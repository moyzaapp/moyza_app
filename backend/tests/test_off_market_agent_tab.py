"""
Pestaña «Off-market» de Propiedades para los agentes y su ficha PDF
(PLAN_OFF_MARKET_PESTANA_AGENTES.md).

- D1: la ven los usuarios con ficha de agente; el admin (y quien no la tiene)
  no, y `tab=off_market` les cae en «Mis propiedades».
- D2, D8: off-market en cartera de todas las empresas activas, con contador;
  ni archivadas, ni vendidas, ni del CRM, ni de una empresa inactiva.
- D3, D4, F4: calle solo en las empresas que el agente puede usar; el título
  abre la ficha completa en las de trabajo de la petición y la comercial
  (`/sheet`) en las demás. «Registrar visita», solo donde se admite. Sin
  propietario.
- D5: `sheet.pdf` de cualquier empresa activa para un agente; el admin, igual
  que antes.
- D7: búsqueda por referencia off-market, y por la calle solo donde se ve.

Las rutas se llaman en proceso con un `Request` armado a mano, contra
PostgreSQL dentro de una transacción que se deshace al terminar (patrón de
tests/test_unified_view_properties.py).

    docker exec moyza_backend python -m pytest tests/test_off_market_agent_tab.py -q
"""
import asyncio
import re
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
from starlette.requests import Request

from app.core.constants import PropertySource
from app.core.constants import PropertyStatus

TAG = "PYTEST-OFFTAB"
OWNER = f"{TAG} Propietaria Secreta"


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
def env(db):
    """Sol (MOYZA), Dual (MOYZA y MOES, con selector), Laura (las dos, vista
    unificada), Mo (MOES), un admin y un usuario agente sin ficha.

    Off-market: de Sol (MOYZA, Activa), de Mo (MOES: Reservada, y Pausada No
    disponible sin captador), archivadas en las dos y una vendida en MOES. Una
    del CRM en MOYZA y otra en MOES."""
    from app.models.agent import Agent
    from app.models.client import Client
    from app.models.company import Company
    from app.models.property import Property
    from app.models.role import Role
    from app.models.user import User

    moyza = db.query(Company).filter_by(code="MOYZA").one()
    moes = db.query(Company).filter_by(code="MOES").one()
    admin_role = db.query(Role).filter(Role.name.ilike("admin")).first()
    agent_role = db.query(Role).filter(Role.name.ilike("agent")).first()
    if admin_role is None or agent_role is None:
        pytest.skip("Faltan roles en la base de datos")

    def person(key, role, *companies, switch=False, agent=True):
        email = f"pytest.offtab.{key}@example.com"
        user = User(email=email, full_name=key, hashed_password="x", role=role, is_active=True,
                    company_switch_enabled=switch, primary_company_id=companies[0].id)
        user.companies.extend(companies)
        db.add(user)
        item = None
        if agent:
            item = Agent(name=f"{TAG} {key}", email=email, phone="34600111222", is_active=True)
            item.companies.extend(companies)
            db.add(item)
        return user, item

    sol, sol_agent = person("sol", agent_role, moyza)
    dual, _ = person("dual", agent_role, moyza, moes, switch=True)
    laura, _ = person("laura", agent_role, moyza, moes)
    _, mo_agent = person("mo", agent_role, moes)
    admin, _ = person("admin", admin_role, moyza, agent=False)
    sin_ficha, _ = person("sinficha", agent_role, moyza, agent=False)
    owner = Client(name=OWNER, phone="34698700199", status="Activo")
    owner.companies.extend([moyza, moes])
    db.add(owner)
    db.flush()

    def prop(key, company, agent, status, ref=None, estado=None):
        item = Property(
            title=ref or f"{TAG} {key}", off_market_ref=ref,
            source=PropertySource.OFF_MARKET if ref else PropertySource.CRM,
            address=f"Calle Offtab{key} 1", city=f"{TAG} Ciudad", zona=f"Zona {key}", property_type="Piso",
            business_type="Venta", price=150000, status=status, estado_inmueble=estado, company_id=company.id,
            agent_id=agent.id if agent else None, client_id=owner.id,
        )
        db.add(item)
        return item

    props = SimpleNamespace(
        moyza=prop("Moyza", moyza, sol_agent, PropertyStatus.ACTIVE, "PT101"),
        moes=prop("Moes", moes, mo_agent, PropertyStatus.RESERVED, "PT201"),
        moes_nod=prop("Moesnod", moes, None, PropertyStatus.PAUSED, "PT202", "No disponible"),
        moyza_arc=prop("Moyzaarc", moyza, sol_agent, PropertyStatus.ARCHIVED, "PT102"),
        moes_arc=prop("Moesarc", moes, mo_agent, PropertyStatus.ARCHIVED, "PT203"),
        moes_ven=prop("Moesven", moes, mo_agent, PropertyStatus.SOLD, "PT204"),
        crm=prop("Crm", moyza, sol_agent, PropertyStatus.ACTIVE),
        crm_moes=prop("Crmmoes", moes, mo_agent, PropertyStatus.ACTIVE),
    )
    db.commit()
    users = SimpleNamespace(sol=sol, dual=dual, laura=laura, admin=admin, sin_ficha=sin_ficha)
    return SimpleNamespace(db=db, moyza=moyza, moes=moes, users=users, props=props)


