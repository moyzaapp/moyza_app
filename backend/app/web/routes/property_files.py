"""Fotos y documentos de las propiedades off-market (PLAN_PROPIEDADES_OFF_MARKET.md §3.4, fase 3).

Los archivos viven en `storage/off_market` pero nunca se sirven por
`/storage` (AuthMiddleware da 404): solo por estas rutas, que comprueban quién
puede verlos.

- `GET /properties/{id}/files/{file_id}` (`?size=thumb` para la miniatura de
  una foto): quien puede abrir la ficha, con la misma regla que
  `property_detail` (`get_property_in_company` con las empresas de la
  petición: el admin, la activa; el agente con vista unificada, las suyas).
  Un agente ve también las fotos de una off-market no archivada de otra
  empresa: son las de su ficha comercial (`sheet_property_for`,
  PLAN_OFF_MARKET_PESTANA_AGENTES.md F1).
  Fotos `inline`; documentos como descarga (`attachment`) con su nombre
  original y, por ahora, solo para el admin (un agente recibe 404).
- `POST /properties/{id}/files` (campo `kind` photo|document, `files` múltiple),
  `POST …/files/{file_id}/delete`, `POST …/files/{file_id}/cover`,
  `POST …/files/reorder`: solo el admin (D5), en su empresa activa.

Una propiedad que no es off-market (o no se ve, o el archivo es de otra) → 404
en texto plano, como las rutas de `/off-market`. Un agente que intenta
escribir vuelve a la ficha con el flash de siempre (`deny_if_not_admin`). El
resultado de cada acción vuelve a la ficha, al bloque de fotos o de
documentos, con un flash que ese bloque pinta en su sitio
(`target="off-market-photos"` / `"off-market-documents"`): qué archivo falló y por qué.
"""
import logging
from pathlib import Path

from fastapi import APIRouter
from fastapi import Depends
from fastapi import Query
from fastapi import Request
from fastapi.responses import FileResponse
from fastapi.responses import HTMLResponse
from fastapi.responses import JSONResponse
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.constants import PropertyFileKind
from app.db.deps import get_db
from app.services import property_files_service as files_service
from app.services import property_files_storage as storage
from app.services.company_scope import get_property_in_company
from app.services.property_files_service import PropertyFilesError
from app.web.dependencies.auth import deny_if_not_admin
from app.web.dependencies.auth import is_admin
from app.web.dependencies.company import get_active_company
from app.web.dependencies.company import get_company_ids
from app.web.routes.property_sheet import sheet_property_for
from app.web.utils.flash import set_flash

router = APIRouter()
logger = logging.getLogger(__name__)

NOT_FOUND_TEXT = "Archivo no encontrado."
# Ancla del bloque en la ficha y `target` del flash (lo pinta ese bloque, no base.html)
ANCHORS = {
    PropertyFileKind.PHOTO: "off-market-photos",
    PropertyFileKind.DOCUMENT: "off-market-documents",
}


def _not_found() -> HTMLResponse:
    return HTMLResponse(NOT_FOUND_TEXT, status_code=404)


def _back(property_id: int, kind: str | None, category: str | None = None, message: str | None = None,
          details=None) -> RedirectResponse:
    anchor = ANCHORS.get(kind, ANCHORS[PropertyFileKind.PHOTO])
    response = RedirectResponse(url=f"/properties/{property_id}#{anchor}", status_code=303)
    if message:
        set_flash(response, category, message, target=anchor, details=details)
    return response


def _wants_json(request: Request) -> bool:
    return request.headers.get("x-requested-with", "").lower() == "fetch"


def _writable_property(request: Request, db: Session, property_id: int):
    """(propiedad, None) si el admin puede escribir; si no, (None, respuesta)."""
    denied = deny_if_not_admin(request, f"/properties/{property_id}")
    if denied:
        return None, denied
    prop = get_property_in_company(db, property_id, get_active_company(request).id)
    if prop is None or not prop.is_off_market:
        return None, _not_found()
    return prop, None


# ---------------------------------------------------------------------------
# Ver / descargar
# ---------------------------------------------------------------------------

@router.get("/properties/{property_id}/files/{file_id}")
async def property_file(
    property_id: int,
    file_id: int,
    request: Request,
    size: str = Query(default=""),
    db: Session = Depends(get_db),
):
    user = getattr(request.state, "user", None)
    company_ids = get_company_ids(request)
    prop = sheet_property_for(db, property_id, company_ids, user)
    if prop is None:
        return _not_found()
    file = files_service.get_file(db, prop.id, file_id)
    if file is None:
        return _not_found()

    is_photo = file.kind == PropertyFileKind.PHOTO
    # Los documentos (nota simple, contrato, DNI…) son solo del admin por ahora
    # (decisión del usuario 2026-12-18, PLAN_PROPIEDADES_OFF_MARKET.md fase 3):
    # para un agente no existen, como el encargo (D8)
    if not is_photo and not is_admin(user):
        return _not_found()
    relative = file.thumb_path if (is_photo and size == "thumb" and file.thumb_path) else file.stored_path
    path = storage.absolute_path(relative)
    if path is None or not path.is_file():
        logger.warning("Archivo off-market %s de la propiedad %s sin archivo en disco: %s",
                       file.id, prop.id, relative)
        return _not_found()

    headers = {"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"}
    if is_photo:
        # Siempre JPEG tras procesarla: el nombre lleva .jpg aunque se subiera un PNG
        filename = f"{Path(file.original_name).stem or 'foto'}.jpg"
        if prop.company_id not in company_ids:
            # De otra empresa: el nombre original puede llevar la calle o al propietario
            filename = f"foto-{file.id}.jpg"
        return FileResponse(path, media_type="image/jpeg", filename=filename,
                            content_disposition_type="inline", headers=headers)
    return FileResponse(path, media_type=file.content_type, filename=file.original_name,
                        content_disposition_type="attachment", headers=headers)


