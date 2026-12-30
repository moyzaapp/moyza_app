import logging
from datetime import datetime

from fastapi import APIRouter
from fastapi import Request
from fastapi import Depends
from fastapi import Form
from fastapi import Query

from fastapi.responses import HTMLResponse
from fastapi.responses import RedirectResponse

from app.web.template_env import templates

from sqlalchemy import and_, or_, cast, Integer, case, func, null
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session, joinedload

from app.core import geo
from app.core.constants import AlertStatus
from app.core.constants import PhoneCountryCodes
from app.core.constants import PropertyFlag
from app.core.constants import PropertyInteractionType
from app.core.constants import PropertySource
from app.core.constants import PropertyStatus
from app.core.constants import ReportType
from app.core.phone import PHONE_ERROR_MESSAGE, PhoneValidationError, phone_from_form, split_phone
from app.db.deps import get_db

from app.models.property import Property
from app.models.client import Client
from app.models.agent import Agent
from app.models.company import Company
from app.models.property_price_history import PropertyPriceHistory
from app.models.property_interaction import PropertyInteraction
from app.models.property_status_history import PropertyStatusHistory
from app.models.property_change_log import PropertyChangeLog
from app.models.property_visit import PropertyVisit
from app.models.report import Report
from app.services.ai_valuation import AIValuationService

from pathlib import Path
from urllib.parse import urlencode

from app.core.constants import PropertyReviewStatus
from app.models.property_review import PropertyReview
from app.services import property_review_service
from app.services import property_match_service
from app.services import alert_view
from app.services import buyer_matching
from app.services.company_scope import (
    scope_properties,
    scope_agents,
    scope_active_agents,
    scope_clients,
    scope_off_market_any_company,
    visitable_property_clause,
    get_property_in_company,
    get_agent_in_company,
    get_client_in_company,
)
from app.services.phone_lookup_service import lookup_properties_by_phone
from app.services.property_metrics import PropertyMetricsService
from app.services.property_link import clean_public_url
from app.web.dependencies.company import get_active_company
from app.web.dependencies.company import get_allowed_companies_from_request
from app.web.dependencies.company import get_company_ids
from app.web.dependencies.company import is_unified_view
from app.services.report_generator import generate_property_report
from app.web.utils.flash import set_flash
from app.web.utils.property_form import extract_fields
from app.web.dependencies.auth import is_admin, get_agent_from_user, deny_if_not_admin


router = APIRouter()
logger = logging.getLogger(__name__)

# Etiquetas legibles para cada campo de propiedad
_FIELD_LABELS = {
    "title": "Título",
    "price": "Precio",
    "status": "Estado",
    "address": "Dirección",
    "city": "Ciudad",
    "description": "Descripción",
    "client_id": "Cliente",
    "agent_id": "Agente",
    "referencia": "Referencia",
    "codigo": "Código",
    "ref_catastral": "Ref. catastral",
    "public_url": "Enlace en la web",
    "property_type": "Tipo de inmueble",
    "business_type": "Operación",
    "estado_inmueble": "Estado del inmueble",
    "situacion": "Situación",
    "pais": "País",
    "zona": "Zona",
    "planta": "Planta",
    "cod_postal": "Código postal",
    "moneda": "Moneda",
    "m2_utiles": "M2 útiles",
    "m2_construidos": "M2 construidos",
    "m2_parcela": "M2 parcela",
    "num_dormitorios": "Dormitorios",
    "num_banos_aseos": "Baños y aseos",
    "num_salones": "Salones",
    "num_terrazas": "Terrazas",
    "num_armarios": "Armarios",
    "num_garaje_aparcam": "Garaje / Aparcamiento",
    "num_ascensores": "Ascensores",
    "num_despachos": "Despachos",
    "num_locales": "Locales",
    "llaves": "Llaves",
    "mandato_acuerdo": "Mandato / Acuerdo",
    "fecha_alta": "Fecha de alta",
    "auto_send_report": "Envío automático",
    "report_frequency": "Frecuencia informe",
    "report_day": "Día informe",
    "report_hour": "Hora informe",
    # Marcas manuales del admin (PLAN_PROPIEDADES_MARCAS_GARAJE_CUOTAS.md D3)
    **PropertyFlag.LABELS,
}


def _str(value) -> str:
    """Convierte cualquier valor a string normalizado para comparar."""
    if value is None:
        return ""
    return str(value).strip()


def _build_change_logs(property_obj, new_values: dict, user_id: int, db) -> list:
    """Compara valores actuales del modelo con los nuevos y devuelve logs de cambio."""
    from app.models.client import Client
    from app.models.agent import Agent

    logs = []
    for field, new_val in new_values.items():
        old_val = getattr(property_obj, field, None)

        old_str = _str(old_val)
        new_str = _str(new_val)

        # Marcas manuales (PLAN_PROPIEDADES_FORMULARIO_EDITAR.md D3): «Sí» / «No»
        # en el historial, como el bloque «Marcas» del detalle
        if field in PropertyFlag.ALL:
            if bool(old_val) == bool(new_val):
                continue
            old_str, new_str = _yes_no(old_val), _yes_no(new_val)

        if old_str == new_str:
            continue

        # Para FKs mostramos el nombre en lugar del ID
        if field == "client_id":
            old_client = db.query(Client).filter(Client.id == old_val).first() if old_val else None
            new_client = db.query(Client).filter(Client.id == new_val).first() if new_val else None
            old_str = old_client.name if old_client else old_str
            new_str = new_client.name if new_client else new_str
        elif field == "agent_id":
            old_agent = db.query(Agent).filter(Agent.id == old_val).first() if old_val else None
            new_agent = db.query(Agent).filter(Agent.id == new_val).first() if new_val else None
            old_str = old_agent.name if old_agent else old_str
            new_str = new_agent.name if new_agent else new_str

        logs.append(PropertyChangeLog(
            property_id=property_obj.id,
            field_name=field,
            field_label=_FIELD_LABELS.get(field, field),
            old_value=old_str or None,
            new_value=new_str or None,
            changed_by_id=user_id,
        ))

    return logs


def _property_flag_items() -> list[dict]:
    """Marcas manuales para las plantillas (PLAN_PROPIEDADES_MARCAS_GARAJE_CUOTAS.md §3.2).

    [{"name", "label", "badge", "filter"}] en el orden de `PropertyFlag.ALL`:
    la columna, la etiqueta del bloque «Marcas», el texto del badge y el
    nombre del filtro del listado. Todo sale de `PropertyFlag`.
    """
    return [
        {
            "name": flag,
            "label": PropertyFlag.LABELS[flag],
            "badge": PropertyFlag.BADGES[flag],
            "filter": PropertyFlag.FILTERS[flag],
        }
        for flag in PropertyFlag.ALL
    ]


def _yes_no(value) -> str:
    return "Sí" if value else "No"


_CHECKED_VALUES = ("true", "1", "on", "yes")


def flag_values_from_form(form) -> dict:
    """Casillas de las marcas manuales de un formulario: {columna: bool}.

    Modal de Propiedades y formulario Off-Market (PLAN_PROPIEDADES_FORMULARIO_EDITAR.md
    D3, D4). Una casilla sin marcar no viaja: cuenta como False. Se lee del
    formulario (y no con `Form(False)`) para que las llamadas en proceso de los
    tests, que no pasan estos argumentos, no tomen el `FieldInfo` por un True.
    """
    return {
        flag: str(form.get(flag) or "").strip().lower() in _CHECKED_VALUES
        for flag in PropertyFlag.ALL
    }


def _public_url_field(form) -> tuple[dict, str | None]:
    """({"public_url": valor limpio}, None), o ({}, mensaje) si no es válido.

    PLAN_ENVIO_PROPIEDAD_COMPRADOR.md §4.2: campo opcional "Enlace en la web"
    (`clean_public_url`: vacío → None, solo http(s), 500 caracteres). Si el
    formulario no trae el campo, ({}, None): no se toca lo guardado.
    """
    if "public_url" not in form:
        return {}, None
    try:
        return {"public_url": clean_public_url(form.get("public_url"))}, None
    except ValueError as exc:
        return {}, str(exc)


