"""Resultados Comerciales (solo admin). PLAN_RESULTADOS_COMERCIALES.md.

Una sección con tres pestañas, todas sobre la empresa activa:

- rendimiento: objetivos y resultados por agente (semana / mes / año).
- evolucion: gráficas del año (barras por agente y evolución mensual).
- compradores: estado de las alertas y desempeño por agente (antes la
  pestaña "General" de /alerts-dashboard).
- registros: captaciones, bajadas de precio y cierres registrados a mano
  (alta y borrado), que son el resultado de esas métricas
  (PLAN_CIERRES_MANUALES_Y_DIRECCIONES.md §2.1, PLAN_CAPTACIONES_BAJADAS_MANUALES.md
  D3). `?tab=cierres`, su nombre anterior, lleva a la misma pestaña.

Sustituye a /alerts-dashboard y /performance-reports, que redirigen aquí.
"""
import csv
import io
import logging
import re
import unicodedata
from datetime import date, datetime, timedelta
from urllib.parse import urlencode

from fastapi import APIRouter
from fastapi import Request
from fastapi import Depends
from fastapi import Form
from fastapi import Query

from fastapi.responses import HTMLResponse
from fastapi.responses import RedirectResponse
from fastapi.responses import Response

from sqlalchemy.orm import Session
from sqlalchemy.orm import joinedload

from app.core.business_calendar import madrid_today
from app.core.constants import AlertStatus
from app.core.constants import BusinessType
from app.core.constants import ManualResultKind
from app.core.constants import PerformanceObjectives
from app.core.constants import PeriodType
from app.core.constants import PropertyStatus
from app.db.deps import get_db
from app.models.agent import Agent
from app.models.closing import Closing
from app.models.company import Company
from app.models.property import Property
from app.models.property_alert import PropertyAlert
from app.services import closing_service
from app.services.closing_service import ClosingError
from app.services.company_scope import get_agent_in_company
from app.services.company_scope import scope_active_agents
from app.services.company_scope import scope_alerts
from app.services.company_scope import scope_properties
from app.services.notification_service import notify_admin_note
from app.services import performance_report_service as performance_module
from app.services.performance_report_service import INDICATOR_ROWS_PAGE
from app.services.performance_report_service import MIN_PERIOD_YEAR
from app.services.performance_report_service import PerformanceReportService
from app.services.visit_agents import companion_agent_groups
from app.web.dependencies.auth import is_admin
from app.web.dependencies.company import get_active_company
from app.web.template_env import madrid_dt
from app.web.template_env import templates
from app.web.utils.flash import set_flash

router = APIRouter()
logger = logging.getLogger(__name__)

BASE_URL = "/commercial-results"

TAB_PERFORMANCE = "rendimiento"
TAB_EVOLUTION = "evolucion"
TAB_BUYERS = "compradores"
TAB_RECORDS = "registros"
TABS = (TAB_PERFORMANCE, TAB_EVOLUTION, TAB_BUYERS, TAB_RECORDS)
# Nombres antiguos de pestañas que siguen valiendo (enlaces guardados)
TAB_ALIASES = {"cierres": TAB_RECORDS}

# Pestañas de /alerts-dashboard -> pestañas nuevas
LEGACY_DASHBOARD_TABS = {
    "general": TAB_BUYERS,
    "rendimiento": TAB_PERFORMANCE,
}


def _results_url(**params) -> str:
    query = urlencode({k: v for k, v in params.items() if v not in (None, "")})
    return f"{BASE_URL}?{query}" if query else BASE_URL


def _performance_url(period_type: str, period_start: str, agent_id: int = None) -> str:
    url = _results_url(
        tab=TAB_PERFORMANCE,
        period_type=period_type,
        period_start=period_start,
        open=agent_id,
    )
    return f"{url}#agent-{agent_id}" if agent_id else url


def _forbidden_redirect(message: str = "Solo administradores pueden acceder a Resultados Comerciales"):
    response = RedirectResponse(url="/alerts", status_code=302)
    set_flash(response, "error", message)
    return response


def _company_agents(db: Session, company_id: int):
    """Agentes activos de la empresa según su ficha (igual a su usuario).

    PLAN_LISTAS_AGENTES_POR_EMPRESA.md §3-1 y §3-3: las listas de agentes de
    Resultados siguen la configuración del usuario y no muestran a los dados
    de baja (Evolución y Compradores; Rendimiento usa `period_agents`, que
    conserva su fila en los períodos congelados).
    """
    return scope_active_agents(db.query(Agent), company_id).order_by(Agent.name.asc()).all()


# ---------------------------------------------------------------------------
# Pestaña Compradores (estado de las alertas de la empresa activa)
# ---------------------------------------------------------------------------

