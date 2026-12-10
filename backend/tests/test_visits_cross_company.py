"""
Visitas a propiedades de cualquier empresa (PLAN_VISITAS_OTRA_EMPRESA.md,
fase E de PLAN_VISTA_UNIFICADA_AGENTES.md).

- Selector: "Mis propiedades" y una sección por empresa activa (también las
  que no son del usuario), con distintivo; la calle de una propiedad de otra
  empresa solo para quien pertenece a ella o el admin.
- Alta: un agente solo de MOYZA registra una visita a una propiedad de MOES
  PREMIUM; la visita queda en MOYZA y el principal se valida contra MOYZA.
  Un agente en las dos elige la empresa de la visita.
- Ficha PDF y vista previa con la marca de la visita y la línea "Inmueble
  comercializado por {empresa de la propiedad}".
- La empresa de la propiedad la ve en solo lectura (ficha de la propiedad y
  /visits). "Hojas de visita" es por agente, de cualquier empresa
  (PLAN_HOJAS_VISITA_POR_AGENTE.md): cuenta a cada agente que participó, y
  los snapshots congelados se recalculan al cambiar los agentes o borrarla.
- El admin con selector, sin cambios.

Contra la base de datos real en una transacción que se deshace al terminar
(como tests/test_unified_view_properties.py; se omiten sin conexión).

    docker exec moyza_backend python -m pytest tests/test_visits_cross_company.py -q
"""
import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest

from tests.test_alert_search import _flash
from tests.test_unified_view_properties import _request

MIA_EMAIL = "pytest.cruzada.mia@example.com"      # solo MOYZA
TEO_EMAIL = "pytest.cruzada.teo@example.com"      # solo MOES (captador)
VERA_EMAIL = "pytest.cruzada.vera@example.com"    # MOYZA y MOES


@pytest.fixture
def db():
    from sqlalchemy.orm import Session
    from app.db.session import engine
    try:
        connection = engine.connect()
    except Exception as e:  # pragma: no cover - depende del entorno
        pytest.skip(f"Sin base de datos: {e}")
    transaction = connection.begin()
    session = Session(bind=connection, autoflush=False, join_transaction_mode="create_savepoint")
    yield session
    session.close()
    transaction.rollback()
    connection.close()


@pytest.fixture
def ctx(db):
    from app.models.agent import Agent
    from app.models.company import Company
    from app.models.property import Property
    from app.models.role import Role
    from app.models.user import User

    moyza = db.query(Company).filter_by(code="MOYZA").one()
    moes = db.query(Company).filter_by(code="MOES").one()
    agent_role = db.query(Role).filter(Role.name.ilike("agent")).first()
    admin = (
        db.query(User).join(Role, Role.id == User.role_id)
        .filter(Role.name.ilike("admin"), User.is_active.isnot(False)).order_by(User.id).first()
    )
    if agent_role is None or admin is None:
        pytest.skip("Faltan roles o un admin en la base de datos")

    def agent(name, email, *companies):
        item = Agent(name=name, email=email)
        item.companies.extend(companies)
        return item

    def user(email, *companies):
        item = User(email=email, full_name=email.split("@")[0], hashed_password="x", role_id=agent_role.id,
                    is_active=True, company_switch_enabled=False, primary_company_id=companies[0].id)
        item.companies.extend(companies)
        return item

    mia = agent("PYTEST-CRUZ MIA", MIA_EMAIL, moyza)
    teo = agent("PYTEST-CRUZ TEO", TEO_EMAIL, moes)
    vera = agent("PYTEST-CRUZ VERA", VERA_EMAIL, moyza, moes)
    users = SimpleNamespace(mia=user(MIA_EMAIL, moyza), teo=user(TEO_EMAIL, moes), vera=user(VERA_EMAIL, moyza, moes))
    db.add_all([mia, teo, vera, users.mia, users.teo, users.vera])
    db.flush()

    def prop(title, company, owner, address, status="Activa"):
        item = Property(title=title, company_id=company.id, agent_id=owner.id, business_type="Venta",
                        status=status, price=999999999, city="Jaén", zona="Centro", address=address)
        db.add(item)
        return item

    props = SimpleNamespace(
        moes=prop("PYTEST-CRUZ ATICO MOES", moes, teo, "Calle Secreta Moes 7"),
        moes_paused=prop("PYTEST-CRUZ PAUSADA MOES", moes, teo, "Calle Pausada Moes 8", status="Pausada"),
        moyza=prop("PYTEST-CRUZ PISO MOYZA", moyza, mia, "Calle Mia Moyza 1"),
    )
    db.flush()
    for item in (users.mia, users.teo, users.vera):
        db.refresh(item)
    return SimpleNamespace(db=db, moyza=moyza, moes=moes, admin=admin, mia=mia, teo=teo, vera=vera,
                           users=users, props=props)


