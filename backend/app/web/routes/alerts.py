import logging
import re
from datetime import date
from datetime import datetime
from datetime import timedelta
from typing import List, Optional

from fastapi import APIRouter
from fastapi import Request
from fastapi import Depends
from fastapi import Form
from fastapi import Query

from fastapi.responses import HTMLResponse
from fastapi.responses import RedirectResponse
from fastapi.responses import JSONResponse
from fastapi.responses import Response

from app.web.template_env import templates

from sqlalchemy.orm import Session, contains_eager, joinedload, selectinload
from sqlalchemy import func, case, or_, and_, exists

from app.core.business_calendar import madrid_today
from app.core.business_calendar import to_utc
from app.core.constants import AlertType, PropertyStatus
from app.core.constants import AlertOrigin
from app.core.constants import BusinessType
from app.core.constants import AlertPriority
from app.core.constants import AlertStatus
from app.core.constants import FollowUpActionType
from app.core.phone import PhoneValidationError, form_matches_stored, phone_display, phone_from_form
from app.core.phone import whatsapp_url
from app.db.deps import get_db

from app.models.property_alert import PropertyAlert
from app.models.alert_follow_up import AlertFollowUp
from app.models.alert_assignment_log import AlertAssignmentLog
from app.models.alert_property import AlertProperty
from app.models.property import Property
from app.models.agent import Agent
from app.models.user import User
from app.models.buyer import Buyer
from app.models.buyer_search_criteria import BuyerSearchCriteria

from app.services.company_scope import (
    scope_alerts,
    scope_active_agents,
    scope_buyers,
    scope_properties,
    get_alert_in_company,
    get_buyer_in_company,
    get_property_in_company,
)
from app.services.alert_duplicate_service import (
    find_duplicate_alerts,
    find_matching_buyers,
    find_open_search_alerts,
    serialize_duplicates,
    serialize_search_duplicates,
    serialize_buyer,
    duplicate_note,
    linked_duplicate_note,
    search_duplicate_note,
    new_contact_note,
    append_note,
)
from app.services import buyer_matching
from app.services import buyer_finance_service
from app.services.company_service import branding_for
from app.services import alert_assignment_service as assignment
from app.services import alert_reserve_service as reserve_svc
from app.models.property_buyer_match import PropertyBuyerMatch
from app.services import alert_view
from app.services import buyer_attention_service
from app.services.buyer_export_service import build_buyers_workbook
from app.services.buyer_rename import BuyerNameError
from app.services.property_link import property_public_url
from app.services.property_link import share_message
from app.services.buyer_rename import NAME_MAX_LENGTH
from app.services.buyer_rename import rename_buyer
from app.services import notification_service
from app.services.alert_assignment_service import AlertAssignmentError
# Cola secuencial y ventana de asignación (PLAN_ALERTA_COMO_NUEVA.md): viven en
# el servicio para que el Inicio las reutilice; se reexportan con su nombre de
# siempre.
from app.services.alert_view import OPEN_ALERT_STATUSES
from app.services.alert_view import agent_open_alerts_ordered as _get_agent_open_alerts_ordered  # noqa: F401
from app.services.alert_view import get_locked_alert_ids
from app.web.utils.flash import set_flash
from app.web.utils.flash import set_flashes
from app.web.dependencies.auth import is_admin, get_agent_from_user, require_admin_role
from app.web.dependencies.company import get_active_company
from app.web.dependencies.company import get_company_ids
from app.web.dependencies.company import is_unified_view


router = APIRouter()
logger = logging.getLogger(__name__)


# Aviso al agente que intenta abrir una alerta bloqueada por la cola
# (PLAN_ALERTA_COMO_NUEVA.md, decisión cerrada: texto exacto)
ALERT_LOCKED_MESSAGE = "Esta alerta está en tu cola. Gestiona primero las anteriores para verla."

# Máximo de sugerencias devueltas por el autocompletado de propiedades
PROPERTY_SEARCH_LIMIT = 15

# Paginación de /alerts (PLAN_PAGINACION_ALERTAS.md): un solo tamaño de página
# para la tabla de alertas y la de compradores, recordado en una cookie.
PAGE_SIZES = (50, 100, 200, 300)
DEFAULT_PAGE_SIZE = 100
PER_PAGE_COOKIE = "alerts_per_page"
PER_PAGE_COOKIE_MAX_AGE = 365 * 24 * 60 * 60  # 1 año

# `/alerts?attention=sin_gestion` (solo admin, PLAN_VENTANA_SIN_GESTION.md)
UNMANAGED_FILTER = "sin_gestion"


def normalize_per_page(value) -> int:
    """Tamaño de página válido: uno de PAGE_SIZES; cualquier otra cosa → 100."""
    try:
        per_page = int(str(value).strip())
    except (TypeError, ValueError):
        return DEFAULT_PAGE_SIZE
    return per_page if per_page in PAGE_SIZES else DEFAULT_PAGE_SIZE