def _readonly_property_rows(query, search: str, include_address: bool = True,
                            address_company_ids=None, visit_company_ids=None) -> list[dict]:
    """Filas de solo lectura para "Resto de propiedades", "Propiedades de {otra empresa}" y "Off-market".

    Cada fila lleva `is_available` (False si `estado_inmueble` dice "No
    disponible") para la marca de la tabla: las pestañas enseñan toda la
    cartera, también las No disponibles (PLAN_CARTERA_COMPLETA_LISTADO.md D3).
    Y `is_reserved`, con la regla de `Property.is_reserved`
    (PLAN_PROPIEDADES_RESERVADAS.md D2).

    Se construyen con `with_entities` sobre columnas explícitas (sin
    `Property.client`/`client_id`) para que el propietario ni siquiera se
    cargue desde el backend, en vez de depender de que la plantilla
    simplemente no lo muestre. Incluye el nombre del agente captador.

    Con `include_address=False` la calle tampoco sale del servidor: no se
    carga `Property.address` (la fila lleva `address=None`) y la búsqueda por
    texto no mira la dirección, para que no se pueda adivinar buscándola
    (PLAN_CIERRES_MANUALES_Y_DIRECCIONES.md §2.2).

    `address_company_ids` (pestaña "Off-market", que mezcla empresas) aplica
    esa misma regla fila a fila: la calle sale, y se busca, solo en las
    propiedades de esas empresas (PLAN_OFF_MARKET_PESTANA_AGENTES.md D3).

    `visit_company_ids` (las empresas de la petición, en las pestañas con
    propiedades de otras) añade `can_visit`: si `/visits/new/{id}` la admite
    (`visitable_property_clause`: de otra empresa, solo las Activas). Sin él,
    la fila no lo lleva y la tabla ofrece siempre la visita.
    """
    query = (
        query
        .outerjoin(Agent, Agent.id == Property.agent_id)
    )

    if search:
        pattern = f"%{search}%"
        conditions = [
            Property.title.ilike(pattern),
            Property.city.ilike(pattern),
            Property.referencia.ilike(pattern),
            # Las off-market no tienen `referencia` (PLAN_OFF_MARKET_PESTANA_AGENTES.md D7)
            Property.off_market_ref.ilike(pattern),
        ]
        if include_address:
            address_match = Property.address.ilike(pattern)
            if address_company_ids is not None:
                address_match = and_(Property.company_id.in_(address_company_ids), address_match)
            conditions.append(address_match)
        query = query.filter(or_(*conditions))

    if not include_address:
        address_column = null().label("address")
    elif address_company_ids is not None:
        address_column = case(
            (Property.company_id.in_(address_company_ids), Property.address), else_=None
        ).label("address")
    else:
        address_column = Property.address

    rows = (
        query
        .with_entities(
            Property.id,
            Property.company_id,
            Property.title,
            address_column,
            Property.city,
            Property.zona,
            Property.property_type,
            Property.business_type,
            Property.price,
            Property.moneda,
            Property.status,
            Property.m2_utiles,
            Property.m2_construidos,
            # Terrenos: la parcela cuando no hay construidos (PLAN_M2_PARCELA_ETL.md)
            Property.m2_parcela,
            Property.num_dormitorios,
            Property.num_banos_aseos,
            Agent.name.label("agent_name"),
            # Enlace a la web (PLAN_ENVIO_PROPIEDAD_COMPRADOR.md §4.2)
            Property.public_url,
            Property.referencia,
            Property.estado_inmueble,
            # Badge «Off-market» (PLAN_PROPIEDADES_OFF_MARKET.md D5, D6)
            Property.source,
            # Badges de las marcas manuales (PLAN_PROPIEDADES_MARCAS_GARAJE_CUOTAS.md D5)
            Property.garage_optional,
            Property.installment_sale,
            *([visitable_property_clause(visit_company_ids).label("can_visit")]
              if visit_company_ids is not None else []),
        )
        .order_by(Property.price.desc().nullslast(), Property.title.asc())
        .all()
    )
    result = []
    for row in rows:
        data = dict(row._mapping)
        data["public_url"] = (data.get("public_url") or "").strip() or None
        estado = data.pop("estado_inmueble", None)
        data["is_available"] = (estado or "").strip().lower() != Property.NOT_AVAILABLE_STATE
        data["is_reserved"] = Property.is_reserved_state(estado, data["status"])
        data["is_off_market"] = data.pop("source", None) == PropertySource.OFF_MARKET
        result.append(data)
    return result


def _work_companies(request: Request, db: Session, company_ids) -> list:
    """Empresas (objetos) de `company_ids`, en orden de id (MOYZA primero).

    Salen de `request.state.allowed_companies` (ya cargadas por el
    middleware); si la petición no las trae, de la BD.
    """
    allowed = [c for c in get_allowed_companies_from_request(request) if c.id in company_ids]
    if len(allowed) == len(set(company_ids)):
        return sorted(allowed, key=lambda c: c.id)
    return db.query(Company).filter(Company.id.in_(company_ids)).order_by(Company.id).all()


def _phone_check(db, country_code, number, other_code, companies=()) -> dict:
    """Contexto `phone_check` de la pestaña "Consultar teléfono".

    Compone el número con los campos del macro `phone_field("phone_")` y
    consulta las propiedades en cartera de ese propietario en `companies`, la
    empresa activa (`lookup_properties_by_phone`). Forma, siempre la misma:

        {"searched", "error", "phone", "country_code", "local_number", "results",
         "company_names"}

    - `company_names`: nombres de las empresas en las que se busca, para el
      texto de alcance de la pestaña.

    - `searched`: True solo si hubo consulta válida (sin error).
    - `phone`: el número consultado en el formato guardado ("34600112233";
      "+41791234567" si el indicativo se escribió a mano), o None.
    - `country_code` / `local_number`: para repintar el formulario. Tras una
      consulta válida, los de `split_phone`; si no, lo que llegó (con "Otro…",
      el indicativo escrito).
    """
    number = (number or "").strip()
    country_code = (country_code or "").strip() or None

    # Para repintar: con "Otro…" el macro espera el indicativo escrito
    shown_code = country_code
    if country_code == PhoneCountryCodes.OTHER:
        shown_code = (other_code or "").strip().lstrip("+").strip() or None

    check = {
        "searched": False,
        "error": None,
        "phone": None,
        "country_code": shown_code,
        "local_number": number,
        "results": [],
        "company_names": [c.name for c in companies],
    }
    if not number:
        return check

    try:
        phone = phone_from_form(country_code, number, other_code=other_code)
    except PhoneValidationError as exc:
        check["error"] = str(exc)
        return check

    if not phone:
        # Llegó texto sin ningún dígito
        check["error"] = PHONE_ERROR_MESSAGE
        return check

    check["searched"] = True
    check["phone"] = phone
    check["country_code"], check["local_number"] = split_phone(phone)
    check["results"] = lookup_properties_by_phone(db, phone, [c.id for c in companies])
    return check


def _phone_result_link(item: dict, company_ids, admin_view: bool, agent, show_others_tab: bool,
                       multi_company: bool) -> str | None:
    """Enlace "Ver en Propiedades" de un resultado de "Consultar teléfono" (D5).

    Abre la pestaña donde se ve la propiedad con la referencia ya escrita en
    el buscador (`search=`), sin abrir la ficha: el propietario sigue
    enmascarado. Sin referencia se busca por el título.

    `_phone_check` solo busca en las empresas de trabajo (`company_ids`: la
    activa, o todas las del agente en la vista unificada), así que hay dos
    casos (PLAN_CARTERA_COMPLETA_LISTADO.md D5):

    - el admin, o la propiedad es del propio agente → "Mis propiedades";
    - de otro agente o sin agente → "Resto de {empresa}" (`tab=others`, con
      `company_id` si la vista unificada tiene varias empresas).

    Un resultado de otra empresa no se da hoy; si llegara, o si no hay
    pestaña donde verla (usuario sin ficha de agente), None: no hay enlace.
    """
    term = (item.get("referencia") or item.get("title") or "").strip()
    if not term or item.get("company_id") not in set(company_ids):
        return None

    if admin_view or (agent is not None and item.get("agent_id") == agent.id):
        return "/properties?" + urlencode({"search": term})

    if not show_others_tab:
        return None
    params = {"tab": "others"}
    if multi_company:
        params["company_id"] = item["company_id"]
    params["search"] = term
    return "/properties?" + urlencode(params)


