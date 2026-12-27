"""
Modal «Editar propiedad» reorganizado y solo para el admin
(PLAN_PROPIEDADES_FORMULARIO_EDITAR.md).

- D1: el botón «Editar» del listado (y el modal) solo los ve el admin;
  `POST /properties/update` rechaza a un agente con flash y sin tocar nada.
- D2: el modal tiene «Gestión en la app» arriba (características extra),
  «Datos del CRM» debajo con el aviso del ETL y cada bloque en un <details>
  (el estado comercial dentro de «Información básica», porque el ETL también
  lo fija) e «Informes automáticos» al final en un <details> cerrado.
- D3: casillas «Garaje opcional» / «Venta por cuotas» en el modal; marcar y
  desmarcar deja historial «Sí» / «No»; el alta también las guarda.
- D4: el formulario Off-Market las tiene y la edición las guarda con historial.

Patrón de test_properties_manual_flags.py: las rutas se llaman en proceso con
un `Request` armado a mano, contra PostgreSQL dentro de una transacción que se
deshace al terminar. Datos con la marca PYTEST-EDITM.

    docker exec moyza_backend python -m pytest tests/test_properties_edit_modal.py -q
"""
import asyncio
import re
from datetime import datetime, timedelta
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
from starlette.requests import Request

from app.core.constants import PropertyFlag, PropertyStatus
from app.web.utils.flash import FLASH_COOKIE_NAME, decode_flash


MARK = "PYTEST-EDITM"
NOW = datetime.utcnow()
ETL_NOTICE = ("Estos datos vienen del CRM: si los cambias aquí, la siguiente pasada del ETL los vuelve "
              "a dejar como en el CRM.")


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
def env(db, monkeypatch):
    """MOYZA; admin de MOYZA; Ana (agente de MOYZA con usuario); un cliente;
    dos propiedades de Ana (una con garaje opcional)."""
    from app.core.config import settings
    from app.models.agent import Agent
    from app.models.client import Client
    from app.models.company import Company
    from app.models.property import Property
    from app.models.role import Role
    from app.models.user import User

    # Los avisos de propiedad nueva y el cruce no son lo que se prueba aquí
    monkeypatch.setattr(settings, "PROPERTY_NEW_NOTIFY_ENABLED", False)

    moyza = db.query(Company).filter_by(code="MOYZA").one()
    admin_role = db.query(Role).filter(Role.name.ilike("admin")).first()
    agent_role = db.query(Role).filter(Role.name.ilike("agent")).first()

    admin = User(email="pytest.editm.admin@example.com", full_name="Admin EDITM", hashed_password="x",
                 is_active=True, role=admin_role)
    admin.companies.append(moyza)
    ana_user = User(email="pytest.editm.ana@example.com", full_name="Ana", hashed_password="x",
                    is_active=True, role=agent_role)
    ana_user.companies.append(moyza)
    ana = Agent(name=f"{MARK} Ana", email="pytest.editm.ana@example.com", is_active=True)
    ana.companies.append(moyza)
    client = Client(name=f"{MARK} Propietario", phone="34600555777", status="Activo")
    client.companies.append(moyza)
    db.add_all([admin, ana_user, ana, client])
    db.flush()

    def prop(title, **extra):
        p = Property(title=title, address="Calle Real 12", city="Jaén", zona="Centro",
                     property_type="Piso", business_type="Venta", price=150000, status=PropertyStatus.ACTIVE,
                     moneda="EUR", pais="España", num_dormitorios=3, m2_construidos=90,
                     market_entry_date=NOW - timedelta(days=40),
                     company_id=moyza.id, agent_id=ana.id, client_id=client.id, **extra)
        db.add(p)
        return p

    props = SimpleNamespace(
        normal=prop(f"{MARK} Normal Ana"),
        garaje=prop(f"{MARK} Garaje opcional Ana", garage_optional=True),
    )
    db.flush()
    db.expire_all()
    return SimpleNamespace(db=db, moyza=moyza, admin=admin, ana_user=ana_user, ana=ana, client=client,
                           props=props)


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


def _list_html(env, user):
    from app.web.routes.properties import properties_page
    request = _request(env, user, "/properties")
    response = asyncio.run(properties_page(request, tab="mine", filtro="", company_id=None,
                                           phone_country_code=None, phone_number=None,
                                           phone_country_code_other=None, db=env.db))
    assert response.status_code == 200
    return response.body.decode("utf-8")


def _row(html, title):
    """Trozo de la fila que empieza en el título (hasta el final de la fila)."""
    start = html.find(title)
    assert start >= 0
    return html[start:html.find("</tr>", start)]


def _edit_form(prop, **extra):
    """Lo que envía el modal sin tocar nada (las casillas sin marcar no viajan)."""
    form = {
        "property_id": prop.id, "title": prop.title, "price": "150000", "moneda": "EUR",
        "property_type": "Piso", "business_type": "Venta", "client_id": prop.client_id,
        "agent_id": prop.agent_id, "description": "", "address": prop.address, "city": prop.city,
        "zona": "Centro", "pais": "España", "num_dormitorios": "3", "m2_construidos": "90",
        "status": prop.status,
    }
    form.update(extra)
    return form