def paginate_params(page, per_page, total) -> dict:
    """Aritmética de paginación, sin base de datos.

    `page` puede llegar como texto de la query string: si no es numérico o es
    menor que 1 se usa la 1, y si pasa de la última se usa la última (nunca
    error). `start`/`end` son posiciones 1-based para "Mostrando start–end de
    total" (0–0 cuando no hay resultados).
    """
    per_page = normalize_per_page(per_page)
    try:
        page = int(str(page).strip())
    except (TypeError, ValueError):
        page = 1
    total = max(int(total or 0), 0)

    pages = max((total + per_page - 1) // per_page, 1)
    page = min(max(page, 1), pages)
    offset = (page - 1) * per_page

    return {
        "page": page,
        "per_page": per_page,
        "total": total,
        "pages": pages,
        "offset": offset,
        "start": offset + 1 if total else 0,
        "end": min(offset + per_page, total),
        "has_prev": page > 1,
        "has_next": page < pages,
    }


def effective_alert_statuses(status_filter, q) -> Optional[list]:
    """Estados que filtra realmente el listado de alertas.

    - Con estados marcados: esos (solo los válidos, sin repetir).
    - Sin estados y sin texto (vista por defecto): Pendiente y En proceso.
    - Sin estados y con texto: None (busca en todos los estados, para que un
      comprador con la alerta ya completada también aparezca).
    """
    valid = []
    for status in status_filter or []:
        if AlertStatus.is_valid(status) and status not in valid:
            valid.append(status)
    if valid:
        return valid
    if q and q.strip():
        return None
    return list(OPEN_ALERT_STATUSES)


def _property_filter_values(db: Session, criteria: Optional[BuyerSearchCriteria] = None) -> dict:
    """Opciones del formulario del perfil a partir de las propiedades de LAS DOS empresas.

    PLAN_SUGERENCIAS_MULTIEMPRESA.md: las sugerencias del perfil salen de
    ambas empresas, así que sus opciones también (se puede elegir una
    población o un tipo que solo tenga la otra). Solo alimenta el formulario
    del perfil (paso Perfil, Contactado y ficha del comprador); nada más.

    - `location`: cascada País → Provincia → Población → Zona
      (PLAN_PERFIL_UBICACION.md): el árbol de `buyer_matching.geo_options`
      (una consulta; va a la página como JSON para el JS) y el estado inicial
      para `criteria` (`buyer_matching.geo_choices`, lo que pinta el servidor).
    - `property_types` y `business_types`: valores distintos de las propiedades.
    """
    def distinct_values(column):
        query = db.query(column).filter(column.isnot(None))
        return [r[0] for r in query.distinct().order_by(column.asc()).all()]

    tree = buyer_matching.geo_options(db)
    return {
        "location": {"tree": tree, **buyer_matching.geo_choices(tree, criteria)},
        "property_types": distinct_values(Property.property_type),
        "business_types": distinct_values(Property.business_type),
    }


def _company_json(company, active_company_id: int) -> dict:
    """Empresa de una propiedad para el JS del buscador de Propuesta (distintivo)."""
    return {
        "id": company.id if company else None,
        "name": company.name if company else "",
        "color": branding_for(company).primary_color,
        "active": company is not None and company.id == active_company_id,
    }


def property_label(prop: Property, alert_company_id: Optional[int]) -> str:
    """Título de la propiedad para notas y avisos; con su empresa si no es la de la alerta.

    PLAN_SUGERENCIAS_MULTIEMPRESA.md: "Piso en Martos (MOES PREMIUM)". Una
    propiedad de la misma empresa que la alerta se nombra como siempre.
    """
    if prop.company_id != alert_company_id and prop.company is not None:
        return f"{prop.title} ({prop.company.name})"
    return prop.title


def _page_profiles(db: Session, alerts, with_missing: bool = False):
    """Perfiles de los compradores de la página: (resúmenes, alertas sin perfil).

    - Resúmenes: {alert.id: resumen del perfil} para las alertas sin
      propiedad (búsquedas generales), en la columna Propiedad. Nunca en
      Alquiler (`buyer_matching.profile_applies`: allí no hay perfil).
    - Sin perfil (solo con `with_missing`, para el admin;
      PLAN_PERFIL_OBLIGATORIO.md): ids de las alertas abiertas que exigen
      perfil (`buyer_matching.profile_required`: Venta con comprador,
      PLAN_PERFIL_SOLO_VENTA.md) y cuyo perfil no está completo
      (`buyer_matching.profile_is_complete`). En Alquiler el perfil es
      opcional: nunca llevan el chip.

    El perfil es uno por comprador; se cargan todos los de la página en una
    sola consulta (sin N+1).
    """
    def counts_as_missing(alert) -> bool:
        return (with_missing and alert.status in OPEN_ALERT_STATUSES
                and buyer_matching.profile_required(alert))

    buyer_ids = {
        a.buyer_id for a in alerts
        if a.buyer_id and (a.property_id is None or counts_as_missing(a))
    }
    if not buyer_ids:
        return {}, set()
    criteria_by_buyer = {
        c.buyer_id: c
        for c in db.query(BuyerSearchCriteria).filter(BuyerSearchCriteria.buyer_id.in_(buyer_ids))
    }
    summaries = {}
    missing = set()
    for alert in alerts:
        if not alert.buyer_id:
            continue
        criteria = criteria_by_buyer.get(alert.buyer_id)
        # En Alquiler el perfil no se muestra (buyer_matching.profile_applies)
        if (alert.property_id is None and criteria is not None
                and buyer_matching.profile_applies(alert.business_type)):
            summary = buyer_matching.criteria_summary(criteria)
            if summary:
                summaries[alert.id] = summary
        if counts_as_missing(alert) and not buyer_matching.profile_is_complete(criteria):
            missing.add(alert.id)
    return summaries, missing


def _created_by_still_counts(db: Session, buyer_id: int, agent_id: Optional[int]) -> bool:
    """¿Sigue dando acceso «lo registré yo» a un usuario no admin?
    (PLAN_COMPRADORES_CREADOR_ADMIN.md)

    Sí, salvo que el comprador tenga alertas asignadas a otros agentes y
    ninguna al agente del usuario (de cualquier status). Sin ficha de agente
    (`agent_id` None), solo si ninguna alerta del comprador tiene agente.
    Así un admin que pasa a agente deja de ver los compradores que registró y
    repartió, y el agente sigue viendo el que creó sin alerta o con la suya.
    Las alertas sin agente (NULL) no cuentan como «de otro agente». Misma
    regla que `_created_by_condition` en SQL.
    """
    assigned = {
        row[0]
        for row in db.query(PropertyAlert.agent_id)
        .filter(PropertyAlert.buyer_id == buyer_id, PropertyAlert.agent_id.isnot(None))
        .distinct()
    }
    if agent_id is not None and agent_id in assigned:
        return True
    return not assigned


def _created_by_condition(current_user, agent_id: Optional[int]):
    """Condición SQL equivalente a `_created_by_still_counts` sobre `Buyer`.

    Dos EXISTS correlacionados con `Buyer.id`; las alertas se miran sin acotar
    por empresa, igual que `can_access_buyer`.
    """
    other_agent = [PropertyAlert.buyer_id == Buyer.id, PropertyAlert.agent_id.isnot(None)]
    if agent_id is not None:
        other_agent.append(PropertyAlert.agent_id != agent_id)
    no_other_agent = ~exists().where(*other_agent)
    if agent_id is None:
        return and_(Buyer.created_by == current_user.id, no_other_agent)
    mine = exists().where(PropertyAlert.buyer_id == Buyer.id, PropertyAlert.agent_id == agent_id)
    return and_(Buyer.created_by == current_user.id, or_(mine, no_other_agent))


def can_access_buyer(buyer: Buyer, current_user, db: Session) -> bool:
    """El admin accede a todos los compradores. El agente, a los que registró
    él (salvo que sus alertas estén asignadas solo a otros agentes, ver
    `_created_by_still_counts`), a los que tienen su ficha asignada como agente
    responsable del perfil de búsqueda, o a los que tienen alguna alerta suya."""
    if is_admin(current_user):
        return True

    agent = get_agent_from_user(current_user, db)

    if current_user and buyer.created_by == current_user.id:
        if _created_by_still_counts(db, buyer.id, agent.id if agent else None):
            return True

    if not agent:
        return False

    if buyer.search_criteria and buyer.search_criteria.agent_id == agent.id:
        return True

    return (
        db.query(PropertyAlert.id)
        .filter(PropertyAlert.buyer_id == buyer.id, PropertyAlert.agent_id == agent.id)
        .first()
        is not None
    )


# Empresa elegida al crear que no es de las del usuario
CREATION_COMPANY_MESSAGE = "Elige una de tus empresas"


def _creation_companies(request: Request) -> list:
    """Empresas entre las que se elige al crear lo que no tiene empresa derivable.

    Comprador nuevo y búsqueda general sin propiedad (PLAN_VISTA_UNIFICADA_AGENTES.md
    §2.1): solo en la vista unificada con más de una empresa. Vacía = no se
    pregunta y se usa la activa (la principal en la vista unificada).
    """
    if not is_unified_view(request):
        return []
    ids = set(get_company_ids(request))
    companies = [c for c in getattr(request.state, "allowed_companies", None) or [] if c.id in ids]
    return companies if len(companies) > 1 else []


def _creation_company_id(request: Request, raw) -> Optional[int]:
    """Empresa de lo que se crea sin empresa derivable, o None si no es válida.

    Sin elegir: la activa (en la vista unificada, la principal). Elegida: debe
    estar en `company_ids`.
    """
    if raw is None or str(raw).strip() == "":
        return get_active_company(request).id
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if value in get_company_ids(request) else None


def visible_buyers_query(db: Session, current_user, company_id):
    """Compradores de la empresa (o de las empresas, vista unificada) que el
    usuario puede ver en listados y buscadores.

    El admin ve todos. El agente ve los que registró él (salvo que sus
    alertas estén asignadas solo a otros agentes: un admin que pasa a agente
    no hereda los compradores que repartió, ver `_created_by_condition`), los
    que tienen su ficha como agente responsable del perfil de búsqueda, y
    aquellos cuyas alertas suyas ya iniciaron seguimiento (status distinto de
    PENDING), así la lista se va llenando a medida que gestiona alertas.
    """
    query = scope_buyers(db.query(Buyer), company_id)

    if is_admin(current_user):
        return query

    agent = get_agent_from_user(current_user, db)
    conditions = [_created_by_condition(current_user, agent.id if agent else None)]

    if agent:
        started_buyer_ids = (
            scope_alerts(db.query(PropertyAlert.buyer_id), company_id)
            .filter(
                PropertyAlert.buyer_id.isnot(None),
                PropertyAlert.status != AlertStatus.PENDING,
                PropertyAlert.agent_id == agent.id,
            )
            .subquery()
        )
        assigned_buyer_ids = (
            db.query(BuyerSearchCriteria.buyer_id)
            .filter(BuyerSearchCriteria.agent_id == agent.id)
            .subquery()
        )
        conditions += [
            Buyer.id.in_(started_buyer_ids),
            Buyer.id.in_(assigned_buyer_ids),
        ]

    return query.filter(or_(*conditions))


def _real_follow_ups(db: Session, alert_id: int, since=None):
    """Seguimientos registrados por un agente o admin (sin las notas del sistema).

    La nota automática de reasignación no cuenta como gestión: no desbloquea
    la cola ni permite cerrar la alerta. Con `since` (normalmente
    `alert_view.assignment_start(alert)`), solo los registrados desde entonces.
    """
    return db.query(AlertFollowUp).filter(
        AlertFollowUp.alert_id == alert_id,
        alert_view.real_follow_ups_clause(since),
    )


def is_alert_locked_for_user(alert: PropertyAlert, current_user, db: Session) -> bool:
    """True si la alerta está bloqueada para este usuario.

    El admin nunca está bloqueado. Un agente está bloqueado si alguna alerta
    anterior en su cola no tiene seguimientos reales desde su asignación
    (PLAN_ALERTA_COMO_NUEVA.md). Las alertas cerradas no cuentan.
    """
    if is_admin(current_user):
        return False

    if alert.status not in OPEN_ALERT_STATUSES:
        return False

    agent = get_agent_from_user(current_user, db)
    if not agent:
        return False

    # La cola se evalúa dentro de la empresa de la propia alerta (columna
    # propia: una búsqueda general puede no tener propiedad). Misma regla que
    # el listado: bloqueada si alguna anterior de la cola no tiene seguimiento
    # desde su asignación.
    return alert.id in get_locked_alert_ids(agent.id, db, alert.company_id)


# Asociar o cambiar la propiedad exige el perfil completo cuando el perfil es
# obligatorio (PLAN_PERFIL_OBLIGATORIO.md; solo Venta, PLAN_PERFIL_SOLO_VENTA.md)
PROFILE_REQUIRED_MESSAGE = "Registra primero el perfil del comprador"


def _search_link_denied(alert: PropertyAlert, current_user, db: Session,
                        require_profile: bool = False) -> Optional[str]:
    """Motivo por el que el usuario NO puede trabajar la búsqueda del comprador, o None.

    Perfil y Propuesta (asociar o cambiar propiedad) de cualquier alerta: solo
    abiertas, solo el agente asignado o el admin, y nunca si la alerta está
    bloqueada por la cola del agente. Desde PLAN_PERFIL_OBLIGATORIO.md el
    origen ya no cuenta (una alerta con referencia también puede cambiar de
    propiedad). `require_profile` marca las acciones que piden el perfil
    (asociar propiedad, buscador de la Propuesta): se exige completo solo si
    la alerta lo requiere (`buyer_matching.profile_required`: Venta; en
    Alquiler se asocia sin perfil, PLAN_PERFIL_SOLO_VENTA.md).
    """
    if alert.status == AlertStatus.RESERVED:
        return reserve_svc.RESERVED_MESSAGE
    if alert.status not in OPEN_ALERT_STATUSES:
        return "La alerta está cerrada"
    if not is_admin(current_user):
        agent = get_agent_from_user(current_user, db)
        if not agent or alert.agent_id != agent.id:
            return "No tienes permisos para esta alerta"
        if is_alert_locked_for_user(alert, current_user, db):
            return ALERT_LOCKED_MESSAGE
    if require_profile and _profile_pending(alert):
        return PROFILE_REQUIRED_MESSAGE
    return None


def _alert_criteria(alert: PropertyAlert) -> Optional[BuyerSearchCriteria]:
    """Perfil de búsqueda del comprador de la alerta (uno por comprador), o None."""
    return alert.buyer.search_criteria if alert.buyer is not None else None


def _reserve_info(db: Session, alerts, now: Optional[datetime] = None) -> dict:
    """{alert_id: {"since", "days", "review_due"}} de las alertas en reserva (PLAN_RESERVA_COMPRADORES.md)."""
    now = now or datetime.utcnow()
    info = {}
    for alert in alerts:
        if alert.status != AlertStatus.RESERVED:
            continue
        since = alert.reserved_at
        info[alert.id] = {
            "since": since,
            "days": (now - since).days if since else None,
            "review_due": reserve_svc.needs_review(db, alert, now),
        }
    return info


def _reserve_context(db: Session, alert: PropertyAlert, own_agent, admin_view: bool, follow_ups) -> dict:
    """Variables de la reserva para el detalle (PLAN_RESERVA_COMPRADORES.md §4.7)."""
    now = datetime.utcnow()
    is_reserved = alert.status == AlertStatus.RESERVED
    can_act = admin_view or (own_agent is not None and alert.agent_id == own_agent.id)
    # El grupo «Reserva» del modal: abierta o ya reservada («Seguir en reserva»),
    # de Venta y con comprador; el perfil se comprueba al guardar
    show_reserve_stage = (
        can_act
        and alert.buyer is not None
        and buyer_matching.profile_applies(alert.business_type)
        and (alert.status in OPEN_ALERT_STATUSES or is_reserved)
    )
    ctx = {
        "is_reserved": is_reserved,
        "show_reserve_stage": show_reserve_stage,
        "can_resume": is_reserved and can_act,
        "reserve_stage": FollowUpActionType.EN_RESERVA,
        "reserve_since": alert.reserved_at,
        "reserve_days": (now - alert.reserved_at).days if alert.reserved_at else None,
        "reserve_review_due": False,
        "reserve_note": None,
        "reserve_matches_since": 0,
        # D6: propiedades compatibles hoy, para avisar antes de reservar
        "reserve_matching_count": reserve_svc.matching_count_for_alert(db, alert) if show_reserve_stage else 0,
    }
    if is_reserved:
        ctx["reserve_review_due"] = reserve_svc.needs_review(db, alert, now)
        reserves = [f for f in follow_ups if f.action_type == FollowUpActionType.EN_RESERVA]
        if reserves:
            ctx["reserve_note"] = max(reserves, key=lambda f: f.created_at or datetime.min).notes
        if alert.reserved_at is not None:
            ctx["reserve_matches_since"] = (
                db.query(PropertyBuyerMatch)
                .filter(PropertyBuyerMatch.alert_id == alert.id, PropertyBuyerMatch.created_at >= alert.reserved_at)
                .count()
            )
    return ctx


def _profile_pending(alert: PropertyAlert, business_type: Optional[str] = None) -> bool:
    """True si la alerta exige perfil (`buyer_matching.profile_required`) y aún no está completo.

    `business_type`: operación pedida en la misma petición (cambio desde el
    perfil); sin ella, la de la alerta.
    """
    return (buyer_matching.profile_required(alert, business_type)
            and not buyer_matching.profile_is_complete(_alert_criteria(alert)))


def _can_hold_profile(alert: PropertyAlert) -> bool:
    """¿Tiene la alerta dónde guardar un perfil (obligatorio u opcional)? Solo si tiene comprador.

    El perfil se guarda en el comprador; una alerta antigua sin comprador
    (anterior a la tabla de compradores) no tiene dónde guardarlo: ni pasos ni
    perfil en el modal, y nunca se le exige (`buyer_matching.profile_required`).
    Esto NO dice si el perfil es obligatorio (eso es solo `profile_required`).
    """
    return alert.buyer is not None


# Campos del formulario del perfil (components/search_profile_form.html), sin
# las listas de poblaciones y zonas ni los imprescindibles, que van aparte.
# País, provincia y operación (PLAN_PERFIL_UBICACION.md) se leen del formulario.
# `elevator` (PLAN_PERFIL_ZONAS.md, fase C): "yes" / "no" / vacío (indiferente);
# con valor cuenta como dato del perfil (`_profile_values_present`).
# `garage` y `terrace` (PLAN_PERFIL_DORMITORIOS_TERRAZA.md): "yes" / vacío
# (indiferente), mismo trato que el ascensor. Igual `garage_optional` e
# `installment_sale`, las marcas manuales de la propiedad
# (PLAN_PERFIL_GARAJE_OPCIONAL_CUOTAS.md).
# `min_m2` / `max_m2` (PLAN_PERFIL_TERRENOS_LOCALES.md, D3): opcionales, solo
# se guardan si algún tipo marcado es terreno, suelo, parcela o local.
PROFILE_TEXT_FIELDS = ("property_type", "min_price", "max_price", "min_bedrooms", "max_bedrooms", "min_m2", "max_m2",
                       "min_bathrooms", "elevator", "garage", "terrace", "garage_optional", "installment_sale")
PROFILE_LOCATION_FIELDS = ("country", "province")


def _profile_values(form_data, notes_field: str = "notes", **overrides) -> dict:
    """Valores crudos del perfil enviados en un formulario.

    `notes_field`: en el modal de seguimiento los imprescindibles llegan como
    `profile_notes` (allí `notes` es la nota del seguimiento). `overrides`
    permite pasar los que FastAPI ya leyó como `Form(...)`. `business_type`
    es la operación elegida en el perfil (en la alerta, puede cambiarla).
    """
    values = {name: form_data.get(name) for name in (*PROFILE_TEXT_FIELDS, *PROFILE_LOCATION_FIELDS)}
    values["notes"] = form_data.get(notes_field)
    values["business_type"] = form_data.get("business_type")
    values.update({k: v for k, v in overrides.items() if k in values})
    # Tipo de inmueble: casillas `property_types` (varios); si no llegan, el
    # `property_type` único de antes. `property_type` queda con el texto de la
    # lista para que cuente como dato del perfil (`_profile_values_present`).
    values["property_types"] = (
        buyer_matching.clean_types(form_data.getlist("property_types"))
        or buyer_matching.clean_types([values["property_type"]])
    )
    values["property_type"] = ", ".join(values["property_types"]) or None
    values["zones"] = [z for z in form_data.getlist("zones") if z]
    values["cities"] = [c for c in form_data.getlist("cities") if c]
    # "Todas" las zonas marcada a propósito (PLAN_PERFIL_ZONAS.md): se guarda como
    # lista vacía, pero hace falta para validar la zona obligatoria
    values["zones_all"] = bool(form_data.get("zones_all"))
    return values


def _profile_range_error(values: dict) -> Optional[str]:
    """Error de rango del perfil enviado: dormitorios o m² con mín. > máx. (None si no hay).

    Los m² solo se comprueban si algún tipo marcado es del grupo sin
    dormitorios (PLAN_PERFIL_TERRENOS_LOCALES.md, D3: si no, no se guardan ni
    filtran, y un valor oculto no debe impedir guardar).
    """
    error = buyer_matching.bedrooms_range_error(values.get("min_bedrooms"), values.get("max_bedrooms"))
    if error is None and buyer_matching.m2_applies(values.get("property_types")):
        error = buyer_matching.m2_range_error(values.get("min_m2"), values.get("max_m2"))
    return error


def _profile_values_present(values: dict) -> bool:
    """True si el formulario trae algún dato del perfil.

    País y operación no cuentan: salen preseleccionados aunque el agente no
    toque nada (la provincia sí, es un mínimo de ubicación).
    """
    if values["zones"] or values["cities"]:
        return True
    return any(str(values[name] or "").strip() for name in (*PROFILE_TEXT_FIELDS, "province", "notes"))


def _profile_kwargs(alert: PropertyAlert, values: dict, criteria: Optional[BuyerSearchCriteria]) -> dict:
    """Argumentos de `buyer_matching.apply_profile` para guardar el perfil desde la alerta.

    La operación es la de la alerta (si el perfil la cambia, la ruta cambia
    antes la de la alerta: `_operation_change`) y el agente responsable del
    perfil, el de la alerta.
    """
    return dict(
        country=values.get("country"),
        province=values.get("province"),
        zones=values["zones"],
        cities=values["cities"],
        property_types=values["property_types"],
        business_type=alert.business_type or (criteria.business_type if criteria is not None else None),
        min_price=values["min_price"],
        max_price=values["max_price"],
        min_bedrooms=values["min_bedrooms"],
        max_bedrooms=values["max_bedrooms"],
        min_m2=values["min_m2"],
        max_m2=values["max_m2"],
        min_bathrooms=values["min_bathrooms"],
        elevator=values["elevator"],
        garage=values["garage"],
        terrace=values["terrace"],
        garage_optional=values["garage_optional"],
        installment_sale=values["installment_sale"],
        notes=values["notes"],
        agent_id=alert.agent_id,
    )


def _operation_change(alert: PropertyAlert, values: dict) -> tuple:
    """Operación pedida en el perfil de la alerta: (nueva operación o None, error o None).

    PLAN_PERFIL_UBICACION.md (decisión 2): la operación se puede cambiar desde
    el perfil y cambia la de la alerta. Sin valor, o igual a la actual, no
    cambia nada. Solo Venta o Alquiler, y solo con la alerta abierta.
    """
    requested = (values.get("business_type") or "").strip()
    if not requested or requested == (alert.business_type or ""):
        return None, None
    if not BusinessType.is_valid(requested):
        return None, "Selecciona la operación del comprador: Venta o Alquiler"
    if alert.status not in OPEN_ALERT_STATUSES:
        return None, "La alerta está cerrada: no se puede cambiar la operación"
    return requested, None


def _apply_operation_change(alert: PropertyAlert, new_operation: Optional[str]) -> Optional[str]:
    """Cambia la operación de la alerta; devuelve la línea para la nota ("Operación: Venta → Alquiler")."""
    if not new_operation:
        return None
    previous = alert.business_type or "sin definir"
    alert.business_type = new_operation
    return f"Operación: {previous} → {new_operation}"


def _join_note(*lines) -> Optional[str]:
    """Nota del seguimiento: las líneas no vacías, una por línea (None si no hay ninguna)."""
    text = "\n".join(line.strip() for line in lines if line and line.strip())
    return text or None


def _missing_in_profile_form(db: Session, alert: PropertyAlert, values: dict) -> list:
    """Mínimos que faltan en el perfil enviado, sin tocar el perfil guardado.

    Se evalúa sobre un perfil temporal (fuera de la sesión) con el mismo
    parseo que se usará al guardar, así la validación y lo guardado coinciden.
    Sin `created_at`, se le aplican siempre los mínimos nuevos
    (PLAN_PERFIL_ZONAS.md §4-4), con la zona según el árbol de ubicaciones.
    """
    preview = buyer_matching.apply_profile(
        BuyerSearchCriteria(), **_profile_kwargs(alert, values, _alert_criteria(alert))
    )
    return buyer_matching.missing_profile_fields(preview, buyer_matching.geo_options(db), values["zones_all"])


def _store_alert_profile(db: Session, alert: PropertyAlert, values: dict, now: datetime) -> BuyerSearchCriteria:
    """Upsert del perfil del comprador de la alerta (sin commit)."""
    buyer = alert.buyer
    criteria = buyer.search_criteria
    if criteria is None:
        criteria = BuyerSearchCriteria(buyer_id=buyer.id)
        db.add(criteria)
        buyer.search_criteria = criteria
    buyer_matching.apply_profile(criteria, **_profile_kwargs(alert, values, criteria), now=now)
    return criteria


def _sync_profile_operation(alert: PropertyAlert, now: datetime) -> Optional[BuyerSearchCriteria]:
    """Cambio de operación sin datos del perfil (perfil opcional): el perfil
    guardado, si existe, toma la operación nueva de la alerta para que las
    sugerencias y el aviso de la Propuesta usen la misma. Sin commit."""
    criteria = _alert_criteria(alert)
    if criteria is not None:
        criteria.business_type = alert.business_type
        criteria.updated_at = now
    return criteria


@router.get("/alerts", response_class=HTMLResponse)
async def alerts_page(
    request: Request,
    q: str = Query(default=""),
    status_filter: List[str] = Query(default=[]),
    agent_id: Optional[str] = Query(default=None),
    # Paginación: se reciben como texto para que un valor no numérico vaya a
    # la página 1 / tamaño por defecto en vez de devolver un 422
    page: Optional[str] = Query(default=None),
    per_page: Optional[str] = Query(default=None),
    b_q: str = Query(default=""),
    b_page: Optional[str] = Query(default=None),
    attention: Optional[str] = Query(default=None),
    db: Session = Depends(get_db)
):
    """Lista de alertas - Admin ve todas, agentes solo las suyas.

    Las dos tablas (alertas y compradores) se paginan en servidor: los
    filtros se aplican sobre todo el conjunto y luego se corta la página.

    `attention=sin_gestion` (solo admin, PLAN_VENTANA_SIN_GESTION.md): solo
    las alertas sin ninguna gestión desde la asignación
    (`BuyerAttention.never_managed`), de la más antigua a la más nueva, sin
    filtro de estado (son abiertas por definición). Para un agente se ignora.
    """

    current_user = request.state.user
    company = get_active_company(request)
    # Empresas que se leen (PLAN_VISTA_UNIFICADA_AGENTES.md): la activa para el
    # admin y la vista por empresa; todas las del agente en la vista unificada
    company_ids = get_company_ids(request)
    unified_view = is_unified_view(request)
    # Distintivo de empresa en cada fila: solo si se ven varias a la vez
    show_company = len(company_ids) > 1
    admin_view = is_admin(current_user)
    agent = None if admin_view else get_agent_from_user(current_user, db)

    # Base query: alertas de la empresa activa (empresa propia de la alerta) o,
    # en la vista unificada, de todas las empresas del agente.
    # OUTER JOIN con la propiedad: una búsqueda general (PLAN_ALERTA_SIN_REFERENCIA.md)
    # puede no tenerla todavía y debe seguir apareciendo. El JOIN con agentes
    # va por el agente de la ALERTA (no el captador de la propiedad):
    # property_alerts tiene dos FK a agents y la propiedad puede no tener captador.
    base_query = scope_alerts(
        db.query(PropertyAlert)
        .outerjoin(Property, Property.id == PropertyAlert.property_id)
        .join(Agent, Agent.id == PropertyAlert.agent_id),
        company_ids,
    )

    # Si es agente, filtrar solo sus alertas
    if not admin_view:
        if agent:
            base_query = base_query.filter(PropertyAlert.agent_id == agent.id)
        else:
            # Si no es admin y no tiene agente asociado, no mostrar nada
            base_query = base_query.filter(PropertyAlert.id == -1)

    # Filtro por texto: nombre del comprador, teléfono o título de propiedad
    # (sin propiedad, el título es NULL y el OR sigue funcionando con los otros)
    if q and q.strip():
        like = f"%{q.strip()}%"
        base_query = base_query.filter(
            or_(
                PropertyAlert.lead_name.ilike(like),
                PropertyAlert.lead_phone.ilike(like),
                Property.title.ilike(like),
            )
        )

    # Filtro por agente (solo admin; agentes ya están filtrados por su propio id)
    agent_id_int = int(agent_id) if agent_id and agent_id.strip() else None
    if agent_id_int and admin_view:
        base_query = base_query.filter(PropertyAlert.agent_id == agent_id_int)

    # Solo sin gestionar (admin): los ids salen del servicio de atención, que
    # carga en lote las abiertas vencidas de la empresa (y del agente)
    unmanaged_view = admin_view and attention == UNMANAGED_FILTER
    if unmanaged_view:
        unmanaged_ids = [
            item.alert.id
            for item in buyer_attention_service.find_buyers_needing_attention(
                db, company_id=company.id, agent_id=agent_id_int or None,
            )
            if item.never_managed
        ]
        base_query = base_query.filter(PropertyAlert.id.in_(unmanaged_ids))

    # Contar alertas por estado (una sola consulta agrupada) ANTES del filtro
    # de estado y sin paginar: las tarjetas muestran los totales reales bajo
    # los filtros de texto y agente, marque el usuario los estados que marque.
    status_counts = dict(
        base_query
        .with_entities(PropertyAlert.status, func.count(PropertyAlert.id))
        .group_by(PropertyAlert.status)
        .all()
    )
    pending_count = status_counts.get(AlertStatus.PENDING, 0)
    in_progress_count = status_counts.get(AlertStatus.IN_PROGRESS, 0)
    completed_count = status_counts.get(AlertStatus.COMPLETED, 0)
    reserved_count = status_counts.get(AlertStatus.RESERVED, 0)

    # Filtro por estado (multi-select). Sin estados marcados y sin texto se
    # muestran solo las abiertas; sin estados y con texto, todas.
    valid_status_filters = [s for s in status_filter if AlertStatus.is_valid(s)]
    effective_statuses = effective_alert_statuses(status_filter, q)
    default_status_view = not valid_status_filters and not (q and q.strip())
    if unmanaged_view:
        # Sin gestionar ya son abiertas: el filtro de estado no aplica
        valid_status_filters, effective_statuses, default_status_view = [], [], False
    filtered_query = base_query
    if effective_statuses:
        filtered_query = filtered_query.filter(PropertyAlert.status.in_(effective_statuses))

    # Tamaño de página: el explícito de la URL manda (y se recuerda en una
    # cookie); si no llega, el de la cookie; si tampoco, 100.
    per_page_explicit = per_page is not None and per_page.strip() != ""
    per_page_value = normalize_per_page(
        per_page if per_page_explicit else request.cookies.get(PER_PAGE_COOKIE)
    )

    # Total filtrado. Los JOIN a Property (outer) y Agent son N:1 (una fila por
    # alerta), así que contar PropertyAlert.id no se multiplica.
    total_alerts = filtered_query.with_entities(func.count(PropertyAlert.id)).scalar() or 0
    alert_pagination = paginate_params(page, per_page_value, total_alerts)

    # Ordenar por prioridad y fecha (el id solo desempata para que la
    # paginación sea estable). Propiedad y agente se rellenan con el JOIN
    # que ya hace la consulta, y los seguimientos de la página se cargan en
    # una segunda consulta: sin esto se hacía una consulta por alerta al
    # pintar la tabla (N+1). La fecha es la de la última asignación para
    # todos los roles (PLAN_CEDER_COMPRADORES.md §1): una alerta reasignada
    # sube arriba, también para el admin.
    date_order = alert_view.assignment_start_expr()
    if unmanaged_view:
        # Sin gestionar: la que más tiempo lleva esperando, primero
        ordering = (date_order.asc(), PropertyAlert.id.asc())
    else:
        ordering = (
            case(
                (PropertyAlert.priority == AlertPriority.ALTA, 1),
                (PropertyAlert.priority == AlertPriority.NORMAL, 2),
                (PropertyAlert.priority == AlertPriority.BAJA, 3),
                else_=4
            ),
            date_order.desc(),
            PropertyAlert.id.desc(),
        )
    page_options = [
        # Empresa de la propiedad: distintivo si es de la otra
        # (PLAN_SUGERENCIAS_MULTIEMPRESA.md), una consulta para la página
        contains_eager(PropertyAlert.property).selectinload(Property.company),
        contains_eager(PropertyAlert.agent),
        selectinload(PropertyAlert.follow_ups),
        # «+N más» de su lista (PLAN_ALERTA_VARIAS_PROPIEDADES.md)
        selectinload(PropertyAlert.extra_properties),
    ]
    if unmanaged_view:
        # Marca "Reasignada el dd/mm · antes Nombre": una consulta para la página
        page_options.append(selectinload(PropertyAlert.previous_agent))
    if show_company:
        # Distintivo de la empresa de la alerta (vista unificada): una consulta
        page_options.append(selectinload(PropertyAlert.company))
    alerts = (
        filtered_query
        .options(*page_options)
        .order_by(*ordering)
        .offset(alert_pagination["offset"])
        .limit(alert_pagination["per_page"])
        .all()
    )

    # `agents`: filtro "Agente" del listado (solo admin): agentes activos de la
    # empresa activa según su usuario (PLAN_LISTAS_AGENTES_POR_EMPRESA.md §3-1 y
    # §3-3; ya no salen los dados de baja). Un `agent_id` de fuera de la lista
    # (dado de baja o de otra empresa, p. ej. desde la ventana "sin gestionar")
    # sigue filtrando y se ve como chip (`filtered_agent`). Las propiedades no
    # se precargan: el formulario de alta las busca por /alerts/search-properties.
    agents = []
    assignable_groups = []
    filtered_agent = None
    if admin_view:
        agents = scope_active_agents(db.query(Agent), company.id).order_by(Agent.name.asc()).all()
        if agent_id_int and agent_id_int not in {a.id for a in agents}:
            filtered_agent = _filtered_agent_chip(db, agent_id_int, company.id)
        # "Agente asignado" del alta y de la reasignación: todas las empresas (§4-1)
        assignable_groups = assignment.assignable_agents(db, company.id)

    # Compradores visibles: el título "Compradores (N)" y el desglose por
    # operación usan el total; la tabla, la página pedida tras el buscador
    # propio de la sección (b_q).
    visible_buyers = visible_buyers_query(db, current_user, company_ids)
    total_visible_buyers = visible_buyers.count()

    buyers_filtered = visible_buyers
    b_q_term = (b_q or "").strip()
    if b_q_term:
        b_like = f"%{b_q_term}%"
        buyers_filtered = buyers_filtered.filter(
            or_(
                Buyer.name.ilike(b_like),
                Buyer.phone.ilike(b_like),
                Buyer.email.ilike(b_like),
            )
        )
    total_buyers = buyers_filtered.count() if b_q_term else total_visible_buyers
    buyer_pagination = paginate_params(b_page, per_page_value, total_buyers)

    if show_company:
        # Distintivo de la empresa del comprador (vista unificada)
        buyers_filtered = buyers_filtered.options(selectinload(Buyer.company))
    buyers = (
        buyers_filtered
        .order_by(Buyer.name.asc(), Buyer.id.asc())
        .offset(buyer_pagination["offset"])
        .limit(buyer_pagination["per_page"])
        .all()
    )

    # Número de alertas de cada comprador de la página (columna "Alertas"), en
    # una consulta agrupada en vez de cargar `buyer.alerts` comprador por comprador.
    buyer_ids = [b.id for b in buyers]
    buyer_alert_counts = {}
    buyer_operation_counts = {}

    if buyer_ids:
        buyer_alert_counts = dict(
            db.query(PropertyAlert.buyer_id, func.count(PropertyAlert.id))
            .filter(PropertyAlert.buyer_id.in_(buyer_ids))
            .group_by(PropertyAlert.buyer_id)
            .all()
        )

    if total_visible_buyers:
        # Conteo por tipo de operación de TODOS los compradores visibles (no
        # solo los de la página ni del total de alertas del sistema), para que
        # el desglose "N Alquiler, N Venta" cuadre con "Compradores (N)". Para
        # el admin cuentan todas sus alertas; para el agente, solo las que ya
        # iniciaron seguimiento y son suyas.
        operation_query = db.query(
            PropertyAlert.business_type, func.count(PropertyAlert.id)
        ).filter(
            PropertyAlert.buyer_id.in_(visible_buyers.with_entities(Buyer.id)),
            PropertyAlert.business_type.isnot(None),
            PropertyAlert.business_type != "",
        )
        if not admin_view:
            operation_query = operation_query.filter(
                PropertyAlert.status != AlertStatus.PENDING,
                PropertyAlert.agent_id == (agent.id if agent else -1),
            )
        buyer_operation_counts = dict(
            operation_query
            .group_by(PropertyAlert.business_type)
            .order_by(PropertyAlert.business_type)
            .all()
        )

    # Búsquedas generales sin propiedad: resumen del perfil del comprador en la
    # columna Propiedad ("Piso · Jaén · 2-3 dorm"). Para el admin, además, las
    # alertas abiertas sin perfil completo (chip "Sin perfil" junto a la etapa,
    # PLAN_PERFIL_OBLIGATORIO.md). Una consulta para la página.
    search_summaries, profile_missing_ids = _page_profiles(db, alerts, with_missing=admin_view)

    # Alertas abiertas del agente en sus OTRAS empresas (PLAN_ASIGNACION_ALERTAS.md
    # §2.6): una alerta asignada en otra empresa no aparece aquí, así que se
    # avisa con un banner para que cambie de empresa. En la vista unificada ya
    # salen todas en el listado: ni banner ni consulta.
    other_company_alerts = []
    if not admin_view and agent and not unified_view:
        for other in getattr(request.state, "allowed_companies", None) or []:
            if other.id == company.id:
                continue
            count = (
                scope_alerts(db.query(PropertyAlert.id), other.id)
                .filter(
                    PropertyAlert.agent_id == agent.id,
                    PropertyAlert.status.in_(OPEN_ALERT_STATUSES),
                )
                .count()
            )
            if count:
                other_company_alerts.append({"company": other, "count": count})

    # Calcular alertas bloqueadas y etapa actual de cada alerta
    # Cola por empresa; en la vista unificada, la unión de las de sus empresas
    locked_alert_ids = set()
    if agent:
        locked_alert_ids = get_locked_alert_ids(agent.id, db, company_ids)

    # Etapa actual de cada alerta: último seguimiento de progresión (ignora
    # SIN_RESPUESTA para no retroceder la etapa visible; si solo hay sin-respuesta,
    # lo muestra igualmente). Las notas del sistema (reasignación) no son una
    # etapa. Para el agente solo cuenta lo registrado desde su asignación: una
    # alerta reasignada sale "Sin iniciar" hasta que él registre un seguimiento
    # (PLAN_ALERTA_COMO_NUEVA.md); el admin ve la etapa con todo el historial.
    # `follow_ups` ya viene cargado con selectinload: se filtra en Python.
    alert_stages = {}
    for alert in alerts:
        since = None if admin_view else alert_view.assignment_start(alert)
        stage = alert_view.current_stage(alert.follow_ups, since)
        if stage:
            alert_stages[alert.id] = stage

    # Badge «Sin gestionar · N d hábiles» solo en las alertas Pendientes sin
    # ninguna gestión desde la asignación (2026-12-21): tiempo hábil desde la
    # asignación, vencido o no (ámbar si venció, gris si aún no). Los demás
    # avisos («Volver a llamar», «Sin actividad»; PLAN_RECORDATORIO_SIN_RESPUESTA.md)
    # no se pintan en el listado desde 2026-12-18: siguen en el detalle, la
    # campana, el email y el filtro «Sin gestionar».
    pending_clocks = {}
    for alert in alerts:
        if alert.status != AlertStatus.PENDING:
            continue
        clock = buyer_attention_service.alert_clock(alert)
        if clock is not None and clock.never_managed:
            pending_clocks[alert.id] = clock

    # En reserva (PLAN_RESERVA_COMPRADORES.md D8): desde cuándo y si toca revisarla
    reserve_info = _reserve_info(db, [a for a in alerts if a.status == AlertStatus.RESERVED])

    # Ceder desde el listado (PLAN_CEDER_COMPRADORES.md §5): solo el agente y
    # solo en las filas que aún puede ceder (abiertas, suyas y en plazo). Los
    # destinos son los agentes de cualquier empresa activa (desde 2026-12-21),
    # un grupo por empresa, con la activa primero.
    cedable_ids = set()
    cession_groups = []
    if agent:
        now = datetime.utcnow()
        cedable_ids = {a.id for a in alerts if assignment.can_cede(a, agent.id, now=now)}
        if cedable_ids:
            cession_groups = assignment.assignable_agents_for_cession(db, company.id, agent.id)

    response = templates.TemplateResponse(
        request=request,
        name="alerts/list.html",
        context={
            "request": request,
            "alerts": alerts,
            "total_alerts": total_alerts,
            "alert_pagination": alert_pagination,
            "buyers": buyers,
            "total_visible_buyers": total_visible_buyers,
            "buyer_pagination": buyer_pagination,
            "b_q": b_q_term,
            "per_page": per_page_value,
            "page_sizes": PAGE_SIZES,
            "effective_statuses": effective_statuses or [],
            "default_status_view": default_status_view,
            "buyer_alert_counts": buyer_alert_counts,
            "buyer_operation_counts": buyer_operation_counts,
            "current_user": current_user,
            "pending_count": pending_count,
            "in_progress_count": in_progress_count,
            "completed_count": completed_count,
            "reserved_count": reserved_count,
            "reserve_info": reserve_info,
            "agents": agents,
            "assignable_groups": assignable_groups,
            "other_company_alerts": other_company_alerts,
            "locked_alert_ids": locked_alert_ids,
            "alert_stages": alert_stages,
            "pending_clocks": pending_clocks,
            "cedable_ids": cedable_ids,
            "cession_groups": cession_groups,
            # Columna "Fecha": última asignación para todos; el admin ve debajo
            # "Creada el …" si difiere (PLAN_CEDER_COMPRADORES.md §1)
            "display_dates": {a.id: alert_view.display_date(a) for a in alerts},
            "created_dates": (
                {a.id: alert_view.created_label(a) for a in alerts} if admin_view else {}
            ),
            "is_admin": is_admin(current_user),
            # Alta de comprador y de búsqueda general: select de empresa si
            # trabaja con varias (vista unificada); la principal preseleccionada
            "creation_companies": _creation_companies(request),
            "search_summaries": search_summaries,
            # Alta sin referencia: en estas operaciones no se toma perfil (texto del modal)
            "no_profile_operations": buyer_matching.no_profile_operations(),
            "profile_missing_ids": profile_missing_ids,
            "AlertType": AlertType,
            "AlertPriority": AlertPriority,
            "AlertStatus": AlertStatus,
            "q": q,
            "status_filter": valid_status_filters,
            "selected_agent_id": agent_id_int,
            "filtered_agent": filtered_agent,
            "attention_filter": UNMANAGED_FILTER if unmanaged_view else None,
            # Casillas y "Reasignar" de varias (PLAN_VENTANA_SIN_GESTION.md fase C)
            "bulk_reassign": unmanaged_view,
            # Modal "Exportar Excel" (admin, PLAN_EXPORT_EXCEL_COMPRADORES.md §2.3):
            # por defecto el mes en curso, del día 1 a hoy (Madrid)
            "export_default_from": madrid_today().replace(day=1).isoformat(),
            "export_default_to": madrid_today().isoformat(),
            # Filtro "Agentes" del modal (§6, D7): los activos de la empresa, por nombre
            "export_agents": agents,
        }
    )

    # Preferencia de tamaño de página: solo se guarda cuando el usuario la elige
    if per_page_explicit:
        response.set_cookie(
            key=PER_PAGE_COOKIE,
            value=str(per_page_value),
            max_age=PER_PAGE_COOKIE_MAX_AGE,
            httponly=True,
            samesite="lax",
            path="/",
        )

    return response


@router.get("/alerts/search-buyers")
async def search_buyers(
    request: Request,
    q: str = "",
    db: Session = Depends(get_db)
):
    """Autocompletado de compradores para el formulario de nueva alerta.

    El agente solo encuentra los compradores que puede ver."""

    current_user = request.state.user

    term = (q or "").strip()

    if len(term) < 2:
        return JSONResponse(content={"results": []})

    like = f"%{term}%"

    buyers = (
        visible_buyers_query(db, current_user, get_company_ids(request))
        .options(selectinload(Buyer.company))
        .filter(
            or_(
                Buyer.name.ilike(like),
                Buyer.phone.ilike(like),
                Buyer.email.ilike(like),
            )
        )
        .order_by(Buyer.name.asc())
        .limit(15)
        .all()
    )

    results = [
        {
            "id": b.id,
            "name": b.name,
            "phone": b.phone or "",
            "phone_display": phone_display(b.phone),
            "email": b.email or "",
            # Vista unificada: el modal pinta la empresa del comprador
            "company_id": b.company_id,
            "company": b.company.name if b.company else "",
        }
        for b in buyers
    ]

    return JSONResponse(content={"results": results})


@router.post("/buyers/create")
async def create_buyer(
    request: Request,
    name: str = Form(...),
    phone_country_code: str = Form(None),
    phone_country_code_other: str = Form(None),
    phone_number: str = Form(None),
    phone: str = Form(None),
    email: str = Form(None),
    notes: str = Form(None),
    company_id: str = Form(None),
    db: Session = Depends(get_db)
):
    """Crear nuevo comprador sin alerta asociada (admin y agentes).

    Empresa (PLAN_VISTA_UNIFICADA_AGENTES.md §2.1): la activa; en la vista
    unificada con varias empresas, la elegida en el modal (`company_id`, la
    principal preseleccionada), que debe ser una de las del usuario.

    El comprador queda registrado a nombre del usuario (`created_by`), que es
    lo que le da acceso al agente que lo creó mientras sus alertas no pasen
    todas a otros agentes (PLAN_COMPRADORES_CREADOR_ADMIN.md).

    Teléfono: indicativo + número (PLAN_TELEFONO_COMPRADOR.md); con "Otro…" el
    indicativo llega escrito en `phone_country_code_other`. `phone` es el campo
    antiguo de texto libre, aceptado si llega solo."""

    current_user = request.state.user

    name = (name or "").strip()
    if not name:
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "El nombre del comprador es obligatorio")
        return response

    try:
        buyer_phone = phone_from_form(
            phone_country_code, phone_number, phone, other_code=phone_country_code_other
        )
    except PhoneValidationError as error:
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", str(error))
        return response

    buyer_company_id = _creation_company_id(request, company_id)
    if buyer_company_id is None:
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", CREATION_COMPANY_MESSAGE)
        return response

    try:
        buyer = Buyer(
            name=name,
            phone=buyer_phone,
            email=(email or "").strip() or None,
            notes=notes,
            created_by=current_user.id,
            company_id=buyer_company_id
        )
        db.add(buyer)
        db.commit()

        response = RedirectResponse(url="/alerts?tab=buyers", status_code=302)
        set_flash(response, "success", f"Comprador {name} creado correctamente")
        return response

    except Exception:
        db.rollback()
        logger.exception("Error creando comprador")
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Ocurrió un error al crear el comprador")
        return response


