"""
Propiedades off-market, fase 2: rutas y pantallas (PLAN_PROPIEDADES_OFF_MARKET.md §3.5, §5 «Rutas»).

Las rutas se llaman en proceso con un `Request` armado a mano (patrón de
test_property_review_routes.py y test_properties_no_agent_filter.py) contra
PostgreSQL dentro de una transacción externa que se deshace al terminar. El
escenario se confirma al final del fixture (como test_off_market_service.py)
para que el `rollback` del servicio ante un error de validación no se lo lleve.
Datos con la marca PYTEST-OFFMARKET.

- Alta desde el formulario -> ficha con flash; error de validación -> 400 con
  el mensaje junto al campo y lo enviado.
- Solo admin: el agente no entra en /off-market, el alta, la edición ni el lookup.
- Propiedades: badge, tarjeta y filtro `off_market` (admin y agente); la otra
  empresa la ve en su pestaña de solo lectura con el badge.
- Ficha: bloque off-market con encargo para el admin y sin él para el agente.
- Lookup del propietario: existe / no existe / teléfono no válido.
- Edición: conserva referencia y empresa; otra empresa o una del CRM -> 404;
  el modal de Propiedades no edita una off-market.

    docker exec moyza_backend python -m pytest tests/test_off_market_routes.py -q
"""
import asyncio
from datetime import datetime
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
from starlette.requests import Request

from app.core.constants import PropertySource
from app.services import off_market_service as svc
from app.web.utils.flash import FLASH_COOKIE_NAME, decode_flash

MARK = "PYTEST-OFFMARKET"
CITY = f"{MARK} Villanueva"
NOW = datetime(2026, 12, 18, 10, 0)
PHONE_OWNER = "34698700111"   # inventado: los clientes reales no lo tienen
PHONE_NEW = "698700112"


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
    """MOYZA (prefijo 1) y MOES (2); admin de MOYZA, admin solo de MOES; Ana
    (agente de MOYZA, captadora) y Bea (agente de MOYZA, otra); un propietario
    de MOYZA; una off-market de Ana ya dada de alta y una propiedad del CRM."""
    from app.core.config import settings
    from app.models.agent import Agent
    from app.models.client import Client
    from app.models.company import Company
    from app.models.property import Property
    from app.models.role import Role
    from app.models.user import User

    # Los avisos y el cruce no son lo que se prueba aquí
    monkeypatch.setattr(settings, "PROPERTY_NEW_NOTIFY_ENABLED", False)

    moyza = db.query(Company).filter_by(code="MOYZA").one()
    moes = db.query(Company).filter_by(code="MOES").one()
    moyza.ref_prefix, moes.ref_prefix = 1, 2
    admin_role = db.query(Role).filter(Role.name.ilike("admin")).first()
    agent_role = db.query(Role).filter(Role.name.ilike("agent")).first()

    admin = User(email="pytest.offmr.admin@example.com", full_name="Admin OFFMR", hashed_password="x",
                 is_active=True, role=admin_role)
    admin.companies.append(moyza)
    admin_moes = User(email="pytest.offmr.adminmoes@example.com", full_name="Admin MOES OFFMR",
                      hashed_password="x", is_active=True, role=admin_role)
    admin_moes.companies.append(moes)
    users, agents = {}, {}
    for key in ("ana", "bea"):
        email = f"pytest.offmr.{key}@example.com"
        users[key] = User(email=email, full_name=key.title(), hashed_password="x", is_active=True, role=agent_role)
        users[key].companies.append(moyza)
        agents[key] = Agent(name=f"{MARK} {key.title()}", email=email, is_active=True)
        agents[key].companies.append(moyza)
    owner = Client(name=f"{MARK} Dueña", phone=PHONE_OWNER, status="Activo")
    owner.companies.append(moyza)
    db.add_all([admin, admin_moes, owner, *users.values(), *agents.values()])
    db.flush()

    crm = Property(title=f"{MARK} CRM 1114", referencia="91114", address="Calle CRM 1", city=CITY,
                   property_type="Piso", business_type="Venta", price=99000, status="Activa",
                   company_id=moyza.id, agent_id=agents["ana"].id, client_id=owner.id)
    db.add(crm)
    db.flush()

    env = SimpleNamespace(db=db, moyza=moyza, moes=moes, admin=admin, admin_moes=admin_moes, users=users,
                          agents=agents, owner=owner, crm=crm)
    env.prop = svc.create(db, moyza, admin, _form(env, client_id=str(owner.id)), now=NOW)
    db.commit()
    return env


