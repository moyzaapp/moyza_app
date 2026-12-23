"""Inicio (/dashboard) por rol. PLAN_DASHBOARD_INICIO.md.

Entradas puras (sin `request`) para que se puedan probar sin la app:

- `period()`: período de los query params (semana / mes / año) con su
  navegación. Es el mismo `period()` de `PerformanceReportService`: una sola
  implementación para el Inicio y Resultados Comerciales.
- `agent_home(agent)`: Inicio del agente, con un bloque de la semana en curso
  y otro del mes en curso (PLAN_INICIO_SEMANA_MES.md: se ven los dos a la vez).
- `admin_home()`: Inicio del admin (equipo de la empresa activa), también con
  bloque de semana y de mes, y la tabla de cumplimiento con ambos períodos.

Reglas:
- Todas las consultas se limitan a la empresa del servicio. El servicio
  acepta un id o una lista: el Inicio del agente en la vista unificada
  (PLAN_VISTA_UNIFICADA_AGENTES.md, fase C) recibe todas sus empresas y
  muestra la **suma** (§5-3): métricas y objetivos se calculan por empresa
  (vivo o snapshot, cada una con los suyos) y se suman (`sum_company_metrics`,
  `sum_targets`); agenda, compradores, cartera y tendencia leen de todas.
- "Contactos" es por agente, de sus alertas de cualquier empresa
  (PLAN_LISTAS_AGENTES_POR_EMPRESA.md §3-2): el equipo de una empresa suma
  los de sus agentes estén donde estén las alertas, y la suma de empresas
  del agente los cuenta una sola vez (`sum_company_metrics`).
- "Hojas de visita" por agente (ranking, tabla del equipo, tendencia y
  última actividad) también es de cualquier empresa y cuenta una vez en la
  suma de empresas (PLAN_HOJAS_VISITA_POR_AGENTE.md, D1-D3). El KPI de
  equipo del admin sigue siendo las visitas registradas en la empresa, cada
  una una vez (`_company_visit_count`).
  El Inicio del admin es siempre de una empresa (`admin_home` usa
  `company_id`, la primera y única de la lista).
- Las métricas salen de `PerformanceReportService` (misma fórmula que
  Resultados Comerciales); aquí solo se agrupan por lotes para no lanzar
  una consulta por agente.
- Objetivos según el tipo de período (`PerformanceObjectives`); el % global
  es la media de los % de esas métricas (`completion_pct`).
"""
from dataclasses import dataclass
from datetime import datetime
from datetime import time
from datetime import timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core import business_week
from app.core.config import settings
from app.core.constants import AlertStatus
from app.core.constants import DashboardThresholds
from app.core.constants import FollowUpActionType
from app.core.constants import ManualResultKind
from app.core.constants import PeriodType
from app.core.constants import PropertyStatus
from app.core.constants import VisitStatus
from app.models.agent import Agent
from app.models.agent_performance_report import AgentPerformanceReport
from app.models.agent_performance_target import AgentPerformanceTarget
from app.models.alert_follow_up import AlertFollowUp
from app.models.closing import Closing
from app.models.company import Company
from app.models.property import Property
from app.models.property_alert import PropertyAlert
from app.models.property_visit import PropertyVisit
from app.services import alert_assignment_service
from app.services.alert_view import assignment_start_expr
from app.services.alert_view import get_locked_alert_ids
from app.services.alert_view import real_follow_ups_clause
from app.core.business_calendar import format_business_duration
from app.services.buyer_attention_service import RULE_CALLBACK
from app.services.buyer_attention_service import RULE_NO_ACTION
from app.services.buyer_reminder_service import get_pending_buyers_by_agent
from app.services.company_scope import CompanyIds
from app.services.company_scope import company_match
from app.services.company_scope import counted_visits_filter
from app.services.company_scope import scope_active_agents
from app.services.company_scope import visible_visit_clause
from app.services.performance_report_service import BREAKDOWN_KEYS
from app.services.performance_report_service import Period
from app.services.performance_report_service import PerformanceReportService
from app.services.performance_report_service import business_kind
from app.services.performance_report_service import metrics_source
from app.services.performance_report_service import sum_company_metrics
from app.services.performance_report_service import sum_targets


MADRID = ZoneInfo("Europe/Madrid")

# Bloques de KPIs del agente: con objetivo posible (desglose venta / alquiler)
# y de actividad (solo resultado).
OBJECTIVE_GROUP = ("captaciones_crm", "bajadas", "cierres")
ACTIVITY_GROUP = ("hojas_visita", "contactos")

KPI_LABELS = {
    "captaciones_crm": "Captaciones",
    "bajadas": "Bajadas de precio",
    "cierres": "Cierres",
    "hojas_visita": "Hojas de visita",
    "contactos": "Contactos",
}

# Estado de propiedad -> tono (tokens.md: activa verde, pausada ámbar,
# vendida rojo, archivada gris; reservada "en curso" azul, retirada gris)
PORTFOLIO_TONES = {
    PropertyStatus.ACTIVE: "green",
    PropertyStatus.RESERVED: "blue",
    PropertyStatus.PAUSED: "amber",
    PropertyStatus.SOLD: "red",
    PropertyStatus.WITHDRAWN: "gray",
    PropertyStatus.ARCHIVED: "gray",
}
PORTFOLIO_ORDER = (
    PropertyStatus.ACTIVE,
    PropertyStatus.RESERVED,
    PropertyStatus.PAUSED,
    PropertyStatus.SOLD,
    PropertyStatus.WITHDRAWN,
    PropertyStatus.ARCHIVED,
)

# Evento de la actividad reciente de cada tipo de registro manual
# (`Closing.kind`; PLAN_CAPTACIONES_BAJADAS_MANUALES.md, D5). Captación y
# bajada con el icono y el tono de sus eventos automáticos del CRM.
MANUAL_FEED_EVENTS = {
    ManualResultKind.CIERRE: {
        "kind": "closing", "icon": "check", "tone": "green", "title": "Cierre", "date_text": "firmado",
    },
    ManualResultKind.CAPTACION: {
        "kind": "captacion", "icon": "home", "tone": "gray", "title": "Captación", "date_text": "captada",
    },
    ManualResultKind.BAJADA: {
        "kind": "bajada", "icon": "trending_down", "tone": "amber", "title": "Bajada", "date_text": "bajada",
    },
}

WEEKDAYS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
MONTHS_LONG = (
    "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
)


def madrid_now(now: Optional[datetime] = None) -> datetime:
    """Hora local de Madrid (naive). `now` se interpreta en UTC (naive)."""
    utc = (now or datetime.utcnow()).replace(tzinfo=ZoneInfo("UTC"))
    return utc.astimezone(MADRID).replace(tzinfo=None)


def long_date_es(value) -> str:
    """'miércoles 8 de octubre'."""
    return f"{WEEKDAYS[value.weekday()]} {value.day} de {MONTHS_LONG[value.month - 1]}"


def attention_summary(buyers: list) -> str:
    """'2 pendientes de volver a llamar · 1 sin gestionar' (filas de `get_pending_buyers_by_agent`).

    R1 es siempre «sin gestionar»: `get_pending_buyers_by_agent` ya no trae
    las R1 «sin actividad» (hubo gestión y luego nada), que solo ve el admin
    en /alerts (PLAN_SIN_ACTIVIDAD_AGENTES.md §3.3).
    """
    callback = sum(1 for b in buyers if b["rule"] == RULE_CALLBACK)
    unmanaged = sum(1 for b in buyers if b["rule"] == RULE_NO_ACTION)
    parts = []
    if callback:
        parts.append(f"{callback} {'pendiente' if callback == 1 else 'pendientes'} de volver a llamar")
    if unmanaged:
        parts.append(f"{unmanaged} sin gestionar")
    return " · ".join(parts)


def semaphore(pct: Optional[int]) -> str:
    """Tono del semáforo de cumplimiento (tokens.md): sin objetivo = gris."""
    if pct is None:
        return "gray"
    if pct >= 100:
        return "green"
    if pct >= 60:
        return "amber"
    return "red"


@dataclass
class Kpi:
    key: str
    label: str
    value: int
    previous: Optional[int]
    is_objective: bool = False
    target: Optional[int] = None
    pct: Optional[int] = None
    breakdown: Optional[dict] = None

    @property
    def delta(self) -> Optional[int]:
        if self.previous is None:
            return None
        return self.value - self.previous

    @property
    def tone(self) -> str:
        """Color del valor: semáforo si tiene objetivo definido; neutro si no."""
        return semaphore(self.pct) if self.is_objective else "gray"

    @property
    def bar_pct(self) -> Optional[int]:
        return min(self.pct, 100) if self.pct is not None else None


# Series categóricas sin significado fijo (charts.md), en orden
CATEGORICAL = ("#2563EB", "#F59E0B", "#10B981", "#8B5CF6", "#EF4444", "#6B7280")
OTHERS_COLOR = "#9CA3AF"

