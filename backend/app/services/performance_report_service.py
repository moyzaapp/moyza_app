"""Rendimiento por agente: métricas, períodos, objetivos y snapshots.

PLAN_RESULTADOS_COMERCIALES.md. Reglas:

- Las métricas se calculan para una empresa (`company_id`): captaciones y
  bajadas, de sus propiedades; cierres, de sus registros. Un agente que está
  en las dos empresas tiene resultados, objetivos y snapshots separados.
- Excepciones **por agente**, de cualquier empresa:
  - "contactos" sale de las alertas (`AGENT_WIDE_INDICATORS`,
    PLAN_LISTAS_AGENTES_POR_EMPRESA.md §3-2): cuenta las alertas que lleva
    en cualquier empresa, no solo en la del servicio. Un agente de MOYZA con
    alertas de MOES las suma en Rendimiento de MOYZA.
  - "hojas de visita" (PLAN_HOJAS_VISITA_POR_AGENTE.md, D1): todas las
    visitas en las que participó (principal o acompañante), las registre la
    empresa que las registre. Si se cambian los agentes de una visita o se
    borra, `refresh_visits_snapshot` recalcula los snapshots congelados.
- La vista unificada del agente (PLAN_VISTA_UNIFICADA_AGENTES.md §5-3) suma
  sus empresas con `sum_company_metrics` (contactos y hojas de visita una
  sola vez) y `sum_targets`.
- Captaciones, bajadas y cierres se desglosan en venta / alquiler. El tipo
  sale de la propiedad; en cierres, del propio registro. Lo que no es venta
  ni alquiler cuenta en el total ("otros") pero en ningún tipo.
- Cierres = registros de `closings` que mete el admin a mano
  (PLAN_CIERRES_MANUALES_Y_DIRECCIONES.md §2.1), no los seguimientos
  «Cerrado» de las alertas. Captaciones y bajadas, mientras estén en
  `MANUAL_INDICATORS` (PLAN_CAPTACIONES_BAJADAS_MANUALES.md), también: los
  registros de `closings` de su tipo (`Closing.kind`), y no las propiedades
  ni el histórico de precios del CRM. Si se registra o borra uno en un
  período ya congelado, `refresh_manual_snapshot` recalcula sus columnas.
- Períodos semana, mes y año. El período en curso se calcula en vivo; uno
  pasado se lee de su snapshot congelado si existe. La semana es la semana
  comercial de viernes 14:00 a viernes 14:00 hora de Madrid, en UTC naive
  (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §A, `app/core/business_week.py`); los
  snapshots semanales antiguos (lunes 00:00) conservan su tramo y etiqueta.
- Las métricas con objetivo dependen del período (`PerformanceObjectives`).
- Trazabilidad (PLAN_TRAZABILIDAD_INDICADORES.md): `indicator_rows` devuelve
  los registros que componen cada número con la MISMA consulta que el
  contador (`_scoped_indicator_query` / `_visits_query`), de modo que
  `len(filas) == número de la tarjeta` por construcción.
"""
import calendar
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Optional

from sqlalchemy import Date
from sqlalchemy import case
from sqlalchemy import extract
from sqlalchemy import func
from sqlalchemy.orm import Session
from sqlalchemy.orm import joinedload

from app.core import business_week
from app.core.constants import ManualResultKind
from app.core.constants import PerformanceObjectives
from app.core.constants import PeriodType
from app.models.agent import Agent
from app.models.agent_performance_report import AgentPerformanceReport
from app.models.agent_performance_target import AgentPerformanceTarget
from app.models.closing import Closing
from app.models.closing import closing_moment_sql
from app.models.company import Company
from app.models.property import Property
from app.models.property_alert import PropertyAlert
from app.models.property_price_history import PropertyPriceHistory
from app.models.property_visit import PropertyVisit
from app.services.company_scope import scope_active_agents
from app.services.company_scope import scope_agents
from app.services.company_scope import counted_visits_filter
from app.services.company_scope import visits_for_agent


SALE = "venta"
RENT = "alquiler"
OTHER = "otros"
KINDS = (SALE, RENT, OTHER)

# Métricas con desglose venta / alquiler -> (clave venta, clave alquiler)
BREAKDOWN_KEYS = {
    "contactos": ("contactos_venta", "contactos_alquiler"),
    "captaciones_crm": ("captaciones_venta", "captaciones_alquiler"),
    "bajadas": ("bajadas_venta", "bajadas_alquiler"),
    "cierres": ("cierres_venta", "cierres_alquiler"),
}

# Indicadores que cuentan registros manuales de `closings` (indicador -> tipo
# `Closing.kind`; PLAN_CAPTACIONES_BAJADAS_MANUALES.md, D2). Es el interruptor:
# mientras un indicador esté aquí, solo cuenta lo que registra el admin y lo
# automático no suma. Quitar una clave devuelve el cálculo automático de
# `_indicator_spec` (propiedades del CRM o histórico de precios) sin
# migración; los snapshots ya congelados conservan su cifra.
MANUAL_INDICATORS = {
    "captaciones_crm": ManualResultKind.CAPTACION,
    "bajadas": ManualResultKind.BAJADA,
    "cierres": ManualResultKind.CIERRE,
}

# Períodos de snapshot que se recalculan al registrar o borrar un resultado
# manual: los del objetivo del indicador (cierres no tiene objetivo semanal)
MANUAL_SNAPSHOT_PERIODS = {
    "captaciones_crm": (PeriodType.WEEKLY, PeriodType.MONTHLY, PeriodType.YEARLY),
    "bajadas": (PeriodType.WEEKLY, PeriodType.MONTHLY, PeriodType.YEARLY),
    "cierres": (PeriodType.MONTHLY, PeriodType.YEARLY),
}

# Indicadores por agente sin filtrar por empresa: salen de las alertas que
# lleva, de cualquier empresa (PLAN_LISTAS_AGENTES_POR_EMPRESA.md §3-2), y sus
# claves de métricas. Captaciones, bajadas y cierres siguen por empresa: la del
# registro manual (o la de la propiedad si captaciones o bajadas vuelven a ser
# automáticas).
AGENT_WIDE_INDICATORS = ("contactos",)
AGENT_WIDE_METRIC_KEYS = tuple(key for ind in AGENT_WIDE_INDICATORS for key in BREAKDOWN_KEYS[ind])

# Claves que `sum_company_metrics` toma una sola vez al sumar empresas: las de
# contactos y las hojas de visita, que también son por agente de cualquier
# empresa (PLAN_HOJAS_VISITA_POR_AGENTE.md, D1-D2).
AGENT_WIDE_ONCE_KEYS = AGENT_WIDE_METRIC_KEYS + ("hojas_visita",)

# Origen de las métricas de una empresa para `sum_company_metrics`
SOURCE_LIVE = "live"                  # calculadas ahora (contactos de cualquier empresa)
SOURCE_SNAPSHOT = "snapshot"          # snapshot con contactos de cualquier empresa
SOURCE_SNAPSHOT_COMPANY = "snapshot_company"  # snapshot antiguo: contactos solo de su empresa

# Métricas de la pestaña Rendimiento, en orden de presentación
RESULT_METRICS = ("captaciones_crm", "bajadas", "cierres", "contactos", "hojas_visita")

# Tipos que suman en el total de cada indicador. Contactos solo cuenta venta y
# alquiler (`metrics_from_counts`); el resto, también "otros".
COUNTED_KINDS = {"contactos": (SALE, RENT)}

# Filas por página en el panel de detalle de un indicador
INDICATOR_ROWS_PAGE = 50

# Indicadores de la pestaña Evolución (orden del selector)
EVOLUTION_INDICATORS = ("captaciones_crm", "cierres", "bajadas")