def _form(env, **overrides):
    form = {
        "property_type": "Piso",
        "business_type": "Venta",
        "price": "150.000",
        "moneda": "EUR",
        "address": "Calle Real 12, 3º B",
        "city": CITY,
        "zona": "Centro",
        "cod_postal": "23001",
        "pais": "España",
        "m2_construidos": "95",
        "num_dormitorios": "3",
        "num_banos_aseos": "2",
        "description": f"{MARK} Piso luminoso",
        "agent_id": str(env.agents["ana"].id),
        "owner_mode": "phone",
        "owner_phone_country_code": "34",
        "owner_phone_number": PHONE_NEW,
        "owner_name": f"{MARK} Propietario nuevo",
        "year_built": "1998",
        "orientation": "SE",
        "has_pool": "1",
        "fees": "3",
        "fees_unit": "%",
        "exclusive": "1",
        "exclusive_months": "6",
        "internal_notes": f"{MARK} Llamar por la tarde",
    }
    form.update(overrides)
    return {k: v for k, v in form.items() if v is not None}


def _request(user, path, company, method="GET", form=None, query=""):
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


def _html(response):
    return response.body.decode("utf-8")


def _list(env, user, filtro="", search=""):
    from app.web.routes.off_market import off_market_list
    request = _request(user, "/off-market", env.moyza, query=urlencode({"filtro": filtro, "search": search}))
    return asyncio.run(off_market_list(request, filtro=filtro, search=search, db=env.db))


def _create(env, user, form):
    from app.web.routes.off_market import off_market_create
    request = _request(user, "/off-market/new", env.moyza, "POST", form=form)
    return asyncio.run(off_market_create(request, db=env.db)), request


def _edit_get(env, user, property_id, company=None):
    from app.web.routes.off_market import off_market_edit
    request = _request(user, f"/off-market/{property_id}/edit", company or env.moyza)
    return asyncio.run(off_market_edit(property_id, request, db=env.db))


def _edit_post(env, user, property_id, form, company=None):
    from app.web.routes.off_market import off_market_update
    request = _request(user, f"/off-market/{property_id}/edit", company or env.moyza, "POST", form=form)
    return asyncio.run(off_market_update(property_id, request, db=env.db))


def _lookup(env, user, number, code="34", other=""):
    import json
    from app.web.routes.off_market import owner_lookup
    request = _request(user, "/off-market/owner-lookup", env.moyza)
    response = asyncio.run(owner_lookup(request, phone_country_code=code, phone_number=number,
                                        phone_country_code_other=other, db=env.db))
    return response.status_code, json.loads(response.body)


def _properties_html(env, user, filtro="", tab="mine", company=None, company_id=None):
    from app.web.routes.properties import properties_page
    company = company or env.moyza
    request = _request(user, "/properties", company, query=urlencode({"filtro": filtro, "tab": tab}))
    response = asyncio.run(properties_page(request, tab=tab, filtro=filtro, company_id=company_id,
                                           phone_country_code=None, phone_number=None,
                                           phone_country_code_other=None, db=env.db))
    assert response.status_code == 200
    return _html(response)


def _detail_html(env, user):
    from app.web.routes.properties import property_detail
    request = _request(user, f"/properties/{env.prop.id}", env.moyza)
    response = asyncio.run(property_detail(env.prop.id, request, db=env.db))
    assert response.status_code == 200
    return _html(response)


def _row(html, title, length=1500):
    """Trozo del HTML desde la fila con ese título."""
    start = html.find(f">{title}")
    if start < 0:
        start = html.find(title)
    return html[start:start + length] if start >= 0 else ""


# ---------------------------------------------------------------------------
# Alta
# ---------------------------------------------------------------------------

def test_admin_crea_desde_el_formulario_y_acaba_en_la_ficha(env):
    from app.models.property import Property

    response, request = _create(env, env.admin, _form(env, address="Calle Nueva 5"))
    assert response.status_code == 303
    prop = env.db.query(Property).filter(Property.address == "Calle Nueva 5").one()
    assert response.headers["location"] == f"/properties/{prop.id}#off-market"
    assert _flash(response) == {"category": "success", "message": f"Propiedad {prop.title} creada · sube las fotos"}
    assert prop.is_off_market and prop.company_id == env.moyza.id and prop.referencia is None
    assert prop.title == prop.off_market_ref and prop.title.startswith("1") and len(prop.title) == 5
    # Propietario nuevo creado con el teléfono del selector con prefijo
    assert prop.client.name == f"{MARK} Propietario nuevo" and prop.client.phone == "34" + PHONE_NEW
    # Registro de actividad con la propiedad creada
    assert request.state.activity_path == f"/off-market/new/{prop.id}"