def _hours(delta) -> float:
    return delta.total_seconds() / 3600


def _assigned(alert):
    """Desde cuándo tiene la alerta su agente actual (PLAN_ASIGNACION_ALERTAS.md §2.5)."""
    return alert.assigned_at or alert.created_at


def buyers_context(db: Session, company_id: int) -> dict:
    """Pestaña Compradores: totales con todas las alertas de la empresa (también
    las que lleva un agente de fuera) y una fila por agente activo de la
    empresa con alertas (PLAN_LISTAS_AGENTES_POR_EMPRESA.md §3-2)."""
    all_alerts = scope_alerts(db.query(PropertyAlert), company_id).all()

    seven_days_ago = datetime.utcnow() - timedelta(days=7)
    abandoned_alerts = [
        a for a in all_alerts
        # Desde la asignación: una alerta recién reasignada no está abandonada
        if a.status == AlertStatus.PENDING and _assigned(a) and _assigned(a) < seven_days_ago
    ]

    response_times = [
        _hours(a.read_at - _assigned(a)) for a in all_alerts if a.read_at and _assigned(a)
    ]
    avg_response_time = sum(response_times) / len(response_times) if response_times else 0

    agents_data = []
    for agent in _company_agents(db, company_id):
        agent_alerts = [a for a in all_alerts if a.agent_id == agent.id]
        if not agent_alerts:
            continue
        agent_times = [
            _hours(a.read_at - _assigned(a)) for a in agent_alerts if a.read_at and _assigned(a)
        ]
        latest = max(agent_alerts, key=lambda a: a.created_at or datetime.min)
        agents_data.append({
            "agent": agent,
            "total_alerts": len(agent_alerts),
            "pending": sum(1 for a in agent_alerts if a.status == AlertStatus.PENDING),
            "in_progress": sum(1 for a in agent_alerts if a.status == AlertStatus.IN_PROGRESS),
            "completed": sum(1 for a in agent_alerts if a.status == AlertStatus.COMPLETED),
            # En reserva (PLAN_RESERVA_COMPRADORES.md D8): comprador vivo apartado;
            # cuenta en el total (la conversión es completadas / total)
            "reserved": sum(1 for a in agent_alerts if a.status == AlertStatus.RESERVED),
            "avg_response_time": round(sum(agent_times) / len(agent_times), 1) if agent_times else 0,
            "last_activity": latest.created_at,
        })

    agents_data.sort(key=lambda x: x["pending"], reverse=True)

    return {
        "total_alerts": len(all_alerts),
        "pending_alerts": sum(1 for a in all_alerts if a.status == AlertStatus.PENDING),
        "in_progress_alerts": sum(1 for a in all_alerts if a.status == AlertStatus.IN_PROGRESS),
        "completed_alerts": sum(1 for a in all_alerts if a.status == AlertStatus.COMPLETED),
        "reserved_alerts": sum(1 for a in all_alerts if a.status == AlertStatus.RESERVED),
        "abandoned_alerts": abandoned_alerts,
        "avg_response_time": round(avg_response_time, 1),
        "agents_data": agents_data,
    }


# ---------------------------------------------------------------------------
# Pestaña Cierres (registro manual; PLAN_CIERRES_MANUALES_Y_DIRECCIONES.md §2.1)
# ---------------------------------------------------------------------------

def _records_kind(kind) -> str | None:
    """Chip de la pestaña Registros: un tipo de `ManualResultKind` o None (Todos)."""
    # isinstance: llamada directa sin el Form (tests) trae el valor por defecto de FastAPI
    value = kind.strip() if isinstance(kind, str) else ""
    return value if ManualResultKind.is_valid(value) else None


def _records_url(year: int = None, kind: str = None) -> str:
    return _results_url(tab=TAB_RECORDS, year=year, kind=_records_kind(kind))


def _closings_year(year: str, today: date) -> int:
    """Año del listado: el pedido si es válido y no futuro; si no, el en curso."""
    if year.isdigit() and MIN_PERIOD_YEAR <= int(year) <= today.year:
        return int(year)
    return today.year