# Columnas de métricas que se congelan en `agent_performance_reports`
SNAPSHOT_METRIC_KEYS = (
    "contactos_venta",
    "contactos_alquiler",
    "bajadas",
    "bajadas_venta",
    "bajadas_alquiler",
    "captaciones_crm",
    "captaciones_venta",
    "captaciones_alquiler",
    "cierres",
    "cierres_venta",
    "cierres_alquiler",
    "hojas_visita",
    "calidad_cartera",
)

# Años navegables: fuera de este rango se vuelve al período en curso
MIN_PERIOD_YEAR = 2000

MONTH_NAMES = (
    "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
    "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre",
)
MONTH_ABBR = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")


@dataclass(frozen=True)
class Period:
    """Período resuelto a partir de los query params, con su navegación."""

    period_type: str
    start: datetime
    end: datetime
    prev_start: datetime
    next_start: datetime
    current_start: datetime
    is_current: bool
    show_next: bool
    label: str

    # Fechas `YYYY-MM-DD` de los enlaces. En la semana, la del viernes de
    # inicio en hora de Madrid (`business_week.start_param`), que
    # `PerformanceReportService.period` vuelve a convertir en el mismo inicio.

    def _param(self, value: datetime) -> str:
        if self.period_type == PeriodType.WEEKLY:
            return business_week.start_param(value)
        return value.strftime("%Y-%m-%d")

    @property
    def start_str(self) -> str:
        return self._param(self.start)

    @property
    def prev_str(self) -> str:
        return self._param(self.prev_start)

    @property
    def next_str(self) -> str:
        return self._param(self.next_start)


def _empty_counts() -> dict:
    return {kind: 0 for kind in KINDS}


def sum_metrics(metrics_list) -> dict:
    """Suma de varios diccionarios de métricas (un agente en varias empresas).

    PLAN_VISTA_UNIFICADA_AGENTES.md §5-3: las métricas del agente en la vista
    unificada son la suma de sus empresas. Cada empresa conserva su cálculo
    (vivo o snapshot); aquí solo se suman. Una clave que es None en todas
    sigue siendo None (p. ej. un desglose anterior a los snapshots con
    desglose); si solo falta en alguna, cuenta como 0.
    """
    metrics_list = [m for m in metrics_list if m is not None]
    if len(metrics_list) == 1:
        return dict(metrics_list[0])
    keys = []
    for metrics in metrics_list:
        keys.extend(k for k in metrics if k not in keys)
    result = {}
    for key in keys:
        values = [m.get(key) for m in metrics_list]
        result[key] = None if all(v is None for v in values) else sum(v or 0 for v in values)
    return result


def metrics_source(report) -> str:
    """Origen de unas métricas: vivo (sin snapshot) o el tipo de snapshot."""
    if report is None:
        return SOURCE_LIVE
    return SOURCE_SNAPSHOT if getattr(report, "contacts_all_companies", False) else SOURCE_SNAPSHOT_COMPANY


def sum_company_metrics(parts) -> dict:
    """Suma de las métricas de un agente en varias empresas sin contar dos
    veces sus contactos (PLAN_LISTAS_AGENTES_POR_EMPRESA.md §3-2) ni sus
    hojas de visita (PLAN_HOJAS_VISITA_POR_AGENTE.md, D2).

    `parts`: [(métricas, origen)] con el origen de `metrics_source`. Todo se
    suma (`sum_metrics`) salvo:

    - `AGENT_WIDE_METRIC_KEYS` (contactos), que en vivo y en los snapshots
      nuevos ya traen las alertas de todas sus empresas en cada parte: se
      toman una vez (el snapshot congelado si hay, el mayor si hay varios;
      si no, el vivo). Los snapshots antiguos solo contaban su empresa: si
      todas las partes son antiguas, se suman como antes.
    - `hojas_visita`, que se toma una vez **siempre** con el mismo criterio
      (congelado si hay, el mayor; si no, el vivo), sin mirar
      `contacts_all_companies`: la migración `u7v8w9x0y1z2` recalculó todos
      los snapshots congelados con la regla por agente (D4).
    """
    parts = [(m, source) for m, source in parts if m is not None]
    if not parts:
        return {}
    result = sum_metrics([m for m, _ in parts])
    if len(parts) == 1:
        return result
    snapshots = [m for m, source in parts if source == SOURCE_SNAPSHOT]
    live = [m for m, source in parts if source == SOURCE_LIVE]
    frozen = [m for m, source in parts if source != SOURCE_LIVE]
    for key in AGENT_WIDE_ONCE_KEYS:
        if key not in result:
            continue
        # Hojas de visita: cualquier snapshot congelado ya es por agente
        candidates = frozen if key == "hojas_visita" else snapshots
        if candidates:
            result[key] = max((m.get(key) or 0) for m in candidates)
        elif live:
            result[key] = live[0].get(key) or 0
    return result


@dataclass(frozen=True)
class SummedTarget:
    """Objetivo de un agente sumado entre empresas (mismos atributos `target_*`
    que `AgentPerformanceTarget`, para `target_value`)."""

    target_contactos: Optional[int] = None
    target_bajadas: Optional[int] = None
    target_captaciones_crm: Optional[int] = None
    target_cierres: Optional[int] = None
    target_hojas_visita: Optional[int] = None


def sum_targets(targets):
    """Suma de los objetivos de un agente en varias empresas (§5-3).

    None si no hay objetivo en ninguna; si solo hay en una, sus valores. Un
    campo sin valor en todas sigue siendo None.
    """
    targets = [t for t in targets if t is not None]
    if not targets:
        return None
    if len(targets) == 1:
        return targets[0]
    values = {}
    for field_name in PerformanceObjectives.TARGET_FIELDS.values():
        parts = [getattr(t, field_name, None) for t in targets]
        values[field_name] = None if all(v is None for v in parts) else sum(v or 0 for v in parts)
    return SummedTarget(**values)


def business_kind(column):
    """Expresión SQL: 'venta', 'alquiler' u 'otros' (NULL incluido) sin distinguir mayúsculas."""
    return case(
        (column.ilike(SALE), SALE),
        (column.ilike(RENT), RENT),
        else_=OTHER,
    )