# Gráfico de tendencia del Inicio (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §F): métricas
# en el orden del selector y color fijo de cada una («Todo» = una línea por
# métrica; una métrica de un solo comercial = barras de su color). Con «Todos»
# del admin, las barras apiladas usan CATEGORICAL por comercial (top 5 + Otros).
TREND_METRICS = ("hojas_visita", "contactos", "cierres", "captaciones_crm", "bajadas")
TREND_COLORS = dict(zip(TREND_METRICS, CATEGORICAL))
# Comerciales con nombre en las barras apiladas; el resto, «Otros»
TREND_NAMED_AGENTS = 5
# Las que salen de los resultados (registros manuales o CRM, según el interruptor)
TREND_RESULT_INDICATORS = ("cierres", "captaciones_crm", "bajadas")


class DashboardService:

    def __init__(self, db: Session, company_id: CompanyIds):
        self.db = db
        if isinstance(company_id, (list, tuple, set, frozenset)):
            # Sin duplicados y en orden estable (MOYZA primero)
            self.company_ids = sorted(set(company_id))
        else:
            self.company_ids = [company_id]
        # Una empresa: la de siempre. Varias (vista unificada del agente): la
        # primera, solo para lo que no se suma (no lo usa el Inicio del agente)
        self.company_id = self.company_ids[0] if self.company_ids else None
        self.perf = PerformanceReportService(db, self.company_id)

    @property
    def is_multi(self) -> bool:
        """True si el servicio suma varias empresas (vista unificada del agente)."""
        return len(self.company_ids) > 1

    def _per_company(self) -> list:
        """Un servicio por empresa, para lo que se calcula por empresa y se suma."""
        return [DashboardService(self.db, company_id) for company_id in self.company_ids]

    def _company_scope(self):
        """Valor para `company_match` / `get_locked_alert_ids`: un id o la lista."""
        return self.company_ids if self.is_multi else self.company_id

    # ------------------------------------------------------------------
    # Período
    # ------------------------------------------------------------------

    @staticmethod
    def period(
        period_type: str = PeriodType.DEFAULT,
        period_start_str: str = "",
        now: Optional[datetime] = None,
    ) -> Period:
        """Período del Inicio. Tipo desconocido -> semana; fecha vacía o inválida -> en curso."""
        return PerformanceReportService.period(period_type, period_start_str, now=now)

    @staticmethod
    def previous_period(period: Period, now: Optional[datetime] = None) -> Period:
        """Período inmediatamente anterior (para los deltas)."""
        return PerformanceReportService.period(period.period_type, period.prev_str, now=now)

    # ------------------------------------------------------------------
    # Métricas por lotes (todos los agentes de una vez)
    # ------------------------------------------------------------------

    def company_agents(self) -> list:
        # Equipo del Inicio: sin los dados de baja (PLAN_BAJA_USUARIOS.md §4.3)
        # Con varias empresas, los agentes de cualquiera de ellas (puesto del agente)
        return scope_active_agents(self.db.query(Agent), self._company_scope()).order_by(Agent.name.asc()).all()

    def _visit_counts(self, agent_ids, start: datetime, end: datetime) -> dict:
        """Hojas de visita por agente participante (principal + acompañante).

        Por agente, de cualquier empresa (PLAN_HOJAS_VISITA_POR_AGENTE.md, D3;
        mismo criterio que `PerformanceReportService._visits_query`): sin
        filtro de empresa, así que no depende de las empresas del servicio.
        El KPI de equipo es otro (`_company_visit_count`). Solo las firmadas
        (`counted_visits_filter`, PLAN_SEIS_CAMBIOS_DICIEMBRE.md §E).
        """
        counts = {}
        if not agent_ids:
            return counts
        for column in (PropertyVisit.agent_id, PropertyVisit.companion_agent_id):
            rows = (
                self.db.query(column, func.count(PropertyVisit.id))
                .filter(
                    column.in_(agent_ids),
                    counted_visits_filter(),
                    PropertyVisit.created_at >= start,
                    PropertyVisit.created_at <= end,
                )
                .group_by(column)
            )
            # Principal y acompañante nunca coinciden: la suma no duplica
            for agent_id, total in rows:
                counts[agent_id] = counts.get(agent_id, 0) + total
        return counts

    def team_metrics(self, agent_ids, period: Period) -> dict:
        """{agent_id: métricas} del período; snapshot congelado si el período está cerrado.

        Mismo criterio que `PerformanceReportService.metrics_for_period`, con
        una consulta agrupada por indicador en lugar de una por agente. Con
        varias empresas, cada una con su criterio (snapshot o vivo) y sumadas
        con `sum_company_metrics`: los contactos y las hojas de visita, que ya
        son de cualquier empresa en cada parte, cuentan una sola vez
        (PLAN_LISTAS_AGENTES_POR_EMPRESA.md §3-2, PLAN_HOJAS_VISITA_POR_AGENTE.md D2).
        """
        agent_ids = list(agent_ids)
        if not agent_ids:
            return {}

        if self.is_multi:
            per_company = [svc._team_metrics_parts(agent_ids, period) for svc in self._per_company()]
            return {
                agent_id: sum_company_metrics([parts[agent_id] for parts in per_company])
                for agent_id in agent_ids
            }

        return {agent_id: metrics for agent_id, (metrics, _source) in self._team_metrics_parts(agent_ids, period).items()}

    def _team_metrics_parts(self, agent_ids, period: Period) -> dict:
        """{agent_id: (métricas, origen)} en la empresa del servicio (una sola).

        Origen según `metrics_source`: vivo, snapshot nuevo o snapshot antiguo
        (contactos solo de esta empresa), para sumar empresas sin duplicar.
        """
        result = {}
        if not period.is_current:
            for report in self.perf._reports_query(agent_ids).filter(
                AgentPerformanceReport.period_type == period.period_type,
                AgentPerformanceReport.period_start == period.start,
                AgentPerformanceReport.is_locked.is_(True),
            ):
                result[report.agent_id] = (self.perf.report_metrics(report), metrics_source(report))

        live_ids = [agent_id for agent_id in agent_ids if agent_id not in result]
        if live_ids:
            counts = {
                indicator: self.perf.grouped_counts(indicator, period.start, period.end, live_ids)
                for indicator in BREAKDOWN_KEYS
            }
            visits = self._visit_counts(live_ids, period.start, period.end)
            for agent_id in live_ids:
                result[agent_id] = (
                    self.perf.metrics_from_counts(
                        {indicator: counts[indicator].get((agent_id, None)) for indicator in BREAKDOWN_KEYS},
                        visits.get(agent_id, 0),
                    ),
                    metrics_source(None),
                )
        return result

    def team_targets(self, agent_ids, period: Period) -> dict:
        """{agent_id: objetivo}; con varias empresas, la suma de los de cada una
        (si solo hay en una, ese)."""
        agent_ids = list(agent_ids)
        if not agent_ids:
            return {}
        if self.is_multi:
            per_company = [svc.team_targets(agent_ids, period) for svc in self._per_company()]
            summed = {
                agent_id: sum_targets([targets.get(agent_id) for targets in per_company])
                for agent_id in agent_ids
            }
            return {agent_id: target for agent_id, target in summed.items() if target is not None}
        return {
            target.agent_id: target
            for target in self.db.query(AgentPerformanceTarget).filter(
                AgentPerformanceTarget.company_id == self.company_id,
                AgentPerformanceTarget.agent_id.in_(agent_ids),
                AgentPerformanceTarget.period_type == period.period_type,
                AgentPerformanceTarget.period_start == period.start,
            )
        }

    # ------------------------------------------------------------------
    # KPIs
    # ------------------------------------------------------------------

    def build_kpis(self, keys, metrics: dict, previous: Optional[dict], target, period_type: str) -> list:
        objective_keys = set(self.perf.objective_keys(period_type))
        kpis = []
        for key in keys:
            value = self.perf.metric_value(metrics, key)
            is_objective = key in objective_keys
            target_value = self.perf.target_value(target, key) if is_objective else None
            kpis.append(Kpi(
                key=key,
                label=KPI_LABELS[key],
                value=value,
                previous=self.perf.metric_value(previous, key) if previous is not None else None,
                is_objective=is_objective,
                target=target_value,
                pct=self.perf.metric_pct(value, target_value),
                breakdown=self.perf.breakdown(metrics, key),
            ))
        return kpis

    @staticmethod
    def ranking(agent_id: int, completions: dict) -> Optional[dict]:
        """Puesto del agente por % global entre los agentes con objetivos (sin nombres).

        None si el agente no tiene % global o es el único con objetivos.
        Empates comparten puesto.
        """
        mine = completions.get(agent_id)
        ranked = [pct for pct in completions.values() if pct is not None]
        if mine is None or len(ranked) < 2:
            return None
        return {"position": 1 + sum(1 for pct in ranked if pct > mine), "total": len(ranked)}

    # ------------------------------------------------------------------
    # Inicio del agente
    # ------------------------------------------------------------------

    def current_periods(self, now: Optional[datetime] = None) -> tuple:
        """(semana en curso, mes en curso): los dos bloques que muestra el Inicio."""
        return self.period(PeriodType.WEEKLY, now=now), self.period(PeriodType.MONTHLY, now=now)

    def agent_period_block(self, agent: Agent, period: Period, agents=None, now: Optional[datetime] = None) -> dict:
        """Lo que depende del período en el Inicio del agente: KPIs contra
        objetivo, actividad, % global, puesto y la nota del admin."""
        previous_period = self.previous_period(period, now=now)
        agents = agents if agents is not None else self.company_agents()
        agent_ids = [a.id for a in agents]
        if agent.id not in agent_ids:
            agent_ids.append(agent.id)

        metrics_now = self.team_metrics(agent_ids, period)
        metrics_prev = self.team_metrics([agent.id], previous_period)
        targets = self.team_targets(agent_ids, period)

        metrics = metrics_now[agent.id]
        target = targets.get(agent.id)
        completions = {
            agent_id: self.perf.completion_pct(metrics_now[agent_id], targets.get(agent_id), period.period_type)
            for agent_id in agent_ids
        }

        # Solo las métricas con objetivo en este tipo de período (semana: sin cierres)
        objective_keys = self.perf.objective_keys(period.period_type)

        return {
            "period": period,
            "objective_kpis": self.build_kpis(
                [k for k in OBJECTIVE_GROUP if k in objective_keys], metrics, metrics_prev[agent.id], target,
                period.period_type,
            ),
            "activity_kpis": self.build_kpis(
                ACTIVITY_GROUP, metrics, metrics_prev[agent.id], target, period.period_type
            ),
            "objective_keys": objective_keys,
            "has_target": target is not None,
            "completion": completions[agent.id],
            "ranking": self.ranking(agent.id, completions),
            "admin_notes": self.admin_notes(agent.id, period),
        }

    def admin_notes(self, agent_id: int, period: Period) -> str:
        """Observación del admin del período (una por empresa en el snapshot).

        Con varias empresas se unen las que haya; si hay más de una, cada una
        con el nombre de su empresa delante.
        """
        notes = []
        for company_id in self.company_ids:
            perf = self.perf if company_id == self.company_id else PerformanceReportService(self.db, company_id)
            report = perf.get_report(agent_id, period.period_type, period.start)
            text = (report.admin_notes or "").strip() if report else ""
            if text:
                notes.append((company_id, text))
        if len(notes) <= 1:
            return notes[0][1] if notes else ""
        names = {c.id: c.name for c in self.db.query(Company).filter(Company.id.in_([cid for cid, _ in notes]))}
        return "\n\n".join(f"{names.get(cid, '')}: {text}" for cid, text in notes)

    def agent_home(
        self,
        agent: Agent,
        now: Optional[datetime] = None,
        week: Optional[Period] = None,
        month: Optional[Period] = None,
    ) -> dict:
        """Inicio del agente: bloque de la semana y del mes en curso más lo que
        no depende del período (agenda, cartera, tendencia, compradores)."""
        default_week, default_month = self.current_periods(now=now)
        week = week or default_week
        month = month or default_month
        agents = self.company_agents()
        pending_buyers = self.pending_buyers_for_agent(agent.id, now=now)

        return {
            # Propiedades nuevas por revisar (PLAN_REVISION_PROPIEDADES_NUEVAS.md §4.4-2):
            # ventana al entrar y bloque propio encima de «Mis resultados»
            "reviews": self.pending_reviews_for_agent(agent.id),
            "week": self.agent_period_block(agent, week, agents=agents, now=now),
            "month": self.agent_period_block(agent, month, agents=agents, now=now),
            "agenda": self.agenda(agent, now=now),
            "portfolio": self.portfolio(agent, now=now),
            "trend": self.trend_dataset([agent], week, now=now),
            "pending_buyers": pending_buyers,
            "pending_summary": attention_summary(pending_buyers),
        }

    def pending_reviews_for_agent(self, agent_id: int) -> list:
        """Propiedades nuevas que esperan la revisión del agente (`pending` y `fixed`),
        de todas las empresas del servicio, la más antigua primero."""
        from app.services import property_review_service
        return property_review_service.pending_for_agent(self.db, agent_id, self._company_scope())

    # ------------------------------------------------------------------
    # Agenda del agente
    # ------------------------------------------------------------------

    def _latest_follow_up_subquery(self):
        """Último seguimiento (por id) de cada alerta desde su asignación, sin
        las notas del sistema (la de reasignación no tiene próxima acción y
        ocultaría la pendiente).

        Para el agente una alerta reasignada es nueva (PLAN_ALERTA_COMO_NUEVA.md):
        un seguimiento del agente anterior con próxima acción no entra en la
        agenda del nuevo.
        """
        return (
            self.db.query(
                AlertFollowUp.alert_id.label("alert_id"),
                func.max(AlertFollowUp.id).label("follow_up_id"),
            )
            .join(PropertyAlert, PropertyAlert.id == AlertFollowUp.alert_id)
            .filter(real_follow_ups_clause(assignment_start_expr()))
            .group_by(AlertFollowUp.alert_id)
            .subquery()
        )

    def _agent_open_alerts(self, agent_id: int, exclude_ids=()):
        # Empresa de la propia alerta: incluye las búsquedas sin propiedad
        # (PLAN_ALERTA_SIN_REFERENCIA.md)
        query = (
            self.db.query(PropertyAlert)
            .filter(
                company_match(PropertyAlert.company_id, self._company_scope()),
                PropertyAlert.agent_id == agent_id,
                PropertyAlert.status.in_([AlertStatus.PENDING, AlertStatus.IN_PROGRESS]),
            )
        )
        if exclude_ids:
            query = query.filter(PropertyAlert.id.notin_(list(exclude_ids)))
        return query

    def agenda(self, agent: Agent, now: Optional[datetime] = None) -> dict:
        """Hoy y pendiente: próximas acciones vencidas o de hoy y sin leer.

        `next_action_date` se guarda como la hora local que el agente escribe
        (input datetime-local), así que se compara con el final del día de
        hoy en Madrid.

        Las próximas acciones solo cuentan seguimientos desde la asignación de
        cada alerta y solo de alertas que el agente puede abrir: las
        bloqueadas por su cola no salen (PLAN_ALERTA_COMO_NUEVA.md). "Sin
        leer" es un contador que lleva al listado, donde las bloqueadas ya se
        muestran sin datos, así que sigue contando toda la cola.

        Ya no cuenta los compradores en «Sin respuesta» desde hace más de N
        días: duplicaba a R3 «volver a llamar» (PLAN_SIN_ACTIVIDAD_AGENTES.md D5).
        """
        local_now = madrid_now(now)
        end_of_today = datetime.combine(local_now.date(), time(23, 59, 59))
        start_of_today = datetime.combine(local_now.date(), time.min)
        latest = self._latest_follow_up_subquery()
        labels = FollowUpActionType.labels()
        # Con varias empresas, unión de los bloqueos de cada cola (por empresa)
        locked = get_locked_alert_ids(agent.id, self.db, self._company_scope())

        due_query = (
            self._agent_open_alerts(agent.id, exclude_ids=locked)
            .join(latest, latest.c.alert_id == PropertyAlert.id)
            .join(AlertFollowUp, AlertFollowUp.id == latest.c.follow_up_id)
            .filter(
                AlertFollowUp.next_action_date.isnot(None),
                AlertFollowUp.next_action_date <= end_of_today,
            )
        )
        due_total = due_query.count()
        due_rows = (
            due_query.with_entities(PropertyAlert, AlertFollowUp)
            .order_by(AlertFollowUp.next_action_date.asc())
            .limit(DashboardThresholds.AGENDA_LIMIT)
            .all()
        )
        due = [
            {
                "alert_id": alert.id,
                "buyer_name": alert.lead_name or "Comprador sin nombre",
                "action_label": labels.get(follow_up.action_type, follow_up.action_type),
                "when": follow_up.next_action_date,
                "overdue": follow_up.next_action_date < start_of_today,
                # Distintivo de empresa en la fila (vista unificada con varias)
                "company": alert.company if self.is_multi else None,
            }
            for alert, follow_up in due_rows
        ]

        unread = (
            self._agent_open_alerts(agent.id)
            .filter(PropertyAlert.status == AlertStatus.PENDING, PropertyAlert.read_at.is_(None))
            .count()
        )

        return {
            "due": due,
            "due_total": due_total,
            "unread": unread,
            "is_empty": not due_total and not unread,
        }

    def pending_buyers_for_agent(self, agent_id: int, now: Optional[datetime] = None) -> list:
        """Compradores que requieren atención en la ventana de inicio del agente.

        PLAN_RUIDO_CAMPANA.md D1: solo R3 "volver a llamar" (intento N de 3) y
        R1 **sin gestionar** (ningún seguimiento real desde la asignación,
        `never_managed`). Mismo criterio que la ventana del admin
        (PLAN_VENTANA_SIN_GESTION.md). Desde PLAN_SIN_ACTIVIDAD_AGENTES.md las
        R1 "sin actividad" ya no llegan de `get_pending_buyers_by_agent` (ni a
        la campana ni al email); el filtro de abajo queda como red de seguridad.

        Horas hábiles; una fila por alerta. Cada fila trae `rule`, `text`,
        `tone`, `due_label`, `since_label`… Con varias empresas, las filas de
        todas, cada una con su `company` (distintivo); sin varias, `company` es None.
        """
        if not self.is_multi:
            pending = get_pending_buyers_by_agent(
                self.db, settings.BUYER_REMINDER_HOURS, now=now, company_id=self.company_id, agent_id=agent_id,
            )
            buyers = [dict(b, company=None) for b in pending.get((agent_id, self.company_id), [])]
        else:
            # Una sola consulta sin empresa, filtrada después por las del servicio
            pending = get_pending_buyers_by_agent(
                self.db, settings.BUYER_REMINDER_HOURS, now=now, company_id=None, agent_id=agent_id,
            )
            companies = {c.id: c for c in self.db.query(Company).filter(Company.id.in_(self.company_ids))}
            buyers = [
                dict(b, company=companies[company_id])
                for (row_agent_id, company_id), rows in pending.items()
                if row_agent_id == agent_id and company_id in companies
                for b in rows
            ]
        # Red de seguridad: con `include_stalled=False` (por defecto) ya no hay
        # R1 sin `never_managed` (PLAN_SIN_ACTIVIDAD_AGENTES.md §3.3)
        buyers = [b for b in buyers if b["never_managed"] or b["rule"] == RULE_CALLBACK]
        return sorted(buyers, key=lambda b: b["hours_elapsed"], reverse=True)

    # ------------------------------------------------------------------
    # Cartera del agente
    # ------------------------------------------------------------------

    def portfolio(self, agent: Agent, now: Optional[datetime] = None) -> dict:
        rows = (
            self.db.query(Property.status, func.count(Property.id))
            .filter(company_match(Property.company_id, self._company_scope()), Property.agent_id == agent.id)
            .group_by(Property.status)
            .all()
        )
        by_status = {status or PropertyStatus.ACTIVE: total for status, total in rows}
        statuses = [
            {"status": status, "count": by_status[status], "tone": PORTFOLIO_TONES.get(status, "gray")}
            for status in PORTFOLIO_ORDER
            if by_status.get(status)
        ]
        # Estados fuera del catálogo (datos antiguos), al final en gris
        statuses += [
            {"status": status, "count": total, "tone": "gray"}
            for status, total in by_status.items()
            if status not in PORTFOLIO_ORDER and total
        ]

        cutoff = (now or datetime.utcnow()) - timedelta(days=DashboardThresholds.STALE_PROPERTY_DAYS)
        recent_visit = (
            self.db.query(PropertyVisit.id)
            # Un borrador no es aún una visita que cuente (§E de PLAN_SEIS_CAMBIOS_DICIEMBRE.md)
            .filter(PropertyVisit.property_id == Property.id, counted_visits_filter(),
                    PropertyVisit.created_at >= cutoff)
            .exists()
        )
        stale_query = (
            self.db.query(Property)
            .filter(
                company_match(Property.company_id, self._company_scope()),
                Property.agent_id == agent.id,
                Property.status == PropertyStatus.ACTIVE,
                Property.available_clause(),
                # Las recién captadas aún no han tenido tiempo de recibir visitas
                (Property.market_entry_date.is_(None)) | (Property.market_entry_date < cutoff),
                ~recent_visit,
            )
        )
        return {
            "statuses": statuses,
            "total": sum(by_status.values()),
            "stale_total": stale_query.count(),
            "stale": stale_query.order_by(Property.market_entry_date.asc().nullsfirst()).limit(5).all(),
            "stale_days": DashboardThresholds.STALE_PROPERTY_DAYS,
        }

    # ------------------------------------------------------------------
    # Tendencia (una consulta por fuente para todas las semanas y comerciales)
    # ------------------------------------------------------------------

    @staticmethod
    def trend_weeks(period: Period, weeks: int, now: Optional[datetime] = None) -> list:
        """Inicios (UTC naive) de las `weeks` semanas comerciales que terminan en la
        del final del período (o la actual). Viernes 14:00 Madrid
        (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §A); se retrocede en hora de Madrid para
        que el cambio de hora no desplace las 14:00."""
        anchor = min(period.end, now or datetime.utcnow())
        last_start = business_week.week_start_containing(anchor)
        return [business_week.shift_week(last_start, -(weeks - 1 - i)) for i in range(weeks)]

    @staticmethod
    def week_label(week_start: datetime) -> str:
        """«4 dic»: viernes de inicio de la semana comercial, en Madrid."""
        return business_week.week_short_label(week_start)

    @staticmethod
    def _trend_range(week_starts: list) -> tuple:
        """(inicio de la primera semana, fin de la última) de una tendencia."""
        return week_starts[0], business_week.week_end(week_starts[-1])

    def _weekly_contacts(self, agent_ids, start: datetime, end: datetime) -> dict:
        """{(agent_id, inicio de semana comercial): contactos venta + alquiler}.

        Por agente, de sus alertas de cualquier empresa (misma regla que el
        indicador, PLAN_LISTAS_AGENTES_POR_EMPRESA.md §3-2): una sola
        consulta, así que la suma de empresas no duplica nada. La semana va de
        viernes 14:00 a viernes 14:00 Madrid y `date_trunc('week')` no sirve:
        se traen las fechas del rango (pocas semanas, poco volumen) y se
        agrupan aquí con `business_week.week_start_containing`.
        """
        kind = business_kind(PropertyAlert.business_type)
        rows = (
            self.db.query(PropertyAlert.agent_id, PropertyAlert.created_at)
            .filter(
                # Por agente: cuentan también las búsquedas sin propiedad y las
                # alertas de cualquier empresa
                PropertyAlert.agent_id.in_(list(agent_ids)),
                PropertyAlert.created_at >= start,
                PropertyAlert.created_at <= end,
                kind != "otros",
            )
        )
        result = {}
        for agent_id, created_at in rows:
            key = (agent_id, business_week.week_start_containing(created_at))
            result[key] = result.get(key, 0) + 1
        return result

    def _weekly_visits(self, agent_ids, start: datetime, end: datetime) -> dict:
        """{(agent_id, inicio de semana comercial): hojas de visita} por agente participante.

        De cualquier empresa, como `_visit_counts` (PLAN_HOJAS_VISITA_POR_AGENTE.md, D3).
        Agrupadas en Python por semana comercial, como `_weekly_contacts`.
        Solo las firmadas (`counted_visits_filter`), por `created_at`.
        """
        result = {}
        for column in (PropertyVisit.agent_id, PropertyVisit.companion_agent_id):
            rows = (
                self.db.query(column, PropertyVisit.created_at)
                .filter(
                    column.in_(list(agent_ids)),
                    counted_visits_filter(),
                    PropertyVisit.created_at >= start,
                    PropertyVisit.created_at <= end,
                )
            )
            for agent_id, created_at in rows:
                key = (agent_id, business_week.week_start_containing(created_at))
                result[key] = result.get(key, 0) + 1
        return result

    def _weekly_results(self, agent_ids, week_starts: list) -> dict:
        """{indicador: {(agent_id, inicio de semana comercial): n}} de cierres,
        captaciones y bajadas, con la misma regla que los KPI.

        Los indicadores de `MANUAL_INDICATORS` (interruptor, leído en cada
        llamada) salen de `closings` por `kind`, `closed_on` y `created_at`, en
        **una sola consulta** para los tres: empresa del registro dentro de las
        del servicio (la activa en el admin; todas las del agente en la vista
        unificada, que suma empresas) y días de Madrid del viernes de la
        primera semana al viernes siguiente al jueves de la última
        (`business_week.day_bounds` más un día). Cada registro cae en la semana
        de su *momento* (`business_week.record_week_start`,
        PLAN_CAPTACIONES_HORA_REGISTRO.md, D1 y D4, la misma regla que los KPI
        y los snapshots): si se registró el mismo día de su fecha decide la
        hora de registro (un viernes antes de las 14:00 es de la semana que
        acaba ese viernes); si no, la de `week_start_for_date` (§A). Las
        semanas fuera de `week_starts` se descartan: el viernes de inicio
        registrado esa mañana es de la semana anterior y el viernes final
        registrado por la tarde, de la siguiente. Un indicador fuera del
        interruptor vuelve a su cálculo automático con la consulta del
        contador (`_scoped_indicator_query`, una por empresa del servicio).
        """
        from app.services.performance_report_service import MANUAL_INDICATORS

        result = {indicator: {} for indicator in TREND_RESULT_INDICATORS}
        agent_ids = list(agent_ids)
        if not agent_ids or not week_starts:
            return result

        def add_week(indicator, agent_id, week):
            bucket = result[indicator]
            bucket[(agent_id, week)] = bucket.get((agent_id, week), 0) + 1

        def add(indicator, agent_id, when):
            if isinstance(when, datetime):
                week = business_week.week_start_containing(when)
            else:
                week = business_week.week_start_for_date(when)
            add_week(indicator, agent_id, week)

        by_kind = {
            MANUAL_INDICATORS[indicator]: indicator
            for indicator in TREND_RESULT_INDICATORS if indicator in MANUAL_INDICATORS
        }
        if by_kind:
            first_day = business_week.day_bounds(*business_week.week_bounds(week_starts[0]))[0]
            last_day = business_week.day_bounds(*business_week.week_bounds(week_starts[-1]))[1]
            # Un día más: el viernes final registrado esa mañana es de la última semana
            last_day += timedelta(days=1)
            shown_weeks = set(week_starts)
            rows = (
                self.db.query(Closing.agent_id, Closing.kind, Closing.closed_on, Closing.created_at)
                .filter(
                    Closing.kind.in_(list(by_kind)),
                    Closing.agent_id.in_(agent_ids),
                    company_match(Closing.company_id, self._company_scope()),
                    Closing.closed_on >= first_day,
                    Closing.closed_on <= last_day,
                )
            )
            for agent_id, kind, closed_on, created_at in rows:
                week = business_week.record_week_start(closed_on, created_at)
                if week in shown_weeks:
                    add_week(by_kind[kind], agent_id, week)

        start, end = self._trend_range(week_starts)
        for indicator in TREND_RESULT_INDICATORS:
            if indicator in MANUAL_INDICATORS:
                continue
            for svc in (self._per_company() if self.is_multi else [self]):
                spec = svc.perf._indicator_spec(indicator)
                agent_col, date_col = spec[0], spec[1]
                query = svc.perf._scoped_indicator_query(
                    spec, self.db.query(agent_col, date_col), agent_ids, start, end,
                )
                for agent_id, when in query:
                    add(indicator, agent_id, when)
        return result

    def trend_dataset(self, agents, period: Period, now: Optional[datetime] = None) -> dict:
        """Datos del gráfico de tendencia del Inicio (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §F).

        Las `TREND_WEEKS` semanas comerciales hasta la del período (la
        actual), las cinco métricas de `TREND_METRICS` y una serie por
        comercial de `agents` (el equipo activo en el admin; solo él en el
        agente). El JS cambia de métrica y de comercial sin pedir nada más.

        Mismas reglas que los KPI en vivo: hojas de visita firmadas en las que
        participó (cualquier empresa), contactos de sus alertas de cualquier
        empresa (venta y alquiler) y cierres, captaciones y bajadas de la
        empresa del servicio (`_weekly_results`). Una consulta por fuente para
        todas las semanas y todos los comerciales.

        `series[métrica][agent_id]` y `totals[métrica]` (suma de los comerciales,
        semana a semana) son listas de `len(weeks)` enteros.
        """
        weeks = self.trend_weeks(period, DashboardThresholds.TREND_WEEKS, now=now)
        start, end = self._trend_range(weeks)
        agent_ids = [a.id for a in agents]

        counts = {}
        if agent_ids:
            counts["hojas_visita"] = self._weekly_visits(agent_ids, start, end)
            counts["contactos"] = self._weekly_contacts(agent_ids, start, end)
            counts.update(self._weekly_results(agent_ids, weeks))

        series = {
            metric: {
                agent_id: [counts.get(metric, {}).get((agent_id, week), 0) for week in weeks]
                for agent_id in agent_ids
            }
            for metric in TREND_METRICS
        }
        totals = {
            metric: [sum(values[i] for values in series[metric].values()) for i in range(len(weeks))]
            for metric in TREND_METRICS
        }
        return {
            "weeks": [self.week_label(week) for week in weeks],
            "week_ranges": [business_week.week_label(week) for week in weeks],
            "metrics": [
                {"key": metric, "label": KPI_LABELS[metric], "color": TREND_COLORS[metric]}
                for metric in TREND_METRICS
            ],
            "agents": [{"id": a.id, "name": a.name} for a in agents],
            "series": series,
            "totals": totals,
            "palette": list(CATEGORICAL[:TREND_NAMED_AGENTS]),
            "others_color": OTHERS_COLOR,
            "named_agents": TREND_NAMED_AGENTS,
            "is_empty": not any(any(values) for values in totals.values()),
        }

    # ------------------------------------------------------------------
    # Inicio del admin
    # ------------------------------------------------------------------

    def admin_period_block(self, period: Period, agents, now: Optional[datetime] = None) -> dict:
        """Lo que depende del período en el Inicio del admin: KPIs del equipo
        contra objetivo, cumplimiento medio y la fila de cada agente."""
        previous_period = self.previous_period(period, now=now)
        agent_ids = [a.id for a in agents]

        metrics_now = self.team_metrics(agent_ids, period)
        metrics_prev = self.team_metrics(agent_ids, previous_period)
        targets_now = self.team_targets(agent_ids, period)
        targets_prev = self.team_targets(agent_ids, previous_period)

        completions = {
            a.id: self.perf.completion_pct(metrics_now[a.id], targets_now.get(a.id), period.period_type)
            for a in agents
        }
        completions_prev = {
            a.id: self.perf.completion_pct(metrics_prev[a.id], targets_prev.get(a.id), period.period_type)
            for a in agents
        }
        defined = [pct for pct in completions.values() if pct is not None]

        return {
            "period": period,
            "kpis": self.team_objective_kpis(metrics_now, metrics_prev, targets_now, period),
            "completion_avg": round(sum(defined) / len(defined)) if defined else None,
            "completion_agents": len(defined),
            "team": self.team_rows(agents, metrics_now, targets_now, completions, completions_prev, period),
            "objective_keys": self.perf.objective_keys(period.period_type),
            # Agentes sin objetivos definidos (solo tiene sentido avisar del período en curso)
            "missing_targets": [a for a in agents if a.id not in targets_now] if period.is_current else [],
        }

    def admin_home(
        self,
        now: Optional[datetime] = None,
        week: Optional[Period] = None,
        month: Optional[Period] = None,
    ) -> dict:
        """Inicio del admin: bloques de semana y mes (KPIs y filas de la tabla
        de cumplimiento, que la plantilla muestra para la semana), actividad del
        mes, atención, actividad reciente, cesiones recientes y tendencia."""
        now = now or datetime.utcnow()
        default_week, default_month = self.current_periods(now=now)
        week = week or default_week
        month = month or default_month
        agents = self.company_agents()
        agent_ids = [a.id for a in agents]

        week_block = self.admin_period_block(week, agents, now=now)
        month_block = self.admin_period_block(month, agents, now=now)
        # Una sola consulta de atención para la sección y la ventana de inicio
        raw_pending = self._pending_buyers(now)
        pending = self.pending_buyers_by_agent(agents, now=now, raw=raw_pending)

        # Visitas y contactos (sin objetivo) solo del mes, frente al mes anterior (D4)
        prev_month = self.previous_period(month, now=now)
        activity_kpis = self.team_activity_kpis(
            self.team_metrics(agent_ids, month), self.team_metrics(agent_ids, prev_month), month, prev_month,
        )

        return {
            "week": week_block,
            "month": month_block,
            "activity_kpis": activity_kpis,
            "pending_buyers": self._company_alerts().filter(PropertyAlert.status == AlertStatus.PENDING).count(),
            "abandoned_buyers": self.abandoned_buyers_count(now),
            "abandoned_days": DashboardThresholds.ABANDONED_BUYER_DAYS,
            "attention": self.attention(
                agents, pending, now,
                missing_targets=[(week, week_block["missing_targets"]), (month, month_block["missing_targets"])],
            ),
            "feed": self.activity_feed(now),
            "trend": self.trend_dataset(agents, week, now=now),
            # Propiedades nuevas que el captador pidió corregir: ventana al entrar
            # y bloque propio (PLAN_REVISION_PROPIEDADES_NUEVAS.md §4.4-5)
            "review_issues": self.review_issues_for_admin(),
            "pending_by_agent": pending,
            "unmanaged_by_agent": self.unmanaged_by_agent(agents, now=now, raw=raw_pending),
            "recent_cessions": self.recent_cessions(now),
            "recent_cessions_days": DashboardThresholds.RECENT_CESSIONS_DAYS,
        }

    def review_issues_for_admin(self) -> list:
        """Revisiones `issues` de la empresa activa (la más antigua primero)."""
        from app.services import property_review_service
        return property_review_service.issues_for_admin(self.db, self.company_id)

    def recent_cessions(self, now: Optional[datetime] = None) -> list:
        """Cesiones de compradores entre agentes de la empresa en los últimos días
        (PLAN_CEDER_COMPRADORES.md §7-5): el admin no tiene campana, así que el
        aviso `alert_ceded` se ve aquí. Filas del historial con su alerta."""
        now = now or datetime.utcnow()
        return alert_assignment_service.recent_cessions(
            self.db, self.company_id,
            since=now - timedelta(days=DashboardThresholds.RECENT_CESSIONS_DAYS),
            limit=DashboardThresholds.RECENT_CESSIONS_LIMIT,
        )

    # -- KPIs del equipo ----------------------------------------------------

    def _company_visit_count(self, start: datetime, end: datetime) -> int:
        """Visitas de la empresa (cada visita una vez, aunque fuera con acompañante).

        Las registradas en la empresa, sea de quien sea la propiedad
        (PLAN_VISITAS_OTRA_EMPRESA.md §2). Es el KPI de equipo: a diferencia
        de las hojas de visita por agente (`_visit_counts`, de cualquier
        empresa), sigue siendo de la empresa (PLAN_HOJAS_VISITA_POR_AGENTE.md, D3).
        Solo las firmadas (`counted_visits_filter`, PLAN_SEIS_CAMBIOS_DICIEMBRE.md §E).
        """
        return (
            self.db.query(func.count(PropertyVisit.id))
            .filter(
                PropertyVisit.company_id == self.company_id,
                counted_visits_filter(),
                PropertyVisit.created_at >= start,
                PropertyVisit.created_at <= end,
            )
            .scalar()
        ) or 0

    def _sum(self, metrics_by_agent: dict, key: str) -> int:
        return sum(self.perf.metric_value(m, key) for m in metrics_by_agent.values())

    def _team_breakdown(self, metrics_now: dict, key: str) -> Optional[dict]:
        if key not in BREAKDOWN_KEYS:
            return None
        details = [self.perf.breakdown(m, key) for m in metrics_now.values()]
        if details and all(d is not None for d in details):
            return {kind: sum(d[kind] for d in details) for kind in ("venta", "alquiler", "otros")}
        return None

    def team_activity_kpis(self, metrics_now, metrics_prev, period, previous_period) -> list:
        """Visitas de la empresa y contactos del equipo (sin objetivo), con delta."""
        return [
            Kpi("hojas_visita", KPI_LABELS["hojas_visita"],
                self._company_visit_count(period.start, period.end),
                self._company_visit_count(previous_period.start, previous_period.end)),
            Kpi("contactos", KPI_LABELS["contactos"], self._sum(metrics_now, "contactos"),
                self._sum(metrics_prev, "contactos"), breakdown=self._team_breakdown(metrics_now, "contactos")),
        ]

    def team_objective_kpis(self, metrics_now, metrics_prev, targets, period) -> list:
        """Métricas con objetivo en el período, sumadas para el equipo.

        El objetivo del equipo es la suma de los objetivos definidos; si ningún
        agente tiene objetivo, la KPI va sin anillo (tono neutro).
        """
        kpis = []
        for key in self.perf.objective_keys(period.period_type):
            team_target = sum(
                self.perf.target_value(t, key) or 0 for t in targets.values()
            ) or None
            value = self._sum(metrics_now, key)
            kpis.append(Kpi(
                key, KPI_LABELS[key], value, self._sum(metrics_prev, key),
                is_objective=True, target=team_target, pct=self.perf.metric_pct(value, team_target),
                breakdown=self._team_breakdown(metrics_now, key),
            ))
        return kpis

    def _company_alerts(self):
        # Empresa de la propia alerta (las búsquedas pueden no tener propiedad)
        return self.db.query(PropertyAlert).filter(PropertyAlert.company_id == self.company_id)

    def abandoned_buyers_count(self, now: datetime) -> int:
        """Compradores PENDING con más de 7 días (misma regla que Resultados Comerciales).

        Se cuenta desde la asignación: una alerta recién reasignada no está abandonada.
        """
        cutoff = now - timedelta(days=DashboardThresholds.ABANDONED_BUYER_DAYS)
        return (
            self._company_alerts()
            .filter(
                PropertyAlert.status == AlertStatus.PENDING,
                func.coalesce(PropertyAlert.assigned_at, PropertyAlert.created_at) < cutoff,
            )
            .count()
        )

    # -- Cumplimiento del equipo -------------------------------------------

    def team_rows(self, agents, metrics_now, targets, completions, completions_prev, period) -> list:
        """Fila por agente para un período: una celda por métrica (barra, % y
        valor / objetivo si la métrica tiene objetivo; solo el valor si no),
        % global y tendencia frente al período anterior.

        `sort_value` en cada celda y `completion_sort` en la fila alimentan la
        ordenación por columnas en el navegador: en métricas con objetivo se
        ordena por % (sin objetivo definido queda vacío y va al final); en las
        demás, por valor.
        """
        objective_keys = set(self.perf.objective_keys(period.period_type))
        rows = []
        for agent in agents:
            metrics = metrics_now[agent.id]
            target = targets.get(agent.id)
            cells = []
            for key in ("hojas_visita", "contactos", "captaciones_crm", "bajadas", "cierres"):
                value = self.perf.metric_value(metrics, key)
                is_objective = key in objective_keys
                target_value = self.perf.target_value(target, key) if is_objective else None
                pct = self.perf.metric_pct(value, target_value)
                if is_objective:
                    sort_value = pct if pct is not None else ""
                else:
                    sort_value = value
                cells.append({
                    "key": key,
                    "value": value,
                    "is_objective": is_objective,
                    "target": target_value,
                    "pct": pct,
                    "bar_pct": min(pct, 100) if pct is not None else None,
                    "tone": semaphore(pct),
                    "sort_value": sort_value,
                })
            current, previous = completions[agent.id], completions_prev[agent.id]
            if current is None or previous is None:
                trend = None
            elif current > previous:
                trend = "up"
            elif current < previous:
                trend = "down"
            else:
                trend = "flat"
            rows.append({
                "agent": agent,
                "period": period,
                "cells": cells,
                "completion": current,
                "completion_sort": current if current is not None else "",
                "completion_tone": semaphore(current),
                "previous_completion": previous,
                "trend": trend,
                "has_target": target is not None,
            })
        # Primero los de mayor cumplimiento; sin objetivos al final
        rows.sort(key=lambda r: (r["completion"] is None, -(r["completion"] or 0), r["agent"].name.lower()))
        return rows

    # -- Requiere atención -------------------------------------------------

    def _pending_buyers(self, now: Optional[datetime] = None) -> dict:
        """{(agent_id, company_id): [filas]} de los compradores que requieren atención en la empresa."""
        return get_pending_buyers_by_agent(
            self.db, settings.BUYER_REMINDER_HOURS, now=now, company_id=self.company_id,
        )

    def _pending_agents(self, agents, pending: dict) -> dict:
        """{agent_id: Agent} de los grupos de compradores pendientes de la empresa.

        Los del equipo (`agents`) y, además, los agentes de fuera de la
        empresa que llevan alertas suyas (asignar no cambia sus empresas,
        PLAN_LISTAS_AGENTES_POR_EMPRESA.md): sin esto salían "Sin agente".
        """
        known = {a.id: a for a in agents}
        missing = {
            agent_id for (agent_id, company_id) in pending
            if company_id == self.company_id and agent_id is not None and agent_id not in known
        }
        if missing:
            for agent in self.db.query(Agent).filter(Agent.id.in_(missing)):
                known[agent.id] = agent
        return known

    def _outside_label(self, agent) -> Optional[str]:
        """Empresas de un agente que no es de la empresa del servicio (para su distintivo)."""
        if agent is None or any(c.id == self.company_id for c in agent.companies):
            return None
        return ", ".join(c.name for c in sorted(agent.companies, key=lambda c: c.id)) or None

    def pending_buyers_by_agent(self, agents, now: Optional[datetime] = None, raw: Optional[dict] = None) -> list:
        """Compradores que requieren atención agrupados por agente (horas hábiles).

        Por grupo: total, cuántos "volver a llamar" (R3, y de ellos en el
        último intento) y cuántos "sin gestión" (R1), y el más antiguo en horas
        hábiles. `raw`: resultado de `_pending_buyers` ya calculado.
        """
        pending = raw if raw is not None else self._pending_buyers(now)
        by_id = self._pending_agents(agents, pending)
        groups = []
        for (agent_id, company_id), buyers in pending.items():
            if company_id != self.company_id:
                continue
            oldest = max(b["business_hours_elapsed"] for b in buyers)
            agent = by_id.get(agent_id)
            groups.append({
                "agent_id": agent_id,
                "agent_name": agent.name if agent is not None else "Sin agente",
                "outside_company": self._outside_label(agent),
                "count": len(buyers),
                "no_action": sum(1 for b in buyers if b["rule"] == RULE_NO_ACTION),
                "callback": sum(1 for b in buyers if b["rule"] == RULE_CALLBACK),
                "last_attempt": sum(1 for b in buyers if b["is_last_attempt"]),
                "oldest_hours": int(oldest),
                "oldest_label": format_business_duration(oldest),
                "summary": attention_summary(buyers),
            })
        return sorted(groups, key=lambda g: (-g["count"], -g["oldest_hours"]))

    def unmanaged_by_agent(self, agents, now: Optional[datetime] = None, raw: Optional[dict] = None) -> list:
        """Compradores sin gestionar agrupados por agente (ventana de inicio del admin).

        PLAN_VENTANA_SIN_GESTION.md: solo R1 con `never_managed` (ninguna
        gestión desde la asignación; en las reasignadas, desde la última
        reasignación). Fuera los "volver a llamar", que siguen en "Requiere
        atención" (las "paradas" ya no llegan: PLAN_SIN_ACTIVIDAD_AGENTES.md). Por grupo: `count`, el más antiguo en horas
        hábiles y `reassigned`, cuántas llegaron al agente por una
        reasignación o cesión (`previous_agent_id`, ver `BuyerAttention.as_dict`)
        y siguen sin gestión. `raw`: resultado de `_pending_buyers` ya calculado.

        PLAN_LISTAS_AGENTES_POR_EMPRESA.md §3-3: sin los dados de baja. Un
        agente activo de otra empresa con alertas de esta sí sale (con el
        distintivo de sus empresas, `outside_company`): las alertas son de la
        empresa y el admin tiene que poder reasignarlas.
        """
        pending = raw if raw is not None else self._pending_buyers(now)
        by_id = self._pending_agents(agents, pending)
        groups = []
        for (agent_id, company_id), buyers in pending.items():
            if company_id != self.company_id:
                continue
            agent = by_id.get(agent_id)
            if agent is not None and agent.is_active is False:
                continue
            unmanaged = [b for b in buyers if b["never_managed"]]
            if not unmanaged:
                continue
            oldest = max(b["business_hours_elapsed"] for b in unmanaged)
            groups.append({
                "agent_id": agent_id,
                "agent_name": agent.name if agent is not None else "Sin agente",
                "outside_company": self._outside_label(agent),
                "count": len(unmanaged),
                "reassigned": sum(1 for b in unmanaged if b["reassigned"]),
                "oldest_hours": int(oldest),
                "oldest_label": format_business_duration(oldest),
            })
        return sorted(groups, key=lambda g: (-g["count"], -g["oldest_hours"]))

    def last_activity_by_agent(self, agent_ids) -> dict:
        """Última actividad de cada agente: visita (principal o acompañante), seguimiento o alerta leída.

        Visitas, las de cualquier empresa (PLAN_HOJAS_VISITA_POR_AGENTE.md, D3);
        seguimientos y lecturas, en sus alertas de cualquier empresa
        (PLAN_LISTAS_AGENTES_POR_EMPRESA.md §3-2).
        """
        agent_ids = list(agent_ids)
        last = {}

        def keep(agent_id, when):
            if agent_id is not None and when is not None and (agent_id not in last or when > last[agent_id]):
                last[agent_id] = when

        if not agent_ids:
            return last
        for column in (PropertyVisit.agent_id, PropertyVisit.companion_agent_id):
            for agent_id, when in (
                self.db.query(column, func.max(PropertyVisit.created_at))
                .filter(column.in_(agent_ids))
                .group_by(column)
            ):
                keep(agent_id, when)
        for agent_id, when in (
            self.db.query(PropertyAlert.agent_id, func.max(AlertFollowUp.created_at))
            .join(AlertFollowUp, AlertFollowUp.alert_id == PropertyAlert.id)
            .filter(
                PropertyAlert.agent_id.in_(agent_ids),
                # La nota de reasignación la escribe el admin y los seguimientos
                # anteriores a la asignación son del agente previo: no son
                # actividad del agente actual
                AlertFollowUp.action_type.notin_(FollowUpActionType.SYSTEM_ACTIONS),
                AlertFollowUp.created_at >= func.coalesce(PropertyAlert.assigned_at, PropertyAlert.created_at),
            )
            .group_by(PropertyAlert.agent_id)
        ):
            keep(agent_id, when)
        for agent_id, when in (
            self.db.query(PropertyAlert.agent_id, func.max(PropertyAlert.read_at))
            .filter(PropertyAlert.agent_id.in_(agent_ids))
            .group_by(PropertyAlert.agent_id)
        ):
            keep(agent_id, when)
        return last

    def whatsapp_errors_count(self, now: datetime) -> int:
        from app.models.visit_whatsapp_log import VisitWhatsappLog
        cutoff = now - timedelta(hours=DashboardThresholds.WHATSAPP_ERROR_HOURS)
        return (
            self.db.query(func.count(func.distinct(VisitWhatsappLog.visit_id)))
            .join(PropertyVisit, PropertyVisit.id == VisitWhatsappLog.visit_id)
            .filter(
                # La ficha es de la empresa de la visita (PLAN_VISITAS_OTRA_EMPRESA.md)
                PropertyVisit.company_id == self.company_id,
                VisitWhatsappLog.status == "ERROR",
                VisitWhatsappLog.attempted_at >= cutoff,
            )
            .scalar()
        ) or 0

    def reserve_review_days(self) -> int:
        from app.services import alert_reserve_service
        return alert_reserve_service.review_days()

    def reserved_review_count(self, now: datetime) -> int:
        """Compradores en reserva de la empresa con la revisión vencida (nunca rompe el Inicio)."""
        import logging
        from app.services import alert_reserve_service
        try:
            return alert_reserve_service.reserved_review_count(self.db, self.company_ids, now=now)
        except Exception:
            logging.getLogger(__name__).exception("No se pudieron contar las reservas por revisar")
            return 0

    def attention(self, agents, pending: list, now: datetime, missing_targets=None) -> list:
        """Lista calculada (no son notificaciones), de más a menos urgente.

        `missing_targets`: [(period, [agentes sin objetivo])], un aviso por período.
        """
        items = []

        for group in pending:
            text = f"{group['summary']}; el más antiguo, {group['oldest_label']} hábiles"
            if group["last_attempt"]:
                text += f"; {group['last_attempt']} en el tercer intento sin respuesta (toca cerrar)"
            items.append({
                "tone": "red" if group["no_action"] or group["last_attempt"] else "amber",
                "icon": "user",
                "title": f"{group['agent_name']} · {group['count']} "
                         f"{'comprador requiere' if group['count'] == 1 else 'compradores requieren'} atención",
                "text": text,
                "href": f"/alerts?agent_id={group['agent_id']}",
            })

        abandoned = self.abandoned_buyers_count(now)
        if abandoned:
            items.append({
                "tone": "red",
                "icon": "inbox",
                "title": f"{abandoned} {'comprador pendiente' if abandoned == 1 else 'compradores pendientes'} "
                         f"desde hace más de {DashboardThresholds.ABANDONED_BUYER_DAYS} días",
                "text": "Siguen en «Pendiente» sin que nadie los haya atendido",
                "href": "/alerts?status_filter=PENDING",
            })

        # Reservas con la revisión vencida (PLAN_RESERVA_COMPRADORES.md D5)
        reserved_due = self.reserved_review_count(now)
        if reserved_due:
            items.append({
                "tone": "amber",
                "icon": "user",
                "title": f"{reserved_due} {'comprador en reserva' if reserved_due == 1 else 'compradores en reserva'} "
                         f"sin revisar desde hace más de {self.reserve_review_days()} días",
                "text": "Sin propiedades nuevas compatibles desde que están en reserva: el agente debe confirmar si siguen buscando o cerrarlos",
                "href": "/alerts?status_filter=RESERVED",
            })

        errors = self.whatsapp_errors_count(now)
        if errors:
            items.append({
                "tone": "amber",
                "icon": "chat",
                "title": f"{errors} {'ficha de visita no enviada' if errors == 1 else 'fichas de visita no enviadas'} por WhatsApp",
                "text": f"Envíos con error en las últimas {DashboardThresholds.WHATSAPP_ERROR_HOURS} h; se pueden reenviar desde Visitas",
                "href": "/visits",
            })

        # Propiedades nuevas (PLAN_REVISION_PROPIEDADES_NUEVAS.md §4.4-5): lo que
        # le toca corregir al admin y lo que el captador no revisa en el plazo
        from app.services import property_review_service
        reviews = property_review_service.counts_for_admin(self.db, self.company_id, now)
        if reviews["issues"]:
            n = reviews["issues"]
            items.append({
                "tone": "amber",
                "icon": "clipboard",
                "title": f"{n} {'propiedad' if n == 1 else 'propiedades'} con observaciones del captador",
                "text": "El captador pide revisar la ficha: corrígela y márcala como corregida",
                "href": "/properties?filtro=revision",
            })
        if reviews["overdue"]:
            n = reviews["overdue"]
            hours = settings.PROPERTY_REVIEW_REMINDER_BUSINESS_HOURS
            items.append({
                "tone": "amber",
                "icon": "clipboard",
                "title": f"{n} {'propiedad nueva sin revisar' if n == 1 else 'propiedades nuevas sin revisar'} "
                         f"desde hace más de {hours} h hábiles",
                "text": "El captador aún no ha confirmado la ficha; puedes marcarla correcta tú",
                "href": "/properties?filtro=revision",
            })

        cutoff = now - timedelta(days=DashboardThresholds.INACTIVE_AGENT_DAYS)
        last = self.last_activity_by_agent([a.id for a in agents])
        for agent in agents:
            when = last.get(agent.id)
            if when is not None and when >= cutoff:
                continue
            if when is None:
                text = "Sin visitas, seguimientos ni compradores leídos registrados"
            else:
                text = f"Última actividad hace {(now - when).days} días"
            items.append({
                "tone": "amber",
                "icon": "clock",
                "title": f"{agent.name} sin actividad en {DashboardThresholds.INACTIVE_AGENT_DAYS} días",
                "text": text,
                "href": f"/alerts?agent_id={agent.id}",
            })

        for period, missing in (missing_targets or []):
            if not missing or not self.perf.objective_keys(period.period_type):
                continue
            items.append({
                "tone": "blue",
                "icon": "flag",
                "title": f"{len(missing)} {'agente sin objetivos' if len(missing) == 1 else 'agentes sin objetivos'} en {period.label}",
                "text": ", ".join(a.name for a in missing[:4]) + ("…" if len(missing) > 4 else ""),
                "href": f"/commercial-results?tab=rendimiento&period_type={period.period_type}&period_start={period.start_str}",
            })

        return items

    # -- Actividad reciente ------------------------------------------------

    def _visit_event_company(self, visit) -> dict:
        """Distintivo de un evento de visita en el feed (PLAN_VISITAS_OTRA_EMPRESA.md §5).

        Propiedad de otra empresa: la de la propiedad ("Propiedad de X").
        Visita registrada por otra empresa a una propiedad suya: la de la
        visita ("Visita de X"). Nada si las dos son la de la empresa.
        """
        prop = visit.property
        if prop is not None and prop.company_id != self.company_id:
            return {"company": prop.company, "company_title": f"Propiedad de {prop.company.name}"}
        if visit.company_id is not None and visit.company_id != self.company_id:
            return {"company": visit.company, "company_title": f"Visita registrada en {visit.company.name}"}
        return {}

    def _visit_event_href(self, visit) -> str:
        """Ficha de la propiedad si es de la empresa; si no (no se abre, o es
        una propiedad externa sin ficha), Visitas."""
        if visit.property is not None and visit.property.company_id == self.company_id:
            return f"/properties/{visit.property_id}"
        return "/visits"

    def activity_feed(self, now: Optional[datetime] = None, days: int = 30) -> list:
        """Últimos eventos de la empresa, de 5 consultas acotadas por fecha y límite.

        Captaciones y bajadas salen de los registros manuales mientras su
        indicador esté en `MANUAL_INDICATORS` (PLAN_CAPTACIONES_BAJADAS_MANUALES.md,
        D5); si se quita la clave, vuelven las del CRM (fecha de entrada al
        mercado e histórico de precios).
        """
        from sqlalchemy.orm import joinedload
        from app.models.property_price_history import PropertyPriceHistory
        # Lectura en cada llamada: el interruptor se puede cambiar (tests)
        from app.services.performance_report_service import MANUAL_INDICATORS

        now = now or datetime.utcnow()
        since = now - timedelta(days=days)
        limit = DashboardThresholds.FEED_LIMIT
        events = []

        # Visitas de la empresa y las que otra empresa registró a sus
        # propiedades (PLAN_VISITAS_OTRA_EMPRESA.md §5), con distintivo
        # (`_visit_event_company`)
        visits = (
            self.db.query(PropertyVisit)
            .options(
                joinedload(PropertyVisit.property).joinedload(Property.agent),
                joinedload(PropertyVisit.property).joinedload(Property.company),
                joinedload(PropertyVisit.company),
                joinedload(PropertyVisit.agent),
                joinedload(PropertyVisit.companion_agent),
            )
            # Sin borradores: una hoja sin firmar no avisa a nadie (§E de
            # PLAN_SEIS_CAMBIOS_DICIEMBRE.md); sale al firmarse, con su fecha
            .filter(visible_visit_clause(self.company_id), counted_visits_filter(),
                    PropertyVisit.created_at >= since)
            .order_by(PropertyVisit.created_at.desc())
            .limit(limit)
            .all()
        )
        for visit in visits:
            prop = visit.property
            owner = prop.agent if prop else None
            visitor = visit.signing_agent
            cross = owner is not None and visitor is not None and owner.id not in visit.participating_agent_ids
            if cross:
                title = f"{visitor.name} visitó el inmueble de {owner.name}"
            elif visitor is not None:
                title = f"{visitor.name} registró una visita"
            else:
                title = "Visita registrada"
            extra = f" · con {visit.companion_agent.name}" if visit.companion_agent else ""
            # `subject`: la del inventario o la externa escrita a mano (sin captador)
            events.append({
                "kind": "visit", "icon": "calendar", "tone": "blue", "cross": cross,
                "external": visit.is_external,
                "title": title,
                "text": f"{visit.subject.title or 'Propiedad'} · visitante: {visit.visitor_name}{extra}",
                "when": visit.created_at, "href": self._visit_event_href(visit),
                **self._visit_event_company(visit),
            })

        signed = (
            self.db.query(PropertyVisit)
            .options(
                joinedload(PropertyVisit.property).joinedload(Property.company),
                joinedload(PropertyVisit.company),
                joinedload(PropertyVisit.agent),
            )
            .filter(
                visible_visit_clause(self.company_id),
                PropertyVisit.visit_status == VisitStatus.COMPLETED,
                PropertyVisit.signature_captured_at.isnot(None),
                PropertyVisit.signature_captured_at >= since,
            )
            .order_by(PropertyVisit.signature_captured_at.desc())
            .limit(limit)
            .all()
        )
        for visit in signed:
            agent = visit.signing_agent
            events.append({
                "kind": "signed", "icon": "document", "tone": "green", "cross": False,
                "external": visit.is_external,
                "title": "Ficha de visita firmada",
                "text": f"{visit.subject.title or 'Propiedad'} · {visit.visitor_name}"
                        + (f" · {agent.name}" if agent else ""),
                "when": visit.signature_captured_at, "href": self._visit_event_href(visit),
                **self._visit_event_company(visit),
            })

        drops = [] if "bajadas" in MANUAL_INDICATORS else (
            self.db.query(PropertyPriceHistory, Property)
            .join(Property, Property.id == PropertyPriceHistory.property_id)
            .filter(
                Property.company_id == self.company_id,
                PropertyPriceHistory.new_price < PropertyPriceHistory.old_price,
                PropertyPriceHistory.created_at >= since,
            )
            .order_by(PropertyPriceHistory.created_at.desc())
            .limit(limit)
            .all()
        )
        for change, prop in drops:
            events.append({
                "kind": "price_drop", "icon": "trending_down", "tone": "amber", "cross": False,
                "title": f"Bajada de precio · {prop.title}",
                "text": f"{_eur(change.old_price)} → {_eur(change.new_price)}",
                "when": change.created_at, "href": f"/properties/{prop.id}",
            })

        # Resultados registrados a mano: cierres (PLAN_CIERRES_MANUALES_Y_DIRECCIONES.md
        # §2.1) y, mientras su indicador sea manual, captaciones y bajadas
        # (PLAN_CAPTACIONES_BAJADAS_MANUALES.md, D5). El evento es el registro
        # (created_at): uno metido tarde aparece al registrarse, con su fecha en
        # el texto. Uno compartido (PLAN_CIERRES_DOS_AGENTES.md) son dos
        # registros con el mismo pair_key y created_at: un solo evento con los
        # dos agentes ("Ana y Bea"), el del Agente 1 (id menor) primero.
        manual_kinds = [kind for kind in MANUAL_INDICATORS.values() if kind in MANUAL_FEED_EVENTS]
        closings = (
            self.db.query(Closing)
            .options(joinedload(Closing.agent), joinedload(Closing.shared_with_agent),
                     joinedload(Closing.property))
            .filter(
                Closing.company_id == self.company_id,
                Closing.kind.in_(manual_kinds),
                Closing.created_at >= since,
            )
            .order_by(Closing.created_at.desc(), Closing.id.asc())
            .limit(limit)
            .all()
        ) if manual_kinds else []
        seen_pairs = set()
        for closing in closings:
            if closing.pair_key:
                if closing.pair_key in seen_pairs:
                    continue
                seen_pairs.add(closing.pair_key)
            feed = MANUAL_FEED_EVENTS[closing.kind]
            subject = closing.property.title if closing.property and closing.property.title else closing.business_type
            names = [a.name for a in (closing.agent, closing.shared_with_agent) if a is not None]
            text_parts = [" y ".join(names) or None]
            if closing.property and closing.property.title:
                text_parts.append(closing.business_type)
            text_parts.append(f"{feed['date_text']} el {closing.closed_on.strftime('%d/%m/%Y')}")
            events.append({
                "kind": feed["kind"], "icon": feed["icon"], "tone": feed["tone"], "cross": False,
                "title": f"{feed['title']} · {subject}",
                "text": " · ".join(p for p in text_parts if p),
                "when": closing.created_at,
                "href": f"/commercial-results?tab=registros&year={closing.closed_on.year}&kind={closing.kind}",
            })

        captures = [] if "captaciones_crm" in MANUAL_INDICATORS else (
            self.db.query(Property)
            .options(joinedload(Property.agent))
            .filter(
                Property.company_id == self.company_id,
                Property.market_entry_date.isnot(None),
                Property.market_entry_date >= since,
                Property.market_entry_date <= now,
            )
            .order_by(Property.market_entry_date.desc())
            .limit(limit)
            .all()
        )
        for prop in captures:
            events.append({
                "kind": "capture", "icon": "home", "tone": "gray", "cross": False,
                "title": f"Captación · {prop.title}",
                "text": " · ".join(x for x in (prop.business_type, prop.agent.name if prop.agent else None) if x),
                "when": prop.market_entry_date, "href": f"/properties/{prop.id}",
            })

        events.sort(key=lambda e: e["when"], reverse=True)
        return events[:limit]


def _eur(value) -> str:
    """120000 -> '120.000 €' (textos.md: espacio antes del símbolo)."""
    if value is None:
        return "—"
    return f"{int(round(value)):,}".replace(",", ".") + " €"
