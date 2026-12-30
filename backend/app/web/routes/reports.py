from fastapi import APIRouter
from fastapi import Request
from fastapi import Depends
from fastapi import UploadFile
from fastapi import File
from fastapi import Form

from fastapi.responses import HTMLResponse
from fastapi.responses import RedirectResponse
from fastapi.responses import FileResponse

from app.web.template_env import templates

from sqlalchemy.orm import Session

from uuid import uuid4

import logging
import shutil
import os

from app.core.config import settings
from app.core.constants import ReportType
from app.db.deps import get_db

from app.models.report import Report
from app.models.property import Property
from app.services.whatsapp import send_report
from app.web.utils.flash import set_flash
from app.web.dependencies.auth import is_admin, get_agent_from_user
from app.web.dependencies.company import get_company_ids
from app.services.company_scope import (
    scope_reports,
    scope_properties,
    get_report_in_company,
    get_property_in_company,
)


router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/reports", response_class=HTMLResponse)
async def reports_page(
    request: Request,
    db: Session = Depends(get_db)
):

    current_user = request.state.user
    # Empresas de trabajo: la activa (admin, vista por empresa) o todas las del
    # agente en la vista unificada (PLAN_VISTA_UNIFICADA_AGENTES.md, fase D).
    # Un informe hereda la empresa de su propiedad.
    company_ids = get_company_ids(request)

    # Todo dentro de las empresas de trabajo.
    # Si es admin, mostrar todos los informes y propiedades
    # Si es agente, mostrar solo informes de sus propiedades
    # El selector para subir informes solo ofrece propiedades disponibles
    # y sin reservar (PLAN_PROPIEDADES_RESERVADAS.md D4);
    # el listado de informes ya subidos se mantiene completo.
    reports_query = scope_reports(db.query(Report), company_ids)
    properties_query = scope_properties(
        db.query(Property).filter(Property.in_market_clause()),
        company_ids
    )

    if is_admin(current_user):
        reports = reports_query.all()
        properties = properties_query.all()
    else:
        agent = get_agent_from_user(current_user, db)
        if agent:
            # Filtrar informes por propiedades del agente
            reports = reports_query.join(Property).filter(Property.agent_id == agent.id).all()
            properties = properties_query.filter(Property.agent_id == agent.id).all()
        else:
            reports = []
            properties = []

    return templates.TemplateResponse(
        request=request,
        name="reports/home.html",
        context={
            "request": request,
            "reports": reports,
            "properties": properties,
            "current_user": current_user
        }
    )


@router.post("/reports/upload")
async def upload_report(
    request: Request,
    property_id: int = Form(...),
    report_type: str = Form(...),
    notes: str = Form(...),
    report_file: UploadFile = File(...),
    send_whatsapp: str = Form(None),
    db: Session = Depends(get_db)
):

    current_user = request.state.user
    response = RedirectResponse(url="/reports", status_code=302)

    # La propiedad debe ser de una de las empresas de trabajo (el informe hereda la suya)
    if not get_property_in_company(db, property_id, get_company_ids(request)):
        set_flash(response, "error", "Propiedad no encontrada")
        return response

    if not ReportType.is_valid_upload(report_type):
        logger.warning(
            "Tipo de informe inválido al subir reporte: property_id=%s report_type=%s",
            property_id,
            report_type
        )
        set_flash(response, "error", "Tipo de informe inválido")
        return response

    extension = report_file.filename.split(".")[-1]

    unique_filename = f"{uuid4()}.{extension}"

    file_path = f"storage/reports/{unique_filename}"

    os.makedirs(
        "storage/reports",
        exist_ok=True
    )

    try:
        with open(file_path, "wb") as buffer:

            shutil.copyfileobj(
                report_file.file,
                buffer
            )

        report = Report(
            property_id=property_id,
            uploaded_by=current_user.id,
            report_type=report_type,
            filename=report_file.filename,
            filepath=file_path,
            notes=notes
        )

        db.add(report)

        db.commit()

    except Exception:
        db.rollback()
        logger.exception("Error subiendo informe: property_id=%s", property_id)
        set_flash(response, "error", "Ocurrió un error al subir el informe")
        return response

    if send_whatsapp:
        try:
            property_item = db.query(Property).filter(Property.id == property_id).first()

            if not property_item or not property_item.client or not property_item.client.phone:
                set_flash(response, "warning", "Informe subido, pero no se pudo enviar por WhatsApp: cliente sin teléfono")
                return response

            client_phone = property_item.client.phone

            logger.info(
                "Enviando informe subido por WhatsApp: report_id=%s property_id=%s",
                report.id,
                property_id
            )

            file_url = settings.public_url(report.filepath)

            send_report(
                phone=client_phone,
                file_url=file_url,
                caption="Reporte generado automáticamente"
            )

            set_flash(response, "success", "Informe subido y enviado por WhatsApp correctamente")
        except Exception:
            logger.exception(
                "Error enviando informe subido por WhatsApp: report_id=%s property_id=%s",
                report.id,
                property_id
            )
            set_flash(response, "warning", "Informe subido, pero ocurrió un error al enviar por WhatsApp")
    else:
        set_flash(response, "success", "Informe subido correctamente")

    return response