@router.get("/properties", response_class=HTMLResponse)
async def properties_page(
    request: Request,
    tab: str = Query(default="mine"),
    filtro: str = Query(default=""),
    company_id: int | None = Query(default=None),
    phone_country_code: str | None = Query(default=None),
    phone_number: str | None = Query(default=None),
    phone_country_code_other: str | None = Query(default=None),
    db: Session = Depends(get_db)
):

    current_user = request.state.user
    company = get_active_company(request)
    # Empresas con las que trabaja (PLAN_VISTA_UNIFICADA_AGENTES.md, fase D):
    # la activa para el admin y la vista por empresa; todas las suyas en la
    # vista unificada del agente
    company_ids = get_company_ids(request)
    work_companies = _work_companies(request, db, company_ids)
    # Vista unificada con varias empresas: distintivo en "Mis propiedades" y
    # una pestaña "Resto de {empresa}" por cada una
    multi_company = is_unified_view(request) and len(company_ids) > 1

    # Solo el admin puede crear o eliminar propiedades
    can_create = is_admin(current_user)
    can_delete = can_create

    admin_view = is_admin(current_user)

    # Filtro por tarjeta: '' (por defecto, ninguna tarjeta marcada: toda la
    # cartera, PLAN_CARTERA_COMPLETA_LISTADO.md D1) | 'activas' (Activa y
    # disponible, sin las reservadas) | 'no_disponible' |
    # 'reservadas' («Reservado» en el CRM o estado comercial Reservada, admin y
    # agente; PLAN_PROPIEDADES_RESERVADAS.md D2) |
    # 'revision' (propiedades nuevas por revisar, PLAN_REVISION_PROPIEDADES_NUEVAS.md §4.4-4) |
    # 'sin_agente' (solo admin: el ETL dejó la propiedad sin captador porque
    # el del CRM no está en su diccionario, PLAN_PROPIEDAD_SIN_AGENTE_ETL.md §4;
    # para un agente es un filtro desconocido y cae en toda la cartera) |
    # 'off_market' (altas de la sección Off-Market, admin y agente;
    # PLAN_PROPIEDADES_OFF_MARKET.md D17) |
    # 'garaje_opcional' / 'venta_cuotas' (marcas manuales del admin, admin y
    # agente; PLAN_PROPIEDADES_MARCAS_GARAJE_CUOTAS.md D4, `PropertyFlag.FILTERS`).
    allowed_filters = (
        "activas", "reservadas", "no_disponible", "revision", "off_market", *PropertyFlag.FILTERS.values()
    )
    if admin_view:
        allowed_filters += ("sin_agente",)
    filtro = filtro if filtro in allowed_filters else ""
    agent = None if admin_view else get_agent_from_user(current_user, db)

    # La pestaña "Resto de propiedades" solo aplica a agentes: el admin ya ve
    # el inventario completo en "Mis propiedades".
    show_others_tab = not admin_view and agent is not None

    # "Propiedades de {otra empresa}": cartera (Activa, Reservada y Pausada)
    # de las demás empresas activas (las que no son de trabajo), visible para todos
    # los roles. Es la única excepción al aislamiento por empresa y se limita
    # a este listado de solo lectura (sin propietario, sin enlace al detalle,
    # sin visitas ni edición). Un agente unificado en MOYZA y MOES no tiene
    # ninguna: las dos son suyas y salen como "Resto de {empresa}".
    other_companies = (
        db.query(Company)
        .filter(Company.is_active.is_(True), Company.id.notin_(company_ids))
        .order_by(Company.id)
        .all()
    )

    selected_other_company = None
    # Empresa de la pestaña "Resto" seleccionada (solo con varias empresas)
    selected_others_company = None
    if tab == "other_company" and other_companies:
        selected_other_company = next(
            (c for c in other_companies if c.id == company_id), other_companies[0]
        )
    elif tab == "phone_check":
        # "Consultar teléfono": visible para todos los roles
        pass
    elif tab == "off_market" and show_others_tab:
        # "Off-market": solo agentes; el admin tiene la sección Off-Market
        pass
    else:
        tab = "others" if (tab == "others" and show_others_tab) else "mine"
        if tab == "others" and multi_company:
            selected_others_company = next(
                (c for c in work_companies if c.id == company_id), work_companies[0]
            )

    # "Consultar teléfono": propiedades en cartera del propietario con ese
    # teléfono, solo en las empresas de trabajo: la activa (la del selector;
    # el agente de una sola empresa queda fijado a la suya) o, en la vista
    # unificada, todas las del agente. Trabajando en MOES no salen
    # propiedades de MOYZA, y al revés, también para el admin.
    # Sin datos del cliente, ver phone_lookup_service. Cada consulta
    # válida queda en el registro de actividad: ActivityMiddleware guarda
    # `request.state.activity_path` en lugar de la ruta.
    phone_companies = work_companies
    if tab == "phone_check":
        phone_check = _phone_check(
            db, phone_country_code, phone_number, phone_country_code_other, phone_companies
        )
    else:
        phone_check = _phone_check(db, None, None, None, phone_companies)

    # "Ver en Propiedades" en cada resultado (D5): la pestaña donde se ve,
    # con la referencia en el buscador
    for item in phone_check["results"]:
        item["link"] = _phone_result_link(
            item, company_ids, admin_view, agent, show_others_tab, multi_company
        )

    if phone_check["searched"]:
        request.state.activity_path = (
            f"/properties?tab=phone_check · tel {phone_check['phone']}"
            f" · {len(phone_check['results'])} propiedades"
        )

    # Si es admin, mostrar todas las propiedades de la empresa activa
    # Si es agente, mostrar solo sus propiedades (de todas sus empresas en la
    # vista unificada)
    base_query = scope_properties(
        db.query(Property).filter(Property.status != PropertyStatus.ARCHIVED),
        company_ids
    )

    if not admin_view:
        if agent:
            base_query = base_query.filter(Property.agent_id == agent.id)
        else:
            # Si no es admin y no tiene agente asociado, no mostrar nada
            base_query = base_query.filter(Property.id == -1)

    # Selectores del formulario: solo clientes y agentes de las empresas de
    # trabajo. Con varias, cada opción lleva sus empresas (`data-companies`) y
    # el formulario solo deja elegir los de la empresa de la propiedad
    clients = (
        scope_clients(db.query(Client), company_ids)
        .options(joinedload(Client.companies))
        .order_by(Client.name)
        .all()
    )

    # Captador: solo agentes activos (PLAN_BAJA_USUARIOS.md §4.3). Los dados de
    # baja que aún figuran como captador de alguna propiedad del listado se
    # añaden para que editar no les quite la propiedad: el formulario los
    # pinta con "(baja)" y solo los muestra al editar esa propiedad.
    agents = (
        scope_active_agents(db.query(Agent), company_ids)
        .options(joinedload(Agent.companies))
        .order_by(Agent.name)
        .all()
    )
    inactive_owners = (
        scope_agents(db.query(Agent), company_ids)
        .filter(
            Agent.is_active.is_(False),
            Agent.id.in_(base_query.with_entities(Property.agent_id)),
        )
        .all()
    )
    if inactive_owners:
        agents = sorted([*agents, *inactive_owners], key=lambda a: a.name or "")

    # Una propiedad No disponible o «Reservado» en el CRM no cuenta como Activa
    # aunque su status sea Activa (PLAN_PROPIEDADES_RESERVADAS.md D4).
    is_not_available = Property.not_available_clause()
    is_active = (Property.status == PropertyStatus.ACTIVE) & Property.in_market_clause()
    is_reserved = Property.reserved_clause()

    # Por revisar: el admin ve todas las abiertas de la empresa (también las
    # que esperan su corrección); el agente, las suyas que esperan su OK. Solo
    # propiedades que siguen activas, como el Inicio y los avisos.
    review_statuses = PropertyReviewStatus.OPEN if admin_view else PropertyReviewStatus.AWAITING_AGENT
    in_review = (Property.status == PropertyStatus.ACTIVE) & Property.id.in_(
        db.query(PropertyReview.property_id).filter(PropertyReview.status.in_(review_statuses))
    )

    # En cartera (D1): Activa, Reservada y Pausada, también las Activas "No
    # disponible". Es la lista sin filtro y el contador de "Mis propiedades".
    in_portfolio = Property.status.in_(PropertyStatus.PORTFOLIO)

    # Los contadores reflejan el total del usuario, no el resultado de la búsqueda.
    # Las tarjetas cuentan como siempre (D2, D6); base_query sigue siendo "no
    # archivadas" para ellas.
    portfolio_count = base_query.filter(in_portfolio).count()
    active_count = base_query.filter(is_active).count()
    reserved_count = base_query.filter(is_reserved).count()
    not_available_count = base_query.filter(is_not_available).count()
    review_count = base_query.filter(in_review).count()
    # Sin agente (solo admin): no archivadas de la empresa activa sin captador,
    # en cualquier estado
    no_agent_count = base_query.filter(Property.agent_id.is_(None)).count() if admin_view else 0
    # Off-market (D17): no archivadas, en cualquier estado, como «Sin agente».
    # El agente, las suyas (base_query ya va por su captador)
    is_off_market = Property.source == PropertySource.OFF_MARKET
    off_market_count = base_query.filter(is_off_market).count()
    # Marcas manuales (PLAN_PROPIEDADES_MARCAS_GARAJE_CUOTAS.md D4): como
    # «Off-market», no archivadas en cualquier estado; el agente, las suyas
    garage_optional_count = base_query.filter(Property.garage_optional.is_(True)).count()
    installment_sale_count = base_query.filter(Property.installment_sale.is_(True)).count()

    search = (request.query_params.get("search") or "").strip()

    filtered_query = base_query

    if filtro == "":
        filtered_query = filtered_query.filter(in_portfolio)
    elif filtro == "activas":
        filtered_query = filtered_query.filter(is_active)
    elif filtro == "reservadas":
        filtered_query = filtered_query.filter(is_reserved)
    elif filtro == "no_disponible":
        filtered_query = filtered_query.filter(is_not_available)
    elif filtro == "revision":
        filtered_query = filtered_query.filter(in_review)
    elif filtro == "sin_agente":
        filtered_query = filtered_query.filter(Property.agent_id.is_(None))
    elif filtro == "off_market":
        filtered_query = filtered_query.filter(is_off_market)
    elif PropertyFlag.for_filter(filtro):
        flag_column = getattr(Property, PropertyFlag.for_filter(filtro))
        filtered_query = filtered_query.filter(flag_column.is_(True))

    if search:
        pattern = f"%{search}%"

        conditions = [
            Property.title.ilike(pattern),
            # Referencia: "Ver en Propiedades" de "Consultar teléfono" llega con
            # ella en el buscador (PLAN_CARTERA_COMPLETA_LISTADO.md D5)
            Property.referencia.ilike(pattern),
            Property.address.ilike(pattern),
            Property.city.ilike(pattern),
            Client.name.ilike(pattern),
            Client.phone.ilike(pattern),
            Agent.name.ilike(pattern),
        ]

        # Búsqueda por teléfono del propietario sin depender del formato:
        # "600 112 233" o "+34 600-112-233" encuentran "34600112233" (y los
        # teléfonos antiguos guardados con espacios o guiones).
        phone_digits = "".join(ch for ch in search if ch.isdigit())
        if len(phone_digits) >= 3 and not search.strip("+()-. 0123456789"):
            conditions.append(
                func.regexp_replace(Client.phone, "[^0-9]", "", "g").like(f"%{phone_digits}%")
            )

        filtered_query = (
            filtered_query
            .outerjoin(Client, Property.client_id == Client.id)
            .outerjoin(Agent, Property.agent_id == Agent.id)
            .filter(or_(*conditions))
        )

    numeric_title = case(
        (Property.title.op("~")(r"^\d+$"), cast(Property.title, Integer)),
        else_=None
    )
    # El teléfono del propietario se pinta en "Mis propiedades": cliente en la misma consulta (sin N+1).
    # "Consultar teléfono" no pinta el listado: no se carga.
    if tab == "phone_check":
        properties = []
    else:
        properties = filtered_query.options(joinedload(Property.client), joinedload(Property.review)).order_by(
            Property.price.desc().nullslast(),
            numeric_title.desc().nullslast()
        ).all()

    # "Resto de propiedades": cartera de la empresa (Activa, Reservada y
    # Pausada, también las No disponibles; PLAN_CARTERA_COMPLETA_LISTADO.md D3)
    # que NO está asociada al agente logueado (sin datos del propietario). Con varias
    # empresas (vista unificada), una pestaña "Resto de {empresa}" por cada
    # una, con su contador; filas solo de la seleccionada.
    other_properties = []
    other_count = 0
    others_tabs = []

    def others_query(others_company_id):
        return scope_properties(
            db.query(Property).filter(
                in_portfolio,
                or_(Property.agent_id != agent.id, Property.agent_id.is_(None)),
            ),
            others_company_id
        )

    if show_others_tab and multi_company:
        for work_company in work_companies:
            others_base = others_query(work_company.id)
            others_tabs.append({"id": work_company.id, "name": work_company.name, "count": others_base.count()})
            if selected_others_company is not None and work_company.id == selected_others_company.id:
                other_properties = _readonly_property_rows(others_base, search)
        other_count = sum(t["count"] for t in others_tabs)
    elif show_others_tab:
        others_base = others_query(company_ids)
        other_count = others_base.count()

        if tab == "others":
            other_properties = _readonly_property_rows(others_base, search)

    # Pestañas de las otras empresas: contador por empresa y filas solo de la
    # seleccionada. Mismo criterio que "Resto de propiedades": toda la cartera.
    other_company_tabs = []
    # False solo si la calle de la otra empresa se oculta (ver más abajo)
    readonly_address_visible = True

    for other in other_companies:
        other_company_base = scope_properties(
            db.query(Property).filter(in_portfolio),
            other.id
        )
        other_company_tabs.append({
            "id": other.id,
            "name": other.name,
            "count": other_company_base.count(),
        })

        if selected_other_company is not None and other.id == selected_other_company.id:
            # La calle de una propiedad de otra empresa solo la ve quien puede
            # usar esa empresa (las suyas y las de su ficha de agente, en
            # `request.state.allowed_companies`); el admin, todas. Si no, la
            # fila se queda en población y zona. Por ahora solo en esta
            # pestaña: sugerencias, alertas, compradores y visitas se tratarán
            # más adelante (PLAN_CIERRES_MANUALES_Y_DIRECCIONES.md §2.2).
            allowed_ids = {c.id for c in getattr(request.state, "allowed_companies", None) or []}
            readonly_address_visible = admin_view or other.id in allowed_ids
            other_properties = _readonly_property_rows(
                other_company_base,
                search,
                include_address=readonly_address_visible,
                visit_company_ids=company_ids,
            )

    # "Off-market" (solo agentes, PLAN_OFF_MARKET_PESTANA_AGENTES.md): las que
    # están en cartera de todas las empresas activas, también las suyas como
    # captador. La calle, solo en las empresas que puede usar (misma regla que
    # "Propiedades de {otra empresa}"). El título abre la ficha completa en las
    # de trabajo, donde `property_detail` la encuentra, y la ficha comercial
    # (`/sheet`, routes/property_sheet.py) en las demás.
    off_market_tab_count = 0
    if show_others_tab:
        off_market_base = scope_off_market_any_company(db.query(Property)).filter(in_portfolio)
        off_market_tab_count = off_market_base.count()

        if tab == "off_market":
            allowed_ids = {c.id for c in get_allowed_companies_from_request(request)}
            company_names = {c.id: c.name for c in db.query(Company).filter(Company.is_active.is_(True))}
            readonly_address_visible = allowed_ids.issuperset(company_names)
            other_properties = _readonly_property_rows(
                off_market_base, search, address_company_ids=allowed_ids, visit_company_ids=company_ids
            )
            for row in other_properties:
                row["company_name"] = company_names.get(row["company_id"])
                row["address_visible"] = row["company_id"] in allowed_ids
                row["detail_url"] = f"/properties/{row['id']}" + ("" if row["company_id"] in company_ids else "/sheet")

    return templates.TemplateResponse(
        request=request,
        name="properties/home.html",
        context={
            "request": request,
            "properties": properties,
            "clients": clients,
            "agents": agents,
            "current_user": current_user,
            "active_count": active_count,
            "portfolio_count": portfolio_count,
            "reserved_count": reserved_count,
            "not_available_count": not_available_count,
            "review_count": review_count,
            "no_agent_count": no_agent_count,
            "off_market_count": off_market_count,
            "garage_optional_count": garage_optional_count,
            "installment_sale_count": installment_sale_count,
            "property_flags": _property_flag_items(),
            "filtro": filtro,
            "search": search,
            "can_create": can_create,
            "can_delete": can_delete,
            "tab": tab,
            "show_others_tab": show_others_tab,
            "other_properties": other_properties,
            "other_count": other_count,
            "off_market_tab_count": off_market_tab_count,
            "is_admin": admin_view,
            "company_name": company.name,
            "other_company_tabs": other_company_tabs,
            "selected_other_company": selected_other_company,
            "others_tabs": others_tabs,
            "selected_others_company": selected_others_company,
            "multi_company": multi_company,
            "readonly_address_visible": readonly_address_visible,
            "phone_check": phone_check,
        }
    )