@pytest.fixture(autouse=True)
def no_side_effects(monkeypatch):
    """Sin auditoría (no es el objeto de estos tests)."""
    import app.services.visit_audit_service as audit
    monkeypatch.setattr(audit, "log_visit_event", lambda **k: None)


def _html(response):
    return response.body.decode("utf-8")


def _select(ctx, user, cookie_company=None):
    from app.web.routes.visits import select_property
    request = _request(ctx, user, "/visits/select-property", cookie_company=cookie_company)
    return asyncio.run(select_property(request, db=ctx.db))


def _new(ctx, user, prop, cookie_company=None):
    from app.web.routes.visits import new_visit
    request = _request(ctx, user, f"/visits/new/{prop.id}", cookie_company=cookie_company)
    return asyncio.run(new_visit(prop.id, request, db=ctx.db))


def _create(ctx, user, prop, cookie_company=None, name="PYTEST-CRUZ VISITANTE", **extra):
    from app.web.routes.visits import create_visit
    form = {"visitor_name": name, "phone_country_code": "34", "phone_number": "600000001",
            "purchase_fees": "2500", "notes": "nota interna", "generate_sheet": "true", **extra}
    request = _request(ctx, user, f"/visits/create/{prop.id}", "POST", form=form, cookie_company=cookie_company)
    return asyncio.run(create_visit(prop.id, request, db=ctx.db))


def _visit(ctx, name="PYTEST-CRUZ VISITANTE"):
    from app.models.property_visit import PropertyVisit
    return ctx.db.query(PropertyVisit).filter_by(visitor_name=name).one_or_none()


def _section(response, title):
    for section in response.context["sections"]:
        if section["title"] == title:
            return section
    raise AssertionError(f"Sin sección {title}: {[s['title'] for s in response.context['sections']]}")


# ---------------------------------------------------------------------------
# Selector de propiedad
# ---------------------------------------------------------------------------

def test_selector_con_una_seccion_por_empresa(ctx):
    response = _select(ctx, ctx.users.mia)
    html = _html(response)
    titles = [s["title"] for s in response.context["sections"]]
    assert titles == ["Mis propiedades", "Otras propiedades de MOYZA", "Propiedades de MOES PREMIUM"]
    assert ctx.props.moyza in _section(response, "Mis propiedades")["properties"]
    moes = _section(response, "Propiedades de MOES PREMIUM")
    assert ctx.props.moes in moes["properties"]
    # De la otra empresa, solo el inventario activo
    assert ctx.props.moes_paused not in moes["properties"]
    # Distintivo y calle oculta (Mia no pertenece a MOES): ni se pinta ni se busca
    assert 'title="Propiedad de MOES PREMIUM"' in html
    assert moes["show_street"] is False
    assert "Calle Secreta Moes" not in html and "calle secreta moes" not in html
    assert "La visita se registra en MOYZA" in html


def test_selector_calle_visible_para_quien_pertenece_y_admin(ctx):
    response = _select(ctx, ctx.users.vera)
    titles = [s["title"] for s in response.context["sections"]]
    assert titles == ["Mis propiedades", "Otras propiedades de MOYZA", "Otras propiedades de MOES PREMIUM"]
    assert "Calle Secreta Moes 7" in _html(response)

    response = _select(ctx, ctx.admin, cookie_company="MOYZA")
    titles = [s["title"] for s in response.context["sections"]]
    assert titles == ["Propiedades de MOYZA", "Propiedades de MOES PREMIUM"]
    assert "Calle Secreta Moes 7" in _html(response)


# ---------------------------------------------------------------------------
# Alta cruzada
# ---------------------------------------------------------------------------

def test_formulario_avisa_de_la_propiedad_de_otra_empresa(ctx):
    response = _new(ctx, ctx.users.mia, ctx.props.moes)
    assert response.status_code == 200
    html = _html(response)
    assert "Propiedad de <span class=\"font-medium\">MOES PREMIUM</span>: la visita se registra en" in html
    assert '<span class="font-medium" id="crossCompanyVisitName">MOYZA</span>' in html
    # Calle oculta, sin select de empresa (Mia solo está en MOYZA) y "Volver" al selector
    assert "Calle Secreta Moes" not in html
    assert 'name="visit_company_id"' not in html
    assert "Volver a seleccionar propiedad" in html


def test_agente_de_moyza_registra_visita_a_propiedad_de_moes(ctx, monkeypatch):
    import app.web.routes.visits as visits_routes
    notified = []
    monkeypatch.setattr(visits_routes, "notify_visit_signed_once", lambda db, visit, **k: notified.append(visit))

    response = _create(ctx, ctx.users.mia, ctx.props.moes)
    assert response.status_code == 302 and "/visits/preview/" in response.headers["location"]
    visit = _visit(ctx)
    assert visit.company_id == ctx.moyza.id and visit.property.company_id == ctx.moes.id
    assert visit.agent_id == ctx.mia.id and visit.is_cross_company
    # El aviso al captador sale al firmar, no al crear (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §E;
    # la firma lo cubre tests/test_visit_drafts.py)
    assert notified == []


