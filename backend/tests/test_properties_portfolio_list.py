"""
Listado de Propiedades con toda la cartera y enlace desde «Consultar teléfono»
(PLAN_CARTERA_COMPLETA_LISTADO.md).

- D1: sin filtro (al entrar) «Mis propiedades» y el listado del admin enseñan
  toda la cartera (Activa, Reservada y Pausada, también las Activas «No
  disponible») con badge de estado y marca «No disponible». Vendidas,
  Retiradas y Archivadas siguen fuera.
- D2: las tarjetas siguen filtrando como siempre (`filtro=activas`, etc.).
- D3: «Resto de {empresa}» y la pestaña de la otra empresa, igual: toda la
  cartera.
- D4: el buscador sin filtro encuentra cualquier referencia de la cartera.
- D5: cada resultado de «Consultar teléfono» enlaza a la pestaña donde se ve
  con la referencia en el buscador.

Patrón de tests/test_unified_view_properties.py: la ruta se llama en proceso
con un `Request` armado a mano, contra PostgreSQL dentro de una transacción
que se deshace al terminar.

    docker exec moyza_backend python -m pytest tests/test_properties_portfolio_list.py -q
"""
import asyncio
import html as html_lib
import re
from datetime import datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from starlette.requests import Request

from app.core.constants import PropertyStatus

TAG = "PYTEST-CARTERA"
OWNER_PHONE = "34699001177"
ANA_EMAIL = "pytest.cartera.ana@example.com"
OTTO_EMAIL = "pytest.cartera.otto@example.com"
MOES_EMAIL = "pytest.cartera.moes@example.com"
LAURA_EMAIL = "pytest.cartera.laura@example.com"
ADMIN_EMAIL = "pytest.cartera.admin@example.com"
SIN_FICHA_EMAIL = "pytest.cartera.sinficha@example.com"
# Marca «No disponible» de la fila (ui.badge); la tarjeta dice «No disponibles»
NO_DISP_BADGE = "No disponible\n</span>"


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
    """MOYZA y MOES. Agentes: Ana y Otto (MOYZA), Mo (MOES) y Laura (las dos, vista
    unificada). Un admin de MOYZA y un usuario agente sin ficha de agente.

    Cartera de Ana en MOYZA: Activa, Reservada, Pausada, Activa No disponible,
    Vendida y Archivada. Otto: Reservada, Activa No disponible y Vendida. Mo en
    MOES: Reservada, Activa No disponible y Archivada. Laura: una Pausada en MOES.
    El propietario con OWNER_PHONE tiene la Reservada de Ana, la de Otto, la de
    Mo y la Pausada de Laura."""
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

    def user(email, role, *companies):
        item = User(email=email, full_name=email.split("@")[0], hashed_password="x", role_id=role.id,
                    is_active=True, company_switch_enabled=False, primary_company_id=companies[0].id)
        item.companies.extend(companies)
        return item

    def agent(name, email, *companies):
        item = Agent(name=name, email=email, is_active=True)
        item.companies.extend(companies)
        return item

    ana, otto = agent(f"{TAG} Ana", ANA_EMAIL, moyza), agent(f"{TAG} Otto", OTTO_EMAIL, moyza)
    mo, laura = agent(f"{TAG} Mo", MOES_EMAIL, moes), agent(f"{TAG} Laura", LAURA_EMAIL, moyza, moes)
    users = SimpleNamespace(
        ana=user(ANA_EMAIL, agent_role, moyza),
        laura=user(LAURA_EMAIL, agent_role, moyza, moes),
        admin=user(ADMIN_EMAIL, admin_role, moyza),
        sin_ficha=user(SIN_FICHA_EMAIL, agent_role, moyza),
    )
    owner = Client(name=f"{TAG} Propietaria Real", phone=OWNER_PHONE, status="Activo")
    owner.companies.extend([moyza, moes])
    other_client = Client(name=f"{TAG} Otro Cliente", phone="34699001188", status="Activo")
    other_client.companies.extend([moyza, moes])
    db.add_all([ana, otto, mo, laura, owner, other_client, *vars(users).values()])
    db.flush()

    def prop(key, company, agent_item, status, estado=None, client=other_client):
        item = Property(
            title=f"{TAG} {key}", referencia=f"PYCART-{key}", address=f"Calle {key} 1", city="Jaén",
            zona="Centro", property_type="Piso", business_type="Venta", price=150000, status=status,
            estado_inmueble=estado, market_entry_date=datetime.utcnow() - timedelta(days=30),
            company_id=company.id, agent_id=agent_item.id, client_id=client.id,
        )
        db.add(item)
        return item

    no_disp = "No disponible"
    props = SimpleNamespace(
        ana_act=prop("ANA-ACT", moyza, ana, PropertyStatus.ACTIVE),
        ana_res=prop("ANA-RES", moyza, ana, PropertyStatus.RESERVED, client=owner),
        ana_pau=prop("ANA-PAU", moyza, ana, PropertyStatus.PAUSED),
        ana_nod=prop("ANA-NOD", moyza, ana, PropertyStatus.ACTIVE, no_disp),
        ana_ven=prop("ANA-VEN", moyza, ana, PropertyStatus.SOLD),
        ana_arc=prop("ANA-ARC", moyza, ana, PropertyStatus.ARCHIVED),
        otto_res=prop("OTTO-RES", moyza, otto, PropertyStatus.RESERVED, client=owner),
        otto_nod=prop("OTTO-NOD", moyza, otto, PropertyStatus.ACTIVE, no_disp),
        otto_ven=prop("OTTO-VEN", moyza, otto, PropertyStatus.SOLD),
        mo_res=prop("MO-RES", moes, mo, PropertyStatus.RESERVED, client=owner),
        mo_nod=prop("MO-NOD", moes, mo, PropertyStatus.ACTIVE, no_disp),
        mo_arc=prop("MO-ARC", moes, mo, PropertyStatus.ARCHIVED),
        laura_pau=prop("LAURA-PAU", moes, laura, PropertyStatus.PAUSED, client=owner),
    )
    db.flush()
    for item in vars(users).values():
        db.refresh(item)
    return SimpleNamespace(db=db, moyza=moyza, moes=moes, users=users, props=props,
                           agents=SimpleNamespace(ana=ana, otto=otto, mo=mo, laura=laura))