def test_formulario_nuevo_se_pinta_con_las_sugerencias(env):
    from app.web.routes.off_market import off_market_new
    response = asyncio.run(off_market_new(_request(env.admin, "/off-market/new", env.moyza), db=env.db))
    assert response.status_code == 200
    html = _html(response)
    assert 'action="/off-market/new"' in html and html.count("<form id=\"offMarketForm\"") == 1
    for section in ('id="inmueble"', 'id="ubicacion"', 'id="propietario"', 'id="agente"'):
        assert section in html
    # Población del árbol de ubicaciones y su zona en el mapa para el JS
    assert f'<option value="{CITY}">' in html
    assert '"Centro"' in html.split('id="zonesByCity"', 1)[1][:20000]
    # Captador: activos de la empresa; propietario de la lista; sin estado comercial en el alta
    assert f"{MARK} Ana" in html and f"{MARK} Dueña" in html
    assert 'name="status"' not in html
    assert 'name="owner_phone_number"' in html and 'value="España"' in html
    # Operación: Venta preseleccionada en el alta
    business = html[html.find('name="business_type"'):html.find('name="business_type"') + 800]
    assert '<option value="Venta" selected>' in business


def test_error_de_validacion_repinta_con_el_mensaje_junto_al_campo(env):
    from app.models.property import Property
    before = env.db.query(Property).filter(Property.source == PropertySource.OFF_MARKET).count()

    response, _ = _create(env, env.admin, _form(env, price="", address="Calle Que Se Conserva 9"))
    assert response.status_code == 400
    html = _html(response)
    # Mensaje junto al campo (el del servicio) y el campo marcado
    assert "Escribe el precio" in html
    price_input = html[html.find('id="price"'):html.find('id="price"') + 600]
    assert 'aria-invalid="true"' in price_input
    # Lo enviado no se pierde
    assert 'value="Calle Que Se Conserva 9"' in html
    assert f'value="{MARK} Propietario nuevo"' in html
    # La sección marcada en rojo en la barra
    nav = html[html.find('aria-label="Secciones del formulario"'):]
    assert 'href="#inmueble"' in nav and "bg-red-600" in nav[:nav.find('href="#ubicacion"')]
    assert env.db.query(Property).filter(Property.source == PropertySource.OFF_MARKET).count() == before


def test_varios_errores_dan_un_resumen_con_enlaces(env):
    response, _ = _create(env, env.admin, _form(env, price="", cod_postal="123", agent_id=""))
    assert response.status_code == 400
    html = _html(response)
    assert "Revisa los 3 campos marcados." in html
    summary = html[html.find('id="formErrors"'):html.find('id="offMarketForm"')]
    for anchor in ("#price", "#cod_postal", "#agent_id"):
        assert f'href="{anchor}"' in summary
    assert "El código postal debe tener 5 dígitos" in html and "Elige el agente captador" in html


# ---------------------------------------------------------------------------
# Solo admin (D5)
# ---------------------------------------------------------------------------

def test_agente_no_entra_en_off_market(env):
    from app.web.routes.off_market import off_market_new
    ana = env.users["ana"]
    for response in (
        _list(env, ana),
        asyncio.run(off_market_new(_request(ana, "/off-market/new", env.moyza), db=env.db)),
        _create(env, ana, _form(env))[0],
        _edit_get(env, ana, env.prop.id),
        _edit_post(env, ana, env.prop.id, _form(env, client_id=str(env.owner.id))),
    ):
        assert response.status_code == 302
        assert response.headers["location"] == "/properties"
        assert _flash(response)["category"] == "error"
    status, data = _lookup(env, ana, PHONE_OWNER[2:])
    assert status == 403 and data["found"] is False


# ---------------------------------------------------------------------------
# Listado /off-market
# ---------------------------------------------------------------------------

