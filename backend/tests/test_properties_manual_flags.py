"""
Marcas manuales «Garaje opcional» y «Venta por cuotas» de las propiedades
(PLAN_PROPIEDADES_MARCAS_GARAJE_CUOTAS.md).

- Migración e7f8a9b0c1d2: dos columnas Boolean NOT NULL con default false.
- `POST /properties/{id}/flags`: solo el admin; marca y desmarca con historial
  «Sí» / «No»; sin cambios no escribe nada.
- Listado: `filtro=garaje_opcional` / `venta_cuotas` para admin y agente, en
  cualquier estado (también No disponible), tarjetas con contador solo si hay
  alguna o es el filtro activo; badges en la fila y en el detalle; bloque
  «Marcas» del detalle solo para el admin.

Patrón de test_properties_no_agent_filter.py: las rutas se llaman en proceso
con un `Request` armado a mano, contra PostgreSQL dentro de una transacción
que se deshace al terminar.

    docker exec moyza_backend python -m pytest tests/test_properties_manual_flags.py -q
"""
import asyncio
import importlib.util
import re
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
from starlette.requests import Request

from app.core.constants import PropertyFlag, PropertyStatus
from app.web.utils.flash import FLASH_COOKIE_NAME, decode_flash


NOW = datetime.utcnow()
GARAGE_CARD = 'href="/properties?filtro=garaje_opcional"'
INSTALLMENT_CARD = 'href="/properties?filtro=venta_cuotas"'
MIGRATION = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "e7f8a9b0c1d2_property_manual_flags.py"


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
    """MOYZA y MOES; admin de MOYZA; Ana y Bea (agentes de MOYZA, Ana con usuario).
    Propiedades de Ana: con garaje opcional, con cuotas (No disponible), sin
    marcas y archivada con las dos; de Bea con las dos; de MOES con las dos."""
    from app.models.agent import Agent
    from app.models.client import Client
    from app.models.company import Company
    from app.models.property import Property
    from app.models.role import Role
    from app.models.user import User

    # Lo que ya estuviera marcado en la base local no debe colarse en los conteos
    db.query(Property).filter(
        (Property.garage_optional.is_(True)) | (Property.installment_sale.is_(True))
    ).update({Property.garage_optional: False, Property.installment_sale: False}, synchronize_session=False)
    db.flush()

    moyza = db.query(Company).filter_by(code="MOYZA").one()
    moes = db.query(Company).filter_by(code="MOES").one()
    admin_role = db.query(Role).filter(Role.name.ilike("admin")).first()
    agent_role = db.query(Role).filter(Role.name.ilike("agent")).first()

    admin = User(email="pytest.flags.admin@example.com", full_name="Admin Marcas", hashed_password="x",
                 is_active=True, role=admin_role)
    admin.companies.append(moyza)
    ana_user = User(email="pytest.flags.ana@example.com", full_name="Ana", hashed_password="x",
                    is_active=True, role=agent_role)
    ana_user.companies.append(moyza)
    ana = Agent(name="PYTEST-FLAGS Ana", email="pytest.flags.ana@example.com", is_active=True)
    ana.companies.append(moyza)
    bea = Agent(name="PYTEST-FLAGS Bea", email="pytest.flags.bea@example.com", is_active=True)
    bea.companies.append(moyza)
    client = Client(name="PYTEST-FLAGS Propietario", phone="34600555444", status="Activo")
    client.companies.append(moyza)
    client.companies.append(moes)
    db.add_all([admin, ana_user, ana, bea, client])
    db.flush()

    def prop(title, company, agent_id, status=PropertyStatus.ACTIVE, **extra):
        p = Property(title=title, address="Calle Real 12", city="Jaén", zona="Centro",
                     property_type="Piso", business_type="Venta", price=150000, status=status,
                     num_dormitorios=3, m2_construidos=90, market_entry_date=NOW - timedelta(days=40),
                     company_id=company.id, agent_id=agent_id, client_id=client.id, **extra)
        db.add(p)
        return p

    props = SimpleNamespace(
        garaje=prop("PYTEST-FLAGS Garaje opcional Ana", moyza, ana.id, garage_optional=True),
        cuotas=prop("PYTEST-FLAGS Cuotas Ana", moyza, ana.id, installment_sale=True,
                    estado_inmueble=Property.NOT_AVAILABLE_STATE),
        normal=prop("PYTEST-FLAGS Normal Ana", moyza, ana.id),
        archivada=prop("PYTEST-FLAGS Archivada Ana", moyza, ana.id, PropertyStatus.ARCHIVED,
                       garage_optional=True, installment_sale=True),
        bea=prop("PYTEST-FLAGS Ambas Bea", moyza, bea.id, garage_optional=True, installment_sale=True),
        moes=prop("PYTEST-FLAGS Ambas MOES", moes, None, garage_optional=True, installment_sale=True),
    )
    db.flush()
    db.expire_all()
    return SimpleNamespace(db=db, moyza=moyza, moes=moes, admin=admin, ana_user=ana_user, ana=ana,
                           bea=bea, props=props)