def closing_operations(closings, company_id: int = None, company_names: dict = None) -> list:
    """Agrupa los registros en operaciones: un cierre compartido (mismo `pair_key`) es una sola.

    Conserva el orden de `closings`. Cada operación es un dict con `closing`
    (el registro del Agente 1, el de id menor), `partner` (el del Agente 2 o
    None) y `partner_name` (nombre del otro agente; PLAN_CIERRES_DOS_AGENTES.md).
    En un cierre entre empresas (PLAN_CIERRES_ENTRE_EMPRESAS.md, D3) el
    registro del otro agente está en la otra empresa y no llega aquí: el
    nombre sale de `shared_with_agent` y `partner_company` lleva las empresas
    del otro agente (de `company_names`, id → nombre) cuando no pertenece a
    `company_id`; si no, None.
    """
    operations = []
    by_pair = {}
    for closing in closings:
        if closing.pair_key and closing.pair_key in by_pair:
            operation = by_pair[closing.pair_key]
            if closing.id < operation["closing"].id:
                operation["closing"], operation["partner"] = closing, operation["closing"]
            else:
                operation["partner"] = closing
            continue
        operation = {"closing": closing, "partner": None}
        operations.append(operation)
        if closing.pair_key:
            by_pair[closing.pair_key] = operation
    for operation in operations:
        main, partner = operation["closing"], operation["partner"]
        if partner is not None and partner.agent is not None:
            operation["partner_name"] = partner.agent.name
        elif main.shared_with_agent is not None:
            operation["partner_name"] = main.shared_with_agent.name
        else:
            operation["partner_name"] = None
        operation["shared"] = bool(main.pair_key)
        partner_agent = partner.agent if partner is not None else main.shared_with_agent
        operation["partner_company"] = None
        if operation["shared"] and partner_agent is not None and company_id is not None:
            partner_company_ids = [c.id for c in partner_agent.companies]
            if company_id not in partner_company_ids:
                operation["partner_company"] = ", ".join(
                    (company_names or {})[i] for i in sorted(partner_company_ids) if i in (company_names or {})
                ) or None
    return operations


def _records_totals(operations: list) -> list:
    """Totales de cabecera por tipo, en el orden de `ManualResultKind.values()`.

    Por operación: un registro compartido por dos agentes cuenta 1 (en la
    métrica cuenta 1 a cada agente)."""
    totals = []
    for kind in ManualResultKind.values():
        ops = [op for op in operations if op["closing"].kind == kind]
        totals.append({
            "kind": kind,
            "total": len(ops),
            "venta": sum(1 for op in ops if op["closing"].business_type == BusinessType.VENTA),
            "alquiler": sum(1 for op in ops if op["closing"].business_type == BusinessType.ALQUILER),
            "shared": sum(1 for op in ops if op["shared"]),
        })
    return totals


def closings_context(db: Session, company_id: int, year: int, today: date, kind: str = None) -> dict:
    """Registros manuales del año en la empresa (más reciente primero) y opciones del modal de alta.

    Pestaña Registros (PLAN_CAPTACIONES_BAJADAS_MANUALES.md, D3): captaciones,
    bajadas y cierres; `kind` (chip) deja solo los de ese tipo. Los totales de
    cabecera son por tipo y siempre de todo el año, con o sin chip. Listado y
    totales son por operación: un registro compartido por dos agentes es una
    fila y cuenta 1 (en la métrica cuenta 1 a cada agente). Los agentes del
    modal son los activos de todas las empresas, agrupados por empresa
    (PLAN_CIERRES_ENTRE_EMPRESAS.md, D1)."""
    kind = _records_kind(kind)
    closings = (
        db.query(Closing)
        .options(joinedload(Closing.agent).selectinload(Agent.companies),
                 joinedload(Closing.shared_with_agent).selectinload(Agent.companies),
                 joinedload(Closing.property), joinedload(Closing.creator))
        .filter(
            Closing.company_id == company_id,
            Closing.closed_on >= date(year, 1, 1),
            Closing.closed_on <= date(year, 12, 31),
        )
        .order_by(Closing.closed_on.desc(), Closing.id.desc())
        .all()
    )
    # Propiedades de la empresa, también vendidas y archivadas: el cierre suele
    # registrarse cuando la propiedad ya no está activa
    # El modal las filtra en el navegador (título, referencia, calle, población),
    # así que van al HTML como JSON ligero en vez de un <select> interminable.
    properties = [
        {
            "id": p.id,
            "title": p.title or f"Propiedad #{p.id}",
            "referencia": p.referencia or "",
            "street": p.street or "",
            "city": p.city or "",
            "status": p.status if p.status and p.status != PropertyStatus.ACTIVE else "",
        }
        for p in scope_properties(db.query(Property), company_id)
        .order_by(Property.title.asc(), Property.id.asc())
        .all()
    ]
    company_names = {c.id: c.name for c in db.query(Company).filter(Company.is_active.is_(True))}
    operations = closing_operations(closings, company_id, company_names)
    return {
        "closings": [op for op in operations if kind is None or op["closing"].kind == kind],
        "closings_year": year,
        "closings_prev_year": year - 1 if year > MIN_PERIOD_YEAR else None,
        "closings_next_year": year + 1 if year < today.year else None,
        "records_kind": kind,
        "records_totals": _records_totals(operations),
        "records_all_total": len(operations),
        "record_kinds": ManualResultKind.values(),
        "record_labels": ManualResultKind.LABELS,
        "closing_agent_groups": companion_agent_groups(db, company_id),
        # Enlace a la propiedad solo si es de la empresa activa: la ficha de otra
        # empresa no se abre con esta activa (PLAN_CIERRES_ENTRE_EMPRESAS.md, D5)
        "closings_company_id": company_id,
        "closing_properties": properties,
        "business_types": BusinessType.values(),
        "today": today,
    }


