"""
Hojas de visita en borrador (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §E).

- Alta con «Guardar y firmar después» (`action=draft`): queda en `draft`, no
  avisa a nadie y vuelve al listado con «Hoja guardada como borrador». Con
  «Guardar y firmar» sigue a la vista previa, también sin avisar.
- El aviso al captador y al acompañante sale al guardar la firma, una sola
  vez (evento de auditoría `signed_notified`); el alta antigua sin ficha
  (`completed` directo) avisa al completar.
- Listado: badge «Borrador», «Continuar», filtro `estado` y KPI «Borradores»
  del agente. La edición de un borrador lo muestra «Sin firmar» y puede
  guardarlo sin pasar por la vista previa.
- Métricas: solo `signed` y `completed` cuentan (`counted_visits_filter`), por
  `created_at`; la firma de un borrador de un período congelado lo recalcula.

Contra la base de datos real en una transacción que se deshace al terminar
(fixtures de tests/test_visits_cross_company.py; se omiten sin conexión).

    docker exec moyza_backend python -m pytest tests/test_visit_drafts.py -q
"""
import asyncio
from datetime import datetime
from datetime import timedelta

import pytest

from app.core.constants import VisitStatus
from tests.test_alert_search import _flash
from tests.test_unified_view_properties import _request
from tests.test_visits_cross_company import ctx  # noqa: F401  (fixture)
from tests.test_visits_cross_company import db  # noqa: F401  (fixture)

VISITOR = "PYTEST-BORRADOR CLIENTE"


def _html(response):
    return response.body.decode("utf-8")


def _form(name=VISITOR, **extra):
    return {"visitor_name": name, "phone_country_code": "34", "phone_number": "600000001",
            "purchase_fees": "2500", "notes": "nota interna", "generate_sheet": "true", **extra}


def _create(ctx, user, prop, cookie_company=None, **extra):
    from app.web.routes.visits import create_visit
    request = _request(ctx, user, f"/visits/create/{prop.id}", "POST", form=_form(**extra),
                       cookie_company=cookie_company)
    return asyncio.run(create_visit(prop.id, request, db=ctx.db))


def _visit(ctx, name=VISITOR):
    from app.models.property_visit import PropertyVisit
    return ctx.db.query(PropertyVisit).filter_by(visitor_name=name).one_or_none()


def _notifications(ctx, visit):
    from app.models.notification import Notification
    return (
        ctx.db.query(Notification)
        .filter(Notification.entity_type == "visit", Notification.entity_id == visit.id)
        .order_by(Notification.id)
        .all()
    )


def _events(ctx, visit, event_type):
    from app.models.visit_audit_log import VisitAuditLog
    return ctx.db.query(VisitAuditLog).filter_by(visit_id=visit.id, event_type=event_type).count()


def _new_visit(ctx, status, agent=None, companion=None, prop=None, name=VISITOR, created_at=None):
    from app.models.property_visit import PropertyVisit
    prop = prop or ctx.props.moes
    visit = PropertyVisit(property_id=prop.id, company_id=ctx.moyza.id, visitor_name=name,
                          phone="34600000002", purchase_fees="2500", notes="nota",
                          agent_id=(agent or ctx.mia).id,
                          companion_agent_id=companion.id if companion else None,
                          visit_status=status)
    if created_at is not None:
        visit.created_at = created_at
    ctx.db.add(visit)
    ctx.db.flush()
    ctx.db.refresh(visit)
    return visit


def _sign(ctx, visit, user, monkeypatch):
    """POST /api/v1/visits/{id}/save-signature sin cookies ni imagen real."""
    import app.api.v1.endpoints.visits as api
    import app.services.signature_service as signature_service

    monkeypatch.setattr(api, "_visit_for_api", lambda request, db, visit_id: (visit, user))
    monkeypatch.setattr(signature_service, "validate_signature_not_empty", lambda data, min_variance=0: (True, None))
    monkeypatch.setattr(signature_service, "save_signature_to_file",
                        lambda signature_base64, visit_id: ("firma.png", "/no/existe/firma.png"))
    visit.data_consent_accepted = True
    ctx.db.flush()
    request = _request(ctx, user, f"/api/v1/visits/{visit.id}/save-signature", "POST")
    return asyncio.run(api.save_signature(visit.id, api.SaveSignatureRequest(signature_data="x"), request, db=ctx.db))


# ---------------------------------------------------------------------------
# Constantes
# ---------------------------------------------------------------------------

def test_estados_y_filtro():
    from app.services.visit_agents import LOCKED_VISIT_STATUSES
    from app.web.routes.visits import UNSIGNED_VISIT_STATUSES

    assert VisitStatus.UNSIGNED == ("draft", "preview") == UNSIGNED_VISIT_STATUSES
    assert VisitStatus.COUNTED == ("signed", "completed") == LOCKED_VISIT_STATUSES
    assert VisitStatus.label("draft") == "Borrador" and VisitStatus.label("signed") == "Firmada"
    assert [VisitStatus.normalize_filter(v) for v in ("borrador", "firmada", "", "otra", None)] == [
        "borrador", "firmada", "todas", "todas", "todas"]