def _request(env, user, path, method="GET", form=None, query=""):
    company = env.moyza
    body = urlencode(form or {}, doseq=True).encode()
    headers = [(b"host", b"testserver")]
    if form is not None:
        headers.append((b"content-type", b"application/x-www-form-urlencoded"))

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    return Request({
        "type": "http", "method": method, "scheme": "http", "server": ("testserver", 80),
        "path": path, "root_path": "", "query_string": query.encode(), "headers": headers,
        "state": {"user": user, "company": company, "allowed_companies": [company],
                  "company_ids": [company.id], "unified_view": False},
    }, receive)


def _flash(response):
    cookie = response.headers.get("set-cookie", "")
    if f"{FLASH_COOKIE_NAME}=" not in cookie:
        return None
    raw = cookie.split(f"{FLASH_COOKIE_NAME}=", 1)[1].split(";", 1)[0].strip('"')
    return decode_flash(raw)[0]


def _post_flags(env, user, prop, garage=False, installment=False):
    from app.web.routes.properties import update_property_flags
    form = {}
    if garage:
        form["garage_optional"] = "true"
    if installment:
        form["installment_sale"] = "true"
    request = _request(env, user, f"/properties/{prop.id}/flags", "POST", form=form)
    return asyncio.run(update_property_flags(prop.id, request, garage_optional=garage,
                                             installment_sale=installment, db=env.db))


def _list_html(env, user, filtro=""):
    from app.web.routes.properties import properties_page
    request = _request(env, user, "/properties", query=f"filtro={filtro}" if filtro else "")
    response = asyncio.run(properties_page(request, tab="mine", filtro=filtro, company_id=None,
                                           phone_country_code=None, phone_number=None,
                                           phone_country_code_other=None, db=env.db))
    assert response.status_code == 200
    return response.body.decode("utf-8")


def _detail_html(env, user, prop):
    from app.web.routes.properties import property_detail
    request = _request(env, user, f"/properties/{prop.id}")
    response = asyncio.run(property_detail(prop.id, request, db=env.db))
    assert response.status_code == 200
    return response.body.decode("utf-8")


def _card_count(html, card_href):
    """Número que pinta la tarjeta (None si no está)."""
    start = html.find(card_href)
    if start < 0:
        return None
    # La ficha de filtro pinta el número en un <span> con tabular-nums (2026-12-29)
    match = re.search(r'<span class="[^"]*tabular-nums[^"]*">\s*(\d+)\s*</span>', html[start:start + 3000])
    return int(match.group(1)) if match else None


def _logs(env, prop):
    from app.models.property_change_log import PropertyChangeLog
    return (
        env.db.query(PropertyChangeLog)
        .filter(PropertyChangeLog.property_id == prop.id)
        .order_by(PropertyChangeLog.id)
        .all()
    )