# ---------------------------------------------------------------------------
# Escribir (solo admin)
# ---------------------------------------------------------------------------

@router.post("/properties/{property_id}/files")
async def upload_property_files(property_id: int, request: Request, db: Session = Depends(get_db)):
    prop, response = _writable_property(request, db, property_id)
    if response:
        return response
    form = await request.form()
    kind = (form.get("kind") or "").strip()
    if not PropertyFileKind.is_valid(kind):
        return _back(prop.id, None, "error", "Tipo de archivo no válido.")
    try:
        # Pillow tarda unos segundos con 10 fotos grandes: en un hilo, para no parar
        # el bucle del worker (y con él al resto de usuarios) mientras tanto
        result = await run_in_threadpool(files_service.upload, db, prop, kind, form.getlist("files"),
                                         request.state.user)
    except PropertyFilesError as error:
        return _back(prop.id, kind, "error", str(error))
    except Exception:
        logger.exception("Error subiendo archivos a la propiedad off-market %s", prop.id)
        return _back(prop.id, kind, "error", "No se pudieron guardar los archivos. Inténtalo de nuevo.")

    if result.saved:
        # Registro de actividad: «Subió fotos / documentos a una propiedad off-market»
        folder = "photos" if kind == PropertyFileKind.PHOTO else "documents"
        request.state.activity_path = f"/properties/{prop.id}/files/{folder}"
    category, message, details = result.summary()
    return _back(prop.id, kind, category, message, details)


@router.post("/properties/{property_id}/files/reorder")
async def reorder_property_files(property_id: int, request: Request, db: Session = Depends(get_db)):
    """Orden de las fotos: `order` (ids separados por comas, el JS de las flechas)
    o `file_id` + `direction` up/down (sin JS). Con `X-Requested-With: fetch`
    responde JSON en vez de redirigir."""
    prop, response = _writable_property(request, db, property_id)
    if response:
        if _wants_json(request):
            status = 404 if response.status_code == 404 else 403
            return JSONResponse({"ok": False, "error": "No tienes permisos para esta acción."}, status_code=status)
        return response
    form = await request.form()
    raw_order = (form.get("order") or "").strip()
    try:
        if raw_order:
            files_service.reorder(db, prop, order=[v for v in raw_order.split(",") if v.strip()])
        else:
            try:
                file_id = int(form.get("file_id") or "")
            except ValueError:
                file_id = None
            files_service.reorder(db, prop, file_id=file_id, direction=(form.get("direction") or "").strip())
    except PropertyFilesError as error:
        if _wants_json(request):
            return JSONResponse({"ok": False, "error": str(error)}, status_code=400)
        return _back(prop.id, PropertyFileKind.PHOTO, "error", str(error))
    except Exception:
        logger.exception("Error ordenando las fotos de la propiedad off-market %s", prop.id)
        if _wants_json(request):
            return JSONResponse({"ok": False, "error": "No se pudo guardar el orden."}, status_code=500)
        return _back(prop.id, PropertyFileKind.PHOTO, "error", "No se pudo guardar el orden. Inténtalo de nuevo.")

    if _wants_json(request):
        return JSONResponse({"ok": True})
    return _back(prop.id, PropertyFileKind.PHOTO)


@router.post("/properties/{property_id}/files/{file_id}/cover")
async def set_property_cover(property_id: int, file_id: int, request: Request, db: Session = Depends(get_db)):
    prop, response = _writable_property(request, db, property_id)
    if response:
        return response
    file = files_service.get_file(db, prop.id, file_id)
    if file is None:
        return _not_found()
    try:
        files_service.set_cover(db, prop, file)
    except PropertyFilesError as error:
        return _back(prop.id, file.kind, "error", str(error))
    except Exception:
        logger.exception("Error cambiando la portada de la propiedad off-market %s", prop.id)
        return _back(prop.id, PropertyFileKind.PHOTO, "error", "No se pudo cambiar la portada. Inténtalo de nuevo.")
    return _back(prop.id, PropertyFileKind.PHOTO, "success", "Portada cambiada")


@router.post("/properties/{property_id}/files/{file_id}/delete")
async def delete_property_file(property_id: int, file_id: int, request: Request, db: Session = Depends(get_db)):
    prop, response = _writable_property(request, db, property_id)
    if response:
        return response
    file = files_service.get_file(db, prop.id, file_id)
    if file is None:
        return _not_found()
    kind, name = file.kind, file.original_name
    try:
        files_service.delete(db, prop, file)
    except Exception:
        logger.exception("Error borrando el archivo %s de la propiedad off-market %s", file_id, prop.id)
        return _back(prop.id, kind, "error", "No se pudo borrar el archivo. Inténtalo de nuevo.")
    # Registro de actividad: «Borró una foto / un documento de una propiedad off-market»
    folder = "photos" if kind == PropertyFileKind.PHOTO else "documents"
    request.state.activity_path = f"/properties/{prop.id}/{folder}/{file_id}/delete"
    message = "Foto borrada" if kind == PropertyFileKind.PHOTO else f"Documento «{name}» borrado"
    return _back(prop.id, kind, "success", message)