@router.post("/properties/create")
async def create_property(
    request: Request,
    title: str = Form(...),
    address: str = Form(...),
    city: str = Form(...),
    price: float = Form(...),
    description: str = Form(...),
    client_id: int = Form(...),
    agent_id: int = Form(...),
    db: Session = Depends(get_db)
):

    # Solo el admin puede crear propiedades
    denied = deny_if_not_admin(request, "/properties")

    if denied:
        return denied

    company = get_active_company(request)

    # Campos replicados de la tabla externa de propiedades
    form = await request.form()
    external_fields, field_errors = extract_fields(form)
    public_url_fields, public_url_error = _public_url_field(form)

    if field_errors or public_url_error:
        response = RedirectResponse(url="/properties", status_code=302)
        set_flash(response, "error", field_errors[0] if field_errors else public_url_error)
        return response

    # El cliente y el agente deben pertenecer a la empresa activa
    if not get_client_in_company(db, client_id, company.id):
        response = RedirectResponse(url="/properties", status_code=302)
        set_flash(response, "error", f"El cliente seleccionado no pertenece a {company.name}")
        return response

    agent_item = get_agent_in_company(db, agent_id, company.id)

    if not agent_item:
        response = RedirectResponse(url="/properties", status_code=302)
        set_flash(response, "error", f"El agente seleccionado no pertenece a {company.name}")
        return response

    # Un agente dado de baja no recibe captaciones nuevas (PLAN_BAJA_USUARIOS.md §4.3);
    # el select ya lo oculta, esto cubre peticiones manipuladas.
    if agent_item.is_active is False:
        response = RedirectResponse(url="/properties", status_code=302)
        set_flash(response, "error", f"{agent_item.name} está dado de baja y no puede ser el captador")
        return response

    try:
        property_item = Property(
            title=title,
            address=address,
            # Grafía oficial de la población ("Jaen" → "Jaén"; PLAN_PERFIL_ZONAS.md, fase D)
            city=geo.normalize_city(city),
            price=price,
            description=description,
            client_id=client_id,
            agent_id=agent_id,
            status=PropertyStatus.ACTIVE,
            company_id=company.id,
            **external_fields,
            **public_url_fields,
            # Marcas del bloque «Gestión en la app» (PLAN_PROPIEDADES_FORMULARIO_EDITAR.md D3)
            **flag_values_from_form(form)
        )

        db.add(property_item)
        db.commit()

        # Revisión del captador al momento (la ETL la recoge el job): se
        # registra y se le avisa; nunca rompe el alta
        # (PLAN_REVISION_PROPIEDADES_NUEVAS.md §4.2)
        property_review_service.safe_register_and_notify(db, actor=request.state.user)

        response = RedirectResponse(url="/properties", status_code=302)
        set_flash(response, "success", f"Propiedad '{title}' creada correctamente")
        return response

    except Exception:
        db.rollback()
        logger.exception("Error creando propiedad: title=%s", title)
        response = RedirectResponse(url="/properties", status_code=302)
        set_flash(response, "error", "Ocurrió un error al crear la propiedad")
        return response