def test_listado_off_market_con_tarjetas_y_buscador(env):
    response = _list(env, env.admin)
    assert response.status_code == 200
    html = _html(response)
    assert "Propiedades Off-Market" in html and 'href="/off-market/new"' in html
    assert f'href="/properties/{env.prop.id}"' in html
    assert env.crm.title not in html
    assert "En cartera" in html and "Sin fotos" in html

    # Buscar por el propietario y por la población
    assert f'href="/properties/{env.prop.id}"' in _html(_list(env, env.admin, search=f"{MARK} Dueña"))
    html = _html(_list(env, env.admin, search="no-existe-xyz"))
    assert f'href="/properties/{env.prop.id}"' not in html
    assert "No hay propiedades off-market con estos filtros" in html

    # «Sin fotos»: en esta fase ninguna tiene fotos
    assert f'href="/properties/{env.prop.id}"' in _html(_list(env, env.admin, filtro="sin_fotos"))


# ---------------------------------------------------------------------------
# Propiedades: badge, tarjeta y filtro (D17)
# ---------------------------------------------------------------------------

def test_listado_de_propiedades_badge_y_filtro_para_el_admin(env):
    html = _properties_html(env, env.admin)
    assert 'href="/properties?filtro=off_market"' in html
    assert "Off-market" in _row(html, env.prop.title)
    # La del CRM sin badge y con el modal de siempre; la off-market edita en Off-Market
    assert "Off-market" not in _row(html, env.crm.title, 300)
    assert f'href="/off-market/{env.prop.id}/edit"' in html
    # Botones «Ver ficha comercial» y «Descargar ficha PDF» solo en la fila off-market
    assert f'href="/properties/{env.prop.id}/sheet"' in html
    assert f'href="/properties/{env.prop.id}/sheet.pdf"' in html
    assert f'href="/properties/{env.crm.id}/sheet"' not in html

    filtered = _properties_html(env, env.admin, filtro="off_market")
    assert "Mostrando:" in filtered and "Off-market ·" in " ".join(filtered.split())
    assert f'href="/properties/{env.prop.id}"' in filtered
    assert f'href="/properties/{env.crm.id}"' not in filtered


def test_filtro_off_market_para_el_agente(env):
    ana_html = _properties_html(env, env.users["ana"], filtro="off_market")
    assert f'href="/properties/{env.prop.id}"' in ana_html
    assert f'href="/properties/{env.crm.id}"' not in ana_html
    assert f'href="/properties/{env.prop.id}/sheet"' in ana_html
    # El agente no edita una off-market: ni el modal ni el formulario
    assert f'href="/off-market/{env.prop.id}/edit"' not in ana_html
    # Bea no tiene ninguna suya: filtro activo, vacío, con su tarjeta
    bea_html = _properties_html(env, env.users["bea"], filtro="off_market")
    assert "No hay propiedades off-market" in bea_html
    assert 'href="/properties?filtro=off_market"' in bea_html


def test_otra_empresa_la_ve_en_su_pestana_de_solo_lectura(env):
    html = _properties_html(env, env.admin_moes, tab="other_company", company=env.moes, company_id=env.moyza.id)
    row = _row(html, env.prop.title)
    assert row and "Off-market" in row


def test_modal_de_propiedades_no_edita_una_off_market(env):
    from app.web.routes.properties import update_property
    form = {"property_id": env.prop.id, "title": "OTRA", "price": 1, "client_id": env.owner.id,
            "agent_id": env.agents["ana"].id, "address": "x", "city": "y", "status": "Activa"}
    request = _request(env.admin, "/properties/update", env.moyza, "POST", form=form)
    response = asyncio.run(update_property(request, property_id=env.prop.id, title="OTRA", price=1,
                                           client_id=env.owner.id, agent_id=env.agents["ana"].id, address="x",
                                           city="y", description="", status="Activa", auto_send_report=False,
                                           report_frequency=None, report_day=None, report_hour=None, db=env.db))
    assert response.status_code == 302
    assert response.headers["location"] == f"/off-market/{env.prop.id}/edit"
    env.db.expire_all()
    assert env.prop.title == env.prop.off_market_ref


# ---------------------------------------------------------------------------
# Ficha
# ---------------------------------------------------------------------------

def test_ficha_con_bloque_off_market_y_encargo_para_el_admin(env):
    html = _detail_html(env, env.admin)
    block = html[html.find('id="off-market"'):]
    assert block and "Datos extra" in block and "Encargo" in block
    assert "3 % + IVA" in block and "Sí · 6 meses" in block
    assert f"{MARK} Llamar por la tarde" in block
    assert "Sureste" in block and "1998" in block
    assert f'href="/off-market/{env.prop.id}/edit"' in block
    # Badge junto al título y sin «Enlace en la web»
    title_start = html.find('<h1 class="text-xl')
    assert "Off-market" in html[title_start:html.find("</h1>", title_start)]
    assert "Enlace en la web" not in html