@router.post("/buyers/{buyer_id}/delete")
async def delete_buyer(
    buyer_id: int,
    request: Request,
    db: Session = Depends(get_db)
):
    """Eliminar un comprador (solo admin)"""

    current_user = request.state.user

    if not is_admin(current_user):
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Solo administradores pueden eliminar compradores")
        return response

    buyer = get_buyer_in_company(db, buyer_id, get_company_ids(request))

    if not buyer:
        response = RedirectResponse(url="/alerts?tab=buyers", status_code=302)
        set_flash(response, "error", "Comprador no encontrado")
        return response

    try:
        db.delete(buyer)
        db.commit()

        response = RedirectResponse(url="/alerts?tab=buyers", status_code=302)
        set_flash(response, "success", f"Comprador {buyer.name} eliminado correctamente")
        return response

    except Exception:
        db.rollback()
        logger.exception("Error eliminando comprador: buyer_id=%s", buyer_id)
        response = RedirectResponse(url="/alerts?tab=buyers", status_code=302)
        set_flash(response, "error", "Ocurrió un error al eliminar el comprador")
        return response


@router.get("/alerts/search-properties")
async def search_properties(
    request: Request,
    q: str = "",
    alert_id: Optional[str] = None,
    db: Session = Depends(get_db)
):
    """Autocompletado de propiedades para el formulario de nueva alerta.

    Devuelve como máximo PROPERTY_SEARCH_LIMIT coincidencias por título,
    dirección o ciudad. Admin y agentes: solo expone título, dirección,
    ciudad y agente (nombre e id, para preseleccionarlo en "Agente asignado"),
    nunca el propietario. Las propiedades sin captador solo las ve el admin.

    Con `alert_id` de una alerta abierta que el usuario puede trabajar y cuyo
    comprador tiene el perfil completo, o que no lo exige (Alquiler,
    PLAN_PERFIL_SOLO_VENTA.md) (paso "Propuesta",
    PLAN_ALERTA_SIN_REFERENCIA.md y PLAN_PERFIL_OBLIGATORIO.md; con o sin
    referencia): todas las disponibles de cualquier agente (decisión cerrada
    3) y de LAS DOS empresas (PLAN_SUGERENCIAS_MULTIEMPRESA.md), para
    asociarlas a esa alerta; cada resultado lleva su empresa (`company`:
    nombre, color y si es la activa) para pintar el distintivo. En cualquier
    otro caso (modal de creación de alertas con referencia), la regla de
    siempre: solo la empresa activa y, para el agente, solo sus propiedades.

    NOTA: debe declararse antes de /alerts/{alert_id}, o FastAPI intentaría
    resolver "search-properties" como un id y devolvería 422.
    """

    term = (q or "").strip()

    if len(term) < 2:
        return JSONResponse(content={"results": []})

    like = f"%{term}%"
    # Empresas del usuario (la activa, o todas las suyas en la vista unificada)
    company_ids = get_company_ids(request)

    # ¿Búsqueda para asociar una propiedad a una alerta (paso Propuesta)?
    link_alert = None
    link_alert_id = assignment._to_int(alert_id)
    if link_alert_id is not None:
        candidate = get_alert_in_company(db, link_alert_id, company_ids)
        if candidate is not None and _search_link_denied(
            candidate, request.state.user, db, require_profile=True
        ) is None:
            link_alert = candidate

    query = db.query(Property).options(joinedload(Property.agent), selectinload(Property.company)).filter(
        Property.status != PropertyStatus.ARCHIVED,
        # Las "No disponible" (inventario sin publicar) y las reservadas también
        # se ofrecen: el resultado lleva `available` y `reserved` para que el
        # buscador lo indique
        or_(
            Property.title.ilike(like),
            Property.address.ilike(like),
            Property.city.ilike(like),
        ),
    )
    if link_alert is None:
        # Modal de creación: solo la empresa activa (en la vista unificada, las
        # del agente; la alerta irá a la empresa de la propiedad)
        query = scope_properties(query, company_ids)
        # El agente solo puede crear alertas sobre sus propiedades asignadas, así
        # que el buscador solo le ofrece esas (esto también excluye las que no
        # tienen captador, que son solo para el admin, §4-7). Asociar una
        # propiedad ajena a su búsqueda sí está permitido (decisión cerrada 2).
        if not is_admin(request.state.user):
            own_agent = get_agent_from_user(request.state.user, db)
            if not own_agent:
                return JSONResponse(content={"results": []})
            query = query.filter(Property.agent_id == own_agent.id)

    properties = query.order_by(Property.title.asc()).limit(PROPERTY_SEARCH_LIMIT).all()

    results = []
    for p in properties:
        item = {
            "id": p.id,
            "title": p.title,
            # Sin número: solo lo anterior a la primera coma (app/core/address.py)
            "address": p.street,
            "city": p.city or "",
            "agent": p.agent.name if p.agent else "",
            "agent_id": p.agent_id,
            # Empresa de la propiedad (vista unificada: el modal de alta la
            # muestra y la alerta irá a esa empresa)
            "company_id": p.company_id,
            "company_name": p.company.name if p.company else "",
            "available": p.is_available,
            "reserved": p.is_reserved,
        }
        if link_alert is not None:
            item["company"] = _company_json(p.company, link_alert.company_id)
        results.append(item)

    return JSONResponse(content={"results": results})


@router.get("/alerts/check-duplicate")
async def check_duplicate_alert(
    request: Request,
    buyer_id: int = Query(...),
    property_id: int = Query(...),
    db: Session = Depends(get_db)
):
    """Alertas ya registradas para el mismo comprador y propiedad.

    Lo consulta el formulario de nueva alerta en cuanto conoce ambos ids,
    para avisar antes de enviar. Devuelve las abiertas y las cerradas
    recientes por separado. Admin, y agentes sobre compradores a los que
    tienen acceso.

    NOTA: debe declararse antes de /alerts/{alert_id}.
    """

    current_user = request.state.user

    buyer = get_buyer_in_company(db, buyer_id, get_company_ids(request))
    if not buyer or not can_access_buyer(buyer, current_user, db):
        return JSONResponse(content={"open": [], "recent_closed": []})

    # Duplicados en la empresa del comprador (la de la alerta que se crearía)
    duplicates = find_duplicate_alerts(db, buyer.company_id, buyer_id, property_id)

    return JSONResponse(content=serialize_duplicates(db, duplicates))


@router.get("/alerts/check-search-duplicate")
async def check_search_duplicate(
    request: Request,
    buyer_id: int = Query(...),
    business_type: str = Query(""),
    db: Session = Depends(get_db)
):
    """Búsquedas generales abiertas del comprador con esa operación.

    Lo consulta el modal de nueva alerta en modo "Sin referencia" en cuanto
    conoce comprador y operación (PLAN_ALERTA_SIN_REFERENCIA.md). Mismo
    formato que /alerts/check-duplicate. Admin, y agentes sobre compradores a
    los que tienen acceso.

    NOTA: debe declararse antes de /alerts/{alert_id}.
    """
    business_type = (business_type or "").strip()

    buyer = get_buyer_in_company(db, buyer_id, get_company_ids(request))
    if not buyer or not can_access_buyer(buyer, request.state.user, db) or not BusinessType.is_valid(business_type):
        return JSONResponse(content={"open": [], "recent_closed": []})

    # La búsqueda general se crea en la empresa del comprador
    alerts = find_open_search_alerts(db, buyer.company_id, buyer_id, business_type)
    return JSONResponse(content=serialize_search_duplicates(db, alerts))


@router.get("/alerts/check-buyer")
async def check_existing_buyer(
    request: Request,
    phone: str = "",
    email: str = "",
    db: Session = Depends(get_db)
):
    """Compradores ya registrados con el mismo teléfono o correo.

    Lo consulta el modo "Nuevo comprador" del formulario para evitar dar de
    alta dos veces a la misma persona. Al agente solo se le muestran
    coincidencias entre los compradores a los que tiene acceso, para no
    exponer los compradores de otros agentes.

    NOTA: debe declararse antes de /alerts/{alert_id}.
    """

    current_user = request.state.user

    buyers = [
        b for b in find_matching_buyers(db, get_company_ids(request), phone=phone, email=email)
        if can_access_buyer(b, current_user, db)
    ]

    return JSONResponse(content={"results": [serialize_buyer(b) for b in buyers]})


def _linkable_property(db: Session, property_id: Optional[int]) -> Optional[Property]:
    """Propiedad que se puede asociar a una alerta desde su Propuesta, de CUALQUIER empresa.

    PLAN_SUGERENCIAS_MULTIEMPRESA.md: única búsqueda por id sin
    `get_property_in_company`; solo la usan `link_property_to_alert` y el aviso
    de duplicado de la Propuesta. Devuelve la propiedad si existe (None si
    no); que no esté archivada y siga disponible lo comprueba
    `link_property_to_alert`, que da un aviso distinto. La alerta conserva su
    `company_id`.
    """
    if property_id is None:
        return None
    return (
        db.query(Property)
        .options(selectinload(Property.company))
        .filter(Property.id == property_id)
        .first()
    )


# Pasos del detalle de una alerta (PLAN_ALERTA_SIN_REFERENCIA.md; desde
# PLAN_PERFIL_OBLIGATORIO.md en todas las alertas, con o sin referencia)
SEARCH_STEPS = (
    ("contact", "1. Contactar"),
    ("profile", "2. Perfil"),
    ("proposal", "3. Propuesta"),
)
# Alquiler: sin perfil de comprador (buyer_matching.profile_applies), solo
# Contactar y Propuesta (buscador manual, sin sugerencias)
SEARCH_STEPS_NO_PROFILE = (
    ("contact", "1. Contactar"),
    ("proposal", "2. Propuesta"),
)

# Tarjetas de propiedades sugeridas en el paso "Propuesta"
SEARCH_SUGGESTION_LIMIT = 30


def _search_context(db: Session, alert: PropertyAlert, current_user, admin_view: bool,
                    step: Optional[str], confirm_property: Optional[str], follow_ups, company_id: int,
                    company_filter: Optional[str] = None, company_ids=None) -> dict:
    """Contexto de los pasos Contactar → Perfil → Propuesta del detalle de una alerta.

    PLAN_PERFIL_OBLIGATORIO.md: en TODAS las alertas (el origen solo es una
    etiqueta), siempre que el usuario pueda trabajarlas (abierta, con
    comprador, agente asignado o admin). Paso por defecto: Contactar si aún no
    hay gestión desde la asignación; Perfil si el perfil del comprador no está
    completo; si no, Propuesta. Sin perfil completo la Propuesta no sugiere ni
    deja asociar ("Perfil pendiente").

    PLAN_PERFIL_SOLO_VENTA.md: todo lo anterior solo si el perfil es
    obligatorio (`profile_required`: Venta con comprador). En Alquiler es
    opcional (`can_propose`): sin perfil, la Propuesta ofrece el buscador
    manual y deja asociar, el paso por defecto tras la gestión es Propuesta y
    en lugar del aviso sale una línea discreta "Perfil opcional".

    Para el modal de seguimiento (Contactado lleva el perfil dentro) entrega
    también `profile_complete`, `profile_missing`, `profile_required`,
    `profile_required_operations` (para que el JS ponga o quite los mínimos
    si cambia la operación) y las opciones del formulario precargado
    (`location`: cascada de ubicación; `property_types`).

    Alquiler sin perfil de comprador (`buyer_matching.profile_applies`,
    `profile_shown`): solo Contactar y Propuesta; ni resumen del perfil, ni
    sugerencias, ni perfil en «Contactado». La Propuesta queda con el
    buscador manual para asociar o cambiar la propiedad. El perfil guardado
    no se borra: solo deja de mostrarse.

    PLAN_PERFIL_UBICACION.md: `operation_mismatch` avisa en la Propuesta de
    que la propiedad asociada es de otra operación que la que busca el
    comprador (la propiedad se mantiene).

    PLAN_SUGERENCIAS_MULTIEMPRESA.md: las sugerencias, la cascada y los tipos
    del perfil salen de las DOS empresas; `suggestions_by_company` da el
    desglose de la cabecera y `company_filter == "active"` deja solo las de
    la empresa activa (`only_active_company`). La propiedad asociada puede
    ser de la otra empresa (`property_other_company`): sin enlace "Ver" (su
    ficha da "no encontrada" fuera de su empresa). `active_company_id` va a
    las tarjetas para el distintivo.

    PLAN_VISTA_UNIFICADA_AGENTES.md: `company_id` es la empresa de la alerta
    (para el admin coincide con la activa) y da el filtro "Solo {empresa}" y
    el distintivo; `company_ids` (las empresas del usuario) decide si la
    propiedad tiene "Ver" (`property_other_company`, `link_company_ids`).
    """
    company_ids = list(company_ids) if company_ids is not None else [company_id]
    criteria = _alert_criteria(alert)
    profile_complete = buyer_matching.profile_is_complete(criteria)
    profile_required = buyer_matching.profile_required(alert)
    # Alquiler: el perfil no se muestra (ni bloque, ni paso Perfil, ni
    # sugerencias, ni campos en «Contactado»); el guardado se conserva
    profile_shown = buyer_matching.profile_applies(alert.business_type)
    search_steps = SEARCH_STEPS if profile_shown else SEARCH_STEPS_NO_PROFILE
    # Propuesta (sugerencias si hay perfil, buscador y asociar): con el perfil
    # completo o si la alerta no lo exige (Alquiler, PLAN_PERFIL_SOLO_VENTA.md)
    can_propose = profile_complete or not profile_required
    ctx = {
        "is_search": alert.is_search,
        "can_manage_search": False,
        "show_steps": False,
        "search_steps": search_steps,
        "step": None,
        "criteria": criteria,
        "profile_shown": profile_shown,
        "criteria_parts": buyer_matching.criteria_parts(criteria) if profile_shown else [],
        "profile_required": profile_required,
        "profile_required_operations": buyer_matching.profile_required_operations(),
        "profile_complete": profile_complete,
        "profile_missing": buyer_matching.missing_profile_fields(criteria),
        "can_propose": can_propose,
        "suggestions": [],
        "suggestions_total": 0,
        "suggestion_limit": SEARCH_SUGGESTION_LIMIT,
        "current_in_suggestions": False,
        "interest_properties": [],
        "interest_ids": set(),
        "link_duplicate": None,
        "own_agent_id": None,
        "property_link_allowed": True,
        "current_stage_label": None,
        "location": {},
        "property_types": [],
        "operation_mismatch": None,
        "active_company_id": company_id,
        # Nombre del filtro "Solo {empresa}" de la Propuesta: la de la alerta
        "proposal_company": alert.company,
        # "Ver" de las tarjetas: propiedades de las empresas del usuario
        "link_company_ids": company_ids,
        "property_other_company": False,
        "suggestions_by_company": [],
        "only_active_company": False,
        # Enviar por WhatsApp desde las tarjetas de la Propuesta
        # (PLAN_ENVIO_PROPIEDAD_COMPRADOR.md): solo si se puede trabajar la alerta
        "send_action": None,
        "sent_dates": {},
    }

    own_agent = None if admin_view else get_agent_from_user(current_user, db)
    ctx["own_agent_id"] = own_agent.id if own_agent else None

    # La ficha de una propiedad de otro agente no se enlaza al agente (tiene
    # datos del propietario), igual que en la ficha del comprador. Cualquier
    # alerta puede tener asociada una propiedad ajena (decisión 2 de
    # PLAN_ALERTA_SIN_REFERENCIA.md, en todas las alertas desde
    # PLAN_PERFIL_OBLIGATORIO.md), o ser una alerta reasignada.
    # PLAN_SUGERENCIAS_MULTIEMPRESA.md: una propiedad de la otra empresa nunca
    # se enlaza (fuera de su empresa la ficha es "no encontrada"), ni al admin.
    prop = alert.property
    if prop is not None:
        ctx["property_other_company"] = prop.company_id not in company_ids
        if not admin_view:
            ctx["property_link_allowed"] = own_agent is not None and prop.agent_id == own_agent.id

    # Lista de propiedades de interés (PLAN_ALERTA_VARIAS_PROPIEDADES.md): la
    # de la alerta y las adicionales, de cualquier empresa y agente
    ctx["interest_properties"] = alert.interest_properties
    ctx["interest_ids"] = {p.id for p in ctx["interest_properties"]}

    # Formulario del perfil (paso Perfil y «Contactado» del modal de
    # seguimiento): valores de las propiedades de la empresa, solo si se va a pintar
    ctx["follow_up_profile"] = (_can_hold_profile(alert) and alert.status in OPEN_ALERT_STATUSES
                                and profile_shown)
    if ctx["follow_up_profile"]:
        ctx.update(_property_filter_values(db, criteria))

    # Propiedad asociada de otra operación que la que busca el comprador
    # (p. ej. tras cambiar la operación en el perfil): se avisa en la Propuesta
    wanted = ((criteria.business_type if criteria is not None and profile_shown else None)
              or alert.business_type)
    if prop is not None and wanted and prop.business_type and prop.business_type != wanted:
        ctx["operation_mismatch"] = {"property": prop.business_type, "wanted": wanted}

    # Etapa actual (último seguimiento real visible), para el paso Contactar
    real = alert_view.real_follow_ups_since(follow_ups, None)
    if real:
        latest = max(real, key=lambda f: f.created_at or datetime.min)
        ctx["current_stage_label"] = FollowUpActionType.labels().get(latest.action_type, latest.action_type)

    can_manage = (
        alert.status in OPEN_ALERT_STATUSES
        and alert.buyer is not None
        and (admin_view or (own_agent is not None and alert.agent_id == own_agent.id))
    )
    ctx["can_manage_search"] = can_manage
    if not can_manage:
        return ctx

    # Último envío de cada propiedad entre los seguimientos que ve el usuario
    # (el agente, desde su asignación)
    ctx["send_action"] = f"/alerts/{alert.id}/send-property"
    ctx["sent_dates"] = sent_dates(follow_ups)

    # Pasos en todas las alertas; una con referencia y sin gestión abre en
    # Contactar con su propiedad visible encima. Perfil por defecto solo si
    # es obligatorio y falta; en Alquiler sin perfil, Propuesta (buscador)
    if step not in {key for key, _ in search_steps}:
        if not alert_view.has_follow_up_since_assignment(follow_ups, alert):
            step = "contact"
        elif not can_propose:
            step = "profile"
        else:
            step = "proposal"
    ctx["show_steps"] = True
    ctx["step"] = step

    # Propuesta: las sugerencias salen del perfil completo. Sin él, en Venta
    # estado vacío con el aviso "Perfil pendiente"; en Alquiler, el buscador
    # manual (asociar no exige perfil). De las dos empresas
    # (PLAN_SUGERENCIAS_MULTIEMPRESA.md), con el desglose por empresa; con
    # `?company=active`, solo las de la activa.
    if step == "proposal" and profile_complete and profile_shown:
        only_active = company_filter == "active"
        by_company = buyer_matching.matching_summary_by_company(db, criteria, first_company_id=company_id)
        ctx["suggestions_by_company"] = by_company
        ctx["only_active_company"] = only_active
        if only_active:
            ctx["suggestions_total"] = sum(row["count"] for row in by_company if row["company"].id == company_id)
        else:
            ctx["suggestions_total"] = sum(row["count"] for row in by_company)
        query = buyer_matching.matching_properties_query(db, criteria, company_id if only_active else None)
        ctx["suggestions"] = query.limit(SEARCH_SUGGESTION_LIMIT).all()
        # La propiedad actual se marca "Asociada ahora"; si no encaja con el
        # perfil (o no está entre las primeras), se pinta aparte encima
        ctx["current_in_suggestions"] = any(p.id == alert.property_id for p in ctx["suggestions"])

    # Aviso de duplicado al asociar: el comprador ya tiene otra alerta abierta
    # sobre esa propiedad (lo pide /link-property antes de confirmar). La
    # propiedad puede ser de la otra empresa (PLAN_SUGERENCIAS_MULTIEMPRESA.md);
    # los duplicados siguen siendo los de la empresa de la alerta.
    # PLAN_ALERTA_VARIAS_PROPIEDADES.md: `confirm_property` puede traer varios
    # ids separados por comas (el lote que se quiso añadir); el aviso lista las
    # que ya están en otra alerta abierta y "Añadir de todas formas" reenvía
    # el lote entero con la confirmación.
    confirm_ids = _unique_ids((confirm_property or "").split(","))
    if step == "proposal" and can_propose and confirm_ids and alert.buyer_id:
        items, batch = [], []
        for pid in confirm_ids:
            target = _linkable_property(db, pid)
            if target is None:
                continue
            batch.append(target.id)
            others = [
                a for a in find_duplicate_alerts(db, alert.company_id, alert.buyer_id, target.id)["open"]
                if a.id != alert.id
            ]
            if others:
                items.append({"property": target, "alerts": others})
        if items:
            ctx["link_duplicate"] = {
                # Compatibilidad: la primera, como cuando solo había una
                "property": items[0]["property"],
                "alerts": items[0]["alerts"],
                "items": items,
                "property_ids": batch,
            }

    return ctx