class PerformanceReportService:

    def __init__(self, db: Session, company_id: Optional[int] = None):
        self.db = db
        self.company_id = company_id

    def _require_company(self) -> int:
        if self.company_id is None:
            raise ValueError("PerformanceReportService necesita company_id para esta operación")
        return self.company_id

    # ------------------------------------------------------------------
    # Helpers de período
    # ------------------------------------------------------------------

    @staticmethod
    def _now(now: Optional[datetime] = None) -> datetime:
        return now or datetime.utcnow()

    @classmethod
    def current_week_start(cls, now: Optional[datetime] = None) -> datetime:
        """Inicio de la semana comercial en curso: último viernes 14:00 Madrid (UTC naive).

        PLAN_SEIS_CAMBIOS_DICIEMBRE.md §A; las reglas están en `app/core/business_week.py`.
        """
        return business_week.week_start_containing(cls._now(now))

    @staticmethod
    def week_bounds(period_start: datetime):
        """Viernes 14:00:00 → viernes 13:59:59 Madrid (en UTC naive).

        Un inicio antiguo (lunes 00:00, snapshots de antes del cambio) conserva
        su tramo: lunes 00:00:00 → domingo 23:59:59.
        """
        return business_week.week_bounds(period_start)

    @classmethod
    def current_month_start(cls, now: Optional[datetime] = None) -> datetime:
        today = cls._now(now)
        return datetime(today.year, today.month, 1)

    @staticmethod
    def month_bounds(period_start: datetime):
        """Día 1 00:00:00 → último día 23:59:59"""
        last_day = calendar.monthrange(period_start.year, period_start.month)[1]
        end = datetime(period_start.year, period_start.month, last_day, 23, 59, 59)
        return period_start, end

    @classmethod
    def current_year_start(cls, now: Optional[datetime] = None) -> datetime:
        return datetime(cls._now(now).year, 1, 1)

    @staticmethod
    def year_bounds(period_start: datetime):
        """1 de enero 00:00:00 → 31 de diciembre 23:59:59"""
        return datetime(period_start.year, 1, 1), datetime(period_start.year, 12, 31, 23, 59, 59)

    @classmethod
    def normalize_start(cls, period_type: str, value: datetime) -> datetime:
        """Inicio del período que contiene `value` (viernes 14:00 Madrid, día 1 o 1 de enero).

        Semana: si `value` es un inicio antiguo (lunes 00:00:00 exacto, el
        `period_start` de los snapshots y objetivos congelados antes de la
        semana comercial), se devuelve tal cual. Así un informe antiguo se
        identifica a sí mismo (`is_current_period`, histórico, etiqueta) en
        lugar de caer en la semana comercial que contiene ese lunes.
        """
        if period_type == PeriodType.YEARLY:
            return datetime(value.year, 1, 1)
        if period_type == PeriodType.MONTHLY:
            return datetime(value.year, value.month, 1)
        if business_week.is_legacy_week_start(value):
            return value
        return business_week.week_start_containing(value)

    @classmethod
    def current_period_start(cls, period_type: str, now: Optional[datetime] = None) -> datetime:
        if period_type == PeriodType.YEARLY:
            return cls.current_year_start(now)
        if period_type == PeriodType.MONTHLY:
            return cls.current_month_start(now)
        return cls.current_week_start(now)

    @classmethod
    def period_bounds(cls, period_type: str, period_start: datetime):
        if period_type == PeriodType.YEARLY:
            return cls.year_bounds(period_start)
        if period_type == PeriodType.MONTHLY:
            return cls.month_bounds(period_start)
        return cls.week_bounds(period_start)

    @staticmethod
    def shift_period(period_type: str, period_start: datetime, steps: int) -> datetime:
        """Inicio del período `steps` posiciones antes (<0) o después (>0)."""
        if period_type == PeriodType.YEARLY:
            return datetime(period_start.year + steps, 1, 1)
        if period_type == PeriodType.MONTHLY:
            index = period_start.year * 12 + (period_start.month - 1) + steps
            return datetime(index // 12, index % 12 + 1, 1)
        # Semana: se suman días en hora de Madrid (el cambio de hora no mueve las 14:00)
        return business_week.shift_week(period_start, steps)

    @classmethod
    def previous_period_start(cls, period_type: str, now: Optional[datetime] = None) -> datetime:
        """Inicio del período cerrado justo antes del que está en curso (para congelar)."""
        return cls.shift_period(period_type, cls.current_period_start(period_type, now), -1)

    @classmethod
    def is_current_period(cls, period_type: str, period_start: datetime, now: Optional[datetime] = None) -> bool:
        return cls.normalize_start(period_type, period_start) == cls.current_period_start(period_type, now)

    @classmethod
    def period_label(cls, period_type: str, period_start: datetime) -> str:
        if period_type == PeriodType.YEARLY:
            return str(period_start.year)
        if period_type == PeriodType.MONTHLY:
            return f"{MONTH_NAMES[period_start.month - 1]} {period_start.year}"
        # «vie 4 dic 14:00 – vie 11 dic 14:00 2026»; un inicio antiguo, «23 nov – 29 nov 2026»
        return business_week.week_label(period_start)

    @classmethod
    def parse_period_start(cls, period_type: str, period_start_str: str) -> datetime:
        """Inicio del período de la fecha `YYYY-MM-DD` de la URL (ValueError si no es fecha).

        Semana: la fecha es la del viernes de inicio en Madrid (`Period.start_str`);
        cualquier otro día cae en la semana que empezó el viernes anterior
        (`business_week.week_start_for_date`). Mes y año: su día 1 / 1 de enero.
        """
        day = datetime.strptime(period_start_str, "%Y-%m-%d")
        if period_type == PeriodType.WEEKLY:
            return business_week.week_start_for_date(day.date())
        return cls.normalize_start(period_type, day)

    @classmethod
    def period(cls, period_type: str, period_start_str: str = "", now: Optional[datetime] = None) -> Period:
        """Resuelve tipo y fecha de los query params en un `Period` completo.

        Tipo desconocido -> semana. Fecha vacía o inválida -> período en curso.
        Cualquier fecha se normaliza al inicio de su período (semana: la del
        viernes ≤ esa fecha, ver `parse_period_start`).
        """
        if not PeriodType.is_valid(period_type):
            period_type = PeriodType.DEFAULT

        current_start = cls.current_period_start(period_type, now)

        start = current_start
        if period_start_str:
            try:
                start = cls.parse_period_start(period_type, period_start_str)
            except (ValueError, OverflowError):
                start = current_start
            # Fechas absurdas (año 1, 9999...) desbordan la navegación
            if not MIN_PERIOD_YEAR <= start.year <= current_start.year + 1:
                start = current_start

        _, end = cls.period_bounds(period_type, start)
        next_start = cls.shift_period(period_type, start, 1)

        return Period(
            period_type=period_type,
            start=start,
            end=end,
            prev_start=cls.shift_period(period_type, start, -1),
            next_start=next_start,
            current_start=current_start,
            is_current=start == current_start,
            # No se navega a períodos futuros
            show_next=next_start <= current_start,
            label=cls.period_label(period_type, start),
        )

    # ------------------------------------------------------------------
    # Objetivos por período y % de cumplimiento
    # ------------------------------------------------------------------

    @staticmethod
    def objective_keys(period_type: str) -> tuple:
        return PerformanceObjectives.for_period(period_type)

    @staticmethod
    def metric_value(metrics: dict, key: str) -> int:
        """Valor total de una métrica. Contactos = venta + alquiler."""
        if key == "contactos":
            return (metrics.get("contactos_venta") or 0) + (metrics.get("contactos_alquiler") or 0)
        return metrics.get(key) or 0

    @staticmethod
    def breakdown(metrics: dict, key: str) -> Optional[dict]:
        """{'venta', 'alquiler', 'otros'} de una métrica, o None si no tiene desglose.

        Un snapshot anterior al desglose (columnas NULL) devuelve None: solo
        se conoce el total.
        """
        keys = BREAKDOWN_KEYS.get(key)
        if keys is None:
            return None
        sale, rent = metrics.get(keys[0]), metrics.get(keys[1])
        if sale is None and rent is None:
            return None
        sale, rent = sale or 0, rent or 0
        total = PerformanceReportService.metric_value(metrics, key)
        return {SALE: sale, RENT: rent, OTHER: max(total - sale - rent, 0)}

    @staticmethod
    def target_value(target, key: str) -> Optional[int]:
        if target is None:
            return None
        return getattr(target, PerformanceObjectives.target_field(key), None)

    @staticmethod
    def metric_pct(value: int, target_value: Optional[int]) -> Optional[int]:
        """% entero (sin tope) de un valor sobre su objetivo; None sin objetivo."""
        if not target_value:
            return None
        return max((value or 0) * 100 // target_value, 0)

    @classmethod
    def objective_rows(cls, metrics: dict, target, period_type: str) -> list:
        """Filas de las métricas con objetivo en el período, en el orden de la constante."""
        rows = []
        for key in cls.objective_keys(period_type):
            value = cls.metric_value(metrics, key)
            target_value = cls.target_value(target, key)
            pct = cls.metric_pct(value, target_value)
            rows.append({
                "key": key,
                "label": PerformanceObjectives.LABELS[key],
                "value": value,
                "target": target_value,
                "pct": pct,
                "bar_pct": min(pct, 100) if pct is not None else None,
            })
        return rows

    @classmethod
    def completion_pct(cls, metrics: dict, target, period_type: str) -> Optional[int]:
        """% global: media simple de los % de las métricas con objetivo del período.

        Solo cuentan las métricas con objetivo definido (> 0); cada % se
        limita a 100 para que un indicador sobrado no tape a otro. None si
        el período no tiene ningún objetivo.
        """
        pcts = [
            min(row["pct"], 100)
            for row in cls.objective_rows(metrics, target, period_type)
            if row["pct"] is not None
        ]
        if not pcts:
            return None
        return round(sum(pcts) / len(pcts))

    # ------------------------------------------------------------------
    # Cálculo de métricas
    # ------------------------------------------------------------------

    def _indicator_spec(self, indicator: str):
        """(columna agente, columna fecha, columna tipo, columna empresa, función que monta FROM/JOIN/WHERE).

        Contactos es métrica **por agente** de la alerta: cuenta también las
        búsquedas sin propiedad (PLAN_ALERTA_SIN_REFERENCIA.md) y las alertas
        de cualquier empresa (PLAN_LISTAS_AGENTES_POR_EMPRESA.md §3-2): sin
        columna de empresa (None), `_scoped_indicator_query` no filtra por
        ella. Los indicadores de `MANUAL_INDICATORS` (cierres y, mientras
        estén ahí, captaciones y bajadas) cuentan los registros manuales de
        `closings` de su tipo (agente, empresa, fecha y operación propios; la
        propiedad es opcional). Fuera del interruptor, captaciones y bajadas
        son de la propiedad (specs automáticas, se conservan para volver).
        """
        if indicator in MANUAL_INDICATORS:
            manual_kind = MANUAL_INDICATORS[indicator]

            def build(query):
                # `closed_on` es una fecha: frente a los límites del período
                # (00:00:00 y 23:59:59) entra el día entero. En la semana
                # comercial decide el momento del registro
                # (`_scoped_indicator_query`, PLAN_CAPTACIONES_HORA_REGISTRO.md)
                return query.select_from(Closing).filter(Closing.kind == manual_kind)
            return Closing.agent_id, Closing.closed_on, Closing.business_type, Closing.company_id, build

        if indicator == "contactos":
            def build(query):
                return query.select_from(PropertyAlert)
            return (PropertyAlert.agent_id, PropertyAlert.created_at, PropertyAlert.business_type,
                    None, build)

        if indicator == "captaciones_crm":
            def build(query):
                return query.select_from(Property)
            return Property.agent_id, Property.market_entry_date, Property.business_type, Property.company_id, build

        if indicator == "bajadas":
            def build(query):
                return (
                    query.select_from(PropertyPriceHistory)
                    .join(Property, Property.id == PropertyPriceHistory.property_id)
                    .filter(PropertyPriceHistory.new_price < PropertyPriceHistory.old_price)
                )
            return (Property.agent_id, PropertyPriceHistory.created_at, Property.business_type,
                    Property.company_id, build)

        raise ValueError(f"Indicador desconocido: {indicator}")

    def _scoped_indicator_query(self, spec, query, agent_ids, period_start: datetime, period_end: datetime):
        """FROM/JOIN/WHERE de un indicador: empresa del servicio, agentes y rango de fechas.

        Punto único de la regla de cada indicador: lo usan el contador
        (`grouped_counts`) y el detalle (`indicator_rows`). Un indicador por
        agente (columna de empresa None, `AGENT_WIDE_INDICATORS`) no filtra
        por empresa: cuenta lo del agente en cualquiera.
        """
        agent_col, date_col, _type_col, company_col, build = spec
        company_id = self._require_company()
        if isinstance(date_col.type, Date):
            if date_col is Closing.closed_on and business_week.is_business_week_bounds(period_start, period_end):
                # Semana comercial: decide el momento del registro
                # (PLAN_CAPTACIONES_HORA_REGISTRO.md, D1-D2), un instante UTC que
                # se compara con los límites: la hora de registro si se registró
                # el mismo día de `closed_on` y, si no, `closed_on` a las 14:00
                # de Madrid (el viernes abre semana, como siempre)
                date_col = closing_moment_sql()
            else:
                # Mes, año y semanas antiguas: columna de fecha sin hora
                # (registros manuales), se compara con días, no con instantes
                period_start, period_end = business_week.day_bounds(period_start, period_end)
        query = build(query).filter(
            agent_col.in_(list(agent_ids)),
            date_col >= period_start,
            date_col <= period_end,
        )
        if company_col is not None:
            query = query.filter(company_col == company_id)
        return query

    def _visits_query(self, query, agent_id: int, period_start: datetime, period_end: datetime):
        """Visitas en las que participó el agente (principal o acompañante),
        registradas en **cualquier empresa** (PLAN_HOJAS_VISITA_POR_AGENTE.md,
        D1: como los contactos, no se filtra por `PropertyVisit.company_id`),
        a propiedades de cualquier empresa (PLAN_VISITAS_OTRA_EMPRESA.md §2) o
        externas (`property_id` NULL: sin join con la propiedad, cuentan
        igual); el captador que no estuvo no suma.

        No depende de la empresa del servicio: `refresh_visits_snapshot` la
        usa sin empresa. Mismo rango (`>=` y `<=`) que la migración
        `u7v8w9x0y1z2`, que recalculó con ella los snapshots congelados.

        Solo las firmadas (`counted_visits_filter`, PLAN_SEIS_CAMBIOS_DICIEMBRE.md
        §E): los borradores no cuentan, ni en el contador ni en el detalle
        de la lupa ni al recalcular snapshots. La fecha sigue siendo
        `created_at` (la de la visita, no la de la firma).
        """
        return (
            visits_for_agent(query, agent_id)
            .filter(
                counted_visits_filter(),
                PropertyVisit.created_at >= period_start,
                PropertyVisit.created_at <= period_end,
            )
        )

    def grouped_counts(
        self,
        indicator: str,
        period_start: datetime,
        period_end: datetime,
        agent_ids,
        by_month: bool = False,
    ) -> dict:
        """Conteo por agente (y mes) y tipo: {(agent_id, mes|None): {'venta', 'alquiler', 'otros'}}.

        Una sola consulta agrupada, filtrada por la empresa del servicio
        (la de la propiedad o la del cierre, según el indicador; contactos,
        sin filtro de empresa); `mes` es 1..12 si `by_month`.
        """
        self._require_company()
        agent_ids = list(agent_ids)
        if not agent_ids:
            return {}

        spec = self._indicator_spec(indicator)
        agent_col, date_col, type_col, _company_col, _build = spec

        group_cols = [agent_col.label("agent_id")]
        if by_month:
            group_cols.append(extract("month", date_col).label("month"))
        group_cols.append(business_kind(type_col).label("kind"))

        query = (
            self._scoped_indicator_query(
                spec, self.db.query(*group_cols, func.count().label("total")),
                agent_ids, period_start, period_end,
            )
            .group_by(*group_cols)
        )

        result = {}
        for row in query.all():
            key = (row.agent_id, int(row.month) if by_month else None)
            result.setdefault(key, _empty_counts())[row.kind] += row.total
        return result

    def calculate_metrics(
        self,
        agent_id: int,
        period_start: datetime,
        period_end: datetime,
    ) -> dict:
        """Métricas del agente en la empresa del servicio y el rango dado
        (contactos y hojas de visita, de cualquier empresa)."""
        self._require_company()

        counts = {
            indicator: self.grouped_counts(indicator, period_start, period_end, [agent_id])
            .get((agent_id, None), _empty_counts())
            for indicator in BREAKDOWN_KEYS
        }

        hojas_visita = self._visits_query(
            self.db.query(PropertyVisit), agent_id, period_start, period_end
        ).count()

        return self.metrics_from_counts(counts, hojas_visita)

    @staticmethod
    def metrics_from_counts(counts: dict, hojas_visita: int) -> dict:
        """Diccionario de métricas a partir de los conteos por tipo de cada indicador.

        `counts`: {indicador: {'venta', 'alquiler', 'otros'}} para los
        indicadores de BREAKDOWN_KEYS (falta = 0). Lo usan `calculate_metrics`
        y el cálculo por lotes del Inicio: una sola fórmula.
        """
        def get(indicator):
            return counts.get(indicator) or _empty_counts()

        metrics = {
            # Contactos: solo venta y alquiler, como hasta ahora
            "contactos_venta": get("contactos")[SALE],
            "contactos_alquiler": get("contactos")[RENT],
            "hojas_visita": hojas_visita,
            "calidad_cartera": None,
        }
        for indicator in ("captaciones_crm", "bajadas", "cierres"):
            sale_key, rent_key = BREAKDOWN_KEYS[indicator]
            c = get(indicator)
            metrics[indicator] = c[SALE] + c[RENT] + c[OTHER]
            metrics[sale_key] = c[SALE]
            metrics[rent_key] = c[RENT]
        return metrics

    @staticmethod
    def report_metrics(report: AgentPerformanceReport) -> dict:
        """Métricas congeladas de un snapshot (desglose None si es anterior a él)."""
        return {key: getattr(report, key) for key in SNAPSHOT_METRIC_KEYS}

    def metrics_for_period(self, agent_id: int, period: Period):
        """(métricas, snapshot): en vivo si el período está en curso o no está congelado."""
        report = self.get_report(agent_id, period.period_type, period.start)
        if self.uses_snapshot(period, report):
            metrics = self.report_metrics(report)
        else:
            metrics = self.calculate_metrics(agent_id, period.start, period.end)
        return metrics, report

    @staticmethod
    def uses_snapshot(period: Period, report: Optional[AgentPerformanceReport]) -> bool:
        """True si la tarjeta del período muestra el snapshot congelado y no el vivo."""
        return not period.is_current and report is not None and bool(report.is_locked)

    def period_agents(self, period: Period) -> list:
        """Filas de Rendimiento (PLAN_LISTAS_AGENTES_POR_EMPRESA.md §3-3), por nombre.

        Agentes activos de la empresa (según su ficha, igual a su usuario).
        En un período pasado se añaden los dados de baja de la empresa con
        dato de ese período: snapshot congelado (dato cerrado) o, sin él,
        alguna métrica distinta de cero. En el período en curso, solo activos.
        """
        company_id = self._require_company()
        agents = scope_active_agents(self.db.query(Agent), company_id).order_by(Agent.name.asc(), Agent.id).all()
        if not period.is_current:
            inactive = scope_agents(self.db.query(Agent), company_id).filter(Agent.is_active.is_(False)).all()
            if inactive:
                frozen = {
                    report.agent_id
                    for report in self._reports_query([a.id for a in inactive]).filter(
                        AgentPerformanceReport.period_type == period.period_type,
                        AgentPerformanceReport.period_start == period.start,
                        AgentPerformanceReport.is_locked.is_(True),
                    )
                }
                kept = [
                    agent.id for agent in inactive
                    if agent.id in frozen or any(
                        value for value in self.calculate_metrics(agent.id, period.start, period.end).values()
                    )
                ]
                if kept:
                    ids = [a.id for a in agents] + kept
                    agents = self.db.query(Agent).filter(Agent.id.in_(ids)).order_by(Agent.name.asc(), Agent.id).all()
        return agents

    def agents_period_data(self, agents, period: Period) -> list:
        """Datos de la pestaña Rendimiento: una entrada por agente."""
        data = []
        for agent in agents:
            metrics, report = self.metrics_for_period(agent.id, period)
            target = self.get_target(agent.id, period.period_type, period.start)
            data.append({
                "agent": agent,
                "metrics": metrics,
                "target": target,
                "report": report,
                "values": {key: self.metric_value(metrics, key) for key in RESULT_METRICS},
                "details": {key: self.breakdown(metrics, key) for key in BREAKDOWN_KEYS},
                "objectives": {
                    row["key"]: row
                    for row in self.objective_rows(metrics, target, period.period_type)
                },
                "completion": self.completion_pct(metrics, target, period.period_type),
                "admin_notes": report.admin_notes if report else "",
                "is_locked": report.is_locked if report else False,
            })
        return data

    # ------------------------------------------------------------------
    # Trazabilidad: qué registros componen cada número (solo admin)
    # PLAN_TRAZABILIDAD_INDICADORES.md
    # ------------------------------------------------------------------

    @staticmethod
    def is_traceable(indicator: str) -> bool:
        return indicator in RESULT_METRICS

    def _indicator_rows_query(self, indicator: str, agent_id: int, period_start: datetime, period_end: datetime):
        """Consulta de filas de un indicador: la del contador con entidades en vez de count().

        Devuelve (query, columna de fecha, columna id para desempatar). Cada
        fila de la query es una tupla con las entidades del indicador y, salvo
        en hojas de visita, la etiqueta `kind` calculada con la misma
        expresión que el contador.
        """
        if indicator == "hojas_visita":
            query = self._visits_query(
                self.db.query(PropertyVisit).options(
                    joinedload(PropertyVisit.property).joinedload(Property.company),
                    joinedload(PropertyVisit.company),
                ),
                agent_id, period_start, period_end,
            )
            return query, PropertyVisit.created_at, PropertyVisit.id

        spec = self._indicator_spec(indicator)
        _agent_col, date_col, type_col, _company_col, _build = spec
        kind = business_kind(type_col).label("kind")

        if indicator == "contactos":
            entities = (PropertyAlert, kind)
            # Empresa de la alerta y de su propiedad: distintivo si no es la del servicio
            options = (joinedload(PropertyAlert.property).joinedload(Property.company),
                       joinedload(PropertyAlert.buyer), joinedload(PropertyAlert.company))
            id_col = PropertyAlert.id
        elif indicator in MANUAL_INDICATORS:
            # Registros manuales (cierres y, mientras sean manuales, captaciones y bajadas)
            entities = (Closing, kind)
            options = (joinedload(Closing.property), joinedload(Closing.shared_with_agent))
            id_col = Closing.id
        elif indicator == "captaciones_crm":
            entities = (Property, kind)
            options = ()
            id_col = Property.id
        else:  # bajadas automáticas
            entities = (PropertyPriceHistory, Property, kind)
            options = ()
            id_col = PropertyPriceHistory.id

        query = self._scoped_indicator_query(
            spec, self.db.query(*entities).options(*options), [agent_id], period_start, period_end,
        )
        counted = COUNTED_KINDS.get(indicator)
        if counted:
            query = query.filter(business_kind(type_col).in_(counted))
        return query, date_col, id_col

    @staticmethod
    def _property_fields(prop) -> dict:
        """Referencia, título y ciudad de la propiedad. Sin dirección: decisión §4
        (nota) hasta que se cierre el cambio de "dirección sin número"."""
        if prop is None:
            return {"property_id": None, "property_ref": None, "property_title": None, "property_city": None}
        return {
            "property_id": prop.id,
            "property_ref": prop.referencia,
            "property_title": prop.title,
            "property_city": prop.city,
        }

    @staticmethod
    def _buyer_name(alert) -> str:
        if alert.buyer is not None and alert.buyer.name:
            return alert.buyer.name
        return alert.lead_name

    def _row_dict(self, indicator: str, row, agent_id: int) -> dict:
        if indicator == "hojas_visita":
            visit = row
            foreign_visit = visit.company_id != self.company_id
            return {
                "id": visit.id,
                "date": visit.created_at,
                "visit_id": visit.id,
                "visitor_name": visit.visitor_name,
                "role": "principal" if visit.agent_id == agent_id else "acompañante",
                "status": visit.visit_status,
                "has_pdf": bool(visit.visit_sheet_filepath),
                # Empresa en la que se registró la visita (CSV) y distintivo si
                # no es la del servicio: las hojas de visita son por agente, de
                # cualquier empresa (PLAN_HOJAS_VISITA_POR_AGENTE.md, D6)
                "company_name": visit.company.name if visit.company is not None else "",
                "visit_company": visit.company if foreign_visit else None,
                # La empresa del servicio la abre si es suya o si la propiedad
                # es suya (misma regla que `visible_visit_clause`)
                "visit_visible": not foreign_visit or (
                    visit.property is not None and visit.property.company_id == self.company_id
                ),
                **self._property_fields(visit.property),
                # Propiedad de otra empresa: distintivo y sin enlace a su ficha
                # (PLAN_VISITAS_OTRA_EMPRESA.md §2)
                "property_company": (
                    visit.property.company
                    if visit.property is not None and visit.property.company_id != self.company_id
                    else None
                ),
                # Propiedad externa (fuera del inventario): cuenta igual; sin
                # ficha que enlazar, con el título y la población escritos a mano
                "property_external": visit.is_external,
                **(
                    {"property_title": visit.subject.title, "property_city": visit.subject.city}
                    if visit.is_external else {}
                ),
            }

        if indicator == "contactos":
            alert, kind = row
            prop = alert.property
            return {
                "id": alert.id,
                "date": alert.created_at,
                "kind": kind,
                "alert_id": alert.id,
                "buyer_name": self._buyer_name(alert),
                "is_search": alert.property_id is None,
                "source": alert.source,
                "status": alert.status,
                **self._property_fields(prop),
                # Alerta de otra empresa (PLAN_LISTAS_AGENTES_POR_EMPRESA.md §3-2):
                # distintivo y sin enlace (no se abre desde esta empresa)
                "company_name": alert.company.name if alert.company is not None else "",
                "alert_company": alert.company if alert.company_id != self.company_id else None,
                "property_company": (
                    prop.company if prop is not None and prop.company_id != self.company_id else None
                ),
            }

        if indicator in MANUAL_INDICATORS:
            # Registro manual (cierre, captación o bajada; PLAN_CAPTACIONES_BAJADAS_MANUALES.md)
            closing, kind = row
            return {
                "id": closing.id,
                "manual": True,
                # Tipo de registro (`ManualResultKind`) y su etiqueta
                "record_kind": closing.kind,
                "record_label": ManualResultKind.label(closing.kind),
                # Fecha sin hora (date): el panel y el CSV la pintan sin hora
                "date": closing.closed_on,
                "kind": kind,
                "notes": closing.notes,
                # Registro compartido (PLAN_CIERRES_DOS_AGENTES.md): nombre del otro agente
                "shared_with": closing.shared_with_agent.name if closing.shared_with_agent else None,
                **self._property_fields(closing.property),
            }

        if indicator == "captaciones_crm":
            prop, kind = row
            return {
                "id": prop.id,
                "date": prop.market_entry_date,
                "kind": kind,
                "price": prop.price,
                "status": prop.status,
                **self._property_fields(prop),
            }

        # Bajadas automáticas (fuera de `MANUAL_INDICATORS`)
        change, prop, kind = row
        return {
            "id": change.id,
            "date": change.created_at,
            "kind": kind,
            "old_price": change.old_price,
            "new_price": change.new_price,
            "reason": change.reason,
            **self._property_fields(prop),
        }

    def indicator_rows(
        self,
        indicator: str,
        agent_id: int,
        period_start: datetime,
        period_end: datetime,
        limit: Optional[int] = INDICATOR_ROWS_PAGE,
        offset: int = 0,
    ) -> list:
        """Registros que componen el número del indicador, del más reciente al más antiguo.

        Misma regla que `calculate_metrics` (empresa del servicio o, en
        contactos y hojas de visita, cualquier empresa; agente y rango): sin
        límite, `len(filas) == metric_value(calculate_metrics(), indicador)`.
        `limit=None` devuelve todas (CSV). Cada fila es un dict con lo que pinta
        el panel; `kind` es 'venta', 'alquiler' u 'otros' (no en hojas de visita).
        """
        if not self.is_traceable(indicator):
            raise ValueError(f"Indicador desconocido: {indicator}")

        query, date_col, id_col = self._indicator_rows_query(indicator, agent_id, period_start, period_end)
        query = query.order_by(date_col.desc(), id_col.desc())
        if offset:
            query = query.offset(offset)
        if limit is not None:
            query = query.limit(limit)
        return [self._row_dict(indicator, row, agent_id) for row in query.all()]

    def indicator_live_counts(self, indicator: str, agent_id: int, period_start: datetime, period_end: datetime) -> dict:
        """{'total', 'detail'} del indicador calculado ahora, con la fórmula de las tarjetas."""
        if not self.is_traceable(indicator):
            raise ValueError(f"Indicador desconocido: {indicator}")

        if indicator == "hojas_visita":
            visits = self._visits_query(self.db.query(PropertyVisit), agent_id, period_start, period_end).count()
            metrics = self.metrics_from_counts({}, visits)
        else:
            counts = self.grouped_counts(indicator, period_start, period_end, [agent_id])
            metrics = self.metrics_from_counts({indicator: counts.get((agent_id, None))}, 0)

        return {"total": self.metric_value(metrics, indicator), "detail": self.breakdown(metrics, indicator)}

    def indicator_live_total(self, indicator: str, agent_id: int, period_start: datetime, period_end: datetime) -> int:
        """Total del indicador recalculado ahora (para compararlo con el snapshot)."""
        return self.indicator_live_counts(indicator, agent_id, period_start, period_end)["total"]

    def indicator_frozen(self, indicator: str, agent_id: int, period: Period) -> Optional[dict]:
        """Valor congelado que muestra la tarjeta, o None si la tarjeta se calcula en vivo.

        {'total', 'detail', 'locked_at'}; mismo criterio que `metrics_for_period`.
        """
        report = self.get_report(agent_id, period.period_type, period.start)
        if not self.uses_snapshot(period, report):
            return None
        metrics = self.report_metrics(report)
        return {
            "total": self.metric_value(metrics, indicator),
            "detail": self.breakdown(metrics, indicator),
            "locked_at": report.locked_at,
        }

    @staticmethod
    def date_range_text(period_start: datetime, period_end: datetime) -> str:
        """'entre el 1 y el 31 de octubre de 2026' (agrupa mes y año comunes).

        Una semana comercial se dice con sus horas: 'desde el viernes 4 de
        diciembre a las 14:00 hasta el viernes 11 de diciembre de 2026 a las
        14:00 (hora de Madrid)'. Acepta también fechas (`date`).
        """
        if isinstance(period_start, datetime) and isinstance(period_end, datetime) \
                and business_week.is_business_week_bounds(period_start, period_end):
            return business_week.week_range_text(period_start)

        def month(d):
            return MONTH_NAMES[d.month - 1].lower()

        if period_start.year != period_end.year:
            return (
                f"entre el {period_start.day} de {month(period_start)} de {period_start.year} "
                f"y el {period_end.day} de {month(period_end)} de {period_end.year}"
            )
        if period_start.month != period_end.month:
            return (
                f"entre el {period_start.day} de {month(period_start)} "
                f"y el {period_end.day} de {month(period_end)} de {period_end.year}"
            )
        return f"entre el {period_start.day} y el {period_end.day} de {month(period_end)} de {period_end.year}"

    @classmethod
    def indicator_rule_text(cls, indicator: str, agent, period_start: datetime, period_end: datetime, company) -> str:
        """Regla del indicador en una frase, con agente, empresa y fechas.

        Se mantiene junto a `_indicator_spec`: si cambia una regla, cambia aquí.
        """
        name = agent.name
        brand = company.name
        dates = cls.date_range_text(period_start, period_end)
        # Registros manuales (fecha sin hora): los días que cuentan, como en `_scoped_indicator_query`
        days = cls.date_range_text(*business_week.day_bounds(period_start, period_end))
        if business_week.is_business_week_bounds(period_start, period_end):
            # En la semana comercial decide el momento del registro
            # (PLAN_CAPTACIONES_HORA_REGISTRO.md, D1); en mes y año, solo la fecha
            days += (
                "; un registro hecho el mismo día de su fecha cuenta por la hora de "
                "registro (corte: viernes 14:00)"
            )
        label = PerformanceObjectives.LABELS.get(indicator, indicator)

        if indicator == "contactos":
            return (
                f"{label} = contactos registrados por {name} en sus alertas de cualquier empresa: "
                f"alertas de comprador cuyo agente actual es {name}, de tipo venta o alquiler, "
                f"creadas {dates}. Las de otra empresa cuentan también en {brand} y llevan su distintivo."
            )
        if indicator == "captaciones_crm" and indicator in MANUAL_INDICATORS:
            return (
                f"{label} = captaciones registradas por el administrador en {brand} a nombre de "
                f"{name}, con fecha {days}. El tipo es el que se indicó al registrarla. Una "
                f"captación compartida con otro agente cuenta entera para cada uno."
            )
        if indicator == "bajadas" and indicator in MANUAL_INDICATORS:
            return (
                f"{label} = bajadas de precio registradas por el administrador en {brand} a nombre "
                f"de {name}, con fecha {days}. El tipo es el que se indicó al registrarla. Una "
                f"bajada compartida con otro agente cuenta entera para cada uno."
            )
        if indicator == "captaciones_crm":
            return (
                f"{label} = propiedades de {brand} cuyo agente es {name} y cuya fecha de entrada "
                f"al mercado está {dates}."
            )
        if indicator == "bajadas":
            return (
                f"{label} = cambios de precio a la baja (precio nuevo menor que el anterior) en "
                f"propiedades de {brand} cuyo agente es {name}, registrados {dates}."
            )
        if indicator == "cierres":
            return (
                f"{label} = cierres (firma o venta de una propiedad) registrados por el "
                f"administrador en {brand} a nombre de {name}, con fecha de cierre {days}. "
                f"El tipo es el que se indicó al registrarlo. Un cierre compartido con otro "
                f"agente cuenta entero para cada uno."
            )
        if indicator == "hojas_visita":
            return (
                f"{label} = visitas realizadas por {name} como principal o acompañante, "
                f"registradas en cualquier empresa, a propiedades de cualquier empresa, "
                f"creadas {dates}. Las registradas fuera de {brand} cuentan también aquí "
                f"y llevan su distintivo."
            )
        raise ValueError(f"Indicador desconocido: {indicator}")

    # ------------------------------------------------------------------
    # Evolución anual (pestaña Evolución)
    # ------------------------------------------------------------------

    def yearly_evolution(self, year: int, agents, now: Optional[datetime] = None) -> dict:
        """Series del año para las gráficas: por agente y mes, con desglose y objetivo anual.

        - Meses con snapshot mensual congelado: valores del snapshot.
        - Resto de meses (en curso o sin congelar): en vivo, una consulta
          agrupada por agente, mes y tipo por indicador.
        - Total anual: snapshot anual congelado si existe; si no, la suma
          de los meses.
        """
        self._require_company()
        agents = list(agents)
        agent_ids = [a.id for a in agents]
        year_start, year_end = self.year_bounds(datetime(year, 1, 1))

        live = {
            indicator: self.grouped_counts(indicator, year_start, year_end, agent_ids, by_month=True)
            for indicator in EVOLUTION_INDICATORS
        }

        monthly_snapshots = {}
        yearly_snapshots = {}
        targets = {}
        if agent_ids:
            for report in self._reports_query(agent_ids).filter(
                AgentPerformanceReport.period_type == PeriodType.MONTHLY,
                AgentPerformanceReport.period_start >= year_start,
                AgentPerformanceReport.period_start <= year_end,
                AgentPerformanceReport.is_locked.is_(True),
            ):
                monthly_snapshots[(report.agent_id, report.period_start.month)] = report

            for report in self._reports_query(agent_ids).filter(
                AgentPerformanceReport.period_type == PeriodType.YEARLY,
                AgentPerformanceReport.period_start == year_start,
                AgentPerformanceReport.is_locked.is_(True),
            ):
                yearly_snapshots[report.agent_id] = report

            for target in (
                self.db.query(AgentPerformanceTarget)
                .filter(
                    AgentPerformanceTarget.company_id == self.company_id,
                    AgentPerformanceTarget.agent_id.in_(agent_ids),
                    AgentPerformanceTarget.period_type == PeriodType.YEARLY,
                    AgentPerformanceTarget.period_start == year_start,
                )
            ):
                targets[target.agent_id] = target

        current_year = self.current_year_start(now).year
        current_month = self._now(now).month if year == current_year else None

        agents_data = []
        for agent in agents:
            monthly = {}
            totals = {}
            year_report = yearly_snapshots.get(agent.id)
            year_metrics = self.report_metrics(year_report) if year_report else None

            for indicator in EVOLUTION_INDICATORS:
                series = {kind: [0] * 12 for kind in KINDS}
                for month in range(1, 13):
                    snapshot = monthly_snapshots.get((agent.id, month))
                    if snapshot is not None and month != current_month:
                        counts = self._snapshot_counts(self.report_metrics(snapshot), indicator)
                    else:
                        counts = live[indicator].get((agent.id, month), _empty_counts())
                    for kind in KINDS:
                        series[kind][month - 1] = counts[kind]
                monthly[indicator] = series

                if year_metrics is not None:
                    total_counts = self._snapshot_counts(year_metrics, indicator)
                else:
                    total_counts = {kind: sum(series[kind]) for kind in KINDS}
                totals[indicator] = dict(
                    total_counts,
                    total=sum(total_counts.values()),
                    target=self.target_value(targets.get(agent.id), indicator),
                )

            completion = self.completion_pct(
                {indicator: totals[indicator]["total"] for indicator in EVOLUTION_INDICATORS},
                targets.get(agent.id),
                PeriodType.YEARLY,
            )
            agents_data.append({
                "id": agent.id,
                "name": agent.name,
                "is_active": agent.is_active,
                "totals": totals,
                "monthly": monthly,
                "completion": completion,
                "has_target": agent.id in targets,
            })

        return {
            "year": year,
            "months": [m[:3] for m in MONTH_NAMES],
            "indicators": {key: PerformanceObjectives.LABELS[key] for key in EVOLUTION_INDICATORS},
            "agents": agents_data,
        }

    @classmethod
    def _snapshot_counts(cls, metrics: dict, indicator: str) -> dict:
        """Conteos por tipo de un snapshot; sin desglose, el total va a 'otros'."""
        detail = cls.breakdown(metrics, indicator)
        if detail is None:
            return {SALE: 0, RENT: 0, OTHER: cls.metric_value(metrics, indicator)}
        return detail

    # ------------------------------------------------------------------
    # Persistencia
    # ------------------------------------------------------------------

    def _reports_query(self, agent_ids=None):
        query = self.db.query(AgentPerformanceReport).filter(
            AgentPerformanceReport.company_id == self._require_company()
        )
        if agent_ids is not None:
            query = query.filter(AgentPerformanceReport.agent_id.in_(list(agent_ids)))
        return query

    def get_report(
        self,
        agent_id: int,
        period_type: str,
        period_start: datetime,
    ) -> Optional[AgentPerformanceReport]:
        return (
            self._reports_query()
            .filter(
                AgentPerformanceReport.agent_id == agent_id,
                AgentPerformanceReport.period_type == period_type,
                AgentPerformanceReport.period_start == period_start,
            )
            .first()
        )

    def get_or_create_report(
        self,
        agent_id: int,
        period_type: str,
        period_start: datetime,
        period_end: datetime,
    ) -> AgentPerformanceReport:
        report = self.get_report(agent_id, period_type, period_start)
        if not report:
            report = AgentPerformanceReport(
                agent_id=agent_id,
                company_id=self._require_company(),
                period_type=period_type,
                period_start=period_start,
                period_end=period_end,
            )
            self.db.add(report)
        return report

    def freeze_report(
        self,
        agent_id: int,
        period_type: str,
        period_start: datetime,
        period_end: datetime,
    ) -> AgentPerformanceReport:
        """Calcula métricas y congela el reporte. Las notas se preservan."""
        metrics = self.calculate_metrics(agent_id, period_start, period_end)
        report = self.get_or_create_report(agent_id, period_type, period_start, period_end)

        for key, value in metrics.items():
            setattr(report, key, value)
        # Regla actual de contactos: alertas de cualquier empresa (§3-2)
        report.contacts_all_companies = True

        report.is_locked = True
        report.locked_at = datetime.utcnow()
        report.updated_at = datetime.utcnow()

        self.db.commit()
        return report

    def freeze_all_for_period(
        self,
        period_type: str,
        period_start: datetime,
        period_end: datetime,
    ):
        """Congela el período para los agentes de la empresa del servicio.

        Sin empresa (scheduler), recorre todas las empresas y, en cada una,
        sus agentes: un agente en las dos empresas obtiene dos snapshots.
        """
        if self.company_id is None:
            for company in self.db.query(Company).order_by(Company.id).all():
                PerformanceReportService(self.db, company.id).freeze_all_for_period(
                    period_type, period_start, period_end
                )
            return

        # Snapshots nuevos solo de agentes activos (PLAN_BAJA_USUARIOS.md §4.3);
        # los ya congelados de un dado de baja se conservan
        agents = scope_active_agents(self.db.query(Agent), self.company_id).order_by(Agent.id).all()
        for agent in agents:
            self.freeze_report(agent.id, period_type, period_start, period_end)

    def refresh_manual_snapshot(
        self,
        indicator: str,
        agent_id: int,
        day: date,
        created_at: Optional[datetime] = None,
    ) -> list:
        """Recalcula un indicador manual en los snapshots congelados que contienen `day`.

        Se llama al registrar o borrar un resultado manual (cierre, captación o
        bajada; decisión §4.4 de PLAN_CIERRES_MANUALES_Y_DIRECCIONES.md y
        PLAN_CAPTACIONES_BAJADAS_MANUALES.md §3.2): en los períodos de
        `MANUAL_SNAPSHOT_PERIODS` (cierres, mes y año; captaciones y bajadas,
        también la semana) ya congelados para el agente en la empresa del
        servicio, se actualizan solo las tres columnas del indicador (total,
        venta y alquiler); el resto del snapshot (y `locked_at`) no se toca.
        Un indicador fuera de `MANUAL_INDICATORS` (cálculo automático) no se
        recalcula. Devuelve los snapshots tocados.

        Semana (PLAN_CAPTACIONES_HORA_REGISTRO.md, D5): la del *momento* del
        registro (`business_week.record_week_start(day, created_at)`), que
        para un viernes registrado ese mismo día antes de las 14:00 es la
        semana que acaba ese viernes; sin `created_at`, la de
        `week_start_for_date(day)` como antes. Además, la semana antigua
        (lunes) si existiera. Mes y año, siempre por `day` (D2).
        """
        self._require_company()
        if indicator not in MANUAL_INDICATORS:
            return []
        moment = datetime(day.year, day.month, day.day)
        sale_key, rent_key = BREAKDOWN_KEYS[indicator]
        starts = []
        for period_type in MANUAL_SNAPSHOT_PERIODS[indicator]:
            if period_type == PeriodType.WEEKLY:
                # Semana comercial del momento del registro y, si el día es de
                # antes del cambio, la semana antigua (lunes) de su snapshot congelado
                week_start = (
                    business_week.record_week_start(day, created_at)
                    if created_at is not None
                    else business_week.week_start_for_date(day)
                )
                starts.append((period_type, week_start))
                starts.append((period_type, moment - timedelta(days=moment.weekday())))
            else:
                starts.append((period_type, self.normalize_start(period_type, moment)))
        touched = []
        for period_type, start in starts:
            report = self.get_report(agent_id, period_type, start)
            if report is None or not report.is_locked:
                continue
            _, end = self.period_bounds(period_type, start)
            counts = self.grouped_counts(indicator, start, end, [agent_id]).get((agent_id, None), _empty_counts())
            setattr(report, indicator, counts[SALE] + counts[RENT] + counts[OTHER])
            setattr(report, sale_key, counts[SALE])
            setattr(report, rent_key, counts[RENT])
            report.updated_at = datetime.utcnow()
            touched.append(report)
        if touched:
            self.db.commit()
        return touched

    def refresh_visits_snapshot(self, agent_ids, created_at: datetime) -> list:
        """Recalcula `hojas_visita` de los snapshots congelados que contienen `created_at`.

        PLAN_HOJAS_VISITA_POR_AGENTE.md, D5: se llama tras cambiar los agentes
        de una visita (editar, quitar al acompañante) o borrarla, con los
        agentes de antes y de después. Las hojas de visita son por agente, de
        cualquier empresa, así que se recalculan los snapshots de esos agentes
        en **todas** sus empresas (no necesita `company_id`) y de cualquier
        tipo de período (semana, mes, año) cuyo `[period_start, period_end]`
        contenga la fecha de la visita. Solo cambia `hojas_visita` (y
        `updated_at`); notas, el resto de métricas y `locked_at` se
        conservan. Devuelve los snapshots tocados.
        """
        agent_ids = sorted({agent_id for agent_id in agent_ids if agent_id is not None})
        if not agent_ids or created_at is None:
            return []
        reports = (
            self.db.query(AgentPerformanceReport)
            .filter(
                AgentPerformanceReport.agent_id.in_(agent_ids),
                AgentPerformanceReport.is_locked.is_(True),
                AgentPerformanceReport.period_start <= created_at,
                AgentPerformanceReport.period_end >= created_at,
            )
            .order_by(AgentPerformanceReport.id)
            .all()
        )
        # Un agente en dos empresas tiene un snapshot por empresa con el mismo
        # número: se cuenta una vez por agente y período
        counts = {}
        for report in reports:
            key = (report.agent_id, report.period_start, report.period_end)
            if key not in counts:
                counts[key] = self._visits_query(
                    self.db.query(PropertyVisit), report.agent_id, report.period_start, report.period_end
                ).count()
            report.hojas_visita = counts[key]
            report.updated_at = datetime.utcnow()
        if reports:
            self.db.commit()
        return reports

    # ------------------------------------------------------------------
    # Objetivos
    # ------------------------------------------------------------------

    def get_target(
        self,
        agent_id: int,
        period_type: str,
        period_start: datetime,
    ) -> Optional[AgentPerformanceTarget]:
        return (
            self.db.query(AgentPerformanceTarget)
            .filter(
                AgentPerformanceTarget.company_id == self._require_company(),
                AgentPerformanceTarget.agent_id == agent_id,
                AgentPerformanceTarget.period_type == period_type,
                AgentPerformanceTarget.period_start == period_start,
            )
            .first()
        )

    @staticmethod
    def allowed_target_fields(period_type: str) -> set:
        return {
            PerformanceObjectives.target_field(key)
            for key in PerformanceObjectives.for_period(period_type)
        }

    def save_target(
        self,
        agent_id: int,
        period_type: str,
        period_start: datetime,
        created_by: int,
        **kwargs,
    ) -> AgentPerformanceTarget:
        """Guarda los objetivos del período.

        Solo se escriben los campos con objetivo en ese tipo de período; el
        resto se ignora y lo que ya hubiera guardado se conserva.
        """
        allowed = self.allowed_target_fields(period_type)

        target = self.get_target(agent_id, period_type, period_start)
        if not target:
            target = AgentPerformanceTarget(
                agent_id=agent_id,
                company_id=self._require_company(),
                period_type=period_type,
                period_start=period_start,
                created_by=created_by,
            )
            self.db.add(target)

        for key, value in kwargs.items():
            if key in allowed:
                setattr(target, key, value)

        target.updated_at = datetime.utcnow()
        self.db.commit()
        return target

    def save_notes(
        self,
        agent_id: int,
        period_type: str,
        period_start: datetime,
        period_end: datetime,
        admin_notes: str,
    ) -> AgentPerformanceReport:
        report = self.get_or_create_report(agent_id, period_type, period_start, period_end)
        report.admin_notes = admin_notes
        report.updated_at = datetime.utcnow()
        self.db.commit()
        return report