@router.post("/properties/update")
async def update_property(
    request: Request,
    property_id: int = Form(...),
    title: str = Form(...),
    price: float = Form(...),
    client_id: int = Form(...),
    agent_id: int = Form(...),
    address: str = Form(...),
    city: str = Form(...),
    description: str = Form(""),
    status: str = Form(...),
    auto_send_report: bool = Form(False),
    report_frequency: str = Form(None),
    report_day: int = Form(None),
    report_hour: int = Form(None),
    db: Session = Depends(get_db)
):

    # El modal «Editar» es solo del admin (PLAN_PROPIEDADES_FORMULARIO_EDITAR.md D1):
    # el botón ya no se pinta para un agente y esto cubre peticiones manipuladas
    if not is_admin(getattr(request.state, "user", None)):
        response = RedirectResponse(url=f"/properties/{property_id}", status_code=302)
        set_flash(response, "error", "Solo el administrador puede editar propiedades")
        return response

    if not PropertyStatus.is_valid(status):
        logger.warning(
            "Estado inválido al actualizar propiedad: property_id=%s status=%s",
            property_id,
            status
        )
        response = RedirectResponse(url="/properties", status_code=302)
        set_flash(response, "error", "Estado de propiedad inválido")
        return response

    # Campos replicados de la tabla externa de propiedades
    form = await request.form()
    external_fields, field_errors = extract_fields(form)
    public_url_fields, public_url_error = _public_url_field(form)

    if field_errors or public_url_error:
        response = RedirectResponse(url="/properties", status_code=302)
        set_flash(response, "error", field_errors[0] if field_errors else public_url_error)
        return response

    # La propiedad, en cualquiera de las empresas de trabajo (vista unificada:
    # también la de la empresa que no es la principal). Editar no cambia su
    # empresa: cliente y captador tienen que ser de la empresa de la propiedad
    property = get_property_in_company(db, property_id, get_company_ids(request))

    if not property:
        response = RedirectResponse(url="/properties", status_code=302)
        set_flash(response, "error", "Propiedad no encontrada")
        return response

    # Una off-market solo la edita el admin y con su formulario completo
    # (PLAN_PROPIEDADES_OFF_MARKET.md D5): este modal no conoce sus campos y
    # reescribiría `title`, que es su referencia interna
    if property.is_off_market:
        admin_user = is_admin(request.state.user)
        response = RedirectResponse(
            url=f"/off-market/{property_id}/edit" if admin_user else f"/properties/{property_id}",
            status_code=302,
        )
        set_flash(response, "error", "Las propiedades off-market se editan desde Off-Market"
                  if admin_user else "Solo el administrador puede editar una propiedad off-market")
        return response

    company = property.company

    if not get_client_in_company(db, client_id, company.id):
        response = RedirectResponse(url=f"/properties/{property_id}", status_code=302)
        set_flash(response, "error", f"El cliente seleccionado no pertenece a {company.name}")
        return response

    agent_item = get_agent_in_company(db, agent_id, company.id)

    if not agent_item:
        response = RedirectResponse(url=f"/properties/{property_id}", status_code=302)
        set_flash(response, "error", f"El agente seleccionado no pertenece a {company.name}")
        return response

    # Un agente dado de baja solo puede seguir como captador de lo que ya tenía
    # (PLAN_BAJA_USUARIOS.md §4.3); no se le pueden pasar propiedades nuevas.
    if agent_item.is_active is False and agent_id != property.agent_id:
        response = RedirectResponse(url=f"/properties/{property_id}", status_code=302)
        set_flash(response, "error", f"{agent_item.name} está dado de baja y no puede ser el captador")
        return response

    try:
        user_id = request.state.user.id
        old_price = property.price
        old_status = property.status

        # Todos los campos nuevos en un dict para comparar antes de aplicar
        new_core = {
            "title": title,
            "price": price,
            "client_id": client_id,
            "agent_id": agent_id,
            "address": address,
            # Grafía oficial de la población (PLAN_PERFIL_ZONAS.md, fase D)
            "city": geo.normalize_city(city),
            "description": description,
            "status": status,
            "auto_send_report": auto_send_report,
            "report_frequency": report_frequency,
            "report_day": report_day,
            "report_hour": report_hour,
        }
        # Marcas manuales (D3): van al historial con «Sí» / «No» como el resto
        all_new = {**new_core, **external_fields, **public_url_fields, **flag_values_from_form(form)}

        change_logs = _build_change_logs(property, all_new, user_id, db)

        # Aplicar cambios al modelo
        for field, value in all_new.items():
            setattr(property, field, value)

        # Historial de precio (tabla existente, se mantiene)
        if old_price != price:
            db.add(PropertyPriceHistory(
                property_id=property_id,
                old_price=old_price,
                new_price=price,
                reason="Actualización manual"
            ))

        # Historial de estado (tabla existente, se mantiene)
        if old_status != status:
            db.add(PropertyStatusHistory(
                property_id=property_id,
                old_status=old_status,
                new_status=status,
                changed_by=user_id
            ))

        for log in change_logs:
            db.add(log)

        db.commit()

    except Exception:
        db.rollback()
        logger.exception("Error actualizando propiedad: property_id=%s", property_id)
        response = RedirectResponse(url="/properties", status_code=302)
        set_flash(response, "error", "Ocurrió un error al actualizar la propiedad")
        return response

    response = RedirectResponse(url=f"/properties/{property_id}", status_code=302)
    set_flash(response, "success", "Propiedad actualizada correctamente")
    return response

@router.post("/properties/delete/{property_id}")
async def delete_property(
    property_id: int,
    request: Request,
    db: Session = Depends(get_db)
):

    # Solo el admin puede eliminar (archivar) propiedades
    denied = deny_if_not_admin(request, "/properties")

    if denied:
        return denied

    property = get_property_in_company(db, property_id, get_active_company(request).id)

    if not property:
        response = RedirectResponse(url="/properties", status_code=302)
        set_flash(response, "error", "Propiedad no encontrada")
        return response

    try:
        old_status = property.status
        user_id = request.state.user.id
        property.status = PropertyStatus.ARCHIVED

        db.add(PropertyStatusHistory(
            property_id=property_id,
            old_status=old_status,
            new_status=PropertyStatus.ARCHIVED,
            changed_by=user_id
        ))

        db.add(PropertyChangeLog(
            property_id=property_id,
            field_name="status",
            field_label="Estado",
            old_value=old_status,
            new_value=PropertyStatus.ARCHIVED,
            changed_by_id=user_id,
        ))

        db.commit()

    except Exception:
        db.rollback()
        logger.exception("Error archivando propiedad: property_id=%s", property_id)
        response = RedirectResponse(url="/properties", status_code=302)
        set_flash(response, "error", "Ocurrió un error al archivar la propiedad")
        return response

    response = RedirectResponse(url="/properties", status_code=302)
    set_flash(response, "success", "Propiedad archivada")
    return response