def _filtered_agent_chip(db: Session, agent_id: int, company_id: int) -> dict:
    """Chip del filtro de agente cuando el agente no sale en el select.

    PLAN_LISTAS_AGENTES_POR_EMPRESA.md: los filtros solo listan a los agentes
    activos de la empresa, pero un enlace con `agent_id` de un dado de baja o
    de un agente de otra empresa (que lleva alertas de esta) sigue filtrando.
    """
    agent = db.get(Agent, agent_id)
    if agent is None:
        return {"id": agent_id, "name": f"Agente #{agent_id}", "note": "no encontrado"}
    if agent.is_active is False:
        note = "dado de baja"
    elif not any(c.id == company_id for c in agent.companies):
        note = "de " + ", ".join(c.name for c in sorted(agent.companies, key=lambda c: c.id))
    else:
        note = None
    return {"id": agent.id, "name": agent.name, "note": note}


def _parse_day(value: Optional[str]) -> Optional[date]:
    """'aaaa-mm-dd' del input date, o None si falta o no es válida."""
    try:
        return date.fromisoformat((value or "").strip())
    except ValueError:
        return None


# Página del historial de asignaciones: período por defecto y filas por página
# (uno de PAGE_SIZES, que es lo que admite paginate_params)
ASSIGNMENT_HISTORY_DAYS = 30
ASSIGNMENT_HISTORY_PAGE_SIZE = 50


# Antes de /alerts/{alert_id}: si no, "assignments" se tomaría por un id
@router.get("/alerts/assignments", response_class=HTMLResponse)
async def alert_assignments_page(
    request: Request,
    agent_id: Optional[str] = Query(default=None),
    kind: Optional[str] = Query(default=None),
    date_from: Optional[str] = Query(default=None),
    date_to: Optional[str] = Query(default=None),
    page: Optional[str] = Query(default=None),
    db: Session = Depends(get_db)
):
    """Historial de cesiones y reasignaciones de la empresa activa (solo admin).

    PLAN_CEDER_COMPRADORES.md §5.2: una fila por asignación (alta, reasignación
    del admin o cesión del agente) con fecha, comprador, de → a, tipo, motivo
    y estado actual de la alerta. Filtros por agente (de o a), tipo y rango de
    fechas (por defecto los últimos 30 días, en hora de Madrid); arriba, las
    cesiones por agente del período.
    """
    current_user = request.state.user
    if not is_admin(current_user):
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Solo un administrador puede ver el historial de asignaciones")
        return response

    company = get_active_company(request)
    today = madrid_today()
    day_to = _parse_day(date_to) or today
    day_from = _parse_day(date_from) or (day_to - timedelta(days=ASSIGNMENT_HISTORY_DAYS))
    if day_from > day_to:
        day_from, day_to = day_to, day_from
    # Días de Madrid → UTC naive: desde las 00:00 del primero hasta las 00:00 del siguiente al último
    start = to_utc(datetime.combine(day_from, datetime.min.time()))
    end = to_utc(datetime.combine(day_to + timedelta(days=1), datetime.min.time()))

    agent_id_int = assignment._to_int(agent_id)
    kind_value = kind if kind in assignment.KIND_LABELS else ""

    query = assignment.history_query(db, company.id, start=start, end=end,
                                     agent_id=agent_id_int, kind=kind_value or None)
    total = query.with_entities(func.count(AlertAssignmentLog.id)).scalar() or 0
    pagination = paginate_params(page, ASSIGNMENT_HISTORY_PAGE_SIZE, total)
    logs = (
        assignment.with_history_details(query)
        .offset(pagination["offset"])
        .limit(pagination["per_page"])
        .all()
    )

    filters_active = bool(agent_id_int or kind_value or date_from or date_to)
    # Filtro de agentes: activos de la empresa (PLAN_LISTAS_AGENTES_POR_EMPRESA.md);
    # un agent_id de fuera de la lista sigue filtrando y se ve como chip
    history_agents = scope_active_agents(db.query(Agent), company.id).order_by(Agent.name.asc()).all()
    filtered_agent = None
    if agent_id_int and agent_id_int not in {a.id for a in history_agents}:
        filtered_agent = _filtered_agent_chip(db, agent_id_int, company.id)

    return templates.TemplateResponse(
        request=request,
        name="alerts/assignments.html",
        context={
            "request": request,
            "current_user": current_user,
            "is_admin": True,
            "logs": logs,
            "pagination": pagination,
            "summary": assignment.cession_summary(db, company.id, start=start, end=end),
            "agents": history_agents,
            "filtered_agent": filtered_agent,
            "kind_labels": assignment.KIND_LABELS,
            "selected_agent_id": agent_id_int,
            "selected_kind": kind_value,
            "date_from": day_from.isoformat(),
            "date_to": day_to.isoformat(),
            "date_from_label": day_from.strftime("%d/%m/%Y"),
            "date_to_label": day_to.strftime("%d/%m/%Y"),
            "default_days": ASSIGNMENT_HISTORY_DAYS,
            "filters_active": filters_active,
            "AlertStatus": AlertStatus,
        }
    )


XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


# Antes de /alerts/{alert_id}: si no, "export.xlsx" se tomaría por un id
@router.get("/alerts/export.xlsx")
async def export_buyers_excel(
    request: Request,
    desde: Optional[str] = Query(default=None),
    hasta: Optional[str] = Query(default=None),
    agente: List[str] = Query(default=[]),
    db: Session = Depends(get_db)
):
    """Excel de compradores dados de alta en el periodo (solo admin).

    PLAN_EXPORT_EXCEL_COMPRADORES.md §2.1: empresa activa, rango de días de
    Madrid inclusivo (por defecto el mes en curso hasta hoy); si `desde` es
    posterior a `hasta` se intercambian. §6 (D7, D8): `agente` repetido filtra
    por los compradores de esos agentes; los ids que no sean agentes activos
    de la empresa se ignoran y sin ninguno válido salen todos.
    """
    admin_user = require_admin_role(request, db)
    if isinstance(admin_user, RedirectResponse):
        return admin_user

    company = get_active_company(request)
    today = madrid_today()
    day_from = _parse_day(desde) if desde else today.replace(day=1)
    day_to = _parse_day(hasta) if hasta else today
    # Años fuera de rango (p. ej. 9999) desbordarían al sumar un día al límite
    if (day_from is None or day_to is None
            or not (2000 <= day_from.year <= 2100 and 2000 <= day_to.year <= 2100)):
        response = RedirectResponse(url="/alerts", status_code=303)
        set_flash(response, "error", "Fecha no válida para exportar el Excel de compradores")
        return response
    if day_from > day_to:
        day_from, day_to = day_to, day_from

    # Solo cifras ASCII de hasta 10 dígitos que quepan en la columna: `isdigit`
    # admite «²» y `int` rechaza cadenas muy largas, y ambos darían un 500
    requested = set()
    for raw in agente:
        text = str(raw).strip()
        if text.isdecimal() and text.isascii() and len(text) <= 10 and int(text) < 2 ** 31:
            requested.add(int(text))
    agent_ids = []
    if requested:
        agent_ids = [
            agent_id for (agent_id,) in scope_active_agents(db.query(Agent.id), company.id)
            .filter(Agent.id.in_(requested))
            .all()
        ]

    content = build_buyers_workbook(db, company, day_from, day_to, agent_ids=agent_ids)
    filename = f"compradores_{company.code.lower()}_{day_from.isoformat()}_{day_to.isoformat()}.xlsx"
    return Response(
        content=content,
        media_type=XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/alerts/{alert_id}", response_class=HTMLResponse)
async def alert_detail(
    alert_id: int,
    request: Request,
    step: Optional[str] = Query(default=None),
    confirm_property: Optional[str] = Query(default=None),
    company: Optional[str] = Query(default=None),
    db: Session = Depends(get_db)
):
    """Detalle de una alerta con historial de seguimientos.

    PLAN_ALERTA_COMO_NUEVA.md: para el agente una alerta reasignada es nueva
    (solo ve lo ocurrido desde su asignación, sin el rastro de la
    reasignación) y una alerta bloqueada por la cola no se puede abrir; el
    admin lo ve todo.

    PLAN_ALERTA_SIN_REFERENCIA.md y PLAN_PERFIL_OBLIGATORIO.md: cualquier
    alerta (con o sin referencia) se trabaja en tres pasos (`step`):
    Contactar, Perfil y Propuesta. `confirm_property` pinta el aviso de
    duplicado al asociar. `company=active` deja en la Propuesta solo las
    sugerencias de la empresa activa (PLAN_SUGERENCIAS_MULTIEMPRESA.md).
    """

    current_user = request.state.user
    admin_view = is_admin(current_user)

    alert = get_alert_in_company(db, alert_id, get_company_ids(request))

    if not alert:
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Alerta no encontrada")
        return response

    # Verificar permisos: admin puede ver todo, agente solo sus alertas
    if not admin_view:
        agent = get_agent_from_user(current_user, db)
        if not agent or alert.agent_id != agent.id:
            response = RedirectResponse(url="/alerts", status_code=302)
            set_flash(response, "error", "No tienes permisos para ver esta alerta")
            return response

    # Cola secuencial: una alerta bloqueada no se abre por ningún camino
    # (listado, notificación, Inicio, ficha del comprador). Se comprueba ANTES
    # de cualquier escritura para no marcarla leída ni pasarla a En proceso.
    if is_alert_locked_for_user(alert, current_user, db):
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "warning", ALERT_LOCKED_MESSAGE)
        return response

    # Auto-marcar como leída al abrir: solo el agente asignado, solo si está abierta
    if not admin_view and not alert.read_at and alert.status in OPEN_ALERT_STATUSES:
        agent = get_agent_from_user(current_user, db)
        if agent and alert.agent_id == agent.id:
            alert.read_at = datetime.utcnow()
            if alert.status == AlertStatus.PENDING:
                alert.status = AlertStatus.IN_PROGRESS
            db.commit()

    # Seguimientos ordenados por fecha (más reciente primero). El admin los ve
    # todos; el agente, solo los reales desde su asignación.
    all_follow_ups = db.query(AlertFollowUp).filter(
        AlertFollowUp.alert_id == alert_id
    ).order_by(AlertFollowUp.created_at.desc()).all()
    follow_ups = alert_view.visible_follow_ups(all_follow_ups, alert, admin_view)

    # Cargar nombres de usuarios que registraron cada seguimiento
    user_ids = {f.created_by for f in follow_ups if f.created_by}
    follow_up_users = {}
    if user_ids:
        users = db.query(User).filter(User.id.in_(user_ids)).all()
        follow_up_users = {u.id: u.full_name for u in users}

    # Ya no puede estar bloqueada para quien llega aquí (el agente bloqueado
    # se redirige arriba); se mantiene por seguridad para la plantilla.
    alert_locked = False

    can_reassign = admin_view and alert.status in assignment.REASSIGNABLE_STATUSES

    # Ceder (PLAN_CEDER_COMPRADORES.md §5): el agente de una alerta abierta ve
    # el botón; activo solo mientras su reloj de atención no haya vencido
    # (si venció, desactivado con el motivo). Destinos: su empresa, sin él.
    own_agent = None if admin_view else get_agent_from_user(current_user, db)
    show_cede = (
        own_agent is not None
        and alert.agent_id == own_agent.id
        and alert.status in assignment.REASSIGNABLE_STATUSES
    )
    can_cede = show_cede and assignment.can_cede(alert, own_agent.id)
    cession_groups = (
        assignment.assignable_agents_for_cession(db, alert.company_id, own_agent.id) if can_cede else []
    )

    # Empresa de la alerta (para el admin, la activa) y las del usuario para
    # el "Ver" de las propiedades (PLAN_VISTA_UNIFICADA_AGENTES.md)
    search_ctx = _search_context(db, alert, current_user, admin_view, step, confirm_property,
                                 follow_ups, alert.company_id, company_filter=company,
                                 company_ids=get_company_ids(request))

    # Plazo en horas hábiles (PLAN_RECORDATORIO_SIN_RESPUESTA.md §3.1): la regla
    # que gobierna la alerta, vencida (banner "Venció el …") o aún no ("Vence el …").
    # El agente no tiene reloj en una alerta ya gestionada (ni banner «Sin
    # actividad» ni «Plazo de gestión»); el admin sí (PLAN_SIN_ACTIVIDAD_AGENTES.md D1 y D2).
    clock = buyer_attention_service.alert_clock(alert, include_stalled=admin_view)
    attention = clock if clock is not None and clock.overdue else None
    upcoming_clocks = [clock] if clock is not None and not clock.overdue else []

    # Reserva (PLAN_RESERVA_COMPRADORES.md): estado, banner, botones y el grupo
    # «Reserva» del modal (solo si se puede reservar: Venta, con comprador, y
    # el agente de la alerta o el admin; el perfil se exige al guardar)
    reserve_ctx = _reserve_context(db, alert, own_agent, admin_view, all_follow_ups)

    # Hasta cuándo puede ceder: el reloj de la cesión sigue contando desde la
    # última gestión aunque el agente ya no vea «Plazo de gestión»
    # (PLAN_SIN_ACTIVIDAD_AGENTES.md §3.2), así que la fecha va junto al botón.
    cession_deadline = None
    if can_cede:
        cession_clock = buyer_attention_service.alert_clock(alert, include_stalled=True)
        cession_deadline = cession_clock.due_label if cession_clock is not None else None

    return templates.TemplateResponse(
        request=request,
        name="alerts/detail.html",
        context={
            **search_ctx,
            "request": request,
            "alert": alert,
            "follow_ups": follow_ups,
            "current_user": current_user,
            "alert_locked": alert_locked,
            "is_admin": admin_view,
            # Bloque "Agente asignado" (quién, antes, motivo, historial): solo admin
            "show_assignment": admin_view,
            # Fecha de la caja de estado del agente (el admin ve creación y
            # asignación por separado)
            "display_date": alert_view.display_date(alert),
            "assignment_start": alert_view.assignment_start(alert),
            # Cerrar exige un seguimiento real desde la asignación (la nota de
            # reasignación y los del agente anterior no cuentan), para ambos roles
            "can_complete": alert_view.has_follow_up_since_assignment(all_follow_ups, alert),
            "can_reassign": can_reassign,
            "show_cede": show_cede,
            "can_cede": can_cede,
            "cession_groups": cession_groups,
            "cession_deadline": cession_deadline,
            "cession_expired_message": assignment.CESSION_EXPIRED_MESSAGE,
            **reserve_ctx,
            "attention": attention,
            "upcoming_clocks": upcoming_clocks,
            "RULE_CALLBACK": buyer_attention_service.RULE_CALLBACK,
            "buyer_name_max_length": NAME_MAX_LENGTH,
            "assignable_groups": (
                assignment.assignable_agents(db, get_active_company(request).id) if can_reassign else []
            ),
            "FollowUpActionType": FollowUpActionType,
            "follow_up_labels": FollowUpActionType.labels(),
            "AlertStatus": AlertStatus,
            "stage_badge_color": FollowUpActionType.stage_badge_color,
            "follow_up_users": follow_up_users,
            "alert_type_labels": {
                AlertType.LEAD_INTERES: "Lead Interesado",
                AlertType.VISITA_SOLICITADA: "Visita Solicitada",
                AlertType.CAMBIO_PRECIO: "Cambio de Precio",
                AlertType.OTRO: "Otro",
            },
        }
    )