def _request(env, user, query=""):
    """Petición con el estado de empresa que dejaría AuthMiddleware para `user` (MOYZA activa)."""
    from app.web.dependencies.company import get_allowed_companies, resolve_company_scope

    scope = resolve_company_scope(user, get_allowed_companies(user, env.db), "MOYZA")

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    return Request({
        "type": "http", "method": "GET", "scheme": "http", "server": ("testserver", 80),
        "path": "/properties", "root_path": "", "query_string": query.encode(),
        "headers": [(b"host", b"testserver")],
        "state": {"user": user, "company": scope.company, "allowed_companies": scope.allowed,
                  "company_ids": scope.company_ids, "unified_view": scope.unified_view},
    }, receive)


def _page(env, user, **params):
    """GET /properties en proceso con esos parámetros. Devuelve (response, html)."""
    from app.web.routes.properties import properties_page

    params = {k: v for k, v in params.items() if v is not None}
    response = asyncio.run(properties_page(
        _request(env, user, urlencode(params)),
        tab=params.get("tab", "mine"),
        filtro=params.get("filtro", ""),
        company_id=int(params["company_id"]) if "company_id" in params else None,
        phone_country_code=params.get("phone_country_code"),
        phone_number=params.get("phone_number"),
        phone_country_code_other=None,
        db=env.db,
    ))
    assert response.status_code == 200
    return response, response.body.decode("utf-8")


def _follow(env, user, link):
    """Abre el enlace "Ver en Propiedades" como lo haría el navegador."""
    query = {k: v[0] for k, v in parse_qs(urlsplit(link).query).items()}
    assert urlsplit(link).path == "/properties"
    return _page(env, user, **query)