# ---------------------------------------------------------------------------
# Alta
# ---------------------------------------------------------------------------

def test_formulario_con_los_dos_botones(ctx):
    from app.web.routes.visits import new_visit
    request = _request(ctx, ctx.users.mia, f"/visits/new/{ctx.props.moes.id}")
    html = _html(asyncio.run(new_visit(ctx.props.moes.id, request, db=ctx.db)))
    assert 'name="action" value="sign"' in html and ">Guardar y firmar</button>" in html
    assert 'name="action" value="draft"' in html and "Guardar y firmar después" in html
    # El primario va primero: es el que envía la tecla Intro
    assert html.index('value="sign"') < html.index('value="draft"')


def test_alta_en_borrador_no_avisa_y_vuelve_al_listado(ctx):
    response = _create(ctx, ctx.users.mia, ctx.props.moes, action="draft",
                       visit_mode="acompanado", companion_agent_id=str(ctx.vera.id))
    assert response.status_code == 302 and response.headers["location"] == "/visits"
    assert _flash(response)["message"] == "Hoja guardada como borrador"
    visit = _visit(ctx)
    assert visit.visit_status == VisitStatus.DRAFT and visit.is_unsigned
    # Ni el captador (Teo) ni la acompañante (Vera) se enteran todavía
    assert _notifications(ctx, visit) == []
    assert _events(ctx, visit, "draft_created") == 1 and _events(ctx, visit, "draft_saved") == 1


def test_guardar_y_firmar_va_a_la_vista_previa_sin_avisar(ctx):
    response = _create(ctx, ctx.users.mia, ctx.props.moes, action="sign")
    assert response.status_code == 302 and response.headers["location"].startswith("/visits/preview/")
    visit = _visit(ctx)
    assert visit.visit_status == VisitStatus.DRAFT
    assert _notifications(ctx, visit) == [] and _events(ctx, visit, "draft_saved") == 0


def test_alta_externa_en_borrador(ctx):
    from app.web.routes.visits import create_external_visit
    form = _form(action="draft", external_address="Calle Externa 1", external_city="Jaén",
                 external_property_type="Piso", external_business_type="Venta", external_price="100.000",
                 external_source="Particular")
    request = _request(ctx, ctx.users.mia, "/visits/create-external", "POST", form=form)
    response = asyncio.run(create_external_visit(request, db=ctx.db))
    assert response.status_code == 302 and response.headers["location"] == "/visits"
    visit = _visit(ctx)
    assert visit.is_external and visit.visit_status == VisitStatus.DRAFT


def test_alta_antigua_sin_ficha_avisa_al_completar(ctx):
    response = _create(ctx, ctx.users.mia, ctx.props.moes, generate_sheet="false")
    assert response.status_code == 302
    visit = _visit(ctx)
    assert visit.visit_status == VisitStatus.COMPLETED
    assert [(n.user_id, n.kind) for n in _notifications(ctx, visit)] == [
        (ctx.users.teo.id, "visit_on_my_property")]
    assert _events(ctx, visit, "signed_notified") == 1


# ---------------------------------------------------------------------------
# Firma
# ---------------------------------------------------------------------------

def test_firmar_avisa_una_sola_vez(ctx, monkeypatch):
    from app.models.notification import Notification
    visit = _new_visit(ctx, VisitStatus.PREVIEW, companion=ctx.vera)

    _sign(ctx, visit, ctx.users.mia, monkeypatch)
    assert visit.visit_status == VisitStatus.SIGNED
    notified = sorted((n.user_id, n.kind) for n in _notifications(ctx, visit))
    assert notified == sorted([(ctx.users.teo.id, "visit_on_my_property"),
                               (ctx.users.vera.id, "visit_as_companion")])
    # Mismos textos que el aviso al crear de antes
    titles = {n.kind: n.title for n in _notifications(ctx, visit)}
    assert titles["visit_on_my_property"] == "PYTEST-CRUZ MIA visitó tu inmueble"
    assert titles["visit_as_companion"] == "PYTEST-CRUZ MIA registró una visita contigo como acompañante"
    assert _events(ctx, visit, "signed_notified") == 1

    # Leídos (para que el antiduplicado de 24 h no lo tape) y otra firma: nada nuevo
    ctx.db.query(Notification).filter(Notification.entity_id == visit.id).update(
        {Notification.read_at: datetime.utcnow()}, synchronize_session=False)
    ctx.db.flush()
    _sign(ctx, visit, ctx.users.mia, monkeypatch)
    assert len(_notifications(ctx, visit)) == 2
    assert _events(ctx, visit, "signed_notified") == 1