def _post_update(env, user, prop, form):
    from app.web.routes.properties import update_property
    request = _request(env, user, "/properties/update", "POST", form=form)
    return asyncio.run(update_property(
        request, property_id=prop.id, title=form["title"], price=float(form["price"]),
        client_id=form["client_id"], agent_id=form["agent_id"], address=form["address"], city=form["city"],
        description=form["description"], status=form["status"], auto_send_report=False,
        report_frequency=None, report_day=None, report_hour=None, db=env.db,
    ))


def _logs(env, prop, fields=None):
    from app.models.property_change_log import PropertyChangeLog
    query = env.db.query(PropertyChangeLog).filter(PropertyChangeLog.property_id == prop.id)
    if fields:
        query = query.filter(PropertyChangeLog.field_name.in_(fields))
    return query.order_by(PropertyChangeLog.id).all()


def _reload(env, prop):
    from app.models.property import Property
    env.db.expire_all()
    return env.db.get(Property, prop.id)


# ---------------------------------------------------------------------------
# D1: botón y ruta solo para el admin
# ---------------------------------------------------------------------------

def test_admin_ve_editar_con_las_marcas_en_data(env):
    html = _list_html(env, env.admin)
    row = _row(html, f"{MARK} Garaje opcional Ana")
    assert 'onclick="editPropertyFromButton(this)"' in row
    assert 'data-garage-optional="true"' in row and 'data-installment-sale="false"' in row
    row = _row(html, f"{MARK} Normal Ana")
    assert 'data-garage-optional="false"' in row and 'data-installment-sale="false"' in row
    assert 'id="propertyModal"' in html


def test_agente_no_ve_editar_ni_el_modal(env):
    html = _list_html(env, env.ana_user)
    assert f"{MARK} Garaje opcional Ana" in html and f"{MARK} Normal Ana" in html
    assert "editPropertyFromButton" not in html
    assert 'id="propertyModal"' not in html and "Datos del CRM" not in html


def test_agente_no_puede_actualizar(env):
    prop = env.props.normal
    form = _edit_form(prop, title=f"{MARK} Cambiada", garage_optional="true")
    response = _post_update(env, env.ana_user, prop, form)
    assert response.status_code == 302
    assert response.headers["location"] == f"/properties/{prop.id}"
    flash = _flash(response)
    assert flash == {"category": "error", "message": "Solo el administrador puede editar propiedades"}
    p = _reload(env, prop)
    assert p.title == f"{MARK} Normal Ana" and p.garage_optional is False
    assert _logs(env, prop) == []


# ---------------------------------------------------------------------------
# D3: marcas desde el modal
# ---------------------------------------------------------------------------

def test_admin_marca_y_desmarca_desde_el_modal_con_historial(env):
    prop = env.props.normal
    response = _post_update(env, env.admin, prop, _edit_form(prop, garage_optional="true"))
    assert response.status_code == 302 and _flash(response)["category"] == "success"
    p = _reload(env, prop)
    assert p.garage_optional is True and p.installment_sale is False
    logs = _logs(env, prop, PropertyFlag.ALL)
    assert [(l.field_name, l.field_label, l.old_value, l.new_value) for l in logs] == [
        ("garage_optional", "Garaje opcional", "No", "Sí"),
    ]
    assert logs[0].changed_by_id == env.admin.id

    # Sin la casilla (desmarcada) vuelve a False, con su log; cuotas a la vez
    response = _post_update(env, env.admin, p, _edit_form(p, installment_sale="true"))
    assert _flash(response)["category"] == "success"
    p = _reload(env, prop)
    assert p.garage_optional is False and p.installment_sale is True
    logs = _logs(env, prop, PropertyFlag.ALL)
    assert [(l.field_name, l.old_value, l.new_value) for l in logs[1:]] == [
        ("garage_optional", "Sí", "No"),
        ("installment_sale", "No", "Sí"),
    ]


def test_admin_sin_cambiar_marcas_no_las_apunta(env):
    prop = env.props.garaje
    _post_update(env, env.admin, prop, _edit_form(prop, garage_optional="true"))
    p = _reload(env, prop)
    assert p.garage_optional is True
    assert _logs(env, prop, PropertyFlag.ALL) == []


def test_alta_guarda_las_marcas(env):
    from app.models.property import Property
    from app.web.routes.properties import create_property

    title = f"{MARK} Alta con cuotas"
    form = {"title": title, "address": "Calle Alta 1", "city": "Jaén", "price": "1000", "description": "x",
            "client_id": env.client.id, "agent_id": env.ana.id, "installment_sale": "true"}
    request = _request(env, env.admin, "/properties/create", "POST", form=form)
    response = asyncio.run(create_property(request, title=title, address="Calle Alta 1", city="Jaén",
                                           price=1000.0, description="x", client_id=env.client.id,
                                           agent_id=env.ana.id, db=env.db))
    assert _flash(response)["category"] == "success"
    created = env.db.query(Property).filter_by(title=title).one()
    assert created.installment_sale is True and created.garage_optional is False