def _request(env, user, path, query="", company="MOYZA"):
    """Petición con el estado de empresa que dejaría AuthMiddleware para `user`."""
    from app.web.dependencies.company import get_allowed_companies
    from app.web.dependencies.company import resolve_company_scope

    scope = resolve_company_scope(user, get_allowed_companies(user, env.db), company)

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    return Request({
        "type": "http", "method": "GET", "scheme": "http", "server": ("testserver", 80),
        "path": path, "root_path": "", "query_string": query.encode(), "headers": [(b"host", b"testserver")],
        "state": {"user": user, "company": scope.company, "allowed_companies": scope.allowed,
                  "company_ids": scope.company_ids, "unified_view": scope.unified_view},
    }, receive)


def _page(env, user, search=TAG, tab="off_market", company_id=None):
    """(contexto, HTML). Por defecto busca la población de los datos del test."""
    from app.web.routes.properties import properties_page
    request = _request(env, user, "/properties", urlencode({"tab": tab, "search": search}))
    response = asyncio.run(properties_page(
        request, tab=tab, filtro="", company_id=company_id, phone_country_code=None, phone_number=None,
        phone_country_code_other=None, db=env.db))
    assert response.status_code == 200
    return response.context, response.body.decode("utf-8")


def _row(html, prop):
    """HTML de la fila de la propiedad (por su enlace a la ficha PDF)."""
    rows = [r for r in re.findall(r"<tr.*?</tr>", html, re.S) if f'href="/properties/{prop.id}/sheet.pdf"' in r]
    assert len(rows) == 1
    return rows[0]


def _titles(context):
    return {r["title"] for r in context["other_properties"]}


def _sheet(env, user, prop):
    from app.web.routes.property_sheet import property_sheet_pdf
    return asyncio.run(property_sheet_pdf(
        prop.id, _request(env, user, f"/properties/{prop.id}/sheet.pdf"), db=env.db))


# ---------------------------------------------------------------------------
# La pestaña
# ---------------------------------------------------------------------------

def test_agente_ve_las_de_todas_las_empresas_en_cartera(env):
    context, html = _page(env, env.users.sol)
    assert context["tab"] == "off_market"
    # Ni archivadas, ni vendida, ni las del CRM; las suyas como captadora, sí
    assert _titles(context) == {"PT101", "PT201", "PT202"}
    assert "Inmuebles off-market de todas las inmobiliarias." in html
    assert "envía la ficha PDF al interesado" in html
    assert OWNER not in html and "34698700199" not in html
    assert "No disponible" in _row(html, env.props.moes_nod)


def test_fila_de_su_empresa_y_de_la_otra(env):
    _, html = _page(env, env.users.sol)

    own = _row(html, env.props.moyza)
    assert "Calle Offtab" in own and f'href="/properties/{env.props.moyza.id}"' in own
    # Botón «Ver ficha comercial» en todas las filas, también en las propias
    assert f'href="/properties/{env.props.moyza.id}/sheet"' in own
    assert "MOYZA" in own and f'href="/properties/{env.props.moyza.id}/sheet.pdf"' in own

    other = _row(html, env.props.moes)
    assert "Calle Offtab" not in other and f'href="/properties/{env.props.moes.id}"' not in other
    assert f'href="/properties/{env.props.moes.id}/sheet"' in other
    assert "MOES PREMIUM" in other and f'href="/properties/{env.props.moes.id}/sheet.pdf"' in other
    assert "Buscar por título, ciudad o referencia..." in html


def test_agente_unificado_calle_y_enlace_en_las_dos(env):
    _, html = _page(env, env.users.laura)
    for prop in (env.props.moyza, env.props.moes):
        row = _row(html, prop)
        assert "Calle Offtab" in row and f'href="/properties/{prop.id}"' in row
    assert "Buscar por título, dirección, ciudad o referencia..." in html


def test_agente_con_selector_enlaza_solo_la_empresa_activa(env):
    # Las dos empresas son suyas (calle), pero la ficha de MOES no abre desde MOYZA
    _, html = _page(env, env.users.dual)
    assert f'href="/properties/{env.props.moyza.id}"' in _row(html, env.props.moyza)
    other = _row(html, env.props.moes)
    assert "Calle Offtab" in other and f'href="/properties/{env.props.moes.id}"' not in other
    assert f'href="/properties/{env.props.moes.id}/sheet"' in other