def test_pausada_de_otra_empresa_no_se_visita(ctx):
    response = _create(ctx, ctx.users.mia, ctx.props.moes_paused)
    assert _flash(response)["message"] == "Propiedad no encontrada"
    assert response.headers["location"] == "/visits/select-property"
    assert _visit(ctx) is None


def test_agente_en_dos_empresas_elige_la_empresa_de_la_visita(ctx, monkeypatch):
    import app.web.routes.visits as visits_routes
    monkeypatch.setattr(visits_routes, "notify_visit_signed_once", lambda *a, **k: [])

    response = _new(ctx, ctx.users.vera, ctx.props.moes)
    html = _html(response)
    assert 'name="visit_company_id"' in html
    assert f'<option value="{ctx.moyza.id}" selected>MOYZA</option>' in html   # la principal
    assert 'id="crossCompanyNotice"' in html

    _create(ctx, ctx.users.vera, ctx.props.moes, visit_company_id=str(ctx.moes.id), name="PYTEST-CRUZ EN MOES")
    assert _visit(ctx, "PYTEST-CRUZ EN MOES").company_id == ctx.moes.id
    _create(ctx, ctx.users.vera, ctx.props.moes, name="PYTEST-CRUZ EN MOYZA")
    assert _visit(ctx, "PYTEST-CRUZ EN MOYZA").company_id == ctx.moyza.id


def test_admin_con_selector_registra_en_la_activa(ctx, monkeypatch):
    import app.web.routes.visits as visits_routes
    monkeypatch.setattr(visits_routes, "notify_visit_signed_once", lambda *a, **k: [])

    # El principal tiene que ser de la empresa de la visita (MOYZA), no de la propiedad
    response = _create(ctx, ctx.admin, ctx.props.moes, cookie_company="MOYZA", agent_id=str(ctx.teo.id))
    assert _flash(response)["message"] == "El agente de la visita no pertenece a MOYZA"
    assert _visit(ctx) is None

    response = _create(ctx, ctx.admin, ctx.props.moes, cookie_company="MOYZA", agent_id=str(ctx.mia.id))
    assert response.status_code == 302
    assert _visit(ctx).company_id == ctx.moyza.id

    # Con su propia empresa activa, como siempre
    _create(ctx, ctx.admin, ctx.props.moyza, cookie_company="MOYZA", agent_id=str(ctx.mia.id),
            name="PYTEST-CRUZ PROPIA")
    visit = _visit(ctx, "PYTEST-CRUZ PROPIA")
    assert visit.company_id == ctx.moyza.id and not visit.is_cross_company


def test_pestana_de_otra_empresa_con_registrar_visita(ctx):
    """La tabla de solo lectura "Propiedades de {otra empresa}" lleva el
    botón "Registrar visita" junto al título (sin columna nueva)."""
    from tests.test_unified_view_properties import _properties

    response, html = _properties(ctx, ctx.users.mia, tab="other_company", company_id=ctx.moes.id)
    assert any(r["id"] == ctx.props.moes.id for r in response.context["other_properties"])
    assert f'href="/visits/new/{ctx.props.moes.id}"' in html
    assert f'aria-label="Registrar visita en {ctx.props.moes.title}"' in html


# ---------------------------------------------------------------------------
# Ficha y vista previa (fase C)
# ---------------------------------------------------------------------------

@pytest.fixture
def cross_visit(ctx):
    """Visita de Mia (MOYZA) a la propiedad de Teo (MOES), sin firmar."""
    from app.models.property_visit import PropertyVisit
    visit = PropertyVisit(property_id=ctx.props.moes.id, company_id=ctx.moyza.id, visitor_name="PYTEST-CRUZ CLIENTE",
                          phone="34600000002", purchase_fees="2500", notes="nota", agent_id=ctx.mia.id,
                          visit_status="draft")
    ctx.db.add(visit)
    ctx.db.flush()
    ctx.db.refresh(visit)
    return visit


@pytest.fixture
def signed_cross_visit(ctx, cross_visit):
    """La misma visita ya firmada: solo las firmadas cuentan en las métricas y el
    feed del Inicio (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §E)."""
    cross_visit.visit_status = "completed"
    ctx.db.flush()
    return cross_visit