@router.post("/alerts/create")
async def create_alert(
    request: Request,
    property_id: Optional[int] = Form(None),
    buyer_id: int = Form(None),
    buyer_name: str = Form(None),
    buyer_phone_country_code: str = Form(None),
    buyer_phone_country_code_other: str = Form(None),
    buyer_phone_number: str = Form(None),
    buyer_phone: str = Form(None),
    buyer_email: str = Form(None),
    source: str = Form(None),
    alert_type: str = Form(AlertType.LEAD_INTERES),
    message: str = Form(None),
    priority: str = Form(AlertPriority.NORMAL),
    business_type: str = Form(None),
    confirm_duplicate: str = Form(None),
    confirm_new_buyer: str = Form(None),
    agent_id: str = Form(None),
    assignment_reason: str = Form(None),
    company_id: str = Form(None),
    return_to: str = Form(None),
    db: Session = Depends(get_db)
):
    """Crear nueva alerta con comprador existente o nuevo (admin y agentes).

    PLAN_FICHA_COMPRADOR_CONSULTA.md: `return_to="buyer"` (botón «Crear
    búsqueda» de la ficha del comprador, siempre con `buyer_id` y sin
    propiedad) lleva al detalle de la alerta recién creada en vez de al
    listado; el aviso de búsqueda duplicada y el error de agente vuelven a la
    ficha.

    Empresa de la alerta (PLAN_VISTA_UNIFICADA_AGENTES.md §2.1): con
    propiedad, la de la propiedad (de cualquiera de las empresas del usuario;
    un comprador existente tiene que ser de esa misma empresa); sin propiedad,
    la del comprador existente o, con comprador nuevo, la activa (en la vista
    unificada con varias empresas, la elegida en `company_id`, validada contra
    las del usuario). El comprador nuevo va a la empresa de la alerta.

    Agente asignado (PLAN_ASIGNACION_ALERTAS.md §2.1): por defecto el captador
    de la propiedad. Solo el admin puede elegir otro (`agent_id`, de cualquier
    empresa; si no pertenece a la de la propiedad se le da acceso) con un
    motivo opcional; también puede crearla sobre una propiedad sin captador si
    elige agente. Un agente que manda otro `agent_id` recibe un error. El
    agente solo puede crear alertas sobre sus propiedades asignadas y solo
    puede usar compradores a los que tiene acceso.

    Validación de duplicados:
    - Comprador existente: si ya hay una alerta abierta para ese comprador y
      esa propiedad, no se crea salvo que llegue ``confirm_duplicate``. Al
      confirmar, se deja constancia en el mensaje.
    - Comprador nuevo: si ya hay un comprador con el mismo teléfono o correo,
      no se crea salvo que llegue ``confirm_new_buyer``.
    El formulario avisa antes de enviar; esto es la red de seguridad.

    Sin propiedad (PLAN_ALERTA_SIN_REFERENCIA.md): alerta "sin referencia"
    (búsqueda general, `origin='search'`) en la empresa activa. El admin
    elige el agente (obligatorio: no hay captador del que deducirlo) y el
    agente queda asignado a sí mismo. No se comprueba propiedad ni
    disponibilidad. Duplicado: otra búsqueda abierta del mismo comprador y
    operación, con la misma confirmación ``confirm_duplicate``.
    """

    current_user = request.state.user

    company_ids = get_company_ids(request)
    is_search = property_id is None
    # Desde la ficha del comprador (PLAN_FICHA_COMPRADOR_CONSULTA.md)
    from_buyer = return_to == "buyer" and bool(buyer_id)
    buyer_url = f"/buyers/{buyer_id}" if buyer_id else "/alerts"

    # Operación obligatoria: solo Venta o Alquiler (no se guarda nada si falta).
    # El formulario rápido de la ficha del comprador vuelve a esa ficha.
    business_type = (business_type or "").strip()
    if not BusinessType.is_valid(business_type):
        back_url = f"/buyers/{buyer_id}" if buyer_id else "/alerts"
        response = RedirectResponse(url=back_url, status_code=302)
        set_flash(response, "error", "Selecciona la operación de la alerta: Venta o Alquiler")
        return response

    # Empresa de la alerta. Con propiedad, la de la propiedad (de las empresas
    # del usuario); sin ella, la del comprador existente o la elegida.
    property_item = None
    if not is_search:
        property_item = get_property_in_company(db, property_id, company_ids)
        if not property_item:
            response = RedirectResponse(url="/alerts", status_code=302)
            set_flash(response, "error", "Propiedad no encontrada")
            return response
        alert_company_id = property_item.company_id
    elif buyer_id:
        alert_company_id = None  # la del comprador, al resolverlo
    else:
        alert_company_id = _creation_company_id(request, company_id)
        if alert_company_id is None:
            response = RedirectResponse(url="/alerts", status_code=302)
            set_flash(response, "error", CREATION_COMPANY_MESSAGE)
            return response

    # Resolver comprador: existente o nuevo
    buyer = None

    if buyer_id:
        buyer = get_buyer_in_company(db, buyer_id, company_ids)
        if not buyer or not can_access_buyer(buyer, current_user, db):
            response = RedirectResponse(url="/alerts", status_code=302)
            set_flash(response, "error", "Comprador no encontrado")
            return response
        if alert_company_id is None:
            alert_company_id = buyer.company_id
        elif buyer.company_id != alert_company_id:
            # Solo en la vista unificada (para el admin todo es de la activa)
            buyer_company = buyer.company.name if buyer.company else ""
            property_company = property_item.company.name if property_item.company else ""
            response = RedirectResponse(url=f"/buyers/{buyer_id}", status_code=302)
            set_flash(
                response,
                "error",
                f"{buyer.name} es de {buyer_company} y la propiedad de {property_company}. "
                "Para proponérsela, asóciala desde la Propuesta de su alerta."
            )
            return response
    else:
        buyer_name = (buyer_name or "").strip()
        if not buyer_name:
            response = RedirectResponse(url="/alerts", status_code=302)
            set_flash(response, "error", "El nombre del comprador es obligatorio")
            return response

        # Teléfono canónico con indicativo (PLAN_TELEFONO_COMPRADOR.md); `buyer_phone`
        # es el campo antiguo de texto libre, aceptado si llega solo
        try:
            new_phone = phone_from_form(
                buyer_phone_country_code, buyer_phone_number, buyer_phone,
                other_code=buyer_phone_country_code_other,
            )
        except PhoneValidationError as error:
            response = RedirectResponse(url="/alerts", status_code=302)
            set_flash(response, "error", str(error))
            return response

        if not confirm_new_buyer:
            # Mismo criterio que /alerts/check-buyer: al agente solo se le
            # avisa de coincidencias con compradores a los que tiene acceso
            matches = [
                b for b in find_matching_buyers(db, alert_company_id, phone=new_phone, email=buyer_email)
                if can_access_buyer(b, current_user, db)
            ]
            if matches:
                existing = matches[0]
                contact = phone_display(existing.phone) or existing.email or ""
                response = RedirectResponse(url="/alerts", status_code=302)
                set_flash(
                    response,
                    "warning",
                    f"Ya existe un comprador con ese teléfono o correo: {existing.name} ({contact}). "
                    "Selecciónalo como comprador existente o confirma que es otra persona."
                )
                return response

        buyer = Buyer(
            name=buyer_name,
            phone=new_phone,
            email=(buyer_email or "").strip() or None,
            created_by=current_user.id,
            company_id=alert_company_id
        )
        db.add(buyer)
        db.flush()  # obtener buyer.id antes del commit

    admin_view = is_admin(current_user)

    if is_search:
        # Alerta sin referencia: agente elegido por el admin o el propio agente
        try:
            assignee = assignment.resolve_search_assignee(
                is_admin_user=admin_view,
                requested_agent_id=agent_id,
                own_agent=None if admin_view else get_agent_from_user(current_user, db),
                lookup_any_agent=assignment.lookup_any_agent(db),
            )
        except AlertAssignmentError as error:
            db.rollback()
            response = RedirectResponse(url=buyer_url if from_buyer else "/alerts", status_code=302)
            set_flash(response, "error", str(error))
            return response

        # Duplicado: otra búsqueda abierta del mismo comprador y operación
        if buyer_id:
            open_searches = find_open_search_alerts(db, alert_company_id, buyer.id, business_type)
            if open_searches:
                existing = open_searches[0]
                if not confirm_duplicate:
                    db.rollback()
                    fecha = existing.created_at.strftime("%d/%m/%Y") if existing.created_at else ""
                    response = RedirectResponse(url=f"{buyer_url}?tab=alerts" if from_buyer else "/alerts",
                                                status_code=302)
                    set_flash(
                        response,
                        "warning",
                        f"{buyer.name} ya tiene una búsqueda de {business_type} abierta (#{existing.id}, {fecha}). "
                        "No se ha creado otra. Si quieres repetirla, confírmalo en el formulario."
                    )
                    return response
                message = append_note(message, search_duplicate_note(existing))
    else:
        # La propiedad ya está comprobada arriba (empresas del usuario). Una
        # "No disponible" también admite alertas: sigue en el inventario.

        # El agente solo puede crear alertas sobre sus propiedades asignadas. El
        # buscador y la ficha del comprador ya no le ofrecen otras; esto es la red
        # de seguridad por si llega un property_id a mano.
        if not admin_view:
            own_agent = get_agent_from_user(current_user, db)
            if not own_agent or property_item.agent_id != own_agent.id:
                db.rollback()
                back_url = f"/buyers/{buyer_id}" if buyer_id else "/alerts"
                response = RedirectResponse(url=back_url, status_code=302)
                set_flash(response, "error", "Solo puedes crear alertas sobre las propiedades que tienes asignadas")
                return response

        try:
            assignee = assignment.resolve_assignee(
                is_admin_user=admin_view,
                requested_agent_id=agent_id,
                owner_agent_id=property_item.agent_id,
                lookup_any_agent=assignment.lookup_any_agent(db),
            )
        except AlertAssignmentError as error:
            db.rollback()
            back_url = f"/buyers/{buyer_id}" if buyer_id else "/alerts"
            response = RedirectResponse(url=back_url, status_code=302)
            set_flash(response, "error", str(error))
            return response

        # Duplicados: solo aplica a compradores existentes (uno nuevo no tiene alertas)
        if buyer_id:
            open_duplicates = find_duplicate_alerts(db, alert_company_id, buyer.id, property_id)["open"]
            if open_duplicates:
                existing = open_duplicates[0]
                if not confirm_duplicate:
                    db.rollback()
                    fecha = existing.created_at.strftime("%d/%m/%Y") if existing.created_at else ""
                    response = RedirectResponse(url="/alerts", status_code=302)
                    set_flash(
                        response,
                        "warning",
                        f"Ya existe una alerta abierta (#{existing.id}, {fecha}) para {buyer.name} "
                        "en esta propiedad. No se ha creado otra. Si quieres repetirla, "
                        "confírmalo en el formulario."
                    )
                    return response
                message = append_note(message, duplicate_note(existing))

    try:
        now = datetime.utcnow()
        alert = PropertyAlert(
            property=property_item,
            company_id=alert_company_id,
            origin=AlertOrigin.SEARCH if is_search else AlertOrigin.PROPERTY,
            buyer_id=buyer.id,
            lead_name=buyer.name,
            lead_phone=buyer.phone,
            lead_email=buyer.email,
            source=source,
            alert_type=alert_type,
            message=message,
            priority=priority,
            business_type=business_type or None,
            status=AlertStatus.PENDING,
            created_at=now,
            created_by=current_user.id
        )

        db.add(alert)
        assignment.assign(
            db,
            alert,
            assignee,
            current_user,
            assignment_reason if admin_view else None,
            is_new=True,
            now=now,
        )
        db.commit()

        # Desde la ficha del comprador, a la alerta nueva (ahí se trabaja)
        response = RedirectResponse(url=f"/alerts/{alert.id}" if from_buyer else "/alerts", status_code=302)
        # Un agente solo crea alertas sobre sus propiedades (o búsquedas a su
        # nombre), así que la alerta siempre queda a su nombre y no hace falta
        # avisarle de la asignación.
        what = "Búsqueda general creada" if is_search else "Alerta creada"
        if admin_view:
            set_flash(response, "success", f"{what} para {buyer.name} y asignada a {assignee.name}")
        elif is_search:
            set_flash(response, "success", f"{what} para {buyer.name}. Ábrela para tomar su perfil de búsqueda")
        else:
            set_flash(response, "success", f"Alerta de comprador creada para {buyer.name}")
        return response

    except Exception:
        db.rollback()
        logger.exception("Error creando alerta: property_id=%s", property_id)
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Ocurrió un error al crear la alerta")
        return response


def _profile_step_url(alert_id: int) -> str:
    """Paso Perfil del detalle (allí se completa el perfil que falta)."""
    return f"/alerts/{alert_id}?step=profile#propuesta"


def _search_denied_response(alert_id: int, reason: str) -> RedirectResponse:
    """Redirección y flash cuando no se puede trabajar la búsqueda."""
    if reason == ALERT_LOCKED_MESSAGE:
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "warning", reason)
    elif reason == "No tienes permisos para esta alerta":
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", reason)
    elif reason == PROFILE_REQUIRED_MESSAGE:
        # Asociar sin perfil: al paso Perfil, donde se completa
        response = RedirectResponse(url=_profile_step_url(alert_id), status_code=302)
        set_flash(response, "error", reason)
    else:
        response = RedirectResponse(url=f"/alerts/{alert_id}", status_code=302)
        set_flash(response, "error", reason)
    return response


@router.post("/alerts/{alert_id}/search-profile")
async def save_alert_search_profile(
    alert_id: int,
    request: Request,
    property_type: str = Form(None),
    min_price: str = Form(None),
    max_price: str = Form(None),
    min_bedrooms: str = Form(None),
    max_bedrooms: str = Form(None),
    min_bathrooms: str = Form(None),
    elevator: str = Form(None),
    garage: str = Form(None),
    terrace: str = Form(None),
    garage_optional: str = Form(None),
    installment_sale: str = Form(None),
    notes: str = Form(None),
    db: Session = Depends(get_db)
):
    """Guarda el perfil de búsqueda del comprador desde su alerta (paso Perfil).

    PLAN_ALERTA_SIN_REFERENCIA.md (decisión cerrada 4): upsert del perfil del
    comprador (uno por comprador; m² solo para tipos sin
    dormitorios: terrenos, locales, garajes…, PLAN_PERFIL_TERRENOS_LOCALES.md D3) con la operación y el agente de la
    alerta. Vale para cualquier alerta, con o sin referencia.

    PLAN_PERFIL_OBLIGATORIO.md: el perfil debe traer los mínimos
    (`buyer_matching.missing_profile_fields`; desde PLAN_PERFIL_ZONAS.md tipo,
    precio máximo, dormitorios mín. o máx. (PLAN_PERFIL_DORMITORIOS_TERRAZA.md),
    población y zona si la población tiene zonas; mín. de dormitorios no mayor
    que el máx., `bedrooms_range_error`; para tipos sin dormitorios
    (terrenos, locales, garajes…) sin ese dato y con precio mín. o máx., y m² opcionales con
    `m2_range_error`, PLAN_PERFIL_TERRENOS_LOCALES.md); si no, no se guarda nada. Si el perfil del
    comprador aún NO estaba completo, guardarlo registra un seguimiento
    CONTACTADO (perfil = contactado, avanza la etapa); si ya lo estaba, es una
    edición y registra PERFIL_GUARDADO (no mueve la etapa). En ambos casos el
    resumen va como nota y cuenta como gestión (desbloquea la cola y permite
    cerrar). Vuelve al paso "Propuesta". Solo el agente asignado o el admin,
    nunca con la alerta bloqueada.

    PLAN_PERFIL_UBICACION.md: guarda también país y provincia, y la operación
    elegida en el perfil; si cambia, cambia la de la alerta (abierta) y queda
    en la nota del mismo seguimiento ("Operación: Venta → Alquiler").

    PLAN_PERFIL_SOLO_VENTA.md: los mínimos se exigen si el perfil es
    obligatorio con la operación pedida (`buyer_matching.profile_required`:
    Venta) o si se envía algún dato. En Alquiler sin ningún dato: si solo
    cambia la operación, se registra PERFIL_GUARDADO con la línea de la
    operación (el perfil no se toca); si tampoco, no se guarda nada (aviso).

    Alquiler sin perfil de comprador (`buyer_matching.profile_applies`): en
    una alerta de Alquiler no se guarda nada (aviso); si el perfil de una de
    Venta la pasa a Alquiler, solo cambia la operación (los campos del perfil
    que lleguen se ignoran y el perfil guardado se conserva).
    """
    current_user = request.state.user
    alert = get_alert_in_company(db, alert_id, get_company_ids(request))
    if not alert:
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Alerta no encontrada")
        return response

    denied = _search_link_denied(alert, current_user, db)
    if denied:
        return _search_denied_response(alert_id, denied)

    buyer = alert.buyer
    if buyer is None:
        response = RedirectResponse(url=f"/alerts/{alert_id}", status_code=302)
        set_flash(response, "error", "La alerta no tiene comprador asociado")
        return response

    # Alquiler: sin perfil de comprador (buyer_matching.profile_applies); el
    # formulario no se pinta y aquí tampoco se guarda nada
    if not buyer_matching.profile_applies(alert.business_type):
        response = RedirectResponse(url=f"/alerts/{alert_id}?step=proposal#propuesta", status_code=302)
        set_flash(response, "info", "En alquiler no se registra el perfil del comprador")
        return response

    form_data = await request.form()
    values = _profile_values(
        form_data, property_type=property_type, min_price=min_price, max_price=max_price,
        min_bedrooms=min_bedrooms, max_bedrooms=max_bedrooms, min_bathrooms=min_bathrooms, elevator=elevator,
        garage=garage, terrace=terrace, garage_optional=garage_optional, installment_sale=installment_sale,
        notes=notes,
    )

    # Operación elegida en el perfil (si cambia, cambia la de la alerta). Se lee
    # antes que los mínimos: la obligatoriedad va con la operación pedida
    # (PLAN_PERFIL_SOLO_VENTA.md: Alquiler → Venta exige el perfil en esta misma petición)
    new_operation, operation_error = _operation_change(alert, values)
    if operation_error:
        response = RedirectResponse(url=_profile_step_url(alert_id), status_code=302)
        set_flash(response, "error", operation_error)
        return response

    # Mínimos del perfil (validación en servidor aunque el formulario ya los pida):
    # siempre si el perfil es obligatorio (Venta); en Alquiler, solo si se ha
    # enviado algún dato (un perfil opcional, si se registra, va completo)
    # Si pasa a Alquiler, solo cambia la operación: el perfil no se guarda
    profile_sent = (_profile_values_present(values)
                    and buyer_matching.profile_applies(new_operation or alert.business_type))
    if profile_sent or buyer_matching.profile_required(alert, new_operation):
        missing = _missing_in_profile_form(db, alert, values)
        if missing:
            response = RedirectResponse(url=_profile_step_url(alert_id), status_code=302)
            set_flash(response, "error",
                      f"Faltan datos del perfil: {buyer_matching.missing_profile_text(missing)}")
            return response
        # Dormitorios y m² (PLAN_PERFIL_TERRENOS_LOCALES.md, D3) con mín. > máx.
        range_error = _profile_range_error(values)
        if range_error:
            response = RedirectResponse(url=_profile_step_url(alert_id), status_code=302)
            set_flash(response, "error", range_error)
            return response
    elif not new_operation:
        # Perfil opcional sin ningún dato ni cambio de operación: del perfil no se
        # guarda nada, pero la situación económica (datos de la persona,
        # PLAN_SEIS_CAMBIOS_DICIEMBRE.md §B) sí, sin seguimiento
        response = RedirectResponse(url=f"/alerts/{alert_id}?step=proposal#propuesta", status_code=302)
        try:
            finance_changed = buyer_finance_service.store_from_form(db, buyer, form_data)
            if finance_changed:
                db.commit()
        except Exception:
            db.rollback()
            logger.exception("Error guardando la situación económica: alert_id=%s", alert_id)
            set_flash(response, "error", "Ocurrió un error al guardar la situación económica")
            return response
        if finance_changed:
            set_flash(response, "success", f"Situación económica de {buyer.name} guardada; el perfil sigue vacío")
            return response
        set_flash(response, "info",
                  f"No se ha guardado nada: el perfil de {buyer.name} está vacío y es opcional"
                  + (f" en {alert.business_type.lower()}" if alert.business_type else ""))
        return response

    # Primera vez que el perfil queda completo = Contactado (decisión 5)
    first_profile = not buyer_matching.profile_is_complete(buyer.search_criteria)

    try:
        now = datetime.utcnow()
        operation_line = _apply_operation_change(alert, new_operation)
        if profile_sent:
            criteria = _store_alert_profile(db, alert, values, now)
            action_type = FollowUpActionType.CONTACTADO if first_profile else FollowUpActionType.PERFIL_GUARDADO
            note = _join_note(operation_line, buyer_matching.profile_note(criteria))
        else:
            # Solo cambia la operación (p. ej. Venta → Alquiler sin perfil): el
            # perfil no se toca, salvo su operación si ya existía
            criteria = _sync_profile_operation(alert, now)
            action_type = FollowUpActionType.PERFIL_GUARDADO
            note = operation_line
        # Situación económica del mismo formulario (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §B):
        # no entra en el cruce ni en la nota del seguimiento
        buyer_finance_service.store_from_form(db, buyer, form_data, now)

        db.add(AlertFollowUp(
            alert_id=alert.id,
            action_type=action_type,
            notes=note,
            created_at=now,
            created_by=current_user.id,
        ))
        if alert.status == AlertStatus.PENDING:
            alert.status = AlertStatus.IN_PROGRESS

        db.commit()
        # Gestión registrada: los avisos de comprador que ya no apliquen se marcan leídos
        notification_service.safe_resolve_buyer_notifications(db, alert.id)
    except Exception:
        db.rollback()
        logger.exception("Error guardando el perfil desde la alerta: alert_id=%s", alert_id)
        response = RedirectResponse(url=f"/alerts/{alert_id}?step=profile", status_code=302)
        set_flash(response, "error", "Ocurrió un error al guardar el perfil")
        return response

    response = RedirectResponse(url=f"/alerts/{alert_id}?step=proposal", status_code=302)
    if not profile_sent:
        set_flash(response, "success",
                  f"La alerta pasa a {new_operation}; el perfil de {buyer.name} queda como estaba")
        return response
    # Sugerencias de las dos empresas, como en la Propuesta (PLAN_SUGERENCIAS_MULTIEMPRESA.md)
    total = sum(row["count"] for row in buyer_matching.matching_summary_by_company(db, criteria))
    set_flash(
        response,
        "success",
        f"Perfil de {buyer.name} guardado"
        + (" y registrado como «Contactado»" if first_profile else "")
        + f": {total} "
        + ("propiedad sugerida" if total == 1 else "propiedades sugeridas")
        + (f". La alerta pasa a {new_operation}" if new_operation else ""),
    )
    return response


@router.post("/alerts/{alert_id}/link-property")
async def link_property_to_alert(
    alert_id: int,
    request: Request,
    property_id: Optional[int] = Form(None),
    confirm_duplicate: str = Form(None),
    db: Session = Depends(get_db)
):
    """Asocia (o cambia) la propiedad de una alerta.

    PLAN_PERFIL_OBLIGATORIO.md: cualquier alerta, con o sin referencia (el
    origen ya no cuenta), y solo si el comprador tiene el perfil completo
    ("Registra primero el perfil del comprador" → paso Perfil).
    PLAN_PERFIL_SOLO_VENTA.md: el perfil se exige solo si la alerta lo
    requiere (`buyer_matching.profile_required`: Venta); en Alquiler se
    asocia sin perfil.

    PLAN_ALERTA_SIN_REFERENCIA.md: una sola alerta (decisión 1); el agente
    que atiende la conserva aunque la propiedad sea de otro agente (decisión
    2: no se toca `agent_id`). La propiedad debe existir, no estar archivada
    y estar disponible. Si el comprador ya tiene otra alerta abierta sobre esa
    propiedad (en la empresa de la alerta), se pide confirmación
    (``confirm_duplicate``) y se deja nota. Registra un seguimiento
    PROPIEDAD_ASOCIADA ("Propiedad asociada: X" o "Cambio de propiedad: de A
    a B"), que cuenta como gestión pero no avanza la etapa.

    PLAN_SUGERENCIAS_MULTIEMPRESA.md: la propiedad puede ser de la OTRA
    empresa (se busca sin `get_property_in_company`, ver
    `_linkable_property`). `alert.company_id` NO cambia: la alerta sigue en la
    empresa donde se captó al comprador. Las notas y avisos nombran la empresa
    de la propiedad cuando no es la de la alerta ("Piso en Martos (MOES
    PREMIUM)").
    """
    current_user = request.state.user
    detail_url = f"/alerts/{alert_id}"

    alert = get_alert_in_company(db, alert_id, get_company_ids(request))
    if not alert:
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Alerta no encontrada")
        return response

    denied = _search_link_denied(alert, current_user, db, require_profile=True)
    if denied:
        return _search_denied_response(alert_id, denied)

    # Cualquier empresa (PLAN_SUGERENCIAS_MULTIEMPRESA.md); la alerta ya está
    # comprobada en las empresas del usuario y su company_id no se toca
    property_item = _linkable_property(db, property_id) if property_id else None
    if property_item is None:
        response = RedirectResponse(url=f"{detail_url}?step=proposal", status_code=302)
        set_flash(response, "error", "Propiedad no encontrada")
        return response

    label = property_label(property_item, alert.company_id)

    if property_item.status == PropertyStatus.ARCHIVED:
        response = RedirectResponse(url=f"{detail_url}?step=proposal", status_code=302)
        set_flash(response, "error", f"{label} no está disponible")
        return response

    if alert.property_id == property_item.id:
        response = RedirectResponse(url=detail_url, status_code=302)
        set_flash(response, "info", f"{label} ya está asociada a esta alerta")
        return response

    # Otra alerta abierta del mismo comprador sobre esa propiedad (de cualquier
    # agente). Duplicados por la empresa de la alerta, como siempre.
    duplicate = None
    if alert.buyer_id:
        others = [
            a for a in find_duplicate_alerts(db, alert.company_id, alert.buyer_id, property_item.id)["open"]
            if a.id != alert.id
        ]
        if others:
            duplicate = others[0]
            if not confirm_duplicate:
                fecha = duplicate.created_at.strftime("%d/%m/%Y") if duplicate.created_at else ""
                response = RedirectResponse(
                    url=f"{detail_url}?step=proposal&confirm_property={property_item.id}#propuesta",
                    status_code=302,
                )
                set_flash(
                    response,
                    "warning",
                    f"{alert.lead_name} ya tiene una alerta abierta sobre {label} "
                    f"(#{duplicate.id}, {fecha}). No se ha asociado: confírmalo si quieres asociarla igualmente."
                )
                return response

    previous = alert.property
    try:
        now = datetime.utcnow()
        if duplicate is not None:
            alert.message = append_note(alert.message, linked_duplicate_note(duplicate))

        # Solo la propiedad: alert.company_id se queda como estaba
        alert.property = property_item
        alert.property_linked_at = now

        if previous is not None:
            note = f"Cambio de propiedad: de {property_label(previous, alert.company_id)} a {label}"
        else:
            note = f"Propiedad asociada: {label}"
        db.add(AlertFollowUp(
            alert_id=alert.id,
            action_type=FollowUpActionType.PROPIEDAD_ASOCIADA,
            notes=note,
            created_at=now,
            created_by=current_user.id,
        ))
        if alert.status == AlertStatus.PENDING:
            alert.status = AlertStatus.IN_PROGRESS

        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Error asociando propiedad: alert_id=%s property_id=%s", alert_id, property_id)
        response = RedirectResponse(url=f"{detail_url}?step=proposal", status_code=302)
        set_flash(response, "error", "Ocurrió un error al asociar la propiedad")
        return response

    # Asociar la propiedad es una gestión real: el aviso "sin gestión" ya no aplica
    notification_service.safe_resolve_buyer_notifications(db, alert.id)

    response = RedirectResponse(url=detail_url, status_code=302)
    if previous is not None:
        set_flash(response, "success", f"Propiedad cambiada: {alert.lead_name} ahora tiene asociada {label}")
    else:
        set_flash(response, "success", f"{label} asociada a la búsqueda de {alert.lead_name}")
    return response


