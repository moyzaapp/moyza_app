"""
Filtro «Sin agente» del listado de Propiedades (PLAN_PROPIEDAD_SIN_AGENTE_ETL.md §4).

El ETL deja sin agente (`agent_id` NULL) la propiedad que ya estaba en la app
cuando el captador del CRM no está en su diccionario. El admin la encuentra con
la tarjeta «Sin agente» (como «Por revisar»): solo si hay alguna o es el filtro
activo. Para un agente `?filtro=sin_agente` es un filtro desconocido.

Patrón de test_property_review_routes.py: la ruta se llama en proceso con un
`Request` armado a mano, contra PostgreSQL dentro de una transacción que se
deshace al terminar.

    docker exec moyza_backend python -m pytest tests/test_properties_no_agent_filter.py -q
"""
import asyncio
import re
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from app.core.constants import PropertyStatus


NOW = datetime.utcnow()
CARD_HREF = 'href="/properties?filtro=sin_agente"'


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
    """MOYZA y MOES; admin de MOYZA; Ana (agente de MOYZA con usuario).
    Propiedades: sin agente en MOYZA (activa y archivada) y en MOES, y una de Ana."""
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

    admin = User(email="pytest.sinag.admin@example.com", full_name="Admin Sin Agente", hashed_password="x",
                 is_active=True, role=admin_role)
    admin.companies.append(moyza)
    ana_user = User(email="pytest.sinag.ana@example.com", full_name="Ana", hashed_password="x",
                    is_active=True, role=agent_role)
    ana_user.companies.append(moyza)
    ana = Agent(name="PYTEST-SINAG Ana", email="pytest.sinag.ana@example.com", is_active=True)
    ana.companies.append(moyza)
    client = Client(name="PYTEST-SINAG Propietario", phone="34600777666", status="Activo")
    client.companies.append(moyza)
    client.companies.append(moes)
    db.add_all([admin, ana_user, ana, client])
    db.flush()

    # Lo que ya hubiera sin agente en la base local no debe colarse en los conteos
    db.query(Property).filter(
        Property.agent_id.is_(None),
        Property.status != PropertyStatus.ARCHIVED,
    ).update({Property.agent_id: ana.id}, synchronize_session=False)
    db.flush()

    def prop(title, company, agent_id, status=PropertyStatus.ACTIVE):
        p = Property(title=title, address="Calle Real 12", city="Jaén", zona="Centro",
                     property_type="Piso", business_type="Venta", price=150000, status=status,
                     num_dormitorios=3, m2_construidos=90, market_entry_date=NOW - timedelta(days=40),
                     company_id=company.id, agent_id=agent_id, client_id=client.id)
        db.add(p)
        return p

    props = SimpleNamespace(
        sin_agente=prop("PYTEST-SINAG Sin agente MOYZA", moyza, None),
        de_ana=prop("PYTEST-SINAG Piso Ana", moyza, ana.id),
        archivada=prop("PYTEST-SINAG Archivada sin agente", moyza, None, PropertyStatus.ARCHIVED),
        moes=prop("PYTEST-SINAG Sin agente MOES", moes, None),
    )
    db.flush()
    db.expire_all()
    return SimpleNamespace(db=db, moyza=moyza, moes=moes, admin=admin, ana_user=ana_user, ana=ana, props=props)


def _list_html(env, user, filtro="activas"):
    from app.web.routes.properties import properties_page
    company = env.moyza

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    request = Request({
        "type": "http", "method": "GET", "scheme": "http", "server": ("testserver", 80),
        "path": "/properties", "root_path": "", "query_string": f"filtro={filtro}".encode(),
        "headers": [(b"host", b"testserver")],
        "state": {"user": user, "company": company, "allowed_companies": [company],
                  "company_ids": [company.id], "unified_view": False},
    }, receive)
    response = asyncio.run(properties_page(request, tab="mine", filtro=filtro, company_id=None,
                                           phone_country_code=None, phone_number=None,
                                           phone_country_code_other=None, db=env.db))
    assert response.status_code == 200
    return response.body.decode("utf-8")


def _card_count(html):
    """Número que pinta la tarjeta «Sin agente» (None si no está)."""
    start = html.find(CARD_HREF)
    if start < 0:
        return None
    # La ficha de filtro pinta el número en un <span> con tabular-nums (2026-12-29)
    match = re.search(r'<span class="[^"]*tabular-nums[^"]*">\s*(\d+)\s*</span>', html[start:start + 3000])
    return int(match.group(1)) if match else None


def test_admin_ve_la_tarjeta_con_el_conteo(env):
    html = _list_html(env, env.admin)
    assert CARD_HREF in html and "Sin agente" in html
    # Solo la activa de MOYZA: ni la archivada ni la de MOES
    assert _card_count(html) == 1
    assert "El captador del CRM no está en el diccionario del ETL" in html
    # Tarjeta sin marcar: el filtro activo es «Activas»
    assert "bg-amber-50 border-amber-300" not in html


def test_filtro_sin_agente_lista_solo_las_de_la_empresa_activa(env):
    html = _list_html(env, env.admin, "sin_agente")
    assert "PYTEST-SINAG Sin agente MOYZA" in html
    assert "PYTEST-SINAG Piso Ana" not in html
    assert "PYTEST-SINAG Archivada sin agente" not in html
    assert "PYTEST-SINAG Sin agente MOES" not in html
    # Tarjeta marcada, etiqueta del filtro y «Quitar filtro»
    assert "bg-amber-50 border-amber-500 ring-2 ring-amber-100" in html
    assert re.search(r"Sin agente\s*·\s*1\b", html)
    assert "Quitar filtro" in html
    assert 'name="filtro" value="sin_agente"' in html


def test_filtro_sin_agente_incluye_no_disponibles_y_otros_estados(env):
    from app.models.property import Property
    env.db.query(Property).filter(Property.id == env.props.sin_agente.id).update(
        {Property.status: PropertyStatus.RESERVED, Property.estado_inmueble: Property.NOT_AVAILABLE_STATE},
        synchronize_session=False)
    env.db.flush()
    html = _list_html(env, env.admin, "sin_agente")
    assert "PYTEST-SINAG Sin agente MOYZA" in html
    assert _card_count(html) == 1


def test_sin_propiedades_sin_agente_no_sale_la_tarjeta(env):
    from app.models.property import Property
    env.db.query(Property).filter(Property.id == env.props.sin_agente.id).update(
        {Property.agent_id: env.ana.id}, synchronize_session=False)
    env.db.flush()
    html = _list_html(env, env.admin)
    assert CARD_HREF not in html

    # Si es el filtro activo (enlace guardado), la tarjeta sigue con 0 y la tabla lo explica
    filtered = _list_html(env, env.admin, "sin_agente")
    assert _card_count(filtered) == 0
    assert "No hay propiedades sin agente" in filtered


def test_el_agente_no_ve_la_tarjeta_y_el_filtro_no_filtra(env):
    html = _list_html(env, env.ana_user)
    assert CARD_HREF not in html

    filtered = _list_html(env, env.ana_user, "sin_agente")
    assert CARD_HREF not in filtered
    # Filtro desconocido: cae en toda la cartera (sin filtro,
    # PLAN_CARTERA_COMPLETA_LISTADO.md D1) y lista sus propiedades
    assert "PYTEST-SINAG Piso Ana" in filtered
    assert "PYTEST-SINAG Sin agente MOYZA" not in filtered
    assert 'name="filtro"' not in filtered
    assert "Toda la cartera" in filtered