def test_preview_con_marca_de_la_visita_y_comercializado_por(ctx, cross_visit):
    from app.web.routes.visits import preview_visit
    response = asyncio.run(preview_visit(cross_visit.id, _request(ctx, ctx.users.mia, "/visits/preview"), db=ctx.db))
    assert response.status_code == 200
    html = _html(response)
    assert "FICHA DE VISITA INMOBILIARIA MOYZA" in html
    assert "en calidad de representante de la agencia inmobiliaria MOYZA" in html
    assert "Inmueble comercializado por MOES PREMIUM" in html
    # El documento lleva la dirección completa aunque Mia no vea la calle en la app
    assert "Calle Secreta Moes 7" in html


def test_pdf_con_marca_de_la_visita_y_comercializado_por(ctx, cross_visit, tmp_path):
    pypdf = pytest.importorskip("pypdf")
    from app.services.visit_sheet_generator import generate_visit_sheet

    output = tmp_path / "ficha.pdf"
    generate_visit_sheet(property_item=cross_visit.property, visit=cross_visit, agent=cross_visit.signing_agent,
                         output_path=str(output))
    text = " ".join(page.extract_text() for page in pypdf.PdfReader(str(output)).pages)
    text = " ".join(text.split())
    assert "FICHA DE VISITA INMOBILIARIA MOYZA" in text
    assert "agencia inmobiliaria MOYZA" in text
    assert "Inmueble comercializado por MOES PREMIUM" in text
    assert "Calle Secreta Moes 7" in text


def test_ficha_de_visita_propia_sin_linea_de_comercializacion(ctx):
    from app.models.property_visit import PropertyVisit
    from app.web.routes.visits import preview_visit
    visit = PropertyVisit(property_id=ctx.props.moes.id, company_id=ctx.moes.id, visitor_name="PYTEST-CRUZ PROPIA",
                          phone="34600000003", purchase_fees="2500", notes="n", agent_id=ctx.teo.id,
                          visit_status="draft")
    ctx.db.add(visit)
    ctx.db.flush()
    response = asyncio.run(preview_visit(visit.id, _request(ctx, ctx.users.teo, "/visits/preview"), db=ctx.db))
    html = _html(response)
    assert "FICHA DE VISITA INMOBILIARIA MOES PREMIUM" in html
    assert "comercializado por" not in html


# ---------------------------------------------------------------------------
# Visibilidad para la empresa de la propiedad (fase C)
# ---------------------------------------------------------------------------

def test_admin_de_moes_ve_la_visita_en_la_ficha_de_la_propiedad(ctx, cross_visit):
    from app.web.routes.properties import property_detail
    request = _request(ctx, ctx.admin, f"/properties/{ctx.props.moes.id}", cookie_company="MOES")
    response = asyncio.run(property_detail(ctx.props.moes.id, request, db=ctx.db))
    html = _html(response)
    assert cross_visit in response.context["visits_registered"]
    assert "PYTEST-CRUZ CLIENTE" in html
    assert 'title="Visita registrada en MOYZA (solo lectura)"' in html
    # Sin generar ni enviar la ficha de una visita ajena
    assert f"/visits/{cross_visit.id}/generate-pdf" not in html


def test_admin_de_moes_la_ve_en_visitas_en_solo_lectura(ctx, cross_visit):
    from app.web.routes.visits import edit_visit
    from app.web.routes.visits import visits_page
    request = _request(ctx, ctx.admin, "/visits", cookie_company="MOES")
    response = asyncio.run(visits_page(request, db=ctx.db))
    html = _html(response)
    assert cross_visit in response.context["visits"]
    assert 'title="Visita registrada en MOYZA (solo lectura)"' in html
    assert f'href="/visits/edit/{cross_visit.id}"' not in html
    assert f'value="{cross_visit.id}"' not in html                        # sin borrar
    assert f"/visits/{cross_visit.id}/generate-pdf" not in html
    # Editar por URL tampoco
    response = asyncio.run(edit_visit(cross_visit.id, _request(ctx, ctx.admin, "/visits/edit", cookie_company="MOES"),
                                      db=ctx.db))
    assert _flash(response)["message"] == "Visita no encontrada"


def test_descarga_de_la_ficha_para_la_empresa_de_la_propiedad(ctx, cross_visit):
    from app.web.routes.visits import download_visit_sheet
    cross_visit.visit_sheet_filepath = "/no/existe/ficha.pdf"
    ctx.db.flush()

    def download(user, cookie_company=None):
        request = _request(ctx, user, "/visits/download", cookie_company=cookie_company)
        return _flash(asyncio.run(download_visit_sheet(cross_visit.id, request, db=ctx.db)))["message"]

    # La visita existe para las dos empresas (falta el archivo, no la visita)
    assert download(ctx.admin, "MOES") == "Archivo de ficha de visita no existe"
    assert download(ctx.users.mia) == "Archivo de ficha de visita no existe"