# ---------------------------------------------------------------------------
# Página
# ---------------------------------------------------------------------------

@router.get(BASE_URL, response_class=HTMLResponse)
async def commercial_results(
    request: Request,
    tab: str = Query(default=TAB_PERFORMANCE),
    period_type: str = Query(default=PeriodType.DEFAULT),
    period_start: str = Query(default=""),
    year: str = Query(default=""),
    open_agent: str = Query(default="", alias="open"),
    record_kind: str = Query(default="", alias="kind"),
    db: Session = Depends(get_db),
):
    current_user = request.state.user

    if not is_admin(current_user):
        return _forbidden_redirect()

    tab = TAB_ALIASES.get(tab, tab)
    if tab not in TABS:
        tab = TAB_PERFORMANCE

    company = get_active_company(request)
    svc = PerformanceReportService(db, company.id)

    context = {
        "request": request,
        "current_user": current_user,
        "tab": tab,
        "period_labels": PeriodType.labels(),
        "metric_labels": PerformanceObjectives.LABELS,
        "target_fields": PerformanceObjectives.TARGET_FIELDS,
        # Lupa de trazabilidad en cada tarjeta (PLAN_TRAZABILIDAD_INDICADORES.md): solo admin
        "can_trace": is_admin(current_user),
    }

    if tab == TAB_PERFORMANCE:
        period = svc.period(period_type, period_start)
        # Activos de la empresa; en un período pasado, también los dados de baja con dato
        agents = svc.period_agents(period)
        context.update({
            "period": period,
            "objective_keys": svc.objective_keys(period.period_type),
            "agents_data": svc.agents_period_data(agents, period),
            # Tras guardar objetivos o notas se reabre el panel de ese agente
            "open_agent_id": int(open_agent) if open_agent.isdigit() else None,
        })

    elif tab == TAB_EVOLUTION:
        # Año elegido (por defecto el en curso); la navegación reutiliza el período anual
        year_period = svc.period(PeriodType.YEARLY, f"{year}-01-01" if year.isdigit() else "")
        if year_period.start > year_period.current_start:
            year_period = svc.period(PeriodType.YEARLY, "")
        agents = _company_agents(db, company.id)
        context.update({
            "year_period": year_period,
            "evolution": svc.yearly_evolution(year_period.start.year, agents),
        })

    elif tab == TAB_BUYERS:
        context.update(buyers_context(db, company.id))

    elif tab == TAB_RECORDS:
        today = madrid_today()
        context.update(closings_context(db, company.id, _closings_year(year, today), today, record_kind))

    return templates.TemplateResponse(
        request=request,
        name="commercial_results/home.html",
        context=context,
    )


# ---------------------------------------------------------------------------
# Detalle de un indicador: de dónde sale el número (solo admin)
# PLAN_TRAZABILIDAD_INDICADORES.md
# ---------------------------------------------------------------------------

KIND_LABELS = {"venta": "Venta", "alquiler": "Alquiler", "otros": "Otros"}

VISIT_STATUS_LABELS = {
    "draft": "Borrador",
    "preview": "Vista previa",
    "signed": "Firmada",
    "completed": "Completada",
}

ALERT_STATUS_LABELS = {
    AlertStatus.PENDING: "Pendiente",
    AlertStatus.IN_PROGRESS: "En proceso",
    AlertStatus.COMPLETED: "Completada",
    AlertStatus.CANCELLED: "Cancelada",
    AlertStatus.RESERVED: "En reserva",
}


def _csv_date(value) -> str:
    return madrid_dt(value) if value else ""


def _csv_price(value) -> str:
    return "" if value is None else f"{float(value):.0f}"


def _csv_day(value) -> str:
    """Fecha sin hora (cierres): sin conversión de zona horaria."""
    return value.strftime("%d/%m/%Y") if value else ""


def _csv_property(row, empty: str = "Búsqueda general") -> str:
    if row.get("property_external"):
        # Visita a una propiedad externa (fuera del inventario): sin referencia
        return f"{row['property_title']} (propiedad externa)"
    if row["property_id"] is None:
        return empty
    return " · ".join(p for p in (row["property_ref"], row["property_title"]) if p)