@router.get("/reports/download/{report_id}")
async def download_report(
    report_id: int,
    request: Request,
    db: Session = Depends(get_db)
):

    report = get_report_in_company(db, report_id, get_company_ids(request))

    if not report:
        response = RedirectResponse(url="/reports", status_code=302)
        set_flash(response, "error", "Informe no encontrado")
        return response

    if not os.path.exists(report.filepath):
        response = RedirectResponse(url="/reports", status_code=302)
        set_flash(response, "error", "Archivo del informe no encontrado en el servidor")
        return response

    return FileResponse(
        path=report.filepath,
        filename=report.filename,
        media_type="application/octet-stream"
    )

@router.post("/reports/delete/")
async def delete_report(
    request: Request,
    report_id: int = Form(...),
    db: Session = Depends(get_db)
):

    report = get_report_in_company(db, report_id, get_company_ids(request))

    response = RedirectResponse(url="/reports", status_code=302)

    if not report:
        set_flash(response, "error", "Informe no encontrado")
        return response

    try:
        if os.path.exists(report.filepath):
            os.remove(report.filepath)

        db.delete(report)
        db.commit()

        set_flash(response, "success", "Informe eliminado correctamente")
    except Exception:
        db.rollback()
        logger.exception("Error eliminando informe: report_id=%s", report_id)
        set_flash(response, "error", "Ocurrió un error al eliminar el informe")

    return response


@router.post("/reports/{report_id}/send-whatsapp")
async def send_report_whatsapp(
    request: Request,
    report_id: int,
    db: Session = Depends(get_db)
):

    redirect_url = request.headers.get("referer") or "/reports"
    response = RedirectResponse(url=redirect_url, status_code=302)

    report = get_report_in_company(db, report_id, get_company_ids(request))

    if not report:
        set_flash(response, "error", "Informe no encontrado")
        return response

    property_item = db.query(Property).filter(Property.id == report.property_id).first()

    if not property_item:
        set_flash(response, "error", "Propiedad asociada no encontrada")
        return response

    if not property_item.client or not property_item.client.phone:
        set_flash(response, "error", "El cliente no tiene un número de teléfono registrado")
        return response

    client_phone = property_item.client.phone

    file_url = settings.public_url(report.filepath)

    logger.info(
        "Enviando informe existente por WhatsApp: report_id=%s property_id=%s",
        report.id,
        property_item.id
    )

    try:
        send_report(
            phone=client_phone,
            file_url=file_url,
            caption="Reporte generado automáticamente"
        )
        set_flash(response, "success", f"Informe enviado por WhatsApp a {client_phone}")
    except Exception:
        logger.exception(
            "Error enviando informe existente por WhatsApp: report_id=%s property_id=%s",
            report.id,
            property_item.id
        )
        set_flash(response, "error", "Ocurrió un error al enviar el informe por WhatsApp")

    return response