def test_agente_de_moyza_ve_su_visita_con_el_distintivo_de_la_propiedad(ctx, cross_visit):
    from app.web.routes.visits import visits_page
    response = asyncio.run(visits_page(_request(ctx, ctx.users.mia, "/visits"), db=ctx.db))
    html = _html(response)
    assert cross_visit in response.context["visits"]
    assert 'title="Propiedad de MOES PREMIUM"' in html
    assert f'href="/visits/edit/{cross_visit.id}"' in html        # es suya: la gestiona
    assert f'href="/properties/{ctx.props.moes.id}"' not in html  # la ficha de MOES no se abre
    assert "(solo lectura)" not in html


def test_feed_del_inicio_con_distintivo(ctx, signed_cross_visit):
    cross_visit = signed_cross_visit
    from app.services.dashboard_service import DashboardService

    def event(company):
        feed = DashboardService(ctx.db, company.id).activity_feed()
        return next(e for e in feed if e["kind"] == "visit" and "PYTEST-CRUZ CLIENTE" in e["text"])

    moyza_event = event(ctx.moyza)
    assert moyza_event["company"].id == ctx.moes.id and moyza_event["href"] == "/visits"
    assert moyza_event["company_title"] == "Propiedad de MOES PREMIUM"
    moes_event = event(ctx.moes)
    assert moes_event["company"].id == ctx.moyza.id and moes_event["cross"] is True
    assert moes_event["href"] == f"/properties/{ctx.props.moes.id}"


def test_aviso_de_ficha_firmada_en_la_empresa_de_la_visita(ctx, cross_visit):
    from app.models.notification import Notification
    from app.services.notification_service import notify_visit_completed

    created = notify_visit_completed(ctx.db, cross_visit, sent=False)
    assert created and all(n.company_id == ctx.moyza.id and n.url == "/visits" for n in created)
    ctx.db.query(Notification).filter(Notification.id.in_([n.id for n in created])).delete(synchronize_session=False)


# ---------------------------------------------------------------------------
# Métrica "Hojas de visita" (fase D)
# ---------------------------------------------------------------------------

def test_cuenta_en_hojas_de_visita_de_cada_agente_en_cualquier_empresa(ctx, signed_cross_visit):
    cross_visit = signed_cross_visit
    """PLAN_HOJAS_VISITA_POR_AGENTE.md, D1-D3: la visita de Mia (MOYZA) con Teo
    (solo MOES) de acompañante suma 1 a cada uno, el servicio sea de la empresa
    que sea; el KPI de equipo sigue siendo de la empresa de la visita."""
    from datetime import datetime, timedelta
    from app.services.dashboard_service import DashboardService
    from app.services.performance_report_service import PerformanceReportService

    cross_visit.companion_agent_id = ctx.teo.id
    ctx.db.flush()
    start, end = datetime.utcnow() - timedelta(days=1), datetime.utcnow() + timedelta(days=1)

    def hojas(company, agent):
        return PerformanceReportService(ctx.db, company.id).calculate_metrics(agent.id, start, end)["hojas_visita"]

    assert hojas(ctx.moyza, ctx.mia) == 1
    assert hojas(ctx.moes, ctx.teo) == 1
    # Por agente: no depende de la empresa del servicio
    assert hojas(ctx.moes, ctx.mia) == 1 and hojas(ctx.moyza, ctx.teo) == 1
    # El Inicio por agente, con el mismo criterio
    assert DashboardService(ctx.db, ctx.moyza.id)._visit_counts([ctx.mia.id], start, end) == {ctx.mia.id: 1}
    assert DashboardService(ctx.db, ctx.moes.id)._visit_counts([ctx.teo.id], start, end) == {ctx.teo.id: 1}
    weekly = DashboardService(ctx.db, ctx.moes.id)._weekly_visits([ctx.teo.id], start, end)
    assert sum(weekly.values()) == 1
    last = DashboardService(ctx.db, ctx.moes.id).last_activity_by_agent([ctx.teo.id])
    assert last[ctx.teo.id] == cross_visit.created_at
    # El KPI de equipo: visitas registradas en la empresa, cada una una vez
    moyza_team = DashboardService(ctx.db, ctx.moyza.id)._company_visit_count(start, end)
    moes_team = DashboardService(ctx.db, ctx.moes.id)._company_visit_count(start, end)
    cross_visit.company_id = ctx.moes.id
    ctx.db.flush()
    assert DashboardService(ctx.db, ctx.moyza.id)._company_visit_count(start, end) == moyza_team - 1
    assert DashboardService(ctx.db, ctx.moes.id)._company_visit_count(start, end) == moes_team + 1


