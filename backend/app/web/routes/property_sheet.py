"""Ficha comercial de una propiedad off-market, en PDF y en HTML
(PLAN_PROPIEDADES_OFF_MARKET.md §3.6, fase 4b; PLAN_OFF_MARKET_PESTANA_AGENTES.md D5 y §7).

- `GET /properties/{id}/sheet.pdf`: se genera al pedirla (no se guarda en disco) y se
  descarga como `Ficha-{ref}.pdf`.
- `GET /properties/{id}/sheet`: el mismo contenido como página de la app. Es lo que abre
  un agente al pinchar una off-market de otra inmobiliaria y la vista previa de lo que
  recibe el comprador.

Quién puede verlas (`sheet_property_for`, también para las fotos en `property_files.py`):
quien puede abrir la ficha completa (`get_property_in_company` con las empresas de la
petición) y, además, un agente la de una off-market no archivada de cualquier empresa
activa. Una propiedad que no se ve o que no es off-market → 404 en texto plano, como las
demás rutas off-market.

Ninguna lleva calle, CP, propietario, honorarios, exclusiva, notas ni documentos, y
ninguna dice que el inmueble es off-market ni «no publicado» (decisión 17).

Contacto (decisión 4 del boceto, `contact_agent_for`): si la abre un agente, él; si la
abre el admin, el captador de la propiedad; sin captador activo, solo la empresa (su
teléfono sale siempre).
"""
import logging
from datetime import datetime

from fastapi import APIRouter
from fastapi import Depends
from fastapi import Request
from fastapi.responses import HTMLResponse
from fastapi.responses import Response
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.constants import PropertyStatus
from app.db.deps import get_db
from app.models.property import Property
from app.services import property_sheet_generator as generator
from app.services.company_scope import get_property_in_company
from app.services.company_scope import get_visitable_property
from app.services.company_scope import scope_off_market_any_company
from app.services.company_service import branding_for
from app.services.property_sheet_generator import build_property_sheet
from app.services.property_sheet_generator import sheet_filename
from app.web.dependencies.auth import get_agent_from_user
from app.web.dependencies.auth import is_admin
from app.web.dependencies.company import get_company_ids
from app.web.template_env import templates

router = APIRouter()
logger = logging.getLogger(__name__)

NOT_FOUND_TEXT = "Propiedad no encontrada."
ERROR_TEXT = "No se pudo generar la ficha PDF. Inténtalo de nuevo."


def contact_agent_for(db: Session, prop, user):
    """Agente del bloque de contacto, o None (solo la empresa).

    Agente que descarga → él (si su usuario no tiene ficha de agente, el captador).
    Admin → el captador. Un agente de baja no sale nunca.
    """
    agent = None
    if user is not None and not is_admin(user):
        agent = get_agent_from_user(user, db)
    if agent is None:
        agent = prop.agent
    if agent is None or agent.is_active is False:
        return None
    return agent


def sheet_property_for(db: Session, property_id: int, company_ids, user):
    """Off-market cuya ficha comercial (PDF, HTML y sus fotos) puede ver `user`, o None.

    La que puede abrir (empresas de la petición) y, si es agente, también la de
    cualquier empresa activa mientras esté en cartera (Activa, Reservada o
    Pausada): las mismas que enseña la pestaña «Off-market» de Propiedades.
    Una Vendida, Retirada o archivada de otra empresa no se ve ni por URL.
    """
    prop = get_property_in_company(db, property_id, company_ids)
    if prop is not None:
        return prop if prop.is_off_market else None

    if is_admin(user) or get_agent_from_user(user, db) is None:
        return None
    return (
        scope_off_market_any_company(db.query(Property))
        .filter(Property.id == property_id, Property.status.in_(PropertyStatus.PORTFOLIO))
        .first()
    )


@router.get("/properties/{property_id}/sheet.pdf")
async def property_sheet_pdf(property_id: int, request: Request, db: Session = Depends(get_db)):
    user = getattr(request.state, "user", None)
    prop = sheet_property_for(db, property_id, get_company_ids(request), user)
    if prop is None:
        return HTMLResponse(NOT_FOUND_TEXT, status_code=404)

    agent = contact_agent_for(db, prop, user)
    # Carga en este hilo lo que el generador va a leer (la sesión no es de hilos)
    _ = (prop.company, prop.details, prop.files)
    try:
        pdf = await run_in_threadpool(
            build_property_sheet, prop, contact_agent=agent, company=prop.company, now=datetime.utcnow())
    except Exception:
        logger.exception("Error generando la ficha PDF de la propiedad off-market %s", prop.id)
        return HTMLResponse(ERROR_TEXT, status_code=500)

    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{sheet_filename(prop)}"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


def sheet_context(prop, agent, now) -> dict:
    """Contenido de la ficha HTML: el del PDF, con las mismas reglas del generador.

    A la plantilla no le llega la propiedad, solo esto: así no puede enseñar la calle, el
    propietario ni nada interno por descuido.
    """
    rating = generator.energy_rating_of(prop)
    cover = prop.cover_photo
    files_url = f"/properties/{prop.id}/files"
    return {
        "reference": generator.sheet_reference(prop),
        "headline": generator.headline(prop),
        "location": generator.location_parts(prop),
        "price": generator.price_text(prop),
        "price_per_m2": generator.price_per_m2_text(prop),
        "features": [{"shapes": generator.ICONS[name], "value": value, "label": label}
                     for name, value, label in generator.key_features(prop)],
        "description": (prop.description or "").strip(),
        "property_rows": generator.property_rows(prop),
        "extra_rows": generator.extra_rows(prop),
        "energy": generator.energy_text(prop),
        "energy_colors": generator.ENERGY_COLORS.get(rating),
        "photos": [{"id": photo.id, "url": f"{files_url}/{photo.id}"} for photo in prop.photos],
        "cover": {"id": cover.id, "url": f"{files_url}/{cover.id}"} if cover is not None else None,
        # El PDF lleva la portada y las siguientes hasta este tope
        "pdf_max_photos": generator.GALLERY_MAX_PHOTOS + 1,
        "no_photos_text": generator.NO_PHOTOS_TEXT,
        "contact": {"name": agent.name, "initials": generator.initials(agent.name), "phone": agent.phone,
                    "email": agent.email} if agent is not None else None,
        "brand": branding_for(prop.company),
        "legal": generator.legal_text(prop, branding_for(prop.company), now),
        "pdf_url": f"/properties/{prop.id}/sheet.pdf",
    }


@router.get("/properties/{property_id}/sheet", response_class=HTMLResponse)
async def property_sheet_page(property_id: int, request: Request, db: Session = Depends(get_db)):
    user = getattr(request.state, "user", None)
    company_ids = get_company_ids(request)
    prop = sheet_property_for(db, property_id, company_ids, user)
    if prop is None:
        return HTMLResponse(NOT_FOUND_TEXT, status_code=404)

    can_visit = get_visitable_property(db, prop.id, company_ids) is not None
    return templates.TemplateResponse(
        request=request,
        name="off_market/sheet.html",
        context={
            "request": request,
            "current_user": user,
            "sheet": sheet_context(prop, contact_agent_for(db, prop, user), datetime.utcnow()),
            # Ficha completa, solo en las empresas de trabajo (donde `property_detail` la abre)
            "detail_url": f"/properties/{prop.id}" if prop.company_id in company_ids else None,
            "visit_url": f"/visits/new/{prop.id}" if can_visit else None,
            "status": prop.status,
        },
    )