def test_ficha_sin_encargo_para_el_agente(env):
    html = _detail_html(env, env.users["ana"])
    block = html[html.find('id="off-market"'):]
    assert "Datos extra" in block and "Sureste" in block
    assert "Encargo" not in block and "3 % + IVA" not in html
    assert f"{MARK} Llamar por la tarde" not in html
    assert f'href="/off-market/{env.prop.id}/edit"' not in html


# ---------------------------------------------------------------------------
# Lookup del propietario (D7)
# ---------------------------------------------------------------------------

def test_lookup_propietario_existente_y_no_existente(env):
    status, data = _lookup(env, env.admin, "698 70 01 11")
    assert status == 200
    assert data["found"] is True and data["id"] == env.owner.id and data["name"] == f"{MARK} Dueña"
    assert data["companies"] == [env.moyza.name] and data["in_company"] is True

    status, data = _lookup(env, env.admin, "698700199")
    assert status == 200 and data["found"] is False and data["error"] is None

    status, data = _lookup(env, env.admin, "12")
    assert data["found"] is False and data["error"]

    status, data = _lookup(env, env.admin, "")
    assert data == {"found": False, "error": None}


def test_lookup_de_un_propietario_de_la_otra_empresa(env):
    env.owner.companies = [env.moes]
    env.db.commit()
    status, data = _lookup(env, env.admin, PHONE_OWNER[2:])
    assert data["found"] is True and data["in_company"] is False and data["companies"] == [env.moes.name]


# ---------------------------------------------------------------------------
# Edición
# ---------------------------------------------------------------------------

def test_edicion_se_pinta_con_los_valores_y_el_estado(env):
    response = _edit_get(env, env.admin, env.prop.id)
    assert response.status_code == 200
    html = _html(response)
    assert f'action="/off-market/{env.prop.id}/edit"' in html
    assert 'value="150000"' in html and 'value="Calle Real 12, 3º B"' in html
    assert 'name="status"' in html
    # Propietario actual elegido en la lista y modo «Elegir de la lista»
    select = html[html.find('<select id="client_id"'):]
    assert f'<option value="{env.owner.id}" selected' in select[:select.find("</select>")]
    assert 'name="owner_mode" value="list" class="sr-only" checked' in html
    # Honorarios en porcentaje
    assert 'id="fees" name="fees" value="3"' in html
    assert '<option value="%" selected' in html


def test_edicion_conserva_referencia_y_empresa(env):
    ref, company_id = env.prop.off_market_ref, env.prop.company_id
    form = _form(env, price="140.000", owner_mode="list", client_id=str(env.owner.id),
                 owner_phone_number="", owner_name="", status="Reservada")
    response = _edit_post(env, env.admin, env.prop.id, form)
    assert response.status_code == 303
    assert response.headers["location"] == f"/properties/{env.prop.id}"
    assert _flash(response) == {"category": "success", "message": f"Propiedad {ref} actualizada"}
    env.db.expire_all()
    assert (env.prop.off_market_ref, env.prop.title, env.prop.company_id) == (ref, ref, company_id)
    assert env.prop.source == PropertySource.OFF_MARKET and env.prop.referencia is None
    assert float(env.prop.price) == 140000 and env.prop.status == "Reservada"
    assert env.prop.client_id == env.owner.id


def test_edicion_con_error_repinta_400(env):
    form = _form(env, owner_mode="list", client_id=str(env.owner.id), num_dormitorios="")
    response = _edit_post(env, env.admin, env.prop.id, form)
    assert response.status_code == 400
    assert "Indica los dormitorios" in _html(response)


def test_edicion_de_otra_empresa_o_del_crm_da_404(env):
    # Admin de MOES: la off-market es de MOYZA
    assert _edit_get(env, env.admin_moes, env.prop.id, company=env.moes).status_code == 404
    assert _edit_post(env, env.admin_moes, env.prop.id, _form(env), company=env.moes).status_code == 404
    # Una del CRM no se edita aquí
    assert _edit_get(env, env.admin, env.crm.id).status_code == 404


# ---------------------------------------------------------------------------
# Registro de actividad
# ---------------------------------------------------------------------------