def test_vista_unificada_cuenta_la_visita_una_vez(ctx, signed_cross_visit):
    cross_visit = signed_cross_visit
    """D2: Vera (MOYZA y MOES) de acompañante suma 1 en cada empresa y 1 en la suma."""
    from datetime import datetime, timedelta
    from app.services.dashboard_service import DashboardService
    from app.services.performance_report_service import PerformanceReportService

    cross_visit.companion_agent_id = ctx.vera.id
    ctx.db.flush()
    now = datetime.utcnow()
    period = DashboardService.period("WEEKLY", now=now)

    for company in (ctx.moyza, ctx.moes):
        metrics = PerformanceReportService(ctx.db, company.id).calculate_metrics(ctx.vera.id, period.start, period.end)
        assert metrics["hojas_visita"] == 1
    unified = DashboardService(ctx.db, [ctx.moyza.id, ctx.moes.id])
    assert unified.team_metrics([ctx.vera.id], period)[ctx.vera.id]["hojas_visita"] == 1
    trend = unified.trend_dataset([ctx.vera], period, now=now)
    assert sum(trend["series"]["hojas_visita"][ctx.vera.id]) == 1


def test_lupa_con_la_regla_y_el_distintivo(ctx, signed_cross_visit):
    cross_visit = signed_cross_visit
    from datetime import datetime, timedelta
    from app.services.performance_report_service import PerformanceReportService

    start, end = datetime.utcnow() - timedelta(days=1), datetime.utcnow() + timedelta(days=1)
    svc = PerformanceReportService(ctx.db, ctx.moyza.id)
    rows = svc.indicator_rows("hojas_visita", ctx.mia.id, start, end)
    assert [r["visit_id"] for r in rows] == [cross_visit.id]
    assert rows[0]["property_company"].id == ctx.moes.id
    # Registrada en la empresa activa: sin distintivo de la visita
    assert rows[0]["visit_company"] is None and rows[0]["visit_visible"] is True
    assert rows[0]["company_name"] == "MOYZA"
    text = svc.indicator_rule_text("hojas_visita", ctx.mia, start, end, ctx.moyza)
    assert "visitas realizadas por PYTEST-CRUZ MIA como principal o acompañante, registradas en cualquier " \
           "empresa, a propiedades de cualquier empresa" in text
    assert "Las registradas fuera de MOYZA cuentan también aquí" in text


def test_lupa_de_la_otra_empresa_con_la_visita_registrada_fuera(ctx, signed_cross_visit):
    cross_visit = signed_cross_visit
    """D6: en MOES, la visita registrada en MOYZA sale en la lupa de Teo con
    `visit_company`; si la propiedad es de MOES, MOES puede abrirla; si no, no."""
    from datetime import datetime, timedelta
    from app.services.performance_report_service import PerformanceReportService
    from app.web.routes.commercial_results import METRIC_CSV_COLUMNS

    cross_visit.companion_agent_id = ctx.teo.id
    ctx.db.flush()
    start, end = datetime.utcnow() - timedelta(days=1), datetime.utcnow() + timedelta(days=1)
    svc = PerformanceReportService(ctx.db, ctx.moes.id)

    [row] = svc.indicator_rows("hojas_visita", ctx.teo.id, start, end, limit=None)
    assert row["role"] == "acompañante"
    assert row["visit_company"].id == ctx.moyza.id
    assert row["property_company"] is None          # la propiedad es de MOES
    assert row["visit_visible"] is True             # MOES la ve: la propiedad es suya
    assert len(svc.indicator_rows("hojas_visita", ctx.teo.id, start, end, limit=None)) == \
        svc.calculate_metrics(ctx.teo.id, start, end)["hojas_visita"]

    # Visita de MOYZA a una propiedad de MOYZA: MOES no la abre
    cross_visit.property_id = ctx.props.moyza.id
    ctx.db.flush()
    ctx.db.expire(cross_visit)
    [row] = svc.indicator_rows("hojas_visita", ctx.teo.id, start, end, limit=None)
    assert row["visit_company"].id == ctx.moyza.id
    assert row["property_company"].id == ctx.moyza.id
    assert row["visit_visible"] is False
    csv = {header: value(row) for header, value in METRIC_CSV_COLUMNS["hojas_visita"]}
    assert csv["Empresa"] == "MOYZA"
    assert csv["Participación"] == "Acompañante"


def test_lupa_pinta_el_distintivo_sin_enlace_a_la_ficha(ctx, signed_cross_visit):
    cross_visit = signed_cross_visit
    from app.web.routes.commercial_results import metric_detail
    request = _request(ctx, ctx.admin, f"/commercial-results/{ctx.mia.id}/metric/hojas_visita", cookie_company="MOYZA")
    response = asyncio.run(metric_detail(ctx.mia.id, "hojas_visita", request, period_type="MONTHLY",
                                         period_start="", offset=0, output="", db=ctx.db))
    html = _html(response)
    assert "PYTEST-CRUZ CLIENTE" in html
    assert 'title="Propiedad de MOES PREMIUM"' in html
    assert f'href="/properties/{ctx.props.moes.id}"' not in html
    assert "a propiedades de cualquier empresa" in html
    assert "Registrada en" not in html


