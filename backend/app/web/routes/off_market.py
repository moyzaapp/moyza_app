"""Sección Off-Market: listado, alta y edición (PLAN_PROPIEDADES_OFF_MARKET.md §3.5, fase 2).

Solo el admin (D5) y siempre en su empresa activa (D3): una propiedad de otra
empresa, o una del CRM, no existe para estas rutas (404). Toda la lógica de
validación y escritura está en `app.services.off_market_service` (fase 1);
aquí solo se arma el formulario, se repinta con los errores junto a cada campo
y se redirige a la ficha de siempre (`/properties/{id}`).

- `GET /off-market`: listado con tarjetas «En cartera» / «Sin fotos» y buscador.
- `GET|POST /off-market/new` y `GET|POST /off-market/{id}/edit`: el mismo
  formulario de página completa (un solo `<form>` con cuatro secciones).
- `GET /off-market/owner-lookup`: JSON para el aviso «Ya existe» del propietario (D7).
"""
import logging
from decimal import Decimal

from fastapi import APIRouter
from fastapi import Depends
from fastapi import Query
from fastapi import Request
from fastapi.responses import HTMLResponse
from fastapi.responses import JSONResponse
from fastapi.responses import RedirectResponse
from sqlalchemy import or_
from sqlalchemy.orm import Session
from sqlalchemy.orm import joinedload

from app.core import geo
from app.core.constants import BusinessType
from app.core.constants import EnergyRating
from app.core.constants import ExteriorKind
from app.core.constants import FurnishedState
from app.core.constants import PhoneCountryCodes
from app.core.constants import PropertyFileKind
from app.core.constants import PropertyOrientation
from app.core.constants import PropertySource
from app.core.constants import PropertyStatus
from app.core.fees import fees_amount
from app.core.fees import fees_unit
from app.core.numbers import format_es_decimal
from app.core.phone import PHONE_ERROR_MESSAGE
from app.core.phone import PhoneValidationError
from app.core.phone import phone_display
from app.core.phone import phone_from_form
from app.db.deps import get_db
from app.models.agent import Agent
from app.models.client import Client
from app.models.property import Property
from app.models.property_file import PropertyFile
from app.services import buyer_matching
from app.services import off_market_service
from app.services.company_scope import get_property_in_company
from app.services.company_scope import scope_active_agents
from app.services.company_scope import scope_clients
from app.services.off_market_service import OffMarketError
from app.web.dependencies.auth import deny_if_not_admin
from app.web.dependencies.auth import is_admin
from app.web.dependencies.company import get_active_company
from app.web.template_env import templates
from app.web.utils.flash import set_flash

router = APIRouter()
logger = logging.getLogger(__name__)

NOT_FOUND_TEXT = "Propiedad off-market no encontrada en la empresa activa."

# Orden de los estados comerciales en el select de la edición (el del formulario de Propiedades)
STATUS_CHOICES = (
    PropertyStatus.ACTIVE, PropertyStatus.RESERVED, PropertyStatus.PAUSED,
    PropertyStatus.SOLD, PropertyStatus.WITHDRAWN, PropertyStatus.ARCHIVED,
)

# Sección del formulario de cada campo: para marcar en la barra de pasos las
# secciones con errores (§3.5, cuatro secciones ancladas)
SECTIONS = (
    ("inmueble", "Inmueble"),
    ("ubicacion", "Ubicación"),
    ("propietario", "Propietario y encargo"),
    ("agente", "Agente y descripción"),
)
_SECTION_OF = {
    **{name: "inmueble" for name in (
        "property_type", "business_type", "price", "moneda", "estado_inmueble", "situacion", "m2_utiles",
        "m2_construidos", "planta", "num_dormitorios", "num_banos_aseos", "num_salones", "num_terrazas",
        "num_armarios", "num_garaje_aparcam", "num_ascensores", "num_despachos", "num_locales", "year_built",
        "orientation", "heating", "has_air_conditioning", "furnished", "exterior", "has_pool", "has_garden",
        "has_storage", "community_fee", "ibi", "energy_rating", "form")},
    **{name: "ubicacion" for name in ("pais", "cod_postal", "city", "zona", "address", "ref_catastral")},
    **{name: "propietario" for name in (
        "client_id", "owner_phone", "owner_name", "owner_email", "fees", "exclusive", "exclusive_months",
        "llaves", "mandato_acuerdo", "internal_notes")},
    **{name: "agente" for name in ("agent_id", "description", "status")},
}