@router.get("/properties/{property_id}")
async def property_detail(
        property_id: int,
        request: Request,
        db: Session = Depends(get_db)
    ):

    # Una propiedad de la otra empresa no existe para esta vista. Vista unificada
    # (PLAN_VISTA_UNIFICADA_AGENTES.md): las de cualquiera de sus empresas, para
    # que abra el "Ver" de las alertas (el resto de propiedades es la fase D)
    property_item = get_property_in_company(db, property_id, get_company_ids(request))

    if not property_item:
        return RedirectResponse(
            url="/properties",
            status_code=302
        )

    history = (
        db.query(PropertyPriceHistory)
        .filter(
            PropertyPriceHistory.property_id == property_id
        )
        .order_by(
            PropertyPriceHistory.created_at.desc()
        )
        .all()
    )

    metrics_service = PropertyMetricsService(db)
    report_data = metrics_service.report_data(
        property_item,
        reductions_count=len(history)
    )

    interactions = (
        db.query(PropertyInteraction)
        .filter(
            PropertyInteraction.property_id == property_id
        )
        .order_by(
            PropertyInteraction.created_at.desc()
        )
        .all()
    )

    price_gap = metrics_service.price_gap(property_item)

    status_history = (
        db.query(PropertyStatusHistory)
        .filter(
            PropertyStatusHistory.property_id == property_id
        )
        .order_by(
            PropertyStatusHistory.created_at.desc()
        )
        .all()
    )

    from sqlalchemy.orm import joinedload as _jl
    change_log = (
        db.query(PropertyChangeLog)
        .options(_jl(PropertyChangeLog.changed_by))
        .filter(PropertyChangeLog.property_id == property_id)
        .order_by(PropertyChangeLog.created_at.desc())
        .all()
    )
    # Off-market: los cambios de honorarios, exclusiva y notas internas llevan sus
    # valores y son solo del admin (PLAN_PROPIEDADES_OFF_MARKET.md D8)
    if property_item.is_off_market and not is_admin(request.state.user):
        from app.services.off_market_service import ADMIN_ONLY_DETAIL_FIELDS
        change_log = [log for log in change_log if log.field_name not in ADMIN_ONLY_DETAIL_FIELDS]

    # Todas las visitas a la propiedad, también las registradas por otra
    # empresa (solo lectura, PLAN_VISITAS_OTRA_EMPRESA.md §5)
    visits_registered = (
        db.query(PropertyVisit)
        .options(_jl(PropertyVisit.company))
        .filter(
            PropertyVisit.property_id == property_id
        )
        .order_by(
            PropertyVisit.created_at.desc()
        )
        .all()
    )

    visit_summary = metrics_service.visit_summary(visits_registered)

    property_reports = (
        db.query(Report)
        .filter(Report.property_id == property_id)
        .order_by(Report.created_at.desc())
        .all()
    )

    latest_report = property_reports[0] if property_reports else None

    # Caja de revisión de la propiedad nueva (PLAN_REVISION_PROPIEDADES_NUEVAS.md §4.4-3)
    current_user = request.state.user
    admin_view = bool(is_admin(current_user))
    review = property_review_service.review_for_property(db, property_item.id)
    review_agent = None if admin_view else get_agent_from_user(current_user, db)
    review_actions = property_review_service.can_review(review, current_user, review_agent, admin_view)

    # Bloque «Compradores compatibles: N · Ver»
    # (PLAN_COMPRADORES_COMPATIBLES_PROPIEDAD_NUEVA.md §4.5): el admin, todos
    # los cruces; un agente, los de sus compradores (p. ej. el captador que dio
    # el OK: `notify` no le avisa a sí mismo). Solo si hay alguno.
    if admin_view:
        matches_count = property_match_service.matches_count_for_property(db, property_item)
    elif review_agent is not None:
        matches_count = property_match_service.matches_count_for_property(db, property_item, agent_id=review_agent.id)
    else:
        matches_count = 0

    off_market = (
        _off_market_block(property_item, admin_view, getattr(request.state, "flash_messages", None))
        if property_item.is_off_market else None
    )

    return templates.TemplateResponse(
        request=request,
        name="properties/detail.html",
        context={
            "request": request,
            "property": property_item,
            "history": history,
            "reductions": report_data["reductions"],
            "days_on_market": report_data["days_on_market"],
            "interactions": interactions,
            "current_user": request.state.user,
            "price_gap": price_gap,
            "consultas": report_data["consultas"],
            "visitas": report_data["visitas"],
            "interesados": report_data["interesados"],
            "ofertas": report_data["ofertas"],
            "status_history": status_history,
            "change_log": change_log,
            "visits_registered": visits_registered,
            "interest_avg": visit_summary["interest_avg"],
            "price_high_count": visit_summary["price_high_count"],
            "property_reports": property_reports,
            "latest_report": latest_report,
            "is_admin": admin_view,
            "review": review,
            "review_actions": review_actions,
            "review_comment_max": property_review_service.COMMENT_MAX,
            "matches_count": matches_count,
            "off_market": off_market,
            "property_flags": _property_flag_items(),
        }
    )


def _off_market_block(prop, admin_view: bool, flash_messages=None) -> dict:
    """Bloque «Off-market» de la ficha (PLAN_PROPIEDADES_OFF_MARKET.md §3.5, D8, D9, D12).

    `extras`: [(etiqueta, valor)] de los datos extra con valor (todos los roles).
    `mandate`: el encargo (honorarios, exclusiva) y `internal_notes`, solo para el
    admin (D8); para un agente quedan vacíos y la plantilla no los pinta.
    Fotos y documentos (fase 3): `photos` en el orden de la galería, `cover`
    (la portada), `documents` (solo admin; `show_documents`), los límites para los textos y el JS, y los
    flashes de las acciones sobre archivos (`web/routes/property_files.py`),
    que el bloque pinta junto a las fotos o los documentos.
    """
    from app.core.constants import EnergyRating, ExteriorKind, FurnishedState, PropertyOrientation
    from app.core.fees import fees_display
    from app.core.numbers import format_es_decimal
    from app.services import property_files_storage as files_storage

    detail = prop.details

    def yes_no(value):
        return None if value is None else ("Sí" if value else "No")

    def amount(value, unit):
        return None if value is None else f"{format_es_decimal(value, pad=True)} {unit}"

    extras, mandate, internal_notes = [], [], None
    if detail is not None:
        extras = [
            ("Año de construcción", detail.year_built),
            ("Orientación", PropertyOrientation.label(detail.orientation) if detail.orientation else None),
            ("Calefacción", detail.heating),
            ("Aire acondicionado", yes_no(detail.has_air_conditioning)),
            ("Amueblado", FurnishedState.label(detail.furnished) if detail.furnished else None),
            ("Exterior / interior", ExteriorKind.label(detail.exterior) if detail.exterior else None),
            ("Piscina", yes_no(detail.has_pool)),
            ("Jardín", yes_no(detail.has_garden)),
            ("Trastero", yes_no(detail.has_storage)),
            ("Comunidad", amount(detail.community_fee, "€/mes")),
            ("IBI", amount(detail.ibi, "€/año")),
            ("Certificado energético", EnergyRating.label(detail.energy_rating) if detail.energy_rating else None),
        ]
        extras = [(label, value) for label, value in extras if value not in (None, "")]
        if admin_view:
            exclusive = yes_no(detail.exclusive)
            if detail.exclusive and detail.exclusive_months:
                months = detail.exclusive_months
                exclusive = f"Sí · {months} {'mes' if months == 1 else 'meses'}"
            mandate = [
                ("Honorarios", fees_display(detail.fees)),
                ("Exclusiva", exclusive),
            ]
            mandate = [(label, value) for label, value in mandate if value]
            internal_notes = detail.internal_notes
    photos = prop.photos
    cover = prop.cover_photo
    flashes = {"off-market-photos": [], "off-market-documents": []}
    for message in flash_messages or []:
        if isinstance(message, dict) and message.get("target") in flashes:
            flashes[message["target"]].append(message)
    return {
        "reference": prop.off_market_ref or prop.title,
        "extras": extras,
        "mandate": mandate,
        "internal_notes": internal_notes,
        "edit_url": f"/off-market/{prop.id}/edit" if admin_view else None,
        "can_manage_files": admin_view,
        "files_url": f"/properties/{prop.id}/files",
        # Ficha comercial en PDF (fase 4b, web/routes/property_sheet.py): admin y agente
        "sheet_url": f"/properties/{prop.id}/sheet.pdf",
        # La misma ficha como página: vista previa de lo que recibe el comprador
        "sheet_page_url": f"/properties/{prop.id}/sheet",
        "photos": photos,
        "cover": cover,
        # Documentos solo para el admin por ahora (decisión del usuario 2026-12-18),
        # como el encargo: la plantilla no pinta el bloque si `show_documents` es False
        "show_documents": admin_view,
        "documents": prop.documents if admin_view else [],
        "max_photos": files_storage.MAX_PHOTOS_PER_PROPERTY,
        "max_documents": files_storage.MAX_DOCUMENTS_PER_PROPERTY,
        "max_per_upload": files_storage.MAX_FILES_PER_UPLOAD,
        "max_mb": files_storage.MAX_FILE_BYTES // (1024 * 1024),
        "photo_flashes": flashes["off-market-photos"],
        "document_flashes": flashes["off-market-documents"],
    }


# ---------------------------------------------------------------------------
# Marcas manuales del admin (PLAN_PROPIEDADES_MARCAS_GARAJE_CUOTAS.md D2, D3)
# ---------------------------------------------------------------------------