# ---------------------------------------------------------------------------
# Varias propiedades de interés por alerta (PLAN_ALERTA_VARIAS_PROPIEDADES.md)
# ---------------------------------------------------------------------------

def _proposal_url(alert_id: int) -> str:
    return f"/alerts/{alert_id}?step=proposal#propuesta"


def _unique_ids(values) -> list:
    """Ids enteros sin repetir, en el orden recibido (lo que no es un número se ignora)."""
    seen, ids = set(), []
    for value in values or []:
        pid = assignment._to_int(value)
        if pid is not None and pid not in seen:
            seen.add(pid)
            ids.append(pid)
    return ids


def interest_note(labels: list) -> str:
    """Nota del seguimiento al añadir: «Propiedad de interés: A» / «Propiedades de interés: A, B»."""
    head = "Propiedad de interés" if len(labels) == 1 else "Propiedades de interés"
    return f"{head}: {', '.join(labels)}"


@router.post("/alerts/{alert_id}/interest-properties")
async def add_interest_properties(
    alert_id: int,
    request: Request,
    property_ids: List[str] = Form(default=[]),
    confirm_duplicate: str = Form(None),
    db: Session = Depends(get_db)
):
    """Añade a la lista de la alerta las propiedades que le interesan al comprador.

    Mismas reglas que /link-property: alerta abierta del agente (o admin), el
    perfil completo si la alerta lo exige, propiedades de CUALQUIER empresa y
    agente (`_linkable_property`), no archivadas y disponibles. Si alguna no
    vale, no se añade ninguna. Las que ya están en la lista se ignoran.

    Si la alerta aún no tiene propiedad, la primera pasa a ser la de la alerta
    (`property_id` y `property_linked_at`); el resto van a `alert_properties`.
    `alert.company_id` y `alert.agent_id` no cambian, y al captador no se le
    avisa. Registra un único seguimiento PROPIEDAD_ASOCIADA («Propiedades de
    interés: A, B (MOES PREMIUM)»): cuenta como gestión pero no avanza la etapa.

    Si el comprador ya tiene otra alerta abierta con alguna de ellas (como
    principal o en su lista), no se añade nada y se pide confirmación para el
    lote entero (`confirm_property` con los ids separados por comas); con
    ``confirm_duplicate`` se añaden y se anota en el mensaje de la alerta.
    """
    current_user = request.state.user
    proposal_url = _proposal_url(alert_id)

    alert = get_alert_in_company(db, alert_id, get_company_ids(request))
    if not alert:
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Alerta no encontrada")
        return response

    denied = _search_link_denied(alert, current_user, db, require_profile=True)
    if denied:
        return _search_denied_response(alert_id, denied)

    ids = _unique_ids(property_ids)
    if not ids:
        response = RedirectResponse(url=proposal_url, status_code=302)
        set_flash(response, "error", "Marca al menos una propiedad")
        return response

    properties = []
    for pid in ids:
        prop = _linkable_property(db, pid)
        if prop is None:
            response = RedirectResponse(url=proposal_url, status_code=302)
            set_flash(response, "error", "Propiedad no encontrada")
            return response
        if prop.status == PropertyStatus.ARCHIVED:
            response = RedirectResponse(url=proposal_url, status_code=302)
            set_flash(response, "error", f"{property_label(prop, alert.company_id)} no está disponible")
            return response
        properties.append(prop)

    in_list = {p.id for p in alert.interest_properties}
    new = [p for p in properties if p.id not in in_list]
    if not new:
        response = RedirectResponse(url=proposal_url, status_code=302)
        if len(properties) == 1:
            set_flash(response, "info", f"{property_label(properties[0], alert.company_id)} ya está en su lista")
        else:
            set_flash(response, "info", "Esas propiedades ya están en su lista")
        return response
    labels = [property_label(p, alert.company_id) for p in new]

    # Otra alerta abierta del mismo comprador con alguna de ellas (en la
    # empresa de la alerta, como siempre)
    duplicates = {}
    duplicate_labels = []
    if alert.buyer_id:
        for prop, label in zip(new, labels):
            others = [
                a for a in find_duplicate_alerts(db, alert.company_id, alert.buyer_id, prop.id)["open"]
                if a.id != alert.id
            ]
            if others:
                duplicate_labels.append(f"{label} (#{others[0].id})")
                for other in others:
                    duplicates.setdefault(other.id, other)
    if duplicates and not confirm_duplicate:
        wanted = ",".join(str(p.id) for p in new)
        response = RedirectResponse(
            url=f"/alerts/{alert_id}?step=proposal&confirm_property={wanted}#propuesta", status_code=302
        )
        set_flash(
            response,
            "warning",
            f"{alert.lead_name} ya tiene una alerta abierta sobre {', '.join(duplicate_labels)}. "
            "No se ha añadido nada: confírmalo si quieres añadirlas igualmente."
        )
        return response

    try:
        now = datetime.utcnow()
        for other in duplicates.values():
            alert.message = append_note(alert.message, linked_duplicate_note(other))
        for prop in new:
            if alert.property is None:
                alert.property = prop
                alert.property_linked_at = now
            else:
                alert.extra_properties.append(
                    AlertProperty(property=prop, added_at=now, added_by=current_user.id)
                )
        db.add(AlertFollowUp(
            alert_id=alert.id,
            action_type=FollowUpActionType.PROPIEDAD_ASOCIADA,
            notes=interest_note(labels),
            created_at=now,
            created_by=current_user.id,
        ))
        if alert.status == AlertStatus.PENDING:
            alert.status = AlertStatus.IN_PROGRESS
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Error añadiendo propiedades de interés: alert_id=%s ids=%s", alert_id, ids)
        response = RedirectResponse(url=proposal_url, status_code=302)
        set_flash(response, "error", "Ocurrió un error al añadir las propiedades")
        return response

    # Es una gestión real: el aviso "sin gestión" ya no aplica
    notification_service.safe_resolve_buyer_notifications(db, alert.id)

    response = RedirectResponse(url=proposal_url, status_code=302)
    if len(new) == 1:
        set_flash(response, "success", f"{labels[0]} añadida a la lista de {alert.lead_name}")
    else:
        set_flash(response, "success", f"{len(new)} propiedades añadidas a la lista de {alert.lead_name}")
    return response


@router.post("/alerts/{alert_id}/interest-properties/{property_id}/remove")
async def remove_interest_property(
    alert_id: int,
    property_id: int,
    request: Request,
    db: Session = Depends(get_db)
):
    """Quita una propiedad de la lista de la alerta (PLAN_ALERTA_VARIAS_PROPIEDADES.md).

    Mismos permisos que añadir. Si es la propiedad de la alerta, la siguiente
    de la lista (la más antigua) pasa a ocupar su lugar. La única propiedad de
    la lista no se quita: para cambiarla se añade otra y se quita esa.
    Registra el seguimiento PROPIEDAD_ASOCIADA «Quitada de su lista: A».
    """
    current_user = request.state.user
    proposal_url = _proposal_url(alert_id)

    alert = get_alert_in_company(db, alert_id, get_company_ids(request))
    if not alert:
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Alerta no encontrada")
        return response

    denied = _search_link_denied(alert, current_user, db, require_profile=True)
    if denied:
        return _search_denied_response(alert_id, denied)

    interest = alert.interest_properties
    target = next((p for p in interest if p.id == property_id), None)
    if target is None:
        response = RedirectResponse(url=proposal_url, status_code=302)
        set_flash(response, "error", "Esa propiedad no está en su lista")
        return response
    label = property_label(target, alert.company_id)
    if len(interest) <= 1:
        response = RedirectResponse(url=proposal_url, status_code=302)
        set_flash(response, "warning", f"{label} es la única de su lista: añade otra antes de quitarla")
        return response

    try:
        now = datetime.utcnow()
        if alert.property_id == target.id:
            successor = next(link for link in alert.extra_properties if link.property_id != target.id)
            alert.property = successor.property
            alert.property_linked_at = now
            alert.extra_properties.remove(successor)
        for link in [link for link in alert.extra_properties if link.property_id == target.id]:
            alert.extra_properties.remove(link)
        db.add(AlertFollowUp(
            alert_id=alert.id,
            action_type=FollowUpActionType.PROPIEDAD_ASOCIADA,
            notes=f"Quitada de su lista: {label}",
            created_at=now,
            created_by=current_user.id,
        ))
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Error quitando propiedad de interés: alert_id=%s property_id=%s", alert_id, property_id)
        response = RedirectResponse(url=proposal_url, status_code=302)
        set_flash(response, "error", "Ocurrió un error al quitar la propiedad")
        return response

    response = RedirectResponse(url=proposal_url, status_code=302)
    set_flash(response, "success", f"{label} quitada de su lista")
    return response


# ---------------------------------------------------------------------------
# Enviar una propiedad al comprador por WhatsApp (PLAN_ENVIO_PROPIEDAD_COMPRADOR.md)
# ---------------------------------------------------------------------------

SEND_NO_LINK_MESSAGE = "no tiene enlace en la web: añádelo al editar la propiedad"
SEND_NO_PHONE_MESSAGE = "El comprador no tiene un teléfono válido para WhatsApp"
SEND_NO_ALERT_MESSAGE = ("No tienes ninguna alerta con este comprador: el envío se registra en una alerta suya")


def sent_dates(follow_ups) -> dict:
    """{property_id: fecha del último envío} de los «Propiedad enviada» de la lista.

    Pinta "Enviada el dd/mm" en la tarjeta de cada propiedad sugerida.
    """
    dates = {}
    for f in follow_ups:
        if f.action_type != FollowUpActionType.PROPIEDAD_ENVIADA or not f.property_id or f.created_at is None:
            continue
        if f.property_id not in dates or f.created_at > dates[f.property_id]:
            dates[f.property_id] = f.created_at
    return dates


def _sender_name(current_user, db: Session) -> str:
    """Nombre con el que se presenta quien envía: el de su ficha de agente o el del usuario."""
    agent = get_agent_from_user(current_user, db)
    if agent is not None and (agent.name or "").strip():
        return agent.name.strip()
    return (getattr(current_user, "full_name", None) or "").strip()


def _send_error(url: str, message: str) -> RedirectResponse:
    response = RedirectResponse(url=url, status_code=302)
    set_flash(response, "error", message)
    return response


def _send_property(db: Session, alert: PropertyAlert, property_id: Optional[int], phone, buyer_name,
                   current_user, back_url: str) -> RedirectResponse:
    """Lo común de las dos rutas de envío (el permiso sobre `alert` ya está comprobado).

    Misma regla de qué propiedad se puede proponer que /link-property: de
    cualquier empresa (`_linkable_property`), no archivada y disponible.
    Además debe tener enlace en la web (`property_public_url`) y el teléfono
    del comprador debe servir para WhatsApp. Si todo cuadra registra un
    seguimiento informativo PROPIEDAD_ENVIADA (no es gestión: no toca estado,
    ni avisos, ni la cola) y responde 303 a wa.me con el mensaje prellenado.
    Cualquier error: flash y `back_url`, nunca WhatsApp.
    """
    prop = _linkable_property(db, property_id) if property_id else None
    if prop is None:
        return _send_error(back_url, "Propiedad no encontrada")

    label = property_label(prop, alert.company_id)
    if prop.status == PropertyStatus.ARCHIVED:
        return _send_error(back_url, f"{label} no está disponible")

    link = property_public_url(prop)
    if not link:
        return _send_error(back_url, f"{label} {SEND_NO_LINK_MESSAGE}")

    target = whatsapp_url(phone, share_message(prop, buyer_name, _sender_name(current_user, db)))
    if not target:
        return _send_error(back_url, SEND_NO_PHONE_MESSAGE)

    try:
        db.add(AlertFollowUp(
            alert_id=alert.id,
            action_type=FollowUpActionType.PROPIEDAD_ENVIADA,
            notes=f"Enviada por WhatsApp: {prop.title} — {link}",
            created_at=datetime.utcnow(),
            created_by=current_user.id,
            property_id=prop.id,
        ))
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Error registrando el envío: alert_id=%s property_id=%s", alert.id, property_id)
        return _send_error(back_url, "Ocurrió un error al registrar el envío")

    return RedirectResponse(url=target, status_code=303)


# Página «Compradores compatibles» de una propiedad nueva
# (PLAN_COMPRADORES_COMPATIBLES_PROPIEDAD_NUEVA.md §4.5): el envío desde ella
# vuelve allí si algo falla
_MATCHES_BACK_URL = re.compile(r"/properties/\d+/matches")


def _send_back_url(next_url: Optional[str], default: str) -> str:
    """`next` del formulario de envío si es la página de compatibles; si no, `default`."""
    # isinstance: llamada directa sin el campo (el valor por defecto es el Form)
    if isinstance(next_url, str) and _MATCHES_BACK_URL.fullmatch(next_url):
        return next_url
    return default


@router.post("/alerts/{alert_id}/send-property")
async def send_property_from_alert(
    alert_id: int,
    request: Request,
    property_id: Optional[int] = Form(None),
    next_url: Optional[str] = Form(None, alias="next"),
    db: Session = Depends(get_db)
):
    """Envía una propiedad sugerida al comprador de la alerta por WhatsApp.

    PLAN_ENVIO_PROPIEDAD_COMPRADOR.md §4.3. Mismo permiso que /link-property
    (alerta abierta, admin o su agente, no bloqueada por la cola), sin exigir
    el perfil. Teléfono: `alert.lead_phone`. Ver `_send_property`. Desde la
    página de compatibles de una propiedad nueva llega `next`
    (/properties/{id}/matches): los errores del envío vuelven allí.
    """
    current_user = request.state.user
    alert = get_alert_in_company(db, alert_id, get_company_ids(request))
    if not alert:
        return _send_error("/alerts", "Alerta no encontrada")

    denied = _search_link_denied(alert, current_user, db)
    if denied:
        return _search_denied_response(alert_id, denied)

    buyer_name = alert.lead_name or (alert.buyer.name if alert.buyer is not None else None)
    return _send_property(db, alert, property_id, alert.lead_phone, buyer_name, current_user,
                          back_url=_send_back_url(next_url, f"/alerts/{alert_id}?step=proposal#propuesta"))


def _safe_back_url(next_url: Optional[str], default: str) -> str:
    """Solo rutas internas de alertas ("/alerts..."), para volver al listado o al detalle."""
    if next_url and next_url.startswith("/alerts") and "//" not in next_url and "\\" not in next_url:
        return next_url
    return default


def _reassign(db: Session, alert, agent, current_user, reason):
    """Lo común de la reasignación individual y la múltiple (el admin ya está comprobado).

    Valida (`validate_reassignment`, lanza AlertAssignmentError) y reasigna con
    `assign(..., is_new=False)`: Pendiente y sin leer, historial, nota
    automática y aviso in-app al nuevo agente. Sin commit.
    """
    assignment.validate_reassignment(alert, agent, is_admin_user=True)
    return assignment.assign(db, alert, agent, current_user, reason, is_new=False)


def _after_reassign(db: Session, alert_ids) -> None:
    """Tras confirmar: el reloj arranca de cero con el nuevo agente y los avisos del anterior ya no aplican."""
    notification_service.safe_resolve_buyer_notifications(db, alert_ids)


@router.post("/alerts/reassign-bulk")
async def reassign_alerts_bulk(
    request: Request,
    alert_ids: List[str] = Form(default=[]),
    agent_id: str = Form(None),
    reason: str = Form(None),
    assignment_reason: str = Form(None),
    next_url: str = Form(None, alias="next"),
    db: Session = Depends(get_db)
):
    """Reasigna varias alertas abiertas a un mismo agente (solo admin).

    PLAN_VENTANA_SIN_GESTION.md, fase C: desde el listado de compradores sin
    gestionar. Cada alerta se valida y reasigna igual que en la individual
    (`_reassign`, cada una en su savepoint para que un fallo no arrastre a las
    demás) y todo se confirma con un solo commit. Motivo opcional (`reason`
    o `assignment_reason`, el nombre del campo de `assign_fields`). Flash con
    las reasignadas y, si alguna falla, cuáles y por qué. Vuelve a `next`.
    """
    current_user = request.state.user
    back_url = _safe_back_url(next_url, f"/alerts?attention={UNMANAGED_FILTER}")

    if not is_admin(current_user):
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Solo un administrador puede reasignar alertas")
        return response

    ids = list(dict.fromkeys(i for i in (assignment._to_int(v) for v in alert_ids) if i is not None))
    if not ids:
        response = RedirectResponse(url=back_url, status_code=302)
        set_flash(response, "error", "Selecciona al menos un comprador para reasignar")
        return response

    agent_id_int = assignment._to_int(agent_id)
    agent = assignment.lookup_any_agent(db)(agent_id_int) if agent_id_int is not None else None
    if agent is None:
        response = RedirectResponse(url=back_url, status_code=302)
        set_flash(response, "error", "El agente elegido no existe, está dado de baja o no pertenece a ninguna empresa activa")
        return response

    # Solo las de la empresa activa: las demás cuentan como no encontradas
    found = {
        alert.id: alert
        for alert in scope_alerts(db.query(PropertyAlert), get_active_company(request).id)
        .options(selectinload(PropertyAlert.property), selectinload(PropertyAlert.agent))
        .filter(PropertyAlert.id.in_(ids))
    }
    reason = reason if reason not in (None, "") else assignment_reason

    done, failed = [], []
    for alert_id in ids:
        alert = found.get(alert_id)
        if alert is None:
            failed.append((f"Alerta {alert_id}", "no encontrada"))
            continue
        name = alert.lead_name or "Comprador"
        try:
            with db.begin_nested():
                _reassign(db, alert, agent, current_user, reason)
            done.append(alert.id)
        except AlertAssignmentError as error:
            message = str(error)
            failed.append((name, message[:1].lower() + message[1:]))
        except Exception:
            logger.exception("Error reasignando alerta en lote: alert_id=%s", alert_id)
            failed.append((name, "error inesperado"))

    if done:
        try:
            db.commit()
        except Exception:
            db.rollback()
            logger.exception("Error confirmando la reasignación múltiple: alert_ids=%s", done)
            response = RedirectResponse(url=back_url, status_code=302)
            set_flash(response, "error", "Ocurrió un error al reasignar los compradores")
            return response
        _after_reassign(db, done)
    else:
        db.rollback()

    messages = []
    if done:
        text = (f"{len(done)} {'comprador reasignado' if len(done) == 1 else 'compradores reasignados'} "
                f"a {agent.name}")
        messages.append(("success", text))
    if failed:
        messages.append(("error", "No se pudieron reasignar: " + ", ".join(f"{n} ({why})" for n, why in failed)))
    response = RedirectResponse(url=back_url, status_code=302)
    set_flashes(response, messages)
    return response


@router.post("/alerts/{alert_id}/reassign")
async def reassign_alert(
    alert_id: int,
    request: Request,
    agent_id: str = Form(None),
    assignment_reason: str = Form(None),
    next_url: str = Form(None, alias="next"),
    db: Session = Depends(get_db)
):
    """Reasigna una alerta abierta a otro agente (solo admin).

    PLAN_ASIGNACION_ALERTAS.md §2.2: cualquier agente de cualquier empresa
    (sus empresas no cambian, PLAN_LISTAS_AGENTES_POR_EMPRESA.md), motivo opcional. La
    alerta vuelve a pendiente y sin leer, conserva sus seguimientos, queda en
    el historial con una nota automática y el nuevo agente recibe un aviso
    in-app. Vuelve a `next` (listado o detalle).
    """
    current_user = request.state.user
    detail_url = f"/alerts/{alert_id}"

    if not is_admin(current_user):
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Solo un administrador puede reasignar alertas")
        return response

    alert = get_alert_in_company(db, alert_id, get_company_ids(request))
    if not alert:
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Alerta no encontrada")
        return response

    back_url = _safe_back_url(next_url, detail_url)

    agent_id_int = assignment._to_int(agent_id)
    agent = assignment.lookup_any_agent(db)(agent_id_int) if agent_id_int is not None else None

    try:
        result = _reassign(db, alert, agent, current_user, assignment_reason)
        db.commit()
    except AlertAssignmentError as error:
        db.rollback()
        response = RedirectResponse(url=back_url, status_code=302)
        set_flash(response, "error", str(error))
        return response
    except Exception:
        db.rollback()
        logger.exception("Error reasignando alerta: alert_id=%s", alert_id)
        response = RedirectResponse(url=back_url, status_code=302)
        set_flash(response, "error", "Ocurrió un error al reasignar la alerta")
        return response

    _after_reassign(db, alert.id)

    previous_name = result.previous_agent.name if result.previous_agent is not None else "sin agente"
    message = f"Alerta de {alert.lead_name} reasignada de {previous_name} a {agent.name}"
    response = RedirectResponse(url=back_url, status_code=302)
    set_flash(response, "success", message)
    return response