# Filtros del listado (tarjetas): '' toda la sección (sin archivadas)
LIST_FILTERS = ("cartera", "sin_fotos")


def _not_found() -> HTMLResponse:
    return HTMLResponse(NOT_FOUND_TEXT, status_code=404)


def _off_market_in_company(db: Session, property_id: int, company):
    """La propiedad off-market de la empresa activa, o None (otra empresa, del CRM o inexistente)."""
    prop = get_property_in_company(db, property_id, company.id)
    if prop is None or not prop.is_off_market:
        return None
    return prop


# ---------------------------------------------------------------------------
# Listado
# ---------------------------------------------------------------------------

@router.get("/off-market", response_class=HTMLResponse)
async def off_market_list(
    request: Request,
    filtro: str = Query(default=""),
    search: str = Query(default=""),
    db: Session = Depends(get_db),
):
    """Propiedades off-market de la empresa activa (§3.5): tarjetas, buscador y tabla."""
    denied = deny_if_not_admin(request, "/properties")
    if denied:
        return denied
    company = get_active_company(request)
    filtro = filtro if filtro in LIST_FILTERS else ""
    search = (search or "").strip()

    base = db.query(Property).filter(
        Property.company_id == company.id,
        Property.source == PropertySource.OFF_MARKET,
        Property.status != PropertyStatus.ARCHIVED,
    )
    in_portfolio = Property.status.in_(PropertyStatus.PORTFOLIO)
    has_photos = Property.id.in_(
        db.query(PropertyFile.property_id).filter(PropertyFile.kind == PropertyFileKind.PHOTO)
    )

    # Contadores sobre la cartera (Activa, Reservada y Pausada), como las tarjetas de Propiedades
    portfolio_count = base.filter(in_portfolio).count()
    no_photos_count = base.filter(in_portfolio, ~has_photos).count()

    query = base
    if filtro == "cartera":
        query = query.filter(in_portfolio)
    elif filtro == "sin_fotos":
        query = query.filter(in_portfolio, ~has_photos)

    if search:
        pattern = f"%{search}%"
        query = query.outerjoin(Client, Property.client_id == Client.id).filter(or_(
            Property.off_market_ref.ilike(pattern),
            Property.title.ilike(pattern),
            Property.address.ilike(pattern),
            Property.city.ilike(pattern),
            Property.zona.ilike(pattern),
            Client.name.ilike(pattern),
        ))

    properties = (
        query.options(joinedload(Property.agent))
        .order_by(Property.market_entry_date.desc().nullslast(), Property.id.desc())
        .all()
    )

    # Nº de fotos y portada de cada fila (fase 3): la marcada como portada o, si
    # no hay ninguna, la primera por orden (como `Property.cover_photo`)
    photo_counts, covers = {}, {}
    photo_rows = (
        db.query(PropertyFile.id, PropertyFile.property_id, PropertyFile.is_cover)
        .filter(PropertyFile.kind == PropertyFileKind.PHOTO,
                PropertyFile.property_id.in_([p.id for p in properties] or [-1]))
        .order_by(PropertyFile.property_id, PropertyFile.position, PropertyFile.id)
        .all()
    )
    for file_id, property_id, is_cover in photo_rows:
        photo_counts[property_id] = photo_counts.get(property_id, 0) + 1
        if is_cover or property_id not in covers:
            covers[property_id] = file_id

    return templates.TemplateResponse(
        request=request,
        name="off_market/list.html",
        context={
            "request": request,
            "current_user": request.state.user,
            "is_admin": True,
            "company_name": company.name,
            "properties": properties,
            "photo_counts": photo_counts,
            "covers": covers,
            "portfolio_count": portfolio_count,
            "no_photos_count": no_photos_count,
            "filtro": filtro,
            "search": search,
        },
    )