def _reload(env, prop):
    from app.models.property import Property
    env.db.expire_all()
    return env.db.get(Property, prop.id)


# ---------------------------------------------------------------------------
# Migración, constantes y modelo
# ---------------------------------------------------------------------------

def test_migracion_revision_y_columnas(db):
    spec = importlib.util.spec_from_file_location("mig_e7f8a9b0c1d2", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == "e7f8a9b0c1d2"
    assert module.down_revision == "d6e7f8a9b0c1"
    source = MIGRATION.read_text(encoding="utf-8")
    assert "'garage_optional'" in source and "'installment_sale'" in source
    assert "PLAN_PROPIEDADES_MARCAS_GARAJE_CUOTAS.md" in source

    from sqlalchemy import text
    rows = db.execute(text(
        "select column_name, data_type, is_nullable, column_default from information_schema.columns "
        "where table_name='properties' and column_name in ('garage_optional','installment_sale')"
    )).all()
    columns = {row[0]: row for row in rows}
    assert set(columns) == {"garage_optional", "installment_sale"}
    for row in columns.values():
        assert row[1] == "boolean" and row[2] == "NO" and row[3] == "false"


def test_constante_unica_fuente():
    assert PropertyFlag.ALL == ("garage_optional", "installment_sale")
    assert PropertyFlag.LABELS == {"garage_optional": "Garaje opcional", "installment_sale": "Venta por cuotas"}
    assert PropertyFlag.FILTERS == {"garage_optional": "garaje_opcional", "installment_sale": "venta_cuotas"}
    assert PropertyFlag.BADGES == {"garage_optional": "Garaje opcional", "installment_sale": "Cuotas"}
    assert PropertyFlag.for_filter("venta_cuotas") == "installment_sale"
    assert PropertyFlag.for_filter("off_market") is None

    from app.web.routes.properties import _FIELD_LABELS
    assert _FIELD_LABELS["garage_optional"] == "Garaje opcional"
    assert _FIELD_LABELS["installment_sale"] == "Venta por cuotas"


def test_defaults_del_modelo(env):
    from app.models.property import Property
    p = Property(title="PYTEST-FLAGS Default", address="x", city="Jaén", status=PropertyStatus.ACTIVE,
                 company_id=env.moyza.id)
    env.db.add(p)
    env.db.flush()
    p = _reload(env, p)
    assert p.garage_optional is False and p.installment_sale is False


# ---------------------------------------------------------------------------
# POST /properties/{id}/flags
# ---------------------------------------------------------------------------

def test_admin_marca_y_desmarca_con_historial(env):
    prop = env.props.normal
    response = _post_flags(env, env.admin, prop, garage=True, installment=True)
    assert response.status_code == 303
    assert response.headers["location"] == f"/properties/{prop.id}"
    flash = _flash(response)
    assert flash["category"] == "success" and flash["message"] == "Características extra guardadas"
    p = _reload(env, prop)
    assert p.garage_optional is True and p.installment_sale is True
    logs = _logs(env, prop)
    assert [(l.field_name, l.field_label, l.old_value, l.new_value) for l in logs] == [
        ("garage_optional", "Garaje opcional", "No", "Sí"),
        ("installment_sale", "Venta por cuotas", "No", "Sí"),
    ]
    assert all(l.changed_by_id == env.admin.id for l in logs)

    # Desmarca solo una: un log más
    response = _post_flags(env, env.admin, prop, garage=False, installment=True)
    assert _flash(response)["message"] == "Características extra guardadas"
    p = _reload(env, prop)
    assert p.garage_optional is False and p.installment_sale is True
    logs = _logs(env, prop)
    assert len(logs) == 3
    assert (logs[-1].field_name, logs[-1].old_value, logs[-1].new_value) == ("garage_optional", "Sí", "No")


def test_admin_sin_cambios_no_escribe_historial(env):
    prop = env.props.garaje
    response = _post_flags(env, env.admin, prop, garage=True, installment=False)
    assert response.status_code == 303
    assert _flash(response)["category"] == "info"
    assert _logs(env, prop) == []
    p = _reload(env, prop)
    assert p.garage_optional is True and p.installment_sale is False


def test_agente_no_puede_marcar(env):
    prop = env.props.normal
    response = _post_flags(env, env.ana_user, prop, garage=True, installment=True)
    assert response.status_code == 303
    assert response.headers["location"] == f"/properties/{prop.id}"
    flash = _flash(response)
    assert flash["category"] == "error" and flash["message"].startswith("Solo el administrador puede marcar")
    p = _reload(env, prop)
    assert p.garage_optional is False and p.installment_sale is False
    assert _logs(env, prop) == []


def test_admin_no_marca_propiedad_de_otra_empresa(env):
    prop = env.props.moes
    response = _post_flags(env, env.admin, prop, garage=False, installment=False)
    assert response.headers["location"] == "/properties"
    assert _flash(response)["message"] == "Propiedad no encontrada"
    p = _reload(env, prop)
    assert p.garage_optional is True and p.installment_sale is True


# ---------------------------------------------------------------------------
# Listado: filtros, contadores y tarjetas
# ---------------------------------------------------------------------------

def test_admin_contadores_y_tarjetas(env):
    html = _list_html(env, env.admin)
    # Garaje opcional: Ana (activa) y Bea; ni la archivada ni la de MOES
    assert _card_count(html, GARAGE_CARD) == 2
    # Cuotas: Ana (No disponible) y Bea
    assert _card_count(html, INSTALLMENT_CARD) == 2
    assert "Ver propiedades con garaje opcional" in html
    assert "Ver propiedades con venta por cuotas" in html


def test_admin_filtro_garaje_opcional(env):
    html = _list_html(env, env.admin, "garaje_opcional")
    assert "PYTEST-FLAGS Garaje opcional Ana" in html
    assert "PYTEST-FLAGS Ambas Bea" in html
    assert "PYTEST-FLAGS Cuotas Ana" not in html
    assert "PYTEST-FLAGS Normal Ana" not in html
    assert "PYTEST-FLAGS Archivada Ana" not in html
    assert "PYTEST-FLAGS Ambas MOES" not in html
    assert re.search(r"Garaje opcional\s*·\s*2\b", html)
    assert "Quitar filtro" in html
    assert 'name="filtro" value="garaje_opcional"' in html


def test_admin_filtro_venta_cuotas_incluye_no_disponible(env):
    html = _list_html(env, env.admin, "venta_cuotas")
    assert "PYTEST-FLAGS Cuotas Ana" in html
    assert "PYTEST-FLAGS Ambas Bea" in html
    assert "PYTEST-FLAGS Garaje opcional Ana" not in html
    assert "PYTEST-FLAGS Normal Ana" not in html
    assert re.search(r"Venta por cuotas\s*·\s*2\b", html)


def test_agente_filtra_solo_las_suyas(env):
    html = _list_html(env, env.ana_user)
    assert _card_count(html, GARAGE_CARD) == 1
    assert _card_count(html, INSTALLMENT_CARD) == 1

    garage = _list_html(env, env.ana_user, "garaje_opcional")
    assert "PYTEST-FLAGS Garaje opcional Ana" in garage
    assert "PYTEST-FLAGS Ambas Bea" not in garage
    assert "PYTEST-FLAGS Normal Ana" not in garage

    installment = _list_html(env, env.ana_user, "venta_cuotas")
    assert "PYTEST-FLAGS Cuotas Ana" in installment
    assert "PYTEST-FLAGS Garaje opcional Ana" not in installment


def test_sin_marcadas_no_salen_las_tarjetas_salvo_filtro_activo(env):
    from app.models.property import Property
    env.db.query(Property).update(
        {Property.garage_optional: False, Property.installment_sale: False}, synchronize_session=False)
    env.db.flush()
    html = _list_html(env, env.admin)
    assert GARAGE_CARD not in html and INSTALLMENT_CARD not in html

    filtered = _list_html(env, env.admin, "garaje_opcional")
    assert _card_count(filtered, GARAGE_CARD) == 0
    assert INSTALLMENT_CARD not in filtered
    assert "No hay propiedades con garaje opcional" in filtered

    filtered = _list_html(env, env.admin, "venta_cuotas")
    assert _card_count(filtered, INSTALLMENT_CARD) == 0
    assert "No hay propiedades con venta por cuotas" in filtered


def test_filtro_desconocido_cae_en_toda_la_cartera(env):
    html = _list_html(env, env.admin, "garaje")
    assert "Toda la cartera" in html
    assert "PYTEST-FLAGS Normal Ana" in html
    assert "PYTEST-FLAGS Garaje opcional Ana" in html
    assert 'name="filtro"' not in html


# ---------------------------------------------------------------------------
# Badges y bloque «Marcas»
# ---------------------------------------------------------------------------

def _badge(html, text):
    """¿Pinta `ui.badge(text)`? (el macro deja el texto entre `>` y `</span>`)."""
    return re.search(r">\s*" + re.escape(text) + r"\s*</span>", html) is not None


def _row(html, title):
    """Trozo de la fila que empieza en el título (hasta la siguiente fila)."""
    start = html.find(title)
    assert start >= 0
    end = html.find("</tr>", start)
    return html[start:end]


def test_badges_en_la_fila(env):
    html = _list_html(env, env.admin)
    row = _row(html, "PYTEST-FLAGS Ambas Bea")
    assert _badge(row, "Garaje opcional") and _badge(row, "Cuotas")
    row = _row(html, "PYTEST-FLAGS Garaje opcional Ana")
    assert _badge(row, "Garaje opcional") and not _badge(row, "Cuotas")
    row = _row(html, "PYTEST-FLAGS Normal Ana")
    assert not _badge(row, "Garaje opcional") and not _badge(row, "Cuotas")


def test_badges_en_resto_de_propiedades(env):
    """Pestaña «Resto de propiedades» del agente (filas de solo lectura)."""
    from app.web.routes.properties import properties_page
    request = _request(env, env.ana_user, "/properties", query="tab=others")
    response = asyncio.run(properties_page(request, tab="others", filtro="", company_id=None,
                                           phone_country_code=None, phone_number=None,
                                           phone_country_code_other=None, db=env.db))
    html = response.body.decode("utf-8")
    row = _row(html, "PYTEST-FLAGS Ambas Bea")
    assert _badge(row, "Garaje opcional") and _badge(row, "Cuotas")


def test_detalle_badges_y_bloque_marcas_solo_admin(env):
    prop = env.props.garaje
    admin_html = _detail_html(env, env.admin, prop)
    assert 'id="marcas"' in admin_html
    assert f'action="/properties/{prop.id}/flags"' in admin_html
    assert "El CRM no tiene estos datos: se marcan aquí a mano y el ETL no los toca." in admin_html
    assert re.search(r'name="garage_optional"[^>]*checked', admin_html)
    assert not re.search(r'name="installment_sale"[^>]*checked', admin_html)
    assert _badge(admin_html, "Garaje opcional")

    agent_html = _detail_html(env, env.ana_user, prop)
    assert 'id="marcas"' not in agent_html
    assert "/flags" not in agent_html
    # El badge de la cabecera sí lo ve el agente
    assert _badge(agent_html, "Garaje opcional")
    assert not _badge(agent_html, "Cuotas")


def test_detalle_historial_con_las_marcas(env):
    prop = env.props.normal
    _post_flags(env, env.admin, prop, garage=True)
    for user in (env.admin, env.ana_user):
        html = _detail_html(env, user, _reload(env, prop))
        assert re.search(r'Garaje opcional\s*</span>\s*</td>.*?title="No".*?title="Sí"', html, re.S)