# Columnas del CSV por indicador: (cabecera, valor de la fila). La tabla del
# panel pinta los mismos datos (commercial_results/_metric_detail.html).
METRIC_CSV_COLUMNS = {
    "contactos": (
        ("Fecha", lambda r: _csv_date(r["date"])),
        ("Comprador", lambda r: r["buyer_name"]),
        ("Propiedad", _csv_property),
        ("Ciudad", lambda r: r["property_city"] or ""),
        ("Tipo", lambda r: KIND_LABELS[r["kind"]]),
        # Empresa de la alerta: los contactos son de cualquier empresa
        # (PLAN_LISTAS_AGENTES_POR_EMPRESA.md §3-2)
        ("Empresa", lambda r: r["company_name"]),
        ("Origen", lambda r: r["source"] or ""),
        ("Estado", lambda r: ALERT_STATUS_LABELS.get(r["status"], r["status"] or "")),
        ("Alerta", lambda r: f"/alerts/{r['alert_id']}"),
    ),
    "captaciones_crm": (
        ("Fecha de entrada", lambda r: _csv_date(r["date"])),
        ("Propiedad", _csv_property),
        ("Ciudad", lambda r: r["property_city"] or ""),
        ("Tipo", lambda r: KIND_LABELS[r["kind"]]),
        ("Precio", lambda r: _csv_price(r["price"])),
        ("Estado", lambda r: r["status"] or ""),
        ("Enlace", lambda r: f"/properties/{r['property_id']}"),
    ),
    "bajadas": (
        ("Fecha", lambda r: _csv_date(r["date"])),
        ("Propiedad", _csv_property),
        ("Ciudad", lambda r: r["property_city"] or ""),
        ("Tipo", lambda r: KIND_LABELS[r["kind"]]),
        ("Precio anterior", lambda r: _csv_price(r["old_price"])),
        ("Precio nuevo", lambda r: _csv_price(r["new_price"])),
        ("Motivo", lambda r: r["reason"] or ""),
        ("Enlace", lambda r: f"/properties/{r['property_id']}"),
    ),
    # Cierres registrados a mano (PLAN_CIERRES_MANUALES_Y_DIRECCIONES.md §2.1):
    # fecha sin hora y propiedad opcional; "Con" es el otro agente si es compartido
    "cierres": (
        ("Fecha de cierre", lambda r: _csv_day(r["date"])),
        ("Operación", lambda r: KIND_LABELS[r["kind"]]),
        # Cierre compartido (PLAN_CIERRES_DOS_AGENTES.md): el otro agente
        ("Con", lambda r: r.get("shared_with") or ""),
        ("Propiedad", lambda r: _csv_property(r, empty="")),
        ("Ciudad", lambda r: r["property_city"] or ""),
        ("Nota", lambda r: r["notes"] or ""),
        ("Enlace", lambda r: f"/properties/{r['property_id']}" if r["property_id"] else ""),
    ),
    "hojas_visita": (
        ("Fecha", lambda r: _csv_date(r["date"])),
        ("Visitante", lambda r: r["visitor_name"]),
        ("Propiedad", _csv_property),
        ("Ciudad", lambda r: r["property_city"] or ""),
        # Empresa en la que se registró: las hojas de visita son por agente, de
        # cualquier empresa (PLAN_HOJAS_VISITA_POR_AGENTE.md, D6)
        ("Empresa", lambda r: r["company_name"]),
        ("Participación", lambda r: r["role"].capitalize()),
        ("Estado", lambda r: VISIT_STATUS_LABELS.get(r["status"], r["status"] or "")),
        # Sin enlace si la empresa activa no puede abrir la visita
        ("Ficha", lambda r: f"/visits/{r['visit_id']}/download" if r["has_pdf"] and r["visit_visible"] else ""),
    ),
}


def _slug(text: str) -> str:
    ascii_text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-") or "agente"


def _metric_url(agent_id: int, key: str, period, **extra) -> str:
    params = {"period_type": period.period_type, "period_start": period.start_str, **extra}
    return f"{BASE_URL}/{agent_id}/metric/{key}?{urlencode(params)}"


def _is_manual_metric(key: str) -> bool:
    """El indicador cuenta registros manuales (`MANUAL_INDICATORS`, leído en
    cada llamada: es el interruptor de PLAN_CAPTACIONES_BAJADAS_MANUALES.md)."""
    return key in performance_module.MANUAL_INDICATORS


def _metric_csv_columns(key: str) -> tuple:
    """Columnas del CSV de un indicador. Los registros manuales (captaciones y
    bajadas mientras sean manuales) tienen la forma de la fila de cierres: sus
    columnas, con «Fecha» en vez de «Fecha de cierre»."""
    if key != "cierres" and _is_manual_metric(key):
        (_header, date_value), *rest = METRIC_CSV_COLUMNS["cierres"]
        return (("Fecha", date_value), *rest)
    return METRIC_CSV_COLUMNS[key]