@router.post("/properties/{property_id}/flags")
async def update_property_flags(
    property_id: int,
    request: Request,
    garage_optional: bool = Form(False),
    installment_sale: bool = Form(False),
    db: Session = Depends(get_db),
):
    """Bloque «Marcas» del detalle: «Garaje opcional» y «Venta por cuotas».

    Solo el admin, sobre una propiedad de la empresa activa (del CRM u
    Off-Market). Cada marca que cambia se apunta en el historial con «Sí» /
    «No»; si no cambia ninguna, flash informativo y nada en el historial. Una
    casilla sin marcar no llega en el formulario: cuenta como False.
    """
    detail_url = f"/properties/{property_id}"
    if not is_admin(request.state.user):
        response = RedirectResponse(url=detail_url, status_code=303)
        set_flash(response, "error", "Solo el administrador puede marcar el garaje opcional o la venta por cuotas.")
        return response

    property_item = get_property_in_company(db, property_id, get_company_ids(request))
    if not property_item:
        response = RedirectResponse(url="/properties", status_code=303)
        set_flash(response, "error", "Propiedad no encontrada")
        return response

    new_values = {
        PropertyFlag.GARAGE_OPTIONAL: bool(garage_optional),
        PropertyFlag.INSTALLMENT_SALE: bool(installment_sale),
    }
    user_id = request.state.user.id
    logs = []
    for flag, new_value in new_values.items():
        old_value = bool(getattr(property_item, flag))
        if old_value == new_value:
            continue
        logs.append(PropertyChangeLog(
            property_id=property_item.id,
            field_name=flag,
            field_label=_FIELD_LABELS[flag],
            old_value=_yes_no(old_value),
            new_value=_yes_no(new_value),
            changed_by_id=user_id,
        ))
        setattr(property_item, flag, new_value)

    response = RedirectResponse(url=detail_url, status_code=303)
    if not logs:
        set_flash(response, "info", "Sin cambios en las características extra")
        return response

    try:
        db.add_all(logs)
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Error guardando las marcas de la propiedad: property_id=%s", property_id)
        response = RedirectResponse(url=detail_url, status_code=303)
        set_flash(response, "error", "Ocurrió un error al guardar las características extra")
        return response

    set_flash(response, "success", "Características extra guardadas")
    return response


# ---------------------------------------------------------------------------
# Revisión de la propiedad nueva por el captador (PLAN_REVISION_PROPIEDADES_NUEVAS.md §4.5)
# ---------------------------------------------------------------------------

def _review_redirect(property_id, category=None, message=None):
    response = RedirectResponse(url=property_review_service.review_url(property_id), status_code=303)
    if message:
        set_flash(response, category, message)
    return response


def _review_context(request: Request, db: Session, property_id: int):
    """(propiedad, revisión, acciones permitidas, es_admin) o una redirección con el error.

    La propiedad tiene que verse con las empresas de la petición: el admin, la
    activa; el agente, las suyas (vista unificada). Quién puede qué lo decide
    `property_review_service.can_review`.
    """
    user = request.state.user
    property_item = get_property_in_company(db, property_id, get_company_ids(request))
    if not property_item:
        response = RedirectResponse(url="/properties", status_code=303)
        set_flash(response, "error", "Propiedad no encontrada")
        return response
    review = property_review_service.review_for_property(db, property_item.id)
    if review is None:
        return _review_redirect(property_item.id, "error", "Esta propiedad no tiene revisión pendiente.")
    admin_view = bool(is_admin(user))
    agent = None if admin_view else get_agent_from_user(user, db)
    actions = property_review_service.can_review(review, user, agent, admin_view)
    return property_item, review, actions, admin_view


@router.post("/properties/{property_id}/review/ok")
async def review_mark_ok(property_id: int, request: Request, db: Session = Depends(get_db)):
    """«Todo correcto» del captador o «Marcar correcta» del admin (P4)."""
    context = _review_context(request, db, property_id)
    if isinstance(context, RedirectResponse):
        return context
    property_item, review, actions, admin_view = context
    if not actions["ok"]:
        return _review_redirect(property_item.id, "error", "No puedes marcar esta propiedad como revisada.")
    try:
        property_review_service.mark_ok(db, review, request.state.user, by_admin=admin_view and not actions["captador"])
    except ValueError as e:
        return _review_redirect(property_item.id, "error", str(e))
    message = f"«{property_item.title}» queda revisada y correcta"
    return _review_redirect(property_item.id, "success",
                            message + _matches_flash(db, property_item, request.state.user, admin_view))


def _matches_flash(db: Session, property_item, user, admin_view: bool) -> str:
    """Coletilla del flash del OK con los compradores compatibles que acaba de encontrar
    (PLAN_COMPRADORES_COMPATIBLES_PROPIEDAD_NUEVA.md). El agente que da el OK no
    recibe aviso de sus propios compradores (`notify` excluye al actor): se lo dice el flash."""
    try:
        if admin_view:
            count = property_match_service.matches_count_for_property(db, property_item)
            if not count:
                return ""
            who = "1 comprador encaja" if count == 1 else f"{count} compradores encajan"
            return f". {who} con ella: se ha avisado a sus agentes"
        agent = get_agent_from_user(user, db)
        count = property_match_service.matches_count_for_property(db, property_item, agent_id=agent.id) if agent else 0
        if not count:
            return ""
        who = "1 de tus compradores encaja" if count == 1 else f"{count} de tus compradores encajan"
        return f". {who} con ella"
    except Exception:
        logger.exception("No se pudieron contar los compradores compatibles de la propiedad %s", property_item.id)
        return ""


@router.post("/properties/{property_id}/review/issues")
async def review_flag_issues(property_id: int, request: Request, comment: str = Form(""),
                             db: Session = Depends(get_db)):
    """«Hay que revisar»: solo el captador, con comentario obligatorio (máx. 1000)."""
    context = _review_context(request, db, property_id)
    if isinstance(context, RedirectResponse):
        return context
    property_item, review, actions, _ = context
    if not actions["issues"]:
        return _review_redirect(property_item.id, "error", "Solo el captador puede pedir que se revise la ficha.")
    try:
        property_review_service.flag_issues(db, review, request.state.user, comment)
    except ValueError as e:
        return _review_redirect(property_item.id, "error", str(e))
    return _review_redirect(property_item.id, "success",
                            f"Enviado al administrador: revisará «{property_item.title}» y te avisará")


@router.post("/properties/{property_id}/review/fixed")
async def review_mark_fixed(property_id: int, request: Request, comment: str = Form(""),
                            db: Session = Depends(get_db)):
    """«Marcar como corregida»: solo el admin; vuelve al captador para el OK."""
    context = _review_context(request, db, property_id)
    if isinstance(context, RedirectResponse):
        return context
    property_item, review, actions, _ = context
    if not actions["fixed"]:
        return _review_redirect(property_item.id, "error", "Solo el administrador puede marcar la propiedad como corregida.")
    try:
        property_review_service.mark_fixed(db, review, request.state.user, comment)
    except ValueError as e:
        return _review_redirect(property_item.id, "error", str(e))
    return _review_redirect(property_item.id, "success",
                            f"«{property_item.title}» marcada como corregida; se ha avisado al captador")


# ---------------------------------------------------------------------------
# Compradores compatibles con una propiedad nueva
# (PLAN_COMPRADORES_COMPATIBLES_PROPIEDAD_NUEVA.md §4.5)
# ---------------------------------------------------------------------------

MATCHES_NOT_FOUND = "Propiedad no encontrada"
MATCHES_NONE_FOR_AGENT = "Ninguno de tus compradores encaja con esta propiedad"


def _matches_denied(url: str, message: str) -> RedirectResponse:
    response = RedirectResponse(url=url, status_code=302)
    set_flash(response, "error", message)
    return response


def _match_send_state(alert, prop, admin_view: bool, company_ids, locked_ids) -> dict:
    """Si se pinta «Enviar por WhatsApp» en la fila y, si no, por qué (§4.5).

    Misma regla que POST /alerts/{id}/send-property y la tarjeta de sugerencias:
    alerta abierta y de una empresa de la petición; el agente, solo las suyas
    y no bloqueadas por su cola; la propiedad con enlace web y el comprador
    con un teléfono válido para WhatsApp.
    """
    from app.core.phone import whatsapp_url
    from app.services.property_link import property_public_url

    if alert.status == AlertStatus.RESERVED:
        return {"can_send": False, "reason": "Comprador en reserva: retómalo para enviarle la propiedad"}
    if alert.status not in alert_view.OPEN_ALERT_STATUSES:
        return {"can_send": False, "reason": "Alerta cerrada"}
    if alert.company_id not in company_ids:
        name = alert.company.name if alert.company is not None else "la otra empresa"
        return {"can_send": False, "reason": f"Comprador de {name}: cambia de empresa para enviarla"}
    if not admin_view and alert.id in locked_ids:
        return {"can_send": False, "reason": "Gestiona antes los compradores anteriores de tu cola"}
    if not property_public_url(prop):
        return {"can_send": False, "reason": "Sin enlace web"}
    if whatsapp_url(alert.lead_phone) is None:
        return {"can_send": False, "reason": "Sin teléfono válido"}
    return {"can_send": True, "reason": None}