def _showing(html):
    """Texto del chip «Mostrando: …» con los espacios normalizados."""
    start = html.index("Mostrando:")
    end = html.index("</span>", html.index("<span", start + 1))
    chip = re.sub(r"<[^>]+>", " ", html[start:end + 7])
    return " ".join(chip.replace("Mostrando:", "").split())


def _mine_titles(response):
    return {p.title for p in response.context["properties"] if p.title.startswith(TAG)}


def _readonly_titles(response):
    return {p["title"] for p in response.context["other_properties"] if p["title"].startswith(TAG)}


def _t(*keys):
    return {f"{TAG} {key}" for key in keys}


# ---------------------------------------------------------------------------
# D1, D2, D4: «Mis propiedades»
# ---------------------------------------------------------------------------

def test_sin_filtro_el_agente_ve_toda_su_cartera(env):
    response, html = _page(env, env.users.ana)

    assert response.context["filtro"] == ""
    assert _mine_titles(response) == _t("ANA-ACT", "ANA-RES", "ANA-PAU", "ANA-NOD")
    assert _showing(html) == "Toda la cartera · 4"
    # Badge de estado (Reservada en azul) y marca «No disponible»
    assert "Reservada" in html and "bg-blue-100 text-blue-800" in html
    assert "Pausada" in html
    assert NO_DISP_BADGE in html
    # Ninguna tarjeta marcada, sin «Quitar filtro» y sin filtro oculto en el buscador
    assert "border-green-500 ring-2" not in html
    assert "Quitar filtro" not in html
    assert 'name="filtro"' not in html
    # Contadores de las tarjetas sin cambios (D2, D6); la pestaña cuenta la cartera
    assert response.context["active_count"] == 1
    assert response.context["not_available_count"] == 1
    assert response.context["portfolio_count"] == 4


def test_filtros_de_tarjeta_como_siempre(env):
    response, html = _page(env, env.users.ana, filtro="activas")
    assert _mine_titles(response) == _t("ANA-ACT")
    assert "border-green-500 ring-2" in html
    assert _showing(html) == "Activas disponibles · 1"
    assert 'name="filtro" value="activas"' in html
    assert "Quitar filtro" in html

    response, html = _page(env, env.users.ana, filtro="no_disponible")
    assert _mine_titles(response) == _t("ANA-NOD")
    assert "Quitar filtro" in html

    # Filtro desconocido: toda la cartera
    response, _ = _page(env, env.users.ana, filtro="inventado")
    assert response.context["filtro"] == ""
    assert _mine_titles(response) == _t("ANA-ACT", "ANA-RES", "ANA-PAU", "ANA-NOD")


def test_buscar_referencia_sin_filtro_encuentra_la_reservada(env):
    response, html = _page(env, env.users.ana, search="PYCART-ANA-RES")
    assert _mine_titles(response) == _t("ANA-RES")
    assert _showing(html) == "Toda la cartera · 1"

    # La Vendida no está en la cartera: no sale ni buscándola
    response, _ = _page(env, env.users.ana, search="PYCART-ANA-VEN")
    assert _mine_titles(response) == set()


def test_admin_sin_filtro_ve_la_cartera_de_la_empresa(env):
    response, html = _page(env, env.users.admin, search=TAG)
    assert _mine_titles(response) == _t("ANA-ACT", "ANA-RES", "ANA-PAU", "ANA-NOD", "OTTO-RES", "OTTO-NOD")
    assert _showing(html) == "Toda la cartera · 6"


# ---------------------------------------------------------------------------
# D3: «Resto de {empresa}» y pestaña de la otra empresa
# ---------------------------------------------------------------------------