def test_firmar_un_borrador_de_un_periodo_congelado_lo_recalcula(ctx, monkeypatch):
    from app.core.constants import PeriodType
    from app.models.agent_performance_report import AgentPerformanceReport

    june = (datetime(2025, 6, 1), datetime(2025, 6, 30, 23, 59, 59))
    visit = _new_visit(ctx, VisitStatus.PREVIEW, created_at=datetime(2025, 6, 10, 10))
    report = AgentPerformanceReport(agent_id=ctx.mia.id, company_id=ctx.moyza.id, period_type=PeriodType.MONTHLY,
                                    period_start=june[0], period_end=june[1], hojas_visita=0,
                                    is_locked=True, locked_at=datetime(2025, 7, 1), contacts_all_companies=True)
    ctx.db.add(report)
    ctx.db.flush()

    _sign(ctx, visit, ctx.users.mia, monkeypatch)
    ctx.db.refresh(report)
    assert report.hojas_visita == 1


# ---------------------------------------------------------------------------
# Listado, filtro y KPI
# ---------------------------------------------------------------------------

def _list(ctx, user, estado="", filtro="", cookie_company=None):
    from app.web.routes.visits import visits_page
    request = _request(ctx, user, "/visits", cookie_company=cookie_company)
    return asyncio.run(visits_page(request, filtro=filtro, estado=estado, db=ctx.db))


def test_listado_badge_continuar_filtro_y_kpi(ctx):
    draft = _new_visit(ctx, VisitStatus.DRAFT, name="PYTEST-BORRADOR UNO")
    preview = _new_visit(ctx, VisitStatus.PREVIEW, name="PYTEST-BORRADOR DOS")
    signed = _new_visit(ctx, VisitStatus.COMPLETED, name="PYTEST-BORRADOR FIRMADA")

    response = _list(ctx, ctx.users.mia)
    html = _html(response)
    assert {draft, preview, signed} <= set(response.context["visits"])
    # Badge «Borrador» ámbar (con punto) en las dos sin firmar
    assert html.count('<span class="w-1.5 h-1.5 rounded-full bg-amber-500" aria-hidden="true"></span>Borrador') == 2
    assert f'href="/visits/preview/{draft.id}"' in html and f'href="/visits/preview/{preview.id}"' in html
    assert f'href="/visits/preview/{signed.id}"' not in html
    # Un borrador se continúa, no se genera su PDF sin firmar
    assert f"/visits/{draft.id}/generate-pdf" not in html
    # KPI «Borradores» con sus dos hojas sin firmar y enlace al filtro
    assert response.context["draft_count"] == 2
    assert 'href="/visits?estado=borrador"' in html and "Hojas tuyas sin firmar por el cliente" in html

    drafts = _list(ctx, ctx.users.mia, estado="borrador").context["visits"]
    assert set(drafts) == {draft, preview}
    signed_only = _list(ctx, ctx.users.mia, estado="firmada").context["visits"]
    assert set(signed_only) == {signed}
    # Las pestañas de tipo conservan el estado
    tabs = _list(ctx, ctx.users.mia, estado="borrador").context["visit_filter_tabs"]
    assert tabs[1][2] == "/visits?filtro=externas&estado=borrador"


def test_kpi_solo_con_borradores_propios(ctx):
    _new_visit(ctx, VisitStatus.COMPLETED)
    response = _list(ctx, ctx.users.mia)
    assert response.context["draft_count"] == 0
    assert "Hojas tuyas sin firmar" not in _html(response)
    # El captador ve el borrador de otro en su propiedad, pero no cuenta en su KPI
    _new_visit(ctx, VisitStatus.DRAFT, name="PYTEST-BORRADOR AJENO")
    response = _list(ctx, ctx.users.teo, cookie_company="MOES")
    assert response.context["draft_count"] == 0


def test_listado_sin_borradores_con_el_filtro(ctx):
    _new_visit(ctx, VisitStatus.COMPLETED)
    html = _html(_list(ctx, ctx.users.mia, estado="borrador"))
    assert "No hay hojas en borrador" in html


# ---------------------------------------------------------------------------
# Edición del borrador
# ---------------------------------------------------------------------------

def _update(ctx, user, visit, **extra):
    from app.web.routes.visits import update_visit
    form = {"visitor_name": visit.visitor_name, "phone_country_code": "34", "phone_number": "600000002",
            "purchase_fees": "2500", "notes": "nota", "agent_id": str(visit.agent_id), **extra}
    request = _request(ctx, user, f"/visits/update/{visit.id}", "POST", form=form)
    return asyncio.run(update_visit(visit.id, request, db=ctx.db))