def test_lupa_pinta_la_visita_registrada_en_otra_empresa(ctx, signed_cross_visit):
    cross_visit = signed_cross_visit
    """D6: en la lupa de MOES, la visita de MOYZA lleva «Registrada en» + MOYZA;
    sin enlace a la ficha cuando MOES no puede abrirla."""
    from app.web.routes.commercial_results import metric_detail

    cross_visit.companion_agent_id = ctx.teo.id
    cross_visit.property_id = ctx.props.moyza.id
    cross_visit.visit_sheet_filepath = "/no/existe/ficha.pdf"
    ctx.db.flush()
    request = _request(ctx, ctx.admin, f"/commercial-results/{ctx.teo.id}/metric/hojas_visita", cookie_company="MOES")
    response = asyncio.run(metric_detail(ctx.teo.id, "hojas_visita", request, period_type="MONTHLY",
                                         period_start="", offset=0, output="", db=ctx.db))
    html = _html(response)
    assert "PYTEST-CRUZ CLIENTE" in html
    assert 'title="Registrada en MOYZA"' in html
    # El distintivo de la propiedad no se repite: es la misma empresa que la visita
    assert 'title="Propiedad de MOYZA"' not in html
    assert f'href="/visits/{cross_visit.id}/download"' not in html
    assert "Desde MOYZA" in html


def test_tras_la_firma_vuelve_a_visitas_si_la_ficha_no_se_abre(ctx, cross_visit):
    from app.web.routes.visits import complete_visit_page
    from app.web.routes.visits import preview_visit
    cross_visit.signature_filepath = "/no/existe/firma.png"
    cross_visit.visit_status = "signed"
    ctx.db.flush()

    response = asyncio.run(complete_visit_page(cross_visit.id, _request(ctx, ctx.users.mia, "/visits/complete"),
                                               db=ctx.db))
    assert response.context["property_url"] == "/visits"
    assert "← Volver a Visitas" in _html(response)
    # Visita ya procesada: de la vista previa, a Visitas (no a una ficha que no se abre)
    response = asyncio.run(preview_visit(cross_visit.id, _request(ctx, ctx.users.mia, "/visits/preview"), db=ctx.db))
    assert response.headers["location"] == "/visits"


# ---------------------------------------------------------------------------
# Snapshots congelados al cambiar los agentes o borrar la visita
# (PLAN_HOJAS_VISITA_POR_AGENTE.md, D5)
# ---------------------------------------------------------------------------

JUNE = (datetime(2025, 6, 1), datetime(2025, 6, 30, 23, 59, 59))


@pytest.fixture
def frozen_june(ctx, cross_visit):
    """La visita de Mia, creada en junio de 2025, con el mes congelado para Mia
    (MOYZA), Teo (MOES) y Vera (MOYZA y MOES) con los valores de entonces."""
    from app.core.constants import PeriodType
    from app.models.agent_performance_report import AgentPerformanceReport

    cross_visit.created_at = datetime(2025, 6, 30, 23, 59, 59)   # último segundo del mes
    cross_visit.visit_status = "draft"
    reports = {}
    for key, agent, company, hojas in (
        ("mia", ctx.mia, ctx.moyza, 1), ("teo", ctx.teo, ctx.moes, 0),
        ("vera_moyza", ctx.vera, ctx.moyza, 0), ("vera_moes", ctx.vera, ctx.moes, 0),
    ):
        reports[key] = AgentPerformanceReport(
            agent_id=agent.id, company_id=company.id, period_type=PeriodType.MONTHLY,
            period_start=JUNE[0], period_end=JUNE[1], hojas_visita=hojas, cierres=3,
            admin_notes="PYTEST nota", is_locked=True, locked_at=datetime(2025, 7, 1),
            contacts_all_companies=True,
        )
    ctx.db.add_all(reports.values())
    ctx.db.flush()
    return SimpleNamespace(**reports)


def _hojas(ctx, *reports):
    for report in reports:
        ctx.db.refresh(report)
    return [report.hojas_visita for report in reports]


def _update_agents(ctx, user, visit, companion=None, cookie_company=None):
    from app.web.routes.visits import update_visit
    form = {"visitor_name": "PYTEST-CRUZ CLIENTE", "phone_country_code": "34", "phone_number": "600000002",
            "purchase_fees": "2500", "notes": "nota", "agent_id": str(visit.agent_id),
            **({"visit_mode": "acompanado", "companion_agent_id": str(companion.id)} if companion else {})}
    request = _request(ctx, user, f"/visits/update/{visit.id}", "POST", form=form, cookie_company=cookie_company)
    return asyncio.run(update_visit(visit.id, request, db=ctx.db))


def _refresh_visit_snapshots(ctx, visit):
    from app.services.performance_report_service import PerformanceReportService
    PerformanceReportService(ctx.db).refresh_visits_snapshot(
        (visit.agent_id, visit.companion_agent_id), visit.created_at
    )