def _metric_csv(key: str, rows: list, filename: str) -> Response:
    buffer = io.StringIO()
    # Punto y coma y BOM: Excel en español lo abre en columnas y con tildes
    writer = csv.writer(buffer, delimiter=";")
    columns = _metric_csv_columns(key)
    writer.writerow([header for header, _ in columns])
    for row in rows:
        writer.writerow([value(row) for _, value in columns])
    return Response(
        content="﻿" + buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get(BASE_URL + "/{agent_id}/metric/{key}")
async def metric_detail(
    agent_id: int,
    key: str,
    request: Request,
    period_type: str = Query(default=PeriodType.DEFAULT),
    period_start: str = Query(default=""),
    offset: int = Query(default=0, ge=0),
    output: str = Query(default="", alias="format"),
    db: Session = Depends(get_db),
):
    """Parcial HTML del panel lateral (o CSV con `?format=csv`) de un indicador.

    `?offset=N` devuelve solo la página siguiente de filas ("Ver más").
    """
    if not is_admin(request.state.user):
        return HTMLResponse("Solo administradores pueden ver el detalle de los indicadores.", status_code=403)

    company = get_active_company(request)
    svc = PerformanceReportService(db, company.id)
    agent = get_agent_in_company(db, agent_id, company.id)
    if agent is None or not svc.is_traceable(key):
        return HTMLResponse("Agente o indicador no encontrado en la empresa activa.", status_code=404)

    period = svc.period(period_type, period_start)

    if output == "csv":
        rows = svc.indicator_rows(key, agent.id, period.start, period.end, limit=None)
        filename = f"{key}_{_slug(agent.name)}_{company.code.lower()}_{period.period_type.lower()}_{period.start_str}.csv"
        return _metric_csv(key, rows, filename)

    live = svc.indicator_live_counts(key, agent.id, period.start, period.end)
    rows = svc.indicator_rows(key, agent.id, period.start, period.end, limit=INDICATOR_ROWS_PAGE, offset=offset)
    next_offset = offset + len(rows)
    has_more = next_offset < live["total"]

    context = {
        "request": request,
        "key": key,
        "manual": _is_manual_metric(key),
        "label": PerformanceObjectives.LABELS[key],
        "agent": agent,
        "company": company,
        "period": period,
        "rows": rows,
        "live": live,
        "offset": offset,
        "rows_only": offset > 0,
        "has_more": has_more,
        "remaining": max(live["total"] - next_offset, 0),
        "more_url": _metric_url(agent.id, key, period, offset=next_offset) if has_more else None,
        "kind_labels": KIND_LABELS,
        "visit_status_labels": VISIT_STATUS_LABELS,
    }
    if offset == 0:
        context.update({
            "rule_text": svc.indicator_rule_text(key, agent, period.start, period.end, company),
            "frozen": svc.indicator_frozen(key, agent.id, period),
            "csv_url": _metric_url(agent.id, key, period, format="csv"),
        })

    return templates.TemplateResponse(
        request=request,
        name="commercial_results/_metric_detail.html",
        context=context,
    )


# ---------------------------------------------------------------------------
# Objetivos y observaciones por agente
# ---------------------------------------------------------------------------

class _TargetValueError(ValueError):
    pass


def _parse_target(raw):
    """Entero >= 0, None si viene vacío. Lanza _TargetValueError si no es válido."""
    if raw is None or not str(raw).strip():
        return None
    try:
        value = int(str(raw).strip())
    except ValueError:
        raise _TargetValueError()
    if value < 0:
        raise _TargetValueError()
    return value


@router.post(BASE_URL + "/{agent_id}/targets")
async def save_targets(
    agent_id: int,
    request: Request,
    period_type: str = Form(...),
    period_start_str: str = Form(""),
    db: Session = Depends(get_db),
):
    current_user = request.state.user

    if not is_admin(current_user):
        return _forbidden_redirect("Acceso no autorizado")

    if not PeriodType.is_valid(period_type):
        response = RedirectResponse(url=_results_url(tab=TAB_PERFORMANCE), status_code=302)
        set_flash(response, "error", "Tipo de período no válido")
        return response

    company_id = get_active_company(request).id
    svc = PerformanceReportService(db, company_id)
    period = svc.period(period_type, period_start_str)
    back_url = _performance_url(period.period_type, period.start_str, agent_id)

    if not get_agent_in_company(db, agent_id, company_id):
        response = RedirectResponse(url=_performance_url(period.period_type, period.start_str), status_code=302)
        set_flash(response, "error", "Agente no encontrado en la empresa activa")
        return response

    # Solo se pueden definir objetivos en períodos activos (no cerrados)
    report = svc.get_report(agent_id, period.period_type, period.start)
    if report and report.is_locked:
        response = RedirectResponse(url=back_url, status_code=302)
        set_flash(response, "error", "No se pueden modificar objetivos en períodos ya cerrados")
        return response

    # Solo se leen los campos con objetivo en este tipo de período
    form = await request.form()
    values = {}
    try:
        for field in svc.allowed_target_fields(period.period_type):
            values[field] = _parse_target(form.get(field))
    except _TargetValueError:
        response = RedirectResponse(url=back_url, status_code=302)
        set_flash(response, "error", "Los objetivos deben ser números enteros iguales o mayores que 0")
        return response

    try:
        svc.save_target(
            agent_id=agent_id,
            period_type=period.period_type,
            period_start=period.start,
            created_by=current_user.id,
            **values,
        )
    except Exception:
        db.rollback()
        logger.exception("Error guardando objetivos: agent_id=%s", agent_id)
        response = RedirectResponse(url=back_url, status_code=302)
        set_flash(response, "error", "Error al guardar los objetivos")
        return response

    response = RedirectResponse(url=back_url, status_code=302)
    set_flash(response, "success", "Objetivos guardados correctamente")
    return response


@router.post(BASE_URL + "/{agent_id}/notes")
async def save_notes(
    agent_id: int,
    request: Request,
    period_type: str = Form(...),
    period_start_str: str = Form(""),
    admin_notes: str = Form(None),
    db: Session = Depends(get_db),
):
    current_user = request.state.user

    if not is_admin(current_user):
        return _forbidden_redirect("Acceso no autorizado")

    if not PeriodType.is_valid(period_type):
        response = RedirectResponse(url=_results_url(tab=TAB_PERFORMANCE), status_code=302)
        set_flash(response, "error", "Tipo de período no válido")
        return response

    company_id = get_active_company(request).id
    svc = PerformanceReportService(db, company_id)
    period = svc.period(period_type, period_start_str)
    back_url = _performance_url(period.period_type, period.start_str, agent_id)

    agent = get_agent_in_company(db, agent_id, company_id)
    if not agent:
        response = RedirectResponse(url=_performance_url(period.period_type, period.start_str), status_code=302)
        set_flash(response, "error", "Agente no encontrado en la empresa activa")
        return response

    notes = (admin_notes or "").strip()
    try:
        report = svc.save_notes(
            agent_id=agent_id,
            period_type=period.period_type,
            period_start=period.start,
            period_end=period.end,
            admin_notes=notes,
        )
    except Exception:
        db.rollback()
        logger.exception("Error guardando notas: agent_id=%s", agent_id)
        response = RedirectResponse(url=back_url, status_code=302)
        set_flash(response, "error", "Error al guardar las observaciones")
        return response

    # Aviso in-app al agente (solo si hay texto; no al propio admin)
    if notes:
        notify_admin_note(db, agent=agent, company_id=company_id, period=period, report=report, actor=current_user)

    response = RedirectResponse(url=back_url, status_code=302)
    set_flash(response, "success", "Observaciones guardadas")
    return response


# ---------------------------------------------------------------------------
# Alta y borrado de registros manuales: captaciones, bajadas y cierres (solo admin)
# ---------------------------------------------------------------------------

# Mensajes de alta y borrado por tipo de registro (`ManualResultKind`)
RECORD_CREATED = {
    ManualResultKind.CIERRE: "Cierre de {names} registrado",
    ManualResultKind.CAPTACION: "Captación de {names} registrada",
    ManualResultKind.BAJADA: "Bajada de {names} registrada",
}
RECORD_DELETED = {
    ManualResultKind.CIERRE: "Cierre eliminado",
    ManualResultKind.CAPTACION: "Captación eliminada",
    ManualResultKind.BAJADA: "Bajada eliminada",
}


def _closing_redirect(category: str, message: str, year: int = None, kind: str = None):
    """Vuelve a la pestaña Registros con el año y el chip (`kind`) indicados."""
    response = RedirectResponse(url=_records_url(year, kind), status_code=302)
    set_flash(response, category, message)
    return response


def _parse_int(raw) -> int:
    value = (raw or "").strip()
    return int(value) if value.isdigit() else None


@router.post(BASE_URL + "/closings")
async def create_closing(
    request: Request,
    agent_id: str = Form(""),
    agent_id_2: str = Form(""),
    closed_on: str = Form(""),
    business_type: str = Form(""),
    property_id: str = Form(""),
    notes: str = Form(""),
    kind: str = Form(default=ManualResultKind.CIERRE),
    return_kind: str = Form(""),
    db: Session = Depends(get_db),
):
    """Registra un cierre, una captación o una bajada (`kind`,
    PLAN_CAPTACIONES_BAJADAS_MANUALES.md; por defecto, cierre): agente activo de cualquier empresa (y un Agente 2
    opcional si cerraron entre dos; PLAN_CIERRES_ENTRE_EMPRESAS.md), fecha no
    futura, Venta / Alquiler, propiedad opcional de la empresa activa y nota.
    Refresca los snapshots congelados (`closing_service.create_closing`).

    `return_kind` es el chip desde el que se registró: si había uno, se vuelve
    al chip del tipo registrado (para ver la fila nueva); sin chip, a Todos."""
    current_user = request.state.user
    if not is_admin(current_user):
        return _forbidden_redirect("Solo administradores pueden registrar captaciones, bajadas y cierres")

    company_id = get_active_company(request).id
    today = madrid_today()
    chip = _records_kind(return_kind)

    agent_pk = _parse_int(agent_id)
    if agent_pk is None:
        return _closing_redirect("error", "Elige un agente activo", kind=chip)
    agent_ids = [agent_pk]
    if (agent_id_2 or "").strip():
        second_pk = _parse_int(agent_id_2)
        if second_pk is None:
            return _closing_redirect("error", "Elige un agente activo como Agente 2", kind=chip)
        agent_ids.append(second_pk)

    try:
        closed_day = datetime.strptime((closed_on or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        return _closing_redirect("error", "Indica la fecha", kind=chip)
    if closed_day > today:
        return _closing_redirect("error", "La fecha no puede ser futura", kind=chip)
    if closed_day.year < MIN_PERIOD_YEAR:
        return _closing_redirect("error", "La fecha no es válida", kind=chip)

    prop_pk = None
    if (property_id or "").strip():
        prop_pk = _parse_int(property_id)
        if prop_pk is None:
            return _closing_redirect("error", "La propiedad no pertenece a la empresa activa", kind=chip)

    try:
        closings = closing_service.create_closing(
            db, company_id, agent_ids, business_type, closed_day,
            property_id=prop_pk, notes=notes, created_by=current_user.id, kind=kind,
        )
    except ClosingError as e:
        db.rollback()
        return _closing_redirect("error", str(e), kind=chip)
    except Exception:
        db.rollback()
        logger.exception("Error registrando %s: agent_ids=%s", kind, agent_ids)
        return _closing_redirect("error", "No se pudo guardar el registro", closed_day.year, kind=chip)

    names = " y ".join(c.agent.name for c in closings)
    return _closing_redirect(
        "success",
        f"{RECORD_CREATED[kind].format(names=names)} ({closed_day.strftime('%d/%m/%Y')})",
        closed_day.year,
        kind=kind if chip else None,
    )


@router.post(BASE_URL + "/closings/{closing_id}/delete")
async def delete_closing(
    closing_id: int,
    request: Request,
    return_kind: str = Form(""),
    db: Session = Depends(get_db),
):
    """Borra un registro manual (captación, bajada o cierre); si es compartido,
    también el del otro agente. Vuelve al año del registro y al chip `return_kind`."""
    current_user = request.state.user
    if not is_admin(current_user):
        return _forbidden_redirect("Solo administradores pueden borrar captaciones, bajadas y cierres")
    chip = _records_kind(return_kind)

    company_id = get_active_company(request).id
    try:
        deleted = closing_service.delete_closing(db, company_id, closing_id)
    except ClosingError as e:
        db.rollback()
        return _closing_redirect("error", str(e), kind=chip)
    except Exception:
        db.rollback()
        logger.exception("Error borrando registro manual: closing_id=%s", closing_id)
        return _closing_redirect("error", "Error al borrar el registro", kind=chip)

    message = RECORD_DELETED[deleted.kind] + (" a los dos agentes" if deleted.shared else "")
    return _closing_redirect("success", message, deleted.closed_on.year, kind=chip)


# ---------------------------------------------------------------------------
# Rutas antiguas: redirección permanente conservando los query params
# ---------------------------------------------------------------------------

@router.get("/alerts-dashboard")
async def legacy_alerts_dashboard(request: Request):
    params = dict(request.query_params)
    # Sin pestaña, /alerts-dashboard mostraba la pestaña General (Compradores)
    params["tab"] = LEGACY_DASHBOARD_TABS.get(params.get("tab", "general"), TAB_PERFORMANCE)
    return RedirectResponse(url=_results_url(**params), status_code=301)


@router.get("/performance-reports")
async def legacy_performance_reports(request: Request):
    params = dict(request.query_params)
    params["tab"] = TAB_PERFORMANCE
    return RedirectResponse(url=_results_url(**params), status_code=301)