# ---------------------------------------------------------------------------
# Formulario (alta y edición)
# ---------------------------------------------------------------------------

def _num(value) -> str:
    """Número para un input de texto: '150000', '80,5' (sin miles: también lo lee extract_fields)."""
    if value is None or value == "":
        return ""
    return format_es_decimal(Decimal(str(value)), thousands=False)


def _bool(value) -> str:
    if value is None:
        return ""
    return "1" if value else "0"


def _values_from_property(prop) -> dict:
    """Valores del formulario para editar una propiedad off-market."""
    values = {
        "property_type": prop.property_type or "",
        "business_type": prop.business_type or "",
        "price": _num(prop.price),
        "moneda": prop.moneda or "EUR",
        "estado_inmueble": prop.estado_inmueble or "",
        "situacion": prop.situacion or "",
        "m2_utiles": _num(prop.m2_utiles),
        "m2_construidos": _num(prop.m2_construidos),
        "planta": prop.planta or "",
        "ref_catastral": prop.ref_catastral or "",
        "address": prop.address or "",
        "city": prop.city or "",
        "zona": prop.zona or "",
        "cod_postal": prop.cod_postal or "",
        "pais": prop.pais or geo.SPAIN,
        "llaves": prop.llaves or "",
        "mandato_acuerdo": prop.mandato_acuerdo or "",
        "description": prop.description or "",
        "agent_id": str(prop.agent_id or ""),
        "client_id": str(prop.client_id or ""),
        "status": prop.status or PropertyStatus.ACTIVE,
        # Casillas «Marcas de la app» (PLAN_PROPIEDADES_FORMULARIO_EDITAR.md D4)
        "garage_optional": "true" if prop.garage_optional else "",
        "installment_sale": "true" if prop.installment_sale else "",
        # Al editar, el propietario actual sale elegido en la lista
        "owner_mode": "list",
    }
    for name in ("num_dormitorios", "num_banos_aseos", "num_salones", "num_terrazas", "num_armarios",
                 "num_garaje_aparcam", "num_ascensores", "num_despachos", "num_locales"):
        value = getattr(prop, name)
        values[name] = "" if value is None else str(value)

    detail = prop.details
    if detail is not None:
        values.update({
            "year_built": "" if detail.year_built is None else str(detail.year_built),
            "orientation": detail.orientation or "",
            "heating": detail.heating or "",
            "furnished": detail.furnished or "",
            "exterior": detail.exterior or "",
            "community_fee": _num(detail.community_fee),
            "ibi": _num(detail.ibi),
            "energy_rating": detail.energy_rating or "",
            "fees": fees_amount(detail.fees) if detail.fees else "",
            "fees_unit": fees_unit(detail.fees) if detail.fees else "€",
            "exclusive": _bool(detail.exclusive),
            "exclusive_months": "" if detail.exclusive_months is None else str(detail.exclusive_months),
            "internal_notes": detail.internal_notes or "",
        })
        for name in ("has_air_conditioning", "has_pool", "has_garden", "has_storage"):
            values[name] = _bool(getattr(detail, name))
    return values


def _values_from_form(form) -> dict:
    """Lo enviado, tal cual, para repintar el formulario tras un error (nada se pierde)."""
    values = {key: (value if isinstance(value, str) else "") for key, value in form.items()}
    values.setdefault("owner_mode", "phone")
    return values


def _owner_phone_parts(values: dict) -> tuple:
    """(indicativo, número) del teléfono del propietario para repintar el campo con prefijo.

    Con «Otro…» el macro espera el indicativo escrito (como `_phone_check` de Propiedades).
    """
    code = (values.get("owner_phone_country_code") or "").strip() or None
    if code == PhoneCountryCodes.OTHER:
        code = (values.get("owner_phone_country_code_other") or "").strip().lstrip("+").strip() or None
    return code, values.get("owner_phone_number") or ""