@router.get("/properties/{property_id}/matches", response_class=HTMLResponse)
async def property_matches(property_id: int, request: Request, db: Session = Depends(get_db)):
    """Compradores compatibles con una propiedad nueva (§4.5).

    Acceso: el admin si la propiedad es de su empresa activa (ve todos los
    cruces, de las dos empresas, agrupados por agente); el agente si lleva
    alguno de los compradores que encajan (solo ve los suyos; la propiedad
    puede ser de otra empresa: la página no enseña propietario ni dirección).
    Cada fila: comprador, teléfono, perfil, estado y etapa de la alerta, «Ver
    comprador» y «Enviar por WhatsApp» (POST a /alerts/{id}/send-property, que
    registra el `PROPIEDAD_ENVIADA` informativo) o el motivo de que no esté.
    """
    from app.web.routes.alerts import sent_dates

    user = request.state.user
    admin_view = bool(is_admin(user))
    company_ids = get_company_ids(request)
    prop = (
        db.query(Property)
        .options(joinedload(Property.company), joinedload(Property.agent))
        .filter(Property.id == property_id)
        .first()
    )
    if prop is None:
        return _matches_denied("/properties", MATCHES_NOT_FOUND)

    agent = None
    if admin_view:
        if prop.company_id not in company_ids:
            return _matches_denied("/properties", MATCHES_NOT_FOUND)
        matches = property_match_service.matches_for_property(db, prop)
        locked_ids = set()
    else:
        agent = get_agent_from_user(user, db)
        matches = property_match_service.matches_for_property(db, prop, agent_id=agent.id) if agent else []
        if not matches:
            return _matches_denied("/alerts", MATCHES_NONE_FOR_AGENT)
        locked_ids = alert_view.get_locked_alert_ids(agent.id, db, company_ids)

    rows = []
    for match in matches:
        alert = match.alert
        criteria = alert.buyer.search_criteria if alert.buyer is not None else None
        rows.append({
            "match": match,
            "alert": alert,
            "name": property_match_service.buyer_name(alert),
            "phone": alert.lead_phone,
            "criteria_summary": buyer_matching.criteria_summary(criteria),
            "stage": alert_view.current_stage(alert.follow_ups, alert_view.assignment_start(alert)),
            "sent_at": sent_dates(alert.follow_ups).get(prop.id),
            # «Ver comprador»: la alerta se abre con las empresas de la petición y
            # no si está bloqueada en la cola del agente
            "can_open": alert.company_id in company_ids and alert.id not in locked_ids,
            **_match_send_state(alert, prop, admin_view, company_ids, locked_ids),
        })

    # Admin: agrupados por agente (el orden ya viene por agente y comprador)
    groups = []
    for row in rows:
        agent_name = row["alert"].agent.name if row["alert"].agent else "Sin agente"
        if not groups or groups[-1]["agent_name"] != agent_name:
            groups.append({"agent_name": agent_name, "rows": []})
        groups[-1]["rows"].append(row)

    review = db.query(PropertyReview).filter(PropertyReview.property_id == prop.id).first()
    subtitle_parts = [
        prop.property_type,
        prop.city,
        (f"{prop.num_dormitorios} dorm." if prop.num_dormitorios is not None else None),
    ]

    return templates.TemplateResponse(
        request=request,
        name="properties/matches.html",
        context={
            "request": request,
            "current_user": user,
            "is_admin": admin_view,
            "property": prop,
            "review": review,
            "subtitle_parts": [p for p in subtitle_parts if p],
            "rows": rows,
            "groups": groups,
            "notified_agents": property_match_service.notified_agents_count(db, prop) if admin_view else None,
            # La ficha incluye datos del propietario: el admin, o el agente sobre las suyas
            "show_detail_link": admin_view or (agent is not None and prop.agent_id == agent.id
                                               and prop.company_id in company_ids),
            "back_url": f"/properties/{prop.id}" if admin_view else "/alerts",
        }
    )


@router.post("/properties/{property_id}/interactions/create")
async def create_interaction(
        property_id: int,
        request: Request,
        interaction_type: str = Form(...),
        contact_name: str = Form(""),
        phone: str = Form(""),
        source: str = Form(""),
        notes: str = Form(""),
        db: Session = Depends(get_db)
    ):

    current_user = request.state.user

    # Acción de la ficha: mismas empresas que la ficha (vista unificada)
    if not get_property_in_company(db, property_id, get_company_ids(request)):
        response = RedirectResponse(url="/properties", status_code=302)
        set_flash(response, "error", "Propiedad no encontrada")
        return response

    if not PropertyInteractionType.is_valid(interaction_type):
        logger.warning(
            "Tipo de interacción inválido: property_id=%s interaction_type=%s",
            property_id,
            interaction_type
        )
        response = RedirectResponse(url=f"/properties/{property_id}", status_code=302)
        set_flash(response, "error", "Tipo de actividad inválido")
        return response

    try:
        interaction = PropertyInteraction(
            property_id=property_id,
            interaction_type=interaction_type,
            contact_name=contact_name,
            phone=phone,
            source=source,
            notes=notes,
            created_by=current_user.id
        )

        db.add(interaction)
        db.commit()

        response = RedirectResponse(url=f"/properties/{property_id}", status_code=302)
        set_flash(response, "success", f"Actividad de tipo '{interaction_type}' registrada correctamente")
        return response

    except Exception:
        db.rollback()
        logger.exception(
            "Error registrando interacción: property_id=%s interaction_type=%s",
            property_id,
            interaction_type
        )
        response = RedirectResponse(url=f"/properties/{property_id}", status_code=302)
        set_flash(response, "error", "Ocurrió un error al registrar la actividad")
        return response

@router.post("/properties/{property_id}/generate-report")
async def generate_report(
        property_id: int,
    request: Request,
        db: Session = Depends(get_db)
    ):

    # Acción de la ficha: mismas empresas que la ficha (vista unificada)
    property_item = get_property_in_company(db, property_id, get_company_ids(request))

    if not property_item:
        response = RedirectResponse(url="/properties", status_code=302)
        set_flash(response, "error", "Propiedad no encontrada")
        return response

    report_data = PropertyMetricsService(db).report_data(property_item)

    try:
        ai_service = AIValuationService(db)
        ai_analysis = ai_service.generate_analysis(property_item, report_data)
        if ai_analysis:
            report_data["ai_valuation"] = ai_analysis.get("valuation")
            report_data["ai_observations"] = ai_analysis.get("observations")
            ai_service.update_property_fair_price(
                property_item,
                ai_analysis.get("valuation")
            )
            logger.info("Análisis de IA generado para propiedad %s", property_item.id)
        else:
            logger.warning(
                "No se pudo generar análisis de IA para propiedad %s",
                property_item.id
            )
    except Exception:
        logger.exception(
            "Error generando análisis de IA para informe manual: property_id=%s",
            property_item.id
        )

    reports_dir = Path("storage/reports")

    reports_dir.mkdir(parents=True, exist_ok=True)

    filename = f"reporte_propiedad_{property_id}_{datetime.utcnow().strftime('%Y%m%d%H%M%S')}.pdf"

    output_path = reports_dir / filename

    try:
        generate_property_report(property_item, report_data, str(output_path))

        report = Report(
            property_id=property_id,
            uploaded_by=None,
            report_type=ReportType.AUTOMATIC,
            filename=filename,
            filepath=str(output_path)
        )

        db.add(report)
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Error generando informe manual: property_id=%s", property_id)
        response = RedirectResponse(url=f"/properties/{property_id}", status_code=302)
        set_flash(response, "error", "No se pudo generar el informe")
        return response

    response = RedirectResponse(url=f"/properties/{property_id}", status_code=302)
    set_flash(response, "success", "Informe generado")
    return response


@router.get("/api/properties/last-update")
async def properties_last_update(
    request: Request,
    db: Session = Depends(get_db)
):
    """Última actividad sobre propiedades de las empresas de trabajo: precio, estado o cambio."""
    from app.services.company_scope import company_match
    from app.web.dependencies.company import get_api_user, resolve_company_ids_for_api

    # Las rutas /api no pasan por AuthMiddleware: resolver usuario y empresas aquí
    user = get_api_user(request, db)
    company_ids = resolve_company_ids_for_api(request, user, db) if user else []

    if not company_ids:
        return JSONResponse({"last_update": None})

    in_company = company_match(Property.company_id, company_ids)

    t1 = (
        db.query(func.max(PropertyPriceHistory.created_at))
        .join(Property, Property.id == PropertyPriceHistory.property_id)
        .filter(in_company).scalar()
    )
    t2 = (
        db.query(func.max(PropertyStatusHistory.created_at))
        .join(Property, Property.id == PropertyStatusHistory.property_id)
        .filter(in_company).scalar()
    )
    t3 = db.query(func.max(Property.market_entry_date)).filter(in_company).scalar()
    t4 = (
        db.query(func.max(PropertyChangeLog.created_at))
        .join(Property, Property.id == PropertyChangeLog.property_id)
        .filter(in_company).scalar()
    )

    candidates = [t for t in [t1, t2, t3, t4] if t is not None]
    result = max(candidates) if candidates else None

    return JSONResponse({
        "last_update": result.isoformat() if result else None
    })