def test_visita_solo_en_las_ajenas_activas(env):
    """F4: Reservada o Pausada de otra empresa, sin botón; de la suya, siempre."""
    env.props.moyza.status = PropertyStatus.RESERVED
    env.db.commit()

    def visit(html, prop):
        return f'href="/visits/new/{prop.id}"' in _row(html, prop)

    _, html = _page(env, env.users.sol)
    assert visit(html, env.props.moyza)
    assert not visit(html, env.props.moes) and not visit(html, env.props.moes_nod)
    _, html = _page(env, env.users.laura)
    assert visit(html, env.props.moes) and visit(html, env.props.moes_nod)

    env.props.moes.status = PropertyStatus.ACTIVE
    env.db.commit()
    assert visit(_page(env, env.users.sol)[1], env.props.moes)


def test_visita_en_la_pestana_de_la_otra_empresa(env):
    _, html = _page(env, env.users.sol, tab="other_company", company_id=env.moes.id)
    assert "PT201" in html and f'href="/visits/new/{env.props.moes.id}"' not in html
    assert f'href="/visits/new/{env.props.crm_moes.id}"' in html


def test_contador_y_posicion_de_la_pestana(env):
    from app.models.company import Company
    from app.models.property import Property
    total = (
        env.db.query(Property).join(Company, Company.id == Property.company_id)
        .filter(Company.is_active.is_(True), Property.source == PropertySource.OFF_MARKET,
                Property.status.in_(PropertyStatus.PORTFOLIO)).count()
    )
    # El total no depende de la búsqueda ni de la pestaña abierta
    context, html = _page(env, env.users.sol, tab="mine")
    assert context["off_market_tab_count"] == total >= 3
    tabs = re.findall(r'<a href="(/properties\?tab=[^"]+)" role="tab"', html)
    assert tabs[-2:] == ["/properties?tab=off_market", "/properties?tab=phone_check"]


def test_admin_y_usuario_sin_ficha_no_tienen_la_pestana(env):
    for user in (env.users.admin, env.users.sin_ficha):
        context, html = _page(env, user)
        assert context["tab"] == "mine" and context["other_properties"] == []
        # (el selector de empresa del admin repite la URL pedida: se mira la pestaña)
        assert 'href="/properties?tab=off_market"' not in html


def test_empresa_inactiva_no_sale(env):
    env.moes.is_active = False
    env.db.commit()
    context, _ = _page(env, env.users.sol)
    assert _titles(context) == {"PT101"}


def test_las_otras_pestanas_no_cambian(env):
    _, html = _page(env, env.users.laura, tab="others")
    assert "/sheet.pdf" not in html and "Empresa <span" not in html


# ---------------------------------------------------------------------------
# Búsqueda
# ---------------------------------------------------------------------------

def test_busqueda_por_referencia_y_por_calle_solo_donde_se_ve(env):
    # El título se puede cambiar: la referencia off-market se busca por su columna
    env.props.moes.title = f"{TAG} otro título"
    env.db.commit()
    assert _titles(_page(env, env.users.sol, search="PT201")[0]) == {f"{TAG} otro título"}

    assert _titles(_page(env, env.users.sol, search="Calle OfftabMoyza")[0]) == {"PT101"}
    # La calle de la otra empresa no se puede adivinar buscándola
    context, html = _page(env, env.users.sol, search="Calle OfftabMoes")
    assert context["other_properties"] == [] and "No se encontraron propiedades para" in html
    assert _titles(_page(env, env.users.laura, search="Calle OfftabMoesnod")[0]) == {"PT202"}


# ---------------------------------------------------------------------------
# Ficha PDF
# ---------------------------------------------------------------------------

def test_agente_descarga_la_ficha_de_otra_empresa(env):
    response = _sheet(env, env.users.sol, env.props.moes)
    assert response.status_code == 200 and response.media_type == "application/pdf"
    assert response.body.startswith(b"%PDF")
    assert _sheet(env, env.users.sol, env.props.moyza).status_code == 200


def test_ficha_404_del_crm_archivada_admin_y_sin_ficha(env):
    assert _sheet(env, env.users.sol, env.props.crm).status_code == 404
    assert _sheet(env, env.users.sol, env.props.crm_moes).status_code == 404
    assert _sheet(env, env.users.sol, env.props.moes_arc).status_code == 404
    # El admin, como siempre: solo su empresa activa
    assert _sheet(env, env.users.admin, env.props.moes).status_code == 404
    assert _sheet(env, env.users.admin, env.props.moyza).status_code == 200
    assert _sheet(env, env.users.sin_ficha, env.props.moes).status_code == 404


def test_ficha_404_de_una_empresa_inactiva(env):
    env.moes.is_active = False
    env.db.commit()
    assert _sheet(env, env.users.sol, env.props.moes).status_code == 404