# ---------------------------------------------------------------------------
# D2: estructura del modal
# ---------------------------------------------------------------------------

def test_modal_reorganizado_app_arriba_y_crm_en_desplegables(env):
    html = _list_html(env, env.admin)
    start = html.find('id="propertyModal"')
    modal = html[start:html.find("</form>", start)]

    app_at, crm_at = modal.find("Gestión en la app"), modal.find("Datos del CRM")
    assert 0 <= app_at < crm_at
    # Características extra en la parte de la app; el estado comercial, con los datos del CRM
    for marker in ('name="garage_optional"', 'name="installment_sale"'):
        assert app_at < modal.find(marker) < crm_at, marker
    assert "Características extra" in modal[app_at:crm_at]
    assert "El CRM no tiene este dato; el ETL no lo toca" in modal
    reports_at = modal.find("data-reports-block")
    assert crm_at < modal.find('name="status"') < reports_at
    assert crm_at < modal.find("Estado comercial") < reports_at
    # Informes automáticos: <details> cerrado al final, después del CRM
    assert re.search(r'<details class="[^"]*" data-reports-block>', modal)
    assert reports_at < modal.find('name="auto_send_report"')
    assert "Informes automáticos" in modal[reports_at:]

    # Aviso del ETL y bloques del CRM en <details> cerrados (el JS los abre en el alta)
    assert ETL_NOTICE in modal
    assert "el ETL completará estos datos desde el CRM si la referencia cruza" in modal
    blocks = re.findall(r'<details class="[^"]*" data-crm-block="(\w+)"\s*>', modal)
    assert blocks == ["basic", "identification", "location", "features", "owner"]
    for title in ("Información básica", "Identificación", "Ubicación", "Características\n",
                  "Cliente y captador"):
        assert crm_at < modal.find(title, crm_at) < reports_at, title
    assert "El ETL puede volver a asignarlos según el CRM" in modal
    # Los campos del CRM siguen con su nombre, dentro de los desplegables
    first_details = modal.find("<details")
    for name in ("title", "referencia", "address", "num_dormitorios", "client_id", "agent_id",
                 "fecha_alta", "mandato_acuerdo"):
        assert modal.find(f'name="{name}"') > first_details, name

    # JS: relleno de las marcas y modo de los desplegables
    assert "data.garageOptional" in html and "data.installmentSale" in html
    assert "setCrmMode(true)" in html and "setCrmMode(false)" in html


# ---------------------------------------------------------------------------
# D4: Off-Market
# ---------------------------------------------------------------------------

def _off_market_form(env, **overrides):
    form = {
        "property_type": "Piso", "business_type": "Venta", "price": "150.000", "moneda": "EUR",
        "address": "Calle Real 12, 3º B", "city": f"{MARK} Villanueva", "zona": "Centro",
        "cod_postal": "23001", "pais": "España", "m2_construidos": "95", "num_dormitorios": "3",
        "num_banos_aseos": "2", "description": f"{MARK} Piso", "agent_id": str(env.ana.id),
        "owner_mode": "list", "client_id": str(env.client.id),
    }
    form.update(overrides)
    return form


def test_off_market_alta_y_edicion_con_las_marcas(env):
    from app.services import off_market_service as svc
    from app.web.routes.off_market import off_market_edit, off_market_update

    env.moyza.ref_prefix = 1
    prop = svc.create(env.db, env.moyza, env.admin, _off_market_form(env, garage_optional="true"), now=NOW)
    assert prop.garage_optional is True and prop.installment_sale is False

    # El formulario de edición pinta las casillas con su valor
    request = _request(env, env.admin, f"/off-market/{prop.id}/edit")
    html = asyncio.run(off_market_edit(prop.id, request, db=env.db)).body.decode("utf-8")
    assert "Características extra" in html
    assert re.search(r'name="garage_optional"[^>]*checked', html)
    assert not re.search(r'name="installment_sale"[^>]*checked', html)

    # Edición: cuotas marcada, garaje opcional sin enviar (desmarcado)
    form = _off_market_form(env, installment_sale="true")
    request = _request(env, env.admin, f"/off-market/{prop.id}/edit", "POST", form=form)
    response = asyncio.run(off_market_update(prop.id, request, db=env.db))
    assert response.status_code == 303
    p = _reload(env, prop)
    assert p.installment_sale is True and p.garage_optional is False
    logs = _logs(env, prop, PropertyFlag.ALL)
    assert sorted((l.field_name, l.field_label, l.old_value, l.new_value) for l in logs) == [
        ("garage_optional", "Garaje opcional", "Sí", "No"),
        ("installment_sale", "Venta por cuotas", "No", "Sí"),
    ]