def _location_choices(db: Session) -> dict:
    """Sugerencias de ubicación (D11) con el árbol del perfil del comprador.

    `buyer_matching.geo_options`: propiedades no archivadas de las dos empresas
    (`DISTINCT pais, cod_postal, city, zona`). Población y zona admiten texto
    nuevo: esto solo alimenta los `<datalist>`. Las zonas van por población
    (mapa para el JS) y juntan las de una población repetida en dos provincias.
    """
    tree = buyer_matching.geo_options(db)
    zones_by_city = buyer_matching.city_zones(tree)
    countries = list(tree)
    if geo.SPAIN not in countries:
        countries.insert(0, geo.SPAIN)
    cities = sorted(zones_by_city, key=lambda city: (geo.sort_key(city), city))
    return {"countries": countries, "cities": cities, "zones_by_city": zones_by_city}


def _form_context(request: Request, db: Session, company, prop=None, values=None, errors=None,
                  message=None) -> dict:
    editing = prop is not None
    values = dict(values if values is not None else (
        _values_from_property(prop) if editing else
        # Venta preseleccionada en el alta (decisión del usuario 2026-12-18): casi todas lo son
        {"pais": geo.SPAIN, "moneda": "EUR", "fees_unit": "€", "owner_mode": "phone",
         "business_type": BusinessType.VENTA}
    ))
    errors = dict(errors or {})

    clients = scope_clients(db.query(Client), company.id).order_by(Client.name).all()
    # Captador: activos de la empresa; al editar también el actual aunque esté de baja
    agents = scope_active_agents(db.query(Agent), company.id).order_by(Agent.name).all()
    if editing:
        if prop.agent is not None and prop.agent not in agents:
            agents = sorted([*agents, prop.agent], key=lambda a: a.name or "")
        if prop.client is not None and prop.client not in clients:
            clients = sorted([*clients, prop.client], key=lambda c: c.name or "")

    section_errors = {}
    for name in errors:
        section = _SECTION_OF.get(name, "inmueble")
        section_errors[section] = section_errors.get(section, 0) + 1

    owner_cc, owner_number = _owner_phone_parts(values)

    return {
        "request": request,
        "current_user": request.state.user,
        "is_admin": True,
        "company_name": company.name,
        "property": prop,
        "editing": editing,
        "action": f"/off-market/{prop.id}/edit" if editing else "/off-market/new",
        "values": values,
        "errors": errors,
        "error_message": message,
        "sections": SECTIONS,
        "section_errors": section_errors,
        "clients": clients,
        "agents": agents,
        "owner_phone_cc": owner_cc,
        "owner_phone_number": owner_number,
        "business_choices": [(value, value) for value in BusinessType.values()],
        "status_choices": [(s, s) for s in STATUS_CHOICES],
        "orientation_choices": [(k, PropertyOrientation.label(k)) for k in PropertyOrientation.values()],
        "furnished_choices": [(k, FurnishedState.label(k)) for k in FurnishedState.values()],
        "exterior_choices": [(k, ExteriorKind.label(k)) for k in ExteriorKind.values()],
        "energy_choices": [(k, EnergyRating.label(k)) for k in EnergyRating.values()],
        "yes_no": [("1", "Sí"), ("0", "No")],
        **_location_choices(db),
    }


def _render_form(request, db, company, prop=None, values=None, errors=None, message=None, status_code=200):
    return templates.TemplateResponse(
        request=request,
        name="off_market/form.html",
        context=_form_context(request, db, company, prop=prop, values=values, errors=errors, message=message),
        status_code=status_code,
    )


@router.get("/off-market/new", response_class=HTMLResponse)
async def off_market_new(request: Request, db: Session = Depends(get_db)):
    denied = deny_if_not_admin(request, "/properties")
    if denied:
        return denied
    return _render_form(request, db, get_active_company(request))