def test_refresh_visits_snapshot_recalcula_solo_hojas_de_visita(ctx, frozen_june):
    from app.services.performance_report_service import PerformanceReportService

    visit = _visit(ctx, "PYTEST-CRUZ CLIENTE")
    visit.companion_agent_id = ctx.teo.id
    visit.visit_status = "signed"   # solo las firmadas cuentan (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §E)
    ctx.db.flush()
    touched = PerformanceReportService(ctx.db).refresh_visits_snapshot(
        [ctx.mia.id, None, ctx.teo.id], visit.created_at
    )
    assert {r.id for r in touched} == {frozen_june.mia.id, frozen_june.teo.id}
    assert _hojas(ctx, frozen_june.mia, frozen_june.teo) == [1, 1]
    # Notas, resto de métricas y fecha de congelado, intactos
    assert frozen_june.teo.cierres == 3 and frozen_june.teo.admin_notes == "PYTEST nota"
    assert frozen_june.teo.locked_at == datetime(2025, 7, 1) and frozen_june.teo.is_locked
    # Otra fecha: ningún snapshot que la contenga
    assert PerformanceReportService(ctx.db).refresh_visits_snapshot([ctx.teo.id], datetime(2025, 7, 1)) == []


def test_editar_el_acompanante_recalcula_los_snapshots(ctx, frozen_june, monkeypatch):
    from app.models.agent import Agent

    visit = _visit(ctx, "PYTEST-CRUZ CLIENTE")

    # Borrador: se recalcula, pero una hoja sin firmar no cuenta para nadie
    # (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §E; el snapshot de Mia se congeló con la regla antigua)
    response = _update_agents(ctx, ctx.users.mia, visit, companion=ctx.teo)
    assert response.status_code == 302 and _flash(response)["category"] == "success"
    assert _hojas(ctx, frozen_june.mia, frozen_june.teo) == [0, 0]

    # Firmada: solo el admin cambia al acompañante (con firma registrada,
    # PLAN_VISITAS_EDITAR_ACOMPANANTE_ADMIN.md) y la hoja cuenta para los dos
    monkeypatch.setattr(Agent, "has_signature_file", property(lambda self: True))
    visit.visit_status = "signed"
    ctx.db.flush()
    _refresh_visit_snapshots(ctx, visit)
    assert _hojas(ctx, frozen_june.mia, frozen_june.teo) == [1, 1]

    # Cambia el acompañante: Teo deja de sumar; Vera suma 1 en cada empresa
    response = _update_agents(ctx, ctx.admin, visit, companion=ctx.vera, cookie_company="MOYZA")
    assert _flash(response)["category"] == "success"
    ctx.db.refresh(visit)
    assert visit.companion_agent_id == ctx.vera.id
    assert _hojas(ctx, frozen_june.teo, frozen_june.vera_moyza, frozen_june.vera_moes) == [0, 1, 1]

    # La vista unificada de Vera la cuenta una vez
    from app.services.dashboard_service import DashboardService
    period = DashboardService.period("MONTHLY", "2025-06-01")
    unified = DashboardService(ctx.db, [ctx.moyza.id, ctx.moes.id])
    assert unified.team_metrics([ctx.vera.id], period)[ctx.vera.id]["hojas_visita"] == 1


def test_quitar_el_acompanante_recalcula_su_snapshot(ctx, frozen_june):
    from app.web.routes.visits import remove_companion

    visit = _visit(ctx, "PYTEST-CRUZ CLIENTE")
    visit.companion_agent_id = ctx.teo.id
    frozen_june.teo.hojas_visita = 1
    visit.visit_status = "signed"
    ctx.db.flush()

    request = _request(ctx, ctx.users.mia, f"/visits/{visit.id}/remove-companion", "POST", form={})
    response = asyncio.run(remove_companion(visit.id, request, db=ctx.db))
    assert response.headers["location"] == f"/visits/complete/{visit.id}"
    assert _hojas(ctx, frozen_june.mia, frozen_june.teo) == [1, 0]


def test_borrar_la_visita_recalcula_los_snapshots(ctx, frozen_june):
    from app.web.routes.visits import delete_visit

    visit = _visit(ctx, "PYTEST-CRUZ CLIENTE")
    visit.companion_agent_id = ctx.teo.id
    frozen_june.teo.hojas_visita = 1
    ctx.db.flush()

    request = _request(ctx, ctx.users.mia, "/visits/delete", "POST", form={"visit_id": visit.id})
    response = asyncio.run(delete_visit(request, visit_id=visit.id, db=ctx.db))
    assert _flash(response)["message"] == "Visita eliminada correctamente"
    assert _hojas(ctx, frozen_june.mia, frozen_june.teo) == [0, 0]