@router.post("/alerts/{alert_id}/cede")
async def cede_alert(
    alert_id: int,
    request: Request,
    agent_id: str = Form(None),
    assignment_reason: str = Form(None),
    confirm_cession: str = Form(None),
    next_url: str = Form(None, alias="next"),
    db: Session = Depends(get_db)
):
    """El agente cede su comprador a otro agente de la empresa (PLAN_CEDER_COMPRADORES.md §5).

    Solo el agente asignado, con la alerta abierta y antes de que venza su
    reloj de atención (§7-1); destino de la empresa de la alerta (§7-2),
    motivo obligatorio (§7-3) y casilla del aviso de comisión. Efectos de una
    reasignación más el aviso a los admins. Tras ceder, la alerta ya no es
    suya: vuelve al listado (o a `next` si es otra página de alertas).
    """
    current_user = request.state.user
    detail_url = f"/alerts/{alert_id}"

    if is_admin(current_user):
        response = RedirectResponse(url=detail_url, status_code=302)
        set_flash(response, "error", "Un administrador reasigna la alerta con «Reasignar»")
        return response

    alert = get_alert_in_company(db, alert_id, get_company_ids(request))
    if not alert:
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Alerta no encontrada")
        return response

    back_url = _safe_back_url(next_url, detail_url)
    own_agent = get_agent_from_user(current_user, db)
    # Cualquier agente activo: si no es de la empresa de la alerta, validate_cession lo dice
    to_agent_id = assignment._to_int(agent_id)
    to_agent = assignment.lookup_any_agent(db)(to_agent_id) if to_agent_id is not None else None

    try:
        assignment.validate_cession(alert, to_agent, by_agent=own_agent, reason=assignment_reason)
        if confirm_cession != "1":
            raise AlertAssignmentError("Marca la casilla «Entiendo que cedo este comprador» para cederlo")
    except AlertAssignmentError as error:
        # Si ya no es suya, el detalle redirigiría: mejor al listado
        error_url = back_url if own_agent is not None and alert.agent_id == own_agent.id else "/alerts"
        response = RedirectResponse(url=error_url, status_code=302)
        set_flash(response, "error", str(error))
        return response

    try:
        assignment.cede(db, alert, to_agent, current_user, assignment_reason)
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Error cediendo alerta: alert_id=%s", alert_id)
        response = RedirectResponse(url=back_url, status_code=302)
        set_flash(response, "error", "Ocurrió un error al ceder el comprador")
        return response

    # El reloj arranca de cero con el nuevo agente: los avisos del anterior ya no aplican
    notification_service.safe_resolve_buyer_notifications(db, alert.id)

    # El detalle de la alerta ya no es accesible para quien la cedió
    done_url = "/alerts" if back_url.split("?")[0] == detail_url else back_url
    response = RedirectResponse(url=done_url, status_code=302)
    set_flash(response, "success", f"Has cedido el comprador {alert.lead_name} a {to_agent.name}")
    return response


@router.post("/alerts/{alert_id}/mark-read")
async def mark_alert_read(
    alert_id: int,
    request: Request,
    db: Session = Depends(get_db)
):
    """Marcar alerta como leída"""

    current_user = request.state.user

    alert = get_alert_in_company(db, alert_id, get_company_ids(request))

    if not alert:
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Alerta no encontrada")
        return response

    # Verificar permisos
    if not is_admin(current_user):
        agent = get_agent_from_user(current_user, db)
        if not agent or alert.agent_id != agent.id:
            response = RedirectResponse(url="/alerts", status_code=302)
            set_flash(response, "error", "No tienes permisos para esta alerta")
            return response

    # Cola secuencial: la alerta anterior debe tener al menos un seguimiento
    if is_alert_locked_for_user(alert, current_user, db):
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Registra un seguimiento en la alerta anterior para desbloquear esta")
        return response

    try:
        if not alert.read_at:
            alert.read_at = datetime.utcnow()

        if alert.status == AlertStatus.PENDING:
            alert.status = AlertStatus.IN_PROGRESS

        db.commit()

        response = RedirectResponse(url=f"/alerts/{alert_id}", status_code=302)
        set_flash(response, "success", "Alerta marcada como leída")
        return response

    except Exception:
        db.rollback()
        logger.exception("Error marcando alerta como leída: alert_id=%s", alert_id)
        response = RedirectResponse(url=f"/alerts/{alert_id}", status_code=302)
        set_flash(response, "error", "Ocurrió un error")
        return response


@router.post("/alerts/{alert_id}/follow-up")
async def add_follow_up(
    alert_id: int,
    request: Request,
    action_type: str = Form(...),
    notes: str = Form(None),
    next_action_date: str = Form(None),
    db: Session = Depends(get_db)
):
    """Agregar seguimiento a una alerta.

    PLAN_PERFIL_OBLIGATORIO.md (validación en servidor aunque el modal ya lo
    impida):

    - Visita programada, Oferta y Cerrado (éxito) exigen el perfil del
      comprador completo; sin él, error y al paso Perfil sin guardar nada.
    - Contactado lleva dentro el perfil (campos del formulario del perfil;
      los imprescindibles llegan como `profile_notes`). Si el perfil no
      estaba completo, los mínimos son obligatorios; si ya lo estaba, son
      opcionales (si llegan, se editan; si no llega ninguno, el perfil no se
      toca). Se guarda el perfil y UN solo seguimiento CONTACTADO con la nota
      del agente más el resumen del perfil (no además un PERFIL_GUARDADO).
      PLAN_PERFIL_UBICACION.md: si la operación del perfil cambia, cambia la
      de la alerta y va en la nota de ese mismo seguimiento.
    - Sin respuesta y los cierres negativos se registran sin perfil.

    PLAN_PERFIL_SOLO_VENTA.md: el perfil solo es obligatorio si la alerta lo
    requiere (`buyer_matching.profile_required`: Venta con comprador). En
    Alquiler las etapas avanzadas no se bloquean y en Contactado los campos
    del perfil son opcionales: si llegan, deben cumplir los mínimos y se
    guardan igual (un solo CONTACTADO). La obligatoriedad de Contactado se
    evalúa con la operación pedida en el mismo formulario.

    Una alerta sin comprador no tiene dónde guardar el perfil: nunca se le
    exige y no lleva el perfil en Contactado (ver `_can_hold_profile`).

    Alquiler sin perfil de comprador (`buyer_matching.profile_applies`): en
    una alerta de Alquiler, Contactado no lee ni guarda el perfil; si el de
    una de Venta la pasa a Alquiler, solo cambia la operación.
    """

    current_user = request.state.user

    alert = get_alert_in_company(db, alert_id, get_company_ids(request))

    if not alert:
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Alerta no encontrada")
        return response

    # Verificar permisos
    if not is_admin(current_user):
        agent = get_agent_from_user(current_user, db)
        if not agent or alert.agent_id != agent.id:
            response = RedirectResponse(url="/alerts", status_code=302)
            set_flash(response, "error", "No tienes permisos para esta alerta")
            return response

    # Cola secuencial: solo se puede trabajar la alerta activa
    if is_alert_locked_for_user(alert, current_user, db):
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Debes completar tu alerta activa antes de atender esta")
        return response

    if not FollowUpActionType.is_valid(action_type):
        response = RedirectResponse(url=f"/alerts/{alert_id}", status_code=302)
        if action_type in FollowUpActionType.LEGACY_STAGES:
            # Etapas retiradas del formulario (PLAN_RECORDATORIO_SIN_RESPUESTA.md §3.3)
            label = FollowUpActionType.labels()[action_type]
            set_flash(response, "error", f"«{label}» ya no se registra como seguimiento. Elige otra etapa.")
        else:
            set_flash(response, "error", "Tipo de acción no válido")
        return response

    # Notas obligatorias al cerrar y al reservar (el motivo)
    if action_type in FollowUpActionType.NOTE_REQUIRED_STAGES and not (notes or "").strip():
        response = RedirectResponse(url=f"/alerts/{alert_id}", status_code=302)
        if action_type in FollowUpActionType.RESERVE_STAGES:
            set_flash(response, "error", "Escribe el motivo de la reserva")
        else:
            set_flash(response, "error", "Debes escribir una nota al cerrar la alerta")
        return response

    # Reserva (PLAN_RESERVA_COMPRADORES.md D1): solo Venta con comprador y
    # perfil completo (lo comprueba `can_reserve`; el perfil pendiente ya
    # redirige arriba como etapa que lo exige). Sobre una alerta reservada,
    # «Seguir en reserva». Las etapas de progresión exigen retomar antes.
    if alert.status == AlertStatus.RESERVED and action_type not in (
            FollowUpActionType.RESERVE_STAGES | FollowUpActionType.CLOSING_STAGES):
        response = RedirectResponse(url=f"/alerts/{alert_id}", status_code=302)
        set_flash(response, "error", "El comprador está en reserva: retómalo para registrar seguimientos")
        return response
    if action_type in FollowUpActionType.RESERVE_STAGES:
        agent_for_reserve = None if is_admin(current_user) else get_agent_from_user(current_user, db)
        denied = reserve_svc.can_reserve(alert, agent_for_reserve, is_admin(current_user))
        if denied:
            response = RedirectResponse(url=f"/alerts/{alert_id}", status_code=302)
            set_flash(response, "error", denied)
            return response
        try:
            if alert.status == AlertStatus.RESERVED:
                reserve_svc.keep_reserved(db, alert, current_user, notes)
                response = RedirectResponse(url=f"/alerts/{alert_id}", status_code=302)
                set_flash(response, "success", f"{alert.lead_name or 'El comprador'} sigue en reserva")
                return response
            reserve_svc.reserve(db, alert, current_user, notes)
        except reserve_svc.AlertReserveError as e:
            db.rollback()
            response = RedirectResponse(url=f"/alerts/{alert_id}", status_code=302)
            set_flash(response, "error", str(e))
            return response
        notification_service.safe_resolve_buyer_notifications(db, alert_id)
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "success",
                  f"{alert.lead_name or 'Comprador'} en reserva: te avisaremos cuando entre una propiedad que encaje")
        return response

    # Perfil del comprador (PLAN_PERFIL_OBLIGATORIO.md), obligatorio solo si
    # la alerta lo requiere (buyer_matching.profile_required: Venta con
    # comprador; PLAN_PERFIL_SOLO_VENTA.md)

    # Etapas avanzadas: exigen el perfil completo si es obligatorio
    if action_type in FollowUpActionType.PROFILE_REQUIRED_STAGES and _profile_pending(alert):
        stage_label = dict(FollowUpActionType.ordered_stages()).get(action_type, action_type)
        response = RedirectResponse(url=_profile_step_url(alert_id), status_code=302)
        set_flash(
            response,
            "error",
            f"Registra primero el perfil del comprador (seguimiento Contactado) para poder marcar «{stage_label}»",
        )
        return response

    # Contactado: el perfil (y la operación) viajan en el mismo formulario
    profile_values = None
    new_operation = None
    # Formulario con la situación económica (bloque del perfil; PLAN_SEIS_CAMBIOS_DICIEMBRE.md §B)
    finance_form = None
    # Alquiler: «Contactado» no lleva perfil (buyer_matching.profile_applies);
    # los campos que llegaran se ignoran y no se exige ni se guarda nada
    if (_can_hold_profile(alert) and action_type == FollowUpActionType.CONTACTADO
            and buyer_matching.profile_applies(alert.business_type)):
        finance_form = await request.form()
        values = _profile_values(finance_form, notes_field="profile_notes")

        # Operación elegida en el perfil (si cambia, cambia la de la alerta). Se
        # lee antes que los mínimos: la obligatoriedad va con la operación pedida
        new_operation, operation_error = _operation_change(alert, values)
        if operation_error:
            response = RedirectResponse(url=_profile_step_url(alert_id), status_code=302)
            set_flash(response, "error", operation_error)
            return response

        range_error = None
        if not buyer_matching.profile_applies(new_operation or alert.business_type):
            # Pasa a Alquiler: solo cambia la operación (sin perfil)
            missing = []
        elif _profile_values_present(values):
            # Con datos: deben cumplir los mínimos (también si el perfil es opcional)
            missing = _missing_in_profile_form(db, alert, values)
            # Dormitorios y m² (PLAN_PERFIL_TERRENOS_LOCALES.md, D3) con mín. > máx.
            range_error = _profile_range_error(values)
            profile_values = values
        else:
            # Sin datos: vale si el perfil ya estaba completo (no se toca) o no
            # es obligatorio con la operación pedida (Alquiler: sin perfil)
            missing = (buyer_matching.missing_profile_fields(_alert_criteria(alert))
                       if _profile_pending(alert, new_operation) else [])
        if missing:
            response = RedirectResponse(url=_profile_step_url(alert_id), status_code=302)
            set_flash(
                response,
                "error",
                "Para registrar «Contactado» completa el perfil del comprador. Falta: "
                + buyer_matching.missing_profile_text(missing),
            )
            return response
        if range_error:
            response = RedirectResponse(url=_profile_step_url(alert_id), status_code=302)
            set_flash(response, "error", range_error)
            return response

    try:
        # Parsear fecha si existe
        next_action_date_parsed = None
        if next_action_date:
            try:
                next_action_date_parsed = datetime.fromisoformat(next_action_date)
            except ValueError:
                pass

        # Contactado con perfil: se guarda el perfil y su resumen va en la
        # nota del mismo seguimiento (uno solo, sin PERFIL_GUARDADO aparte).
        # El cambio de operación va en esa misma nota, también sin perfil.
        operation_line = _apply_operation_change(alert, new_operation)
        profile_line = None
        if profile_values is not None:
            criteria = _store_alert_profile(db, alert, profile_values, datetime.utcnow())
            profile_line = buyer_matching.profile_note(criteria)
        elif new_operation:
            _sync_profile_operation(alert, datetime.utcnow())
        # Situación económica del bloque del perfil (fuera de la nota del seguimiento)
        buyer_finance_service.store_from_form(db, alert.buyer, finance_form)
        if operation_line or profile_line:
            notes = _join_note(notes, operation_line, profile_line)

        follow_up = AlertFollowUp(
            alert_id=alert_id,
            action_type=action_type,
            notes=notes,
            next_action_date=next_action_date_parsed,
            created_by=current_user.id
        )

        db.add(follow_up)

        # Actualizar estado de alerta
        if alert.status == AlertStatus.PENDING:
            alert.status = AlertStatus.IN_PROGRESS

        # Etapas de cierre: completan la alerta automáticamente
        if action_type in FollowUpActionType.CLOSING_STAGES:
            alert.status = AlertStatus.COMPLETED
            alert.completed_at = datetime.utcnow()
            db.commit()
            notification_service.safe_resolve_buyer_notifications(db, alert_id)
            closing_labels = {
                FollowUpActionType.CERRADO: "Alerta cerrada con éxito",
                FollowUpActionType.SIN_INTERES: "Alerta cerrada: comprador sin interés",
                FollowUpActionType.SIN_SOLVENCIA_ECONOMICA: "Alerta cerrada: sin solvencia económica",
                FollowUpActionType.NO_APTO_PROPIETARIO: "Alerta cerrada: no apto para el propietario",
            }
            msg = closing_labels.get(action_type, "Alerta cerrada correctamente")
            response = RedirectResponse(url="/alerts", status_code=302)
            set_flash(response, "success", msg)
            return response

        db.commit()
        # Gestión registrada: los avisos de comprador que ya no apliquen se marcan leídos
        notification_service.safe_resolve_buyer_notifications(db, alert_id)

        response = RedirectResponse(url=f"/alerts/{alert_id}", status_code=302)
        if profile_values is not None:
            set_flash(response, "success", f"«Contactado» registrado con el perfil de {alert.buyer.name}")
        elif new_operation:
            set_flash(response, "success", f"Seguimiento agregado correctamente. La alerta pasa a {new_operation}")
        else:
            set_flash(response, "success", "Seguimiento agregado correctamente")
        return response

    except Exception:
        db.rollback()
        logger.exception("Error agregando seguimiento: alert_id=%s", alert_id)
        response = RedirectResponse(url=f"/alerts/{alert_id}", status_code=302)
        set_flash(response, "error", "Ocurrió un error al agregar el seguimiento")
        return response


@router.post("/alerts/{alert_id}/resume")
async def resume_alert(alert_id: int, request: Request, db: Session = Depends(get_db)):
    """«Retomar» un comprador en reserva (PLAN_RESERVA_COMPRADORES.md D4).

    El agente de la alerta o el admin. Vuelve como alerta en proceso del
    mismo agente, fuera de la cola y con el reloj «Sin gestionar» de cero.
    """
    current_user = request.state.user
    alert = get_alert_in_company(db, alert_id, get_company_ids(request))
    if not alert:
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Alerta no encontrada")
        return response
    agent = None if is_admin(current_user) else get_agent_from_user(current_user, db)
    denied = reserve_svc.can_resume(alert, agent, is_admin(current_user))
    if denied:
        response = RedirectResponse(url=f"/alerts/{alert_id}", status_code=302)
        set_flash(response, "error", denied)
        return response
    try:
        reserve_svc.wake(db, alert, by_user=current_user, status=AlertStatus.IN_PROGRESS)
    except reserve_svc.AlertReserveError as e:
        db.rollback()
        response = RedirectResponse(url=f"/alerts/{alert_id}", status_code=302)
        set_flash(response, "error", str(e))
        return response
    response = RedirectResponse(url=f"/alerts/{alert_id}", status_code=302)
    set_flash(response, "success", f"{alert.lead_name or 'Comprador'} retomado: registra un seguimiento")
    return response


@router.post("/alerts/{alert_id}/reserve-keep")
async def keep_alert_reserved(alert_id: int, request: Request, notes: str = Form(None),
                              db: Session = Depends(get_db)):
    """«Seguir en reserva» (PLAN_RESERVA_COMPRADORES.md D5): reinicia el plazo de revisión."""
    current_user = request.state.user
    alert = get_alert_in_company(db, alert_id, get_company_ids(request))
    if not alert:
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Alerta no encontrada")
        return response
    agent = None if is_admin(current_user) else get_agent_from_user(current_user, db)
    denied = reserve_svc.can_resume(alert, agent, is_admin(current_user))
    if denied:
        response = RedirectResponse(url=f"/alerts/{alert_id}", status_code=302)
        set_flash(response, "error", denied)
        return response
    reserve_svc.keep_reserved(db, alert, current_user, notes)
    response = RedirectResponse(url=f"/alerts/{alert_id}", status_code=302)
    set_flash(response, "success", f"{alert.lead_name or 'El comprador'} sigue en reserva")
    return response


@router.post("/alerts/{alert_id}/register-contact")
async def register_contact_on_alert(
    alert_id: int,
    request: Request,
    source: str = Form(None),
    notes: str = Form(None),
    priority: str = Form(None),
    db: Session = Depends(get_db)
):
    """Registra un nuevo contacto del comprador sobre una alerta ya abierta.

    Es la alternativa a crear una alerta duplicada: deja constancia en el
    mensaje de la alerta (fecha, origen, quién lo registró), la vuelve a
    marcar como no leída para el agente y sube la prioridad si el nuevo
    contacto llega con una más alta. No crea seguimientos, así que no
    altera la cola secuencial ni la etapa del comprador. Solo admin.
    """

    current_user = request.state.user

    if not is_admin(current_user):
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Solo administradores pueden registrar contactos")
        return response

    alert = get_alert_in_company(db, alert_id, get_company_ids(request))

    if not alert:
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Alerta no encontrada")
        return response

    if alert.status not in OPEN_ALERT_STATUSES:
        response = RedirectResponse(url=f"/alerts/{alert_id}", status_code=302)
        set_flash(response, "error", "La alerta está cerrada; reactívala o crea una nueva")
        return response

    try:
        alert.message = append_note(
            alert.message,
            new_contact_note(source, current_user.full_name, notes),
        )
        if not alert.source and source and source.strip():
            alert.source = source.strip()
        if priority == AlertPriority.ALTA and alert.priority != AlertPriority.ALTA:
            alert.priority = AlertPriority.ALTA
        alert.read_at = None  # el agente la verá como nueva

        db.commit()

        response = RedirectResponse(url=f"/alerts/{alert_id}", status_code=302)
        set_flash(response, "success", "Nuevo contacto registrado en la alerta existente")
        return response

    except Exception:
        db.rollback()
        logger.exception("Error registrando contacto: alert_id=%s", alert_id)
        response = RedirectResponse(url=f"/alerts/{alert_id}", status_code=302)
        set_flash(response, "error", "Ocurrió un error al registrar el contacto")
        return response


@router.post("/alerts/{alert_id}/complete")
async def complete_alert(
    alert_id: int,
    request: Request,
    db: Session = Depends(get_db)
):
    """Completar/cerrar una alerta"""

    current_user = request.state.user

    alert = get_alert_in_company(db, alert_id, get_company_ids(request))

    if not alert:
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Alerta no encontrada")
        return response

    # Verificar permisos
    if not is_admin(current_user):
        agent = get_agent_from_user(current_user, db)
        if not agent or alert.agent_id != agent.id:
            response = RedirectResponse(url="/alerts", status_code=302)
            set_flash(response, "error", "No tienes permisos para esta alerta")
            return response

    # Cola secuencial: solo se puede completar la alerta activa
    if is_alert_locked_for_user(alert, current_user, db):
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Debes completar tu alerta activa antes de atender esta")
        return response

    # No se puede cerrar una alerta sin al menos un seguimiento registrado
    # desde su asignación (la nota automática de reasignación y los
    # seguimientos del agente anterior no cuentan; PLAN_ALERTA_COMO_NUEVA.md)
    follow_ups_count = _real_follow_ups(
        db, alert_id, since=alert_view.assignment_start(alert)
    ).count()

    if follow_ups_count == 0:
        response = RedirectResponse(url=f"/alerts/{alert_id}", status_code=302)
        set_flash(
            response,
            "error",
            "Debes registrar al menos un seguimiento antes de cerrar la alerta"
        )
        return response

    try:
        alert.status = AlertStatus.COMPLETED
        alert.completed_at = datetime.utcnow()

        db.commit()
        notification_service.safe_resolve_buyer_notifications(db, alert_id)

        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "success", "Alerta completada correctamente")
        return response

    except Exception:
        db.rollback()
        logger.exception("Error completando alerta: alert_id=%s", alert_id)
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Ocurrió un error al completar la alerta")
        return response


@router.post("/alerts/{alert_id}/reactivate")
async def reactivate_alert(
    alert_id: int,
    request: Request,
    db: Session = Depends(get_db)
):
    """Reactivar una alerta cerrada o cancelada (solo admin)"""

    current_user = request.state.user

    if not is_admin(current_user):
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Solo administradores pueden reactivar alertas")
        return response

    alert = get_alert_in_company(db, alert_id, get_company_ids(request))

    if not alert:
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Alerta no encontrada")
        return response

    if alert.status in OPEN_ALERT_STATUSES:
        response = RedirectResponse(url=f"/alerts/{alert_id}", status_code=302)
        set_flash(response, "error", "La alerta ya está activa")
        return response

    try:
        # Vuelve a la cola del agente como "en proceso" si ya fue leída
        alert.status = (
            AlertStatus.IN_PROGRESS if alert.read_at else AlertStatus.PENDING
        )
        alert.completed_at = None

        db.commit()

        response = RedirectResponse(url=f"/alerts/{alert_id}", status_code=302)
        set_flash(response, "success", "Alerta reactivada correctamente")
        return response

    except Exception:
        db.rollback()
        logger.exception("Error reactivando alerta: alert_id=%s", alert_id)
        response = RedirectResponse(url=f"/alerts/{alert_id}", status_code=302)
        set_flash(response, "error", "Ocurrió un error al reactivar la alerta")
        return response


@router.get("/api/alerts/unread-count")
async def get_unread_count(
    request: Request,
    db: Session = Depends(get_db)
):
    """API endpoint para obtener contador de alertas no leídas (para badge)"""

    # Obtener usuario y empresa desde las cookies (las rutas API no pasan por AuthMiddleware)
    from app.web.dependencies.company import get_api_user, resolve_company_ids_for_api

    current_user = get_api_user(request, db)
    if not current_user:
        return JSONResponse(content={"unread_count": 0})

    # La activa o, en la vista unificada, todas las empresas del agente
    company_ids = resolve_company_ids_for_api(request, current_user, db)
    if not company_ids:
        return JSONResponse(content={"unread_count": 0})

    base_query = scope_alerts(
        db.query(PropertyAlert).filter(
            PropertyAlert.status.in_([AlertStatus.PENDING, AlertStatus.IN_PROGRESS])
        ),
        company_ids
    )

    # Si es agente, filtrar solo sus alertas
    if not is_admin(current_user):
        agent = get_agent_from_user(current_user, db)
        if agent:
            base_query = base_query.filter(PropertyAlert.agent_id == agent.id)
        else:
            return JSONResponse(content={"unread_count": 0})

    unread_count = base_query.count()

    return JSONResponse(content={"unread_count": unread_count})