def test_actividad_de_off_market():
    from app.services.activity_log_view import describe
    created = describe("POST", "/off-market/new/42", 303)
    assert (created["module"], created["label"], created["detail"]) == (
        "Propiedades Off-Market", "Creó una propiedad off-market", "#42")
    edited = describe("POST", "/off-market/42/edit", 303)
    assert edited["label"] == "Editó una propiedad off-market"
    opened = describe("GET", "/off-market/42/edit", 200)
    assert opened["href"] == "/properties/42"
    assert describe("GET", "/off-market/owner-lookup", 200)["kind"] == "tech"


# ---------------------------------------------------------------------------
# Certificado energético (fase 4b, decisión 10) y botón de la ficha PDF
# ---------------------------------------------------------------------------

def test_formulario_con_el_certificado_energetico(env):
    from app.web.routes.off_market import off_market_new
    request = _request(env.admin, "/off-market/new", env.moyza)
    html = _html(asyncio.run(off_market_new(request, db=env.db)))
    select = html[html.find('<select id="energy_rating"'):]
    select = select[:select.find("</select>")]
    assert select, "falta el select del certificado"
    assert 'name="energy_rating"' in select
    for value, label in (("A", "A"), ("G", "G"), ("pending", "En trámite"), ("exempt", "Exento")):
        assert f'<option value="{value}"' in select and f">{label}</option>" in select
    assert "Certificado energético" in html


def test_certificado_energetico_desde_el_formulario_edicion_y_ficha(env):
    form = _form(env, energy_rating="C", client_id=str(env.owner.id), owner_mode="list",
                 owner_phone_number="", owner_name="")
    response = _edit_post(env, env.admin, env.prop.id, form)
    assert response.status_code == 303
    env.db.expire_all()
    assert env.prop.details.energy_rating == "C"
    html = _html(_edit_get(env, env.admin, env.prop.id))
    select = html[html.find('<select id="energy_rating"'):]
    assert '<option value="C" selected' in select[:select.find("</select>")]
    for user in (env.admin, env.users["ana"]):
        block = _detail_html(env, user)
        block = block[block.find('id="off-market"'):]
        assert "Certificado energético" in block

    # Valor no válido: error junto al campo, en la sección Inmueble
    response = _edit_post(env, env.admin, env.prop.id, {**form, "energy_rating": "Z"})
    assert response.status_code == 400
    assert "Certificado energético: opción no válida" in _html(response)


def test_ficha_con_boton_de_descarga_y_aviso_sin_fotos(env):
    for user in (env.admin, env.users["ana"]):
        html = _detail_html(env, user)
        block = html[html.find('id="off-market"'):]
        assert f'href="/properties/{env.prop.id}/sheet.pdf"' in block
        assert "Descargar ficha PDF" in block
        # Sin fotos: aviso junto al botón
        assert "Sin fotos: la ficha saldrá sin imágenes" in block


def test_actividad_de_la_ficha_pdf():
    from app.services.activity_log_view import describe
    row = describe("GET", "/properties/42/sheet.pdf", 200)
    assert (row["module"], row["label"]) == ("Propiedades Off-Market", "Descargó la ficha PDF de una propiedad off-market")
    assert row["href"] == "/properties/42"


def test_historial_de_cambios_sin_encargo_ni_notas_para_el_agente(env):
    """Fase 5: la edición deja en `PropertyChangeLog` los valores de honorarios, exclusiva
    y notas internas; el «Historial de cambios» de la ficha no se los enseña a un agente (D8)."""
    form = _form(env, owner_mode="list", client_id=str(env.owner.id), owner_phone_number="", owner_name="",
                 price="140.000", fees="4.000", fees_unit="€", exclusive="1", exclusive_months="9",
                 internal_notes=f"{MARK} Nota secreta nueva")
    assert _edit_post(env, env.admin, env.prop.id, form).status_code == 303
    env.db.expire_all()

    admin_html = _detail_html(env, env.admin)
    history = admin_html[admin_html.find("Historial de cambios"):]
    assert "Honorarios" in history and f"{MARK} Nota secreta nueva" in history and "Meses de exclusiva" in history

    agent_html = _detail_html(env, env.users["ana"])
    history = agent_html[agent_html.find("Historial de cambios"):]
    assert "Precio" in history
    for secret in ("Honorarios", "Notas internas", "Meses de exclusiva", f"{MARK} Nota secreta", f"{MARK} Llamar por la tarde"):
        assert secret not in history
    assert "4.000" not in agent_html