@router.post("/off-market/new")
async def off_market_create(request: Request, db: Session = Depends(get_db)):
    """Alta (D3, D4): en la empresa activa; errores de validación junto a cada campo (400)."""
    denied = deny_if_not_admin(request, "/properties")
    if denied:
        return denied
    company = get_active_company(request)
    form = await request.form()
    try:
        prop = off_market_service.create(db, company, request.state.user, form)
    except OffMarketError as error:
        return _render_form(request, db, company, values=_values_from_form(form), errors=error.field_errors,
                            message=error.message, status_code=400)
    except Exception:
        logger.exception("Error dando de alta una propiedad off-market en %s", company.code)
        return _render_form(request, db, company, values=_values_from_form(form),
                            message="No se pudo guardar la propiedad. Inténtalo de nuevo.", status_code=500)

    # Registro de actividad con el id de la nueva (activity_log_view: «Creó una propiedad off-market»)
    request.state.activity_path = f"/off-market/new/{prop.id}"
    # A la ficha, al bloque off-market: lo siguiente es subir las fotos (fase 3)
    response = RedirectResponse(url=f"/properties/{prop.id}#off-market", status_code=303)
    set_flash(response, "success", f"Propiedad {prop.title} creada · sube las fotos")
    return response


@router.get("/off-market/owner-lookup")
async def owner_lookup(
    request: Request,
    phone_country_code: str | None = Query(default=None),
    phone_number: str | None = Query(default=None),
    phone_country_code_other: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    """¿Existe ya un cliente con ese teléfono? (D7, aviso «Ya existe» del formulario).

    Busca en todos los clientes (de cualquier empresa: si es de la otra, el alta
    lo añade a la activa) con el teléfono canónico, como el alta
    (`off_market_service.find_owner_by_phone`). Solo admin.

    JSON: `found`, `error` (teléfono no válido), y si existe `id`, `name`,
    `phone` (para mostrar), `companies` (nombres) e `in_company` (es ya de la
    empresa activa: «Usar este» puede elegirlo directamente).
    """
    if not is_admin(getattr(request.state, "user", None)):
        return JSONResponse({"found": False, "error": "No tienes permisos para esta consulta."}, status_code=403)
    company = get_active_company(request)

    number = (phone_number or "").strip()
    if not number:
        return JSONResponse({"found": False, "error": None})
    try:
        phone = phone_from_form(phone_country_code, number, other_code=phone_country_code_other)
    except PhoneValidationError as error:
        return JSONResponse({"found": False, "error": str(error) or PHONE_ERROR_MESSAGE})
    if not phone:
        return JSONResponse({"found": False, "error": PHONE_ERROR_MESSAGE})

    client = off_market_service.find_owner_by_phone(db, phone)
    if client is None:
        return JSONResponse({"found": False, "error": None, "phone": phone_display(phone)})
    companies = sorted(client.companies, key=lambda c: c.id)
    return JSONResponse({
        "found": True,
        "error": None,
        "id": client.id,
        "name": client.name,
        "phone": phone_display(client.phone or phone),
        "companies": [c.name for c in companies],
        "in_company": any(c.id == company.id for c in companies),
    })


@router.get("/off-market/{property_id}/edit", response_class=HTMLResponse)
async def off_market_edit(property_id: int, request: Request, db: Session = Depends(get_db)):
    denied = deny_if_not_admin(request, "/properties")
    if denied:
        return denied
    company = get_active_company(request)
    prop = _off_market_in_company(db, property_id, company)
    if prop is None:
        return _not_found()
    return _render_form(request, db, company, prop=prop)


@router.post("/off-market/{property_id}/edit")
async def off_market_update(property_id: int, request: Request, db: Session = Depends(get_db)):
    """Edición: nunca cambia empresa, origen ni referencia (lo garantiza el servicio)."""
    denied = deny_if_not_admin(request, "/properties")
    if denied:
        return denied
    company = get_active_company(request)
    prop = _off_market_in_company(db, property_id, company)
    if prop is None:
        return _not_found()
    form = await request.form()
    try:
        off_market_service.update(db, prop, form, request.state.user)
    except OffMarketError as error:
        return _render_form(request, db, company, prop=prop, values=_values_from_form(form),
                            errors=error.field_errors, message=error.message, status_code=400)
    except Exception:
        logger.exception("Error editando la propiedad off-market %s", property_id)
        return _render_form(request, db, company, prop=prop, values=_values_from_form(form),
                            message="No se pudieron guardar los cambios. Inténtalo de nuevo.", status_code=500)

    response = RedirectResponse(url=f"/properties/{prop.id}", status_code=303)
    set_flash(response, "success", f"Propiedad {prop.title} actualizada")
    return response