@router.post("/alerts/{alert_id}/delete")
async def delete_alert(
    alert_id: int,
    request: Request,
    db: Session = Depends(get_db)
):
    """Eliminar una alerta (solo admin)"""

    current_user = request.state.user

    if not is_admin(current_user):
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Solo administradores pueden eliminar alertas")
        return response

    alert = get_alert_in_company(db, alert_id, get_company_ids(request))

    if not alert:
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Alerta no encontrada")
        return response

    try:
        # Los seguimientos se eliminan automáticamente por cascade
        lead_name = alert.lead_name
        db.delete(alert)
        db.commit()
        notification_service.safe_resolve_buyer_notifications(db, alert_id)

        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "success", f"Alerta de {lead_name} eliminada correctamente")
        return response

    except Exception:
        db.rollback()
        logger.exception("Error eliminando alerta: alert_id=%s", alert_id)
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Ocurrió un error al eliminar la alerta")
        return response


# ---------------------------------------------------------------------------
# Detalle del comprador y perfil de búsqueda
# ---------------------------------------------------------------------------

def _buyer_send_alert(db: Session, buyer: Buyer, current_user) -> Optional[PropertyAlert]:
    """Alerta donde se registra un envío hecho desde la ficha del comprador, o None.

    PLAN_ENVIO_PROPIEDAD_COMPRADOR.md §4.3: la alerta **abierta** más reciente
    del comprador que el usuario puede gestionar (admin: cualquiera; agente:
    las suyas); si no hay abierta, la más reciente cerrada. "Más reciente" por
    la última asignación, el mismo orden que la pestaña Alertas. None si el
    usuario no tiene ninguna alerta con ese comprador: la ficha no ofrece el
    botón y la ruta lo rechaza.
    """
    query = db.query(PropertyAlert).filter(PropertyAlert.buyer_id == buyer.id)
    if not is_admin(current_user):
        agent = get_agent_from_user(current_user, db)
        if agent is None:
            return None
        query = query.filter(PropertyAlert.agent_id == agent.id)
    order = (alert_view.assignment_start_expr().desc(), PropertyAlert.id.desc())
    latest_open = query.filter(PropertyAlert.status.in_(OPEN_ALERT_STATUSES)).order_by(*order).first()
    return latest_open or query.order_by(*order).first()


def _buyer_work_alert(db: Session, buyer: Buyer, current_user) -> Optional[PropertyAlert]:
    """Alerta ABIERTA desde la que el usuario trabaja a este comprador, o None.

    PLAN_FICHA_COMPRADOR_CONSULTA.md: la ficha no deja trabajar fuera de la
    alerta. El perfil se guarda en ella, las compatibles se añaden a su lista
    y el aviso de cabecera enlaza a ella. Misma elección que
    `_buyer_send_alert` pero solo abiertas (agente: las suyas; admin:
    cualquiera; la más reciente por asignación). Sin ella, la ficha ofrece
    crear la búsqueda.
    """
    alert = _buyer_send_alert(db, buyer, current_user)
    return alert if alert is not None and alert.status in OPEN_ALERT_STATUSES else None


@router.get("/buyers/{buyer_id}", response_class=HTMLResponse)
async def buyer_detail(
    buyer_id: int,
    request: Request,
    tab: str = "criteria",
    db: Session = Depends(get_db)
):
    """Detalle del comprador: perfil de búsqueda, matches y alertas.

    Comprador solo de alquiler (`buyer_matching.buyer_profile_applies`): sin
    las pestañas de perfil y compatibles; se abre en Alertas."""

    current_user = request.state.user

    buyer = get_buyer_in_company(db, buyer_id, get_company_ids(request))
    if not buyer:
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Comprador no encontrado")
        return response

    # Agente solo puede ver compradores relacionados con él
    if not can_access_buyer(buyer, current_user, db):
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "No tienes acceso a este comprador")
        return response

    # Empresa del comprador (para el admin, la activa; en la vista unificada
    # puede ser cualquiera de las del agente, PLAN_VISTA_UNIFICADA_AGENTES.md)
    company = buyer.company
    company_ids = get_company_ids(request)

    criteria = buyer.search_criteria

    # Comprador solo de alquiler (todas sus alertas, o sin alertas de Venta y
    # perfil en Alquiler): sin pestañas de perfil ni de compatibles
    # (buyer_matching.buyer_profile_applies). Se miran todas sus alertas, no
    # solo las del agente: el perfil es del comprador. El perfil guardado se
    # conserva; solo deja de mostrarse.
    alert_operations = [
        row.business_type
        for row in db.query(PropertyAlert.business_type).filter(PropertyAlert.buyer_id == buyer_id)
    ]
    profile_shown = buyer_matching.buyer_profile_applies(
        alert_operations, criteria.business_type if criteria is not None else None
    )
    if not profile_shown and tab in ("criteria", "matches"):
        tab = "alerts"

    # Propiedades compatibles (solo si hay perfil). Servicio compartido con el
    # paso "Propuesta" de las alertas; sin filtros de m². De las dos empresas
    # (PLAN_SUGERENCIAS_MULTIEMPRESA.md), cada tarjeta con su empresa.
    matching_properties = []
    if criteria and profile_shown:
        matching_properties = buyer_matching.matching_properties(db, criteria)

    # Valores disponibles en la BD para los selectores (cascada de ubicación,
    # PLAN_PERFIL_UBICACION.md, con el estado inicial del perfil guardado).
    # Sin perfil visible no se pinta el formulario: no hacen falta.
    filter_values = (_property_filter_values(db, criteria) if profile_shown
                     else {"location": {}, "property_types": [], "business_types": []})
    property_types = filter_values["property_types"]
    business_types = filter_values["business_types"]

    # "Agente responsable" del perfil: solo activos (PLAN_BAJA_USUARIOS.md §4.3),
    # más el actual si está dado de baja para que guardar el perfil no lo quite
    # sin querer (opción "(baja)")
    agents = scope_active_agents(db.query(Agent), company.id).order_by(Agent.name.asc()).all()
    if criteria is not None and criteria.agent is not None and criteria.agent.is_active is False:
        agents = sorted([*agents, criteria.agent], key=lambda a: a.name or "")

    # "Agente asignado" del formulario rápido: solo el admin elige (§4-2)
    assignable_groups = assignment.assignable_agents(db, company.id) if is_admin(current_user) else []

    # Para el agente: su propia ficha (las propiedades de otros agentes se
    # muestran como recomendadas pero sin enlace al detalle, que incluye
    # datos del propietario).
    own_agent = None if is_admin(current_user) else get_agent_from_user(current_user, db)

    # Pestaña Alertas (PLAN_ALERTA_COMO_NUEVA.md). El admin ve todas las del
    # comprador. El agente solo las suyas (las de otros agentes no puede
    # abrirlas), y las bloqueadas por su cola salen como "En cola" sin datos ni
    # enlace. Para ambos, fecha y orden por la última asignación
    # (PLAN_CEDER_COMPRADORES.md §1).
    admin_view = is_admin(current_user)
    buyer_alerts_query = db.query(PropertyAlert).filter(PropertyAlert.buyer_id == buyer_id)
    locked_alert_ids = set()
    date_order = alert_view.assignment_start_expr()
    if not admin_view:
        buyer_alerts_query = buyer_alerts_query.filter(
            PropertyAlert.agent_id == (own_agent.id if own_agent else -1)
        )
        if own_agent:
            # Cola por empresa; unión de las del usuario (vista unificada)
            locked_alert_ids = get_locked_alert_ids(own_agent.id, db, company_ids)
    buyer_alerts = (
        buyer_alerts_query
        # La propiedad se pinta en cada fila: en la misma consulta (puede faltar),
        # con su empresa para el distintivo si es de la otra (sin N+1)
        .options(selectinload(PropertyAlert.property).selectinload(Property.company),
                 selectinload(PropertyAlert.extra_properties))
        .order_by(date_order.desc(), PropertyAlert.id.desc())
        .all()
    )

    # Enviar por WhatsApp desde "Propiedades compatibles"
    # (PLAN_ENVIO_PROPIEDAD_COMPRADOR.md): solo si el usuario tiene una alerta
    # del comprador donde registrarlo. "Enviada el …" con los envíos de las
    # alertas que ve en la pestaña Alertas.
    send_alert = _buyer_send_alert(db, buyer, current_user) if matching_properties else None
    # Alerta abierta desde la que se trabaja (PLAN_FICHA_COMPRADOR_CONSULTA.md)
    # y su lista de interés, para marcar «En su lista» en las compatibles
    work_alert = _buyer_work_alert(db, buyer, current_user)
    work_interest_ids = {p.id for p in work_alert.interest_properties} if work_alert is not None else set()
    # Sin alerta abierta pero con una en reserva (PLAN_RESERVA_COMPRADORES.md D8):
    # el banner ofrece retomarla en lugar de crear una búsqueda nueva
    reserved_alert = None
    if work_alert is None:
        reserved_query = db.query(PropertyAlert).filter(PropertyAlert.buyer_id == buyer.id,
                                                        PropertyAlert.status == AlertStatus.RESERVED)
        if not admin_view:
            reserved_query = reserved_query.filter(PropertyAlert.agent_id == (own_agent.id if own_agent else -1))
        reserved_alert = reserved_query.order_by(date_order.desc(), PropertyAlert.id.desc()).first()
    buyer_sent_dates = {}
    if send_alert is not None and buyer_alerts:
        buyer_sent_dates = sent_dates(
            db.query(AlertFollowUp).filter(
                AlertFollowUp.alert_id.in_([a.id for a in buyer_alerts]),
                AlertFollowUp.action_type == FollowUpActionType.PROPIEDAD_ENVIADA,
            )
        )

    return templates.TemplateResponse(
        request=request,
        name="buyers/detail.html",
        context={
            "request": request,
            "current_user": current_user,
            "is_admin": is_admin(current_user),
            "buyer": buyer,
            "criteria": criteria,
            "matching_properties": matching_properties,
            # Distintivo de empresa en las tarjetas y en la columna Propiedad
            # (respecto a la empresa del comprador) y "Ver" de las propiedades
            # de las empresas del usuario
            "active_company_id": company.id,
            "link_company_ids": company_ids,
            # Resumen del perfil para las búsquedas sin propiedad de la pestaña Alertas
            "criteria_summary": buyer_matching.criteria_summary(criteria),
            "criteria_parts": buyer_matching.criteria_parts(criteria),
            "own_agent": own_agent,
            "buyer_alerts": buyer_alerts,
            "locked_alert_ids": locked_alert_ids,
            "display_dates": {a.id: alert_view.display_date(a) for a in buyer_alerts},
            "created_dates": (
                {a.id: alert_view.created_label(a) for a in buyer_alerts} if admin_view else {}
            ),
            "agents": agents,
            "assignable_groups": assignable_groups,
            "location": filter_values["location"],
            "property_types": property_types,
            "business_types": business_types,
            # Operaciones con perfil obligatorio (PLAN_PERFIL_SOLO_VENTA.md): el
            # formulario pone o quita los mínimos al cambiar la operación
            "profile_required_operations": buyer_matching.profile_required_operations(),
            # Alquiler sin perfil de comprador: pestañas y resúmenes del perfil ocultos
            "profile_shown": profile_shown,
            "profile_applies": buyer_matching.profile_applies,
            "send_action": f"/buyers/{buyer.id}/send-property" if send_alert is not None else None,
            "sent_dates": buyer_sent_dates,
            "work_alert": work_alert,
            "work_interest_ids": work_interest_ids,
            "reserved_alert": reserved_alert,
            "tab": tab,
            "AlertStatus": AlertStatus,
            "AlertPriority": AlertPriority,
        }
    )


@router.post("/buyers/{buyer_id}/send-property")
async def send_property_from_buyer(
    buyer_id: int,
    request: Request,
    property_id: Optional[int] = Form(None),
    db: Session = Depends(get_db)
):
    """Envía una propiedad compatible al comprador por WhatsApp desde su ficha.

    PLAN_ENVIO_PROPIEDAD_COMPRADOR.md §4.3. Teléfono: `buyer.phone`. El
    registro informativo va a `_buyer_send_alert`; sin alerta del usuario con
    ese comprador se rechaza. Ver `_send_property`.
    """
    current_user = request.state.user
    buyer = get_buyer_in_company(db, buyer_id, get_company_ids(request))
    if not buyer:
        return _send_error("/alerts", "Comprador no encontrado")
    if not can_access_buyer(buyer, current_user, db):
        return _send_error("/alerts", "No tienes acceso a este comprador")

    back_url = f"/buyers/{buyer_id}?tab=matches"
    alert = _buyer_send_alert(db, buyer, current_user)
    if alert is None:
        return _send_error(back_url, SEND_NO_ALERT_MESSAGE)

    return _send_property(db, alert, property_id, buyer.phone, buyer.name, current_user, back_url=back_url)


@router.post("/buyers/{buyer_id}/update-contact")
async def update_buyer_contact(
    buyer_id: int,
    request: Request,
    name: str = Form(...),
    phone_country_code: str = Form(None),
    phone_country_code_other: str = Form(None),
    phone_number: str = Form(None),
    phone: str = Form(None),
    email: str = Form(None),
    db: Session = Depends(get_db)
):
    """Actualiza nombre, teléfono y email del comprador. Accesible para admin y agentes asignados.

    Teléfono: indicativo + número (PLAN_TELEFONO_COMPRADOR.md). Si llega igual
    que lo que pintó el formulario (`split_phone` del guardado), se conserva el
    valor guardado tal cual: editar solo el correo no reescribe un teléfono
    antiguo. `phone` es el campo antiguo, aceptado si llega solo."""
    current_user = request.state.user

    buyer = get_buyer_in_company(db, buyer_id, get_company_ids(request))
    if not buyer:
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Comprador no encontrado")
        return response

    if not can_access_buyer(buyer, current_user, db):
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "No tienes acceso a este comprador")
        return response

    unchanged = form_matches_stored(
        buyer.phone, phone_country_code, phone_number, phone_country_code_other
    )
    if not unchanged:
        try:
            new_phone = phone_from_form(
                phone_country_code, phone_number, phone, other_code=phone_country_code_other
            )
        except PhoneValidationError as error:
            response = RedirectResponse(url=f"/buyers/{buyer_id}", status_code=303)
            set_flash(response, "error", str(error))
            return response
        buyer.phone = new_phone

    # El nombre se propaga a todas sus alertas (PLAN_RENOMBRAR_COMPRADOR.md)
    try:
        rename_buyer(db, buyer, name)
    except BuyerNameError as error:
        db.rollback()
        response = RedirectResponse(url=f"/buyers/{buyer_id}", status_code=303)
        set_flash(response, "error", str(error))
        return response
    buyer.email = email.strip() if email and email.strip() else None
    db.commit()

    response = RedirectResponse(url=f"/buyers/{buyer_id}", status_code=303)
    set_flash(response, "success", "Datos del comprador actualizados correctamente")
    return response


@router.post("/alerts/{alert_id}/rename-buyer")
async def rename_buyer_from_alert(
    alert_id: int,
    request: Request,
    name: str = Form(...),
    db: Session = Depends(get_db)
):
    """Corrige el nombre del comprador desde el detalle de la alerta.

    PLAN_RENOMBRAR_COMPRADOR.md: muchos compradores se registran con un nombre
    provisional ("SN") y se completa al contactarlos. Mismo permiso que ver la
    alerta (admin o su agente). Actualiza la ficha y todas las alertas del
    comprador; si la alerta no tiene ficha (`buyer_id` nulo), solo la alerta.
    """
    current_user = request.state.user
    alert = get_alert_in_company(db, alert_id, get_company_ids(request))
    if not alert:
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "Alerta no encontrada")
        return response

    if not is_admin(current_user):
        agent = get_agent_from_user(current_user, db)
        if not agent or alert.agent_id != agent.id:
            response = RedirectResponse(url="/alerts", status_code=302)
            set_flash(response, "error", "No tienes permisos para editar esta alerta")
            return response

    response = RedirectResponse(url=f"/alerts/{alert_id}", status_code=303)
    try:
        rename_buyer(db, alert.buyer, name, alert=alert)
        db.commit()
    except BuyerNameError as error:
        db.rollback()
        set_flash(response, "error", str(error))
        return response
    except Exception:
        db.rollback()
        logger.exception("Error renombrando comprador: alert_id=%s", alert_id)
        set_flash(response, "error", "Ocurrió un error al cambiar el nombre")
        return response

    set_flash(response, "success", f"Nombre actualizado: {alert.lead_name}")
    return response


@router.post("/buyers/{buyer_id}/search-criteria")
async def save_search_criteria(
    buyer_id: int,
    request: Request,
    agent_id: int = Form(None),
    property_type: str = Form(None),
    business_type: str = Form(None),
    min_price: str = Form(None),
    max_price: str = Form(None),
    min_bedrooms: str = Form(None),
    max_bedrooms: str = Form(None),
    min_m2: str = Form(""),
    max_m2: str = Form(""),
    min_bathrooms: str = Form(None),
    elevator: str = Form(None),
    garage: str = Form(None),
    terrace: str = Form(None),
    garage_optional: str = Form(None),
    installment_sale: str = Form(None),
    notes: str = Form(None),
    db: Session = Depends(get_db)
):
    """Crear o actualizar el perfil de búsqueda de un comprador.

    Admin y agentes con acceso al comprador. Para el agente, el agente
    responsable del perfil es siempre su propia ficha. m²
    (PLAN_PERFIL_TERRENOS_LOCALES.md, D3): opcionales, solo se guardan si
    algún tipo marcado es terreno, suelo, parcela o local (si no, NULL), con
    mín. no mayor que el máx. (`m2_range_error`).

    PLAN_PERFIL_UBICACION.md: mismos mínimos que el perfil de la alerta
    (`buyer_matching.missing_profile_fields`; desde PLAN_PERFIL_ZONAS.md tipo,
    precio máximo, dormitorios mín. o máx., población y zona si la población
    tiene zonas), con país y provincia de la cascada. Aquí no hay alerta: la operación se edita
    como siempre y no se registra ningún seguimiento.

    PLAN_PERFIL_SOLO_VENTA.md: los mínimos solo se exigen si la operación
    enviada es la que los requiere
    (`buyer_matching.profile_required_for_business_type`: Venta). En Alquiler
    se guarda lo que llegue.

    PLAN_FICHA_COMPRADOR_CONSULTA.md: la ficha ya no envía aquí. Con alerta
    abierta el formulario va a `/alerts/{id}/search-profile` (deja
    seguimiento) y sin ella es de solo lectura. La ruta se conserva por
    compatibilidad."""

    current_user = request.state.user

    buyer = get_buyer_in_company(db, buyer_id, get_company_ids(request))
    if not buyer:
        response = RedirectResponse(url="/alerts?tab=buyers", status_code=302)
        set_flash(response, "error", "Comprador no encontrado")
        return response

    if not can_access_buyer(buyer, current_user, db):
        response = RedirectResponse(url="/alerts", status_code=302)
        set_flash(response, "error", "No tienes acceso a este comprador")
        return response

    if not is_admin(current_user):
        own_agent = get_agent_from_user(current_user, db)
        if not own_agent:
            response = RedirectResponse(url=f"/buyers/{buyer_id}", status_code=302)
            set_flash(response, "error", "Tu usuario no tiene ficha de agente asociada")
            return response
        agent_id = own_agent.id

    # Operación obligatoria: solo Venta o Alquiler (no se guarda nada si falta)
    business_type = (business_type or "").strip()
    if not BusinessType.is_valid(business_type):
        response = RedirectResponse(url=f"/buyers/{buyer_id}?tab=criteria", status_code=302)
        set_flash(response, "error", "Selecciona la operación del comprador: Venta o Alquiler")
        return response

    # Poblaciones y zonas vienen como lista de casillas; país y provincia, de la cascada
    form_data = await request.form()
    profile = dict(
        country=form_data.get("country"),
        province=form_data.get("province"),
        zones=form_data.getlist("zones"),
        cities=form_data.getlist("cities"),
        property_types=(buyer_matching.clean_types(form_data.getlist("property_types"))
                        or buyer_matching.clean_types([property_type])),
        business_type=business_type,
        min_price=min_price,
        max_price=max_price,
        min_bedrooms=min_bedrooms,
        max_bedrooms=max_bedrooms,
        min_m2=min_m2,
        max_m2=max_m2,
        min_bathrooms=min_bathrooms,
        elevator=elevator,
        garage=garage,
        terrace=terrace,
        garage_optional=garage_optional,
        installment_sale=installment_sale,
        notes=notes,
        agent_id=agent_id,
    )

    # Mínimos del perfil, evaluados sobre un perfil temporal con el mismo parseo;
    # solo si la operación enviada los exige (Venta; PLAN_PERFIL_SOLO_VENTA.md)
    # (siempre con los mínimos nuevos y la zona según el árbol: PLAN_PERFIL_ZONAS.md)
    missing = []
    if buyer_matching.profile_required_for_business_type(business_type):
        missing = buyer_matching.missing_profile_fields(
            buyer_matching.apply_profile(BuyerSearchCriteria(), **profile),
            buyer_matching.geo_options(db), bool(form_data.get("zones_all")),
        )
    if missing:
        response = RedirectResponse(url=f"/buyers/{buyer_id}?tab=criteria", status_code=302)
        set_flash(response, "error",
                  f"Faltan datos del perfil: {buyer_matching.missing_profile_text(missing)}")
        return response
    # Mín. de dormitorios mayor que el máx.: en cualquier operación (PLAN_PERFIL_DORMITORIOS_TERRAZA.md §3.1);
    # igual con los m² si algún tipo es del grupo (PLAN_PERFIL_TERRENOS_LOCALES.md, D3)
    range_error = _profile_range_error(profile)
    if range_error:
        response = RedirectResponse(url=f"/buyers/{buyer_id}?tab=criteria", status_code=302)
        set_flash(response, "error", range_error)
        return response

    try:
        criteria = buyer.search_criteria
        if criteria is None:
            criteria = BuyerSearchCriteria(buyer_id=buyer_id)
            db.add(criteria)

        buyer_matching.apply_profile(criteria, **profile)
        # Situación económica del mismo formulario (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §B)
        buyer_finance_service.store_from_form(db, buyer, form_data)

        db.commit()

        response = RedirectResponse(url=f"/buyers/{buyer_id}?tab=matches", status_code=302)
        set_flash(response, "success", "Perfil de búsqueda guardado")
        return response

    except Exception:
        db.rollback()
        logger.exception("Error guardando criterios: buyer_id=%s", buyer_id)
        response = RedirectResponse(url=f"/buyers/{buyer_id}", status_code=302)
        set_flash(response, "error", "Ocurrió un error al guardar el perfil")
        return response
