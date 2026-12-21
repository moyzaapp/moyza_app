"""Ficha comercial en PDF de una propiedad off-market (PLAN_PROPIEDADES_OFF_MARKET.md §3.6, fase 4b).

`GET /properties/{id}/sheet.pdf`: la descargan el admin y el agente que pueden abrir
la ficha (misma regla que `property_detail`: `get_property_in_company` con las
empresas de la petición). Una propiedad que no se ve o que no es off-market → 404
en texto plano, como las demás rutas off-market. Se genera al pedirla (no se guarda
en disco) y se descarga como `Ficha-{ref}.pdf`.

Contacto del PDF (decisión 4 del boceto, `contact_agent_for`): si descarga un agente,
él; si descarga el admin, el captador de la propiedad; sin captador activo, solo la
empresa (su teléfono sale siempre).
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

from app.db.deps import get_db
from app.services.company_scope import get_property_in_company
from app.services.property_sheet_generator import build_property_sheet
from app.services.property_sheet_generator import sheet_filename
from app.web.dependencies.auth import get_agent_from_user
from app.web.dependencies.auth import is_admin
from app.web.dependencies.company import get_company_ids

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


@router.get("/properties/{property_id}/sheet.pdf")
async def property_sheet_pdf(property_id: int, request: Request, db: Session = Depends(get_db)):
    prop = get_property_in_company(db, property_id, get_company_ids(request))
    if prop is None or not prop.is_off_market:
        return HTMLResponse(NOT_FOUND_TEXT, status_code=404)

    agent = contact_agent_for(db, prop, getattr(request.state, "user", None))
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