def test_resto_de_la_empresa_muestra_toda_la_cartera(env):
    response, html = _page(env, env.users.ana, tab="others", search=TAG)
    assert response.context["tab"] == "others"
    assert _readonly_titles(response) == _t("OTTO-RES", "OTTO-NOD")
    rows = {p["title"]: p for p in response.context["other_properties"]}
    assert rows[f"{TAG} OTTO-NOD"]["is_available"] is False
    assert rows[f"{TAG} OTTO-RES"]["is_available"] is True
    assert "Reservada" in html and NO_DISP_BADGE in html


def test_pestana_otra_empresa_muestra_toda_la_cartera(env):
    response, html = _page(env, env.users.ana, tab="other_company", company_id=env.moes.id, search=TAG)
    assert response.context["selected_other_company"].id == env.moes.id
    assert _readonly_titles(response) == _t("MO-RES", "MO-NOD", "LAURA-PAU")
    assert NO_DISP_BADGE in html
    # El contador de la pestaña cuenta la cartera, no solo las disponibles
    tab = next(t for t in response.context["other_company_tabs"] if t["id"] == env.moes.id)
    assert tab["count"] >= 3


# ---------------------------------------------------------------------------
# D5: «Ver en Propiedades» en «Consultar teléfono»
# ---------------------------------------------------------------------------

def _phone_results(env, user):
    response, html = _page(env, user, tab="phone_check", phone_country_code="34", phone_number="699001177")
    results = {r["title"]: r for r in response.context["phone_check"]["results"] if r["title"].startswith(TAG)}
    return results, html


def test_consulta_agente_enlaza_a_mis_propiedades_y_al_resto(env):
    results, html = _phone_results(env, env.users.ana)
    # Solo MOYZA (la empresa de trabajo): ni la de Mo ni la de Laura en MOES
    assert set(results) == _t("ANA-RES", "OTTO-RES")

    own = results[f"{TAG} ANA-RES"]["link"]
    assert own == "/properties?search=PYCART-ANA-RES"
    other = results[f"{TAG} OTTO-RES"]["link"]
    assert other == "/properties?tab=others&search=PYCART-OTTO-RES"

    assert "Ver en Propiedades" in html
    assert f'href="{html_lib.escape(other)}"' in html

    # El listado al que lleva contiene la referencia
    response, _ = _follow(env, env.users.ana, own)
    assert _mine_titles(response) == _t("ANA-RES")
    response, _ = _follow(env, env.users.ana, other)
    assert _readonly_titles(response) == _t("OTTO-RES")


def test_consulta_admin_enlaza_a_su_listado(env):
    results, _ = _phone_results(env, env.users.admin)
    assert set(results) == _t("ANA-RES", "OTTO-RES")
    for title, item in results.items():
        assert item["link"] == "/properties?search=" + item["referencia"]
        response, _ = _follow(env, env.users.admin, item["link"])
        assert _mine_titles(response) == {title}


def test_consulta_vista_unificada_enlaza_al_resto_de_cada_empresa(env):
    response, _ = _page(env, env.users.laura)
    assert response.context["multi_company"] is True

    results, _ = _phone_results(env, env.users.laura)
    assert set(results) == _t("ANA-RES", "OTTO-RES", "MO-RES", "LAURA-PAU")

    assert results[f"{TAG} LAURA-PAU"]["link"] == "/properties?search=PYCART-LAURA-PAU"
    assert results[f"{TAG} OTTO-RES"]["link"] == (
        f"/properties?tab=others&company_id={env.moyza.id}&search=PYCART-OTTO-RES"
    )
    assert results[f"{TAG} MO-RES"]["link"] == (
        f"/properties?tab=others&company_id={env.moes.id}&search=PYCART-MO-RES"
    )

    for title, item in results.items():
        response, _ = _follow(env, env.users.laura, item["link"])
        found = _mine_titles(response) if response.context["tab"] == "mine" else _readonly_titles(response)
        assert found == {title}


def test_sin_ficha_de_agente_no_hay_enlace(env):
    results, html = _phone_results(env, env.users.sin_ficha)
    assert set(results) == _t("ANA-RES", "OTTO-RES")
    assert all(item["link"] is None for item in results.values())
    assert "Ver en Propiedades" not in html