def test_editar_un_borrador_cambia_agentes_y_sigue_en_borrador(ctx):
    visit = _new_visit(ctx, VisitStatus.DRAFT)

    response = _update(ctx, ctx.users.mia, visit, visit_mode="acompanado",
                       companion_agent_id=str(ctx.vera.id), action="draft")
    assert response.headers["location"] == "/visits"
    assert _flash(response)["message"] == "Hoja guardada como borrador"
    ctx.db.refresh(visit)
    assert visit.companion_agent_id == ctx.vera.id and visit.visit_status == VisitStatus.DRAFT

    # «Guardar y firmar»: a la vista previa (el estado lo cambia la vista previa, no la edición)
    response = _update(ctx, ctx.users.mia, visit)
    assert response.headers["location"] == f"/visits/preview/{visit.id}"
    ctx.db.refresh(visit)
    assert visit.visit_status == VisitStatus.DRAFT and visit.companion_agent_id is None


def test_firmada_ignora_action_draft(ctx):
    visit = _new_visit(ctx, VisitStatus.COMPLETED)
    response = _update(ctx, ctx.users.mia, visit, action="draft")
    assert response.headers["location"] == "/visits"
    assert _flash(response)["message"] == "Visita actualizada correctamente"
    ctx.db.refresh(visit)
    assert visit.visit_status == VisitStatus.COMPLETED


def test_edicion_de_un_borrador_avisa_sin_firmar(ctx):
    from app.web.routes.visits import edit_visit
    visit = _new_visit(ctx, VisitStatus.PREVIEW)
    html = _html(asyncio.run(edit_visit(visit.id, _request(ctx, ctx.users.mia, "/visits/edit"), db=ctx.db)))
    assert "Sin firmar: el cliente aún no ha firmado" in html
    assert f'href="/visits/preview/{visit.id}"' in html and "Continuar y firmar" in html
    assert 'name="action" value="draft"' in html

    visit.visit_status = VisitStatus.COMPLETED
    ctx.db.flush()
    html = _html(asyncio.run(edit_visit(visit.id, _request(ctx, ctx.users.mia, "/visits/edit"), db=ctx.db)))
    assert "Sin firmar" not in html and 'value="draft"' not in html


# ---------------------------------------------------------------------------
# Métricas: solo las firmadas
# ---------------------------------------------------------------------------

def test_contadores_ignoran_borradores_y_cuentan_firmadas(ctx):
    from app.core import business_week
    from app.services.dashboard_service import DashboardService
    from app.services.performance_report_service import PerformanceReportService

    now = datetime.utcnow()
    start = business_week.week_start_containing(now)
    end = start + timedelta(days=7)
    for index, status in enumerate((VisitStatus.DRAFT, VisitStatus.PREVIEW, VisitStatus.SIGNED, VisitStatus.COMPLETED)):
        _new_visit(ctx, status, companion=ctx.vera, name=f"PYTEST-BORRADOR {index}", created_at=start + timedelta(hours=1))

    dashboard = DashboardService(ctx.db, ctx.moyza.id)
    weekly = dashboard._weekly_visits([ctx.mia.id, ctx.vera.id], start, end)
    assert weekly[(ctx.mia.id, start)] == 2 and weekly[(ctx.vera.id, start)] == 2
    assert dashboard._visit_counts([ctx.mia.id, ctx.vera.id], start, end) == {ctx.mia.id: 2, ctx.vera.id: 2}
    # El KPI del equipo es de la empresa: las otras visitas de la semana pesan igual antes y después
    before = dashboard._company_visit_count(start, end)
    _new_visit(ctx, VisitStatus.DRAFT, name="PYTEST-BORRADOR EXTRA", created_at=start + timedelta(hours=2))
    assert dashboard._company_visit_count(start, end) == before

    perf = PerformanceReportService(ctx.db, ctx.moyza.id)
    assert perf.calculate_metrics(ctx.mia.id, start, end)["hojas_visita"] == 2
    # La lupa enseña las mismas que cuenta
    rows = perf.indicator_rows("hojas_visita", ctx.mia.id, start, end)
    assert sorted(row["status"] for row in rows) == ["completed", "signed"]


def test_feed_del_inicio_sin_borradores(ctx):
    from app.services.dashboard_service import DashboardService
    draft = _new_visit(ctx, VisitStatus.DRAFT, name="PYTEST-BORRADOR FEED")
    feed = DashboardService(ctx.db, ctx.moyza.id).activity_feed()
    assert not any(e["kind"] == "visit" and "PYTEST-BORRADOR FEED" in e["text"] for e in feed)
    draft.visit_status = VisitStatus.SIGNED
    ctx.db.flush()
    feed = DashboardService(ctx.db, ctx.moyza.id).activity_feed()
    assert any(e["kind"] == "visit" and "PYTEST-BORRADOR FEED" in e["text"] for e in feed)
