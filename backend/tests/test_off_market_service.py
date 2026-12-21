"""
Propiedades off-market, fase 1: servicio (PLAN_PROPIEDADES_OFF_MARKET.md §3.1, §3.3, §5).

Con PostgreSQL dentro de una transacción externa que se deshace al terminar
(los commit del servicio solo cierran savepoints), patrón de
test_property_match_service.py. El escenario se confirma al final del fixture
para que los `rollback` del servicio ante un error de validación no se lo
lleven. Datos de prueba con la marca PYTEST-OFFMARKET; la población es
inventada para que los perfiles reales de la base no encajen.

- Referencia: 5 dígitos con el prefijo de la empresa, consecutiva, única por
  empresa, salta una `referencia` del CRM igual, empresa sin prefijo o
  secuencia agotada -> error.
- Propietario: nuevo, existente en la misma empresa, existente en la otra
  (se añade), por email, elegido de la lista, datos que faltan.
- Alta: `source`, `referencia` NULL, `title` = referencia, revisión `skipped`
  (el job no la deja pendiente), aviso a todos los agentes activos incluido el
  captador, cruce con compradores; obligatorios (D10); agente de otra empresa
  o de baja; un fallo del aviso no rompe el alta.
- Edición: log de cambios, historial de precio y estado, sin cambios espurios,
  nunca cambia empresa, `source` ni referencia; solo off-market.

    docker exec moyza_backend python -m pytest tests/test_off_market_service.py -q
"""
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import IntegrityError

from app.core.constants import AlertStatus
from app.core.constants import PropertyReviewStatus as RS
from app.core.constants import PropertySource
from app.models.notification import Notification
from app.models.property_buyer_match import PropertyBuyerMatch
from app.models.property_review import PropertyReview
from app.services import off_market_service as svc
from app.services import property_review_service as review_svc
from app.services.notification_service import NotificationKind

MARK = "PYTEST-OFFMARKET"
CITY = f"{MARK} Villanueva"
NOW = datetime(2026, 12, 18, 10, 0)
# Teléfonos inventados (los clientes reales no los tienen)
PHONE_NEW = "34698700101"
PHONE_SAME = "34698700102"
PHONE_OTHER = "34698700103"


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
def ctx(db, monkeypatch):
    """MOYZA (prefijo 1) y MOES (prefijo 2); admin; Ana (MOYZA, captadora, con
    usuario), Bea (solo MOES, con usuario), Baja (MOYZA, de baja, con usuario);
    propietarios: uno de MOYZA y otro solo de MOES; una alerta de Bea en MOES
    cuyo perfil encaja con el piso del formulario base."""
    from app.core.config import settings
    from app.models.agent import Agent
    from app.models.client import Client
    from app.models.company import Company
    from app.models.role import Role
    from app.models.user import User

    monkeypatch.setattr(settings, "PROPERTY_NEW_NOTIFY_ENABLED", True)

    moyza = db.query(Company).filter_by(code="MOYZA").one()
    moes = db.query(Company).filter_by(code="MOES").one()
    moyza.ref_prefix, moes.ref_prefix = 1, 2
    admin_role = db.query(Role).filter(Role.name.ilike("admin")).first()
    agent_role = db.query(Role).filter(Role.name.ilike("agent")).first()

    admin = User(email="pytest.offmarket.admin@example.com", full_name="Admin OFFMARKET", hashed_password="x",
                 is_active=True, role=admin_role)
    admin.companies.extend([moyza, moes])
    users, agents = {}, {}
    for key, companies, active in (("ana", [moyza], True), ("bea", [moes], True), ("baja", [moyza], False)):
        email = f"pytest.offmarket.{key}@example.com"
        agents[key] = Agent(name=f"{MARK} {key.title()}", email=email, is_active=active)
        agents[key].companies.extend(companies)
        users[key] = User(email=email, full_name=key.title(), hashed_password="x", is_active=active, role=agent_role)
        users[key].companies.extend(companies)
    owner_same = Client(name=f"{MARK} Dueña MOYZA", phone="698 70 01 02", status="Activo")
    owner_same.companies.append(moyza)
    owner_other = Client(name=f"{MARK} Dueño MOES", phone="+34 698-700-103",
                         email="pytest.offmarket.owner.moes@example.com", status="Activo")
    owner_other.companies.append(moes)
    db.add_all([admin, *users.values(), *agents.values(), owner_same, owner_other])
    db.flush()

    env = SimpleNamespace(db=db, moyza=moyza, moes=moes, admin=admin, users=users, agents=agents,
                          owner_same=owner_same, owner_other=owner_other)
    env.alert = _alert(env)
    db.commit()
    return env


def _alert(env):
    from app.models.buyer import Buyer
    from app.models.buyer_search_criteria import BuyerSearchCriteria
    from app.models.property_alert import PropertyAlert

    db = env.db
    name = f"{MARK} Comprador"
    buyer = Buyer(name=name, phone="34698700199", company_id=env.moes.id)
    db.add(buyer)
    db.flush()
    db.add(BuyerSearchCriteria(buyer_id=buyer.id, created_at=NOW, property_types=["Piso"], property_type="Piso",
                               business_type="Venta", max_price=200000, max_bedrooms=3, cities=[CITY],
                               zones=["Centro"]))
    alert = PropertyAlert(company_id=env.moes.id, agent_id=env.agents["bea"].id, lead_name=name,
                          lead_phone="34698700199", status=AlertStatus.PENDING, priority="NORMAL", origin="search",
                          business_type="Venta", buyer_id=buyer.id, created_by=env.admin.id, created_at=NOW,
                          assigned_at=NOW)
    db.add(alert)
    db.flush()
    return alert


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
        "pais": "",
        "m2_construidos": "95",
        "m2_utiles": "80,5",
        "num_dormitorios": "3",
        "num_banos_aseos": "2",
        "description": f"{MARK} Piso luminoso",
        "agent_id": str(env.agents["ana"].id),
        "owner_phone": PHONE_NEW,
        "owner_name": f"{MARK} Propietario nuevo",
        "year_built": "1998",
        "orientation": "SE",
        "heating": "Gas natural",
        "has_air_conditioning": "1",
        "furnished": "partial",
        "exterior": "exterior",
        "has_pool": "0",
        "community_fee": "45,50",
        "ibi": "320",
        "fees": "3",
        "fees_unit": "%",
        "exclusive": "1",
        "exclusive_months": "6",
        "internal_notes": "Llamar por la tarde",
    }
    form.update(overrides)
    return {k: v for k, v in form.items() if v is not None}


def _create(env, **overrides):
    return svc.create(env.db, env.moyza, env.admin, _form(env, **overrides), now=NOW)


def _off_market_count(env):
    from app.models.property import Property
    return env.db.query(Property).filter(Property.source == PropertySource.OFF_MARKET,
                                         Property.description.like(f"{MARK}%")).count()


def _crm_property(env, company, referencia, **extra):
    from app.models.property import Property
    prop = Property(title=f"{MARK} CRM {referencia}", referencia=referencia, city=CITY, status="Activa",
                    company_id=company.id, **extra)
    env.db.add(prop)
    env.db.commit()
    return prop


# ---------------------------------------------------------------------------
# Referencia (§3.1)
# ---------------------------------------------------------------------------

def test_referencia_de_cinco_digitos_con_el_prefijo_de_cada_empresa(ctx):
    moyza_ref = svc.next_reference(ctx.db, ctx.moyza)
    moes_ref = svc.next_reference(ctx.db, ctx.moes)
    assert len(moyza_ref) == 5 and moyza_ref.isdigit() and moyza_ref[0] == "1"
    assert len(moes_ref) == 5 and moes_ref.isdigit() and moes_ref[0] == "2"


def test_referencias_consecutivas_por_empresa(ctx):
    first = _create(ctx)
    second = _create(ctx, owner_phone=PHONE_SAME)
    assert int(second.off_market_ref) == int(first.off_market_ref) + 1
    # La de MOES lleva su propia secuencia
    moes_ref = svc.next_reference(ctx.db, ctx.moes)
    assert moes_ref[0] == "2"


def test_salta_la_referencia_del_crm_de_la_misma_empresa(ctx):
    expected = svc.next_reference(ctx.db, ctx.moyza)
    ctx.db.rollback()
    nxt = str(int(expected) + 1)
    # Una igual en la otra empresa no cuenta; en la misma sí (también con espacios)
    _crm_property(ctx, ctx.moes, str(int(expected) + 2))
    _crm_property(ctx, ctx.moyza, expected)
    _crm_property(ctx, ctx.moyza, f" {nxt} ")
    prop = _create(ctx)
    assert prop.off_market_ref == str(int(expected) + 2)


def test_referencia_unica_por_empresa_en_la_base(ctx):
    from app.models.property import Property
    _crm_property(ctx, ctx.moyza, None, source=PropertySource.OFF_MARKET, off_market_ref="19990")
    # En la otra empresa el mismo número no choca
    _crm_property(ctx, ctx.moes, None, source=PropertySource.OFF_MARKET, off_market_ref="19990")
    with pytest.raises(IntegrityError):
        with ctx.db.begin_nested():
            ctx.db.add(Property(title="dup", company_id=ctx.moyza.id, source=PropertySource.OFF_MARKET,
                                off_market_ref="19990"))
            ctx.db.flush()


def test_secuencia_agotada(ctx):
    _crm_property(ctx, ctx.moyza, None, source=PropertySource.OFF_MARKET, off_market_ref="19999")
    with pytest.raises(svc.OffMarketError, match="agotado"):
        svc.next_reference(ctx.db, ctx.moyza)


def test_empresa_sin_prefijo_no_puede_dar_de_alta(ctx):
    ctx.moes.ref_prefix = None
    ctx.db.commit()
    with pytest.raises(svc.OffMarketError, match="prefijo"):
        svc.next_reference(ctx.db, ctx.moes)
    clients_before = _clients_named(ctx)
    with pytest.raises(svc.OffMarketError, match="prefijo"):
        svc.create(ctx.db, ctx.moes, ctx.admin, _form(ctx, agent_id=str(ctx.agents["bea"].id)), now=NOW)
    # Nada a medias: ni propiedad ni propietario nuevo
    assert _off_market_count(ctx) == 0
    assert _clients_named(ctx) == clients_before


def _clients_named(env):
    from app.models.client import Client
    return env.db.query(Client).filter(Client.name.like(f"{MARK}%")).count()


# ---------------------------------------------------------------------------
# Propietario (D7)
# ---------------------------------------------------------------------------

def test_propietario_nuevo(ctx):
    client, created = svc.find_or_create_owner(ctx.db, ctx.moyza, {"owner_phone": "698 70 01 01",
                                                                   "owner_name": f"{MARK} Nuevo"})
    assert created is True
    assert client.phone == PHONE_NEW
    assert [c.id for c in client.companies] == [ctx.moyza.id]


def test_propietario_nuevo_con_el_selector_de_prefijo(ctx):
    data = {"owner_phone_country_code": "34", "owner_phone_number": "698700101", "owner_name": f"{MARK} Nuevo"}
    client, created = svc.find_or_create_owner(ctx.db, ctx.moyza, data)
    assert created is True and client.phone == PHONE_NEW


def test_propietario_existente_en_la_misma_empresa(ctx):
    # Guardado en texto libre ("698 70 01 02"): se reconoce por el teléfono canónico
    client, created = svc.find_or_create_owner(ctx.db, ctx.moyza, {"owner_phone": f"+{PHONE_SAME}"})
    assert created is False and client.id == ctx.owner_same.id
    assert {c.id for c in client.companies} == {ctx.moyza.id}


def test_propietario_de_la_otra_empresa_se_anade_a_la_activa(ctx):
    client, created = svc.find_or_create_owner(ctx.db, ctx.moyza, {"owner_phone": PHONE_OTHER,
                                                                   "owner_name": "No se usa"})
    assert created is False and client.id == ctx.owner_other.id
    assert {c.id for c in client.companies} == {ctx.moyza.id, ctx.moes.id}
    assert client.name == f"{MARK} Dueño MOES"


def test_propietario_por_email_si_el_telefono_no_coincide(ctx):
    client, created = svc.find_or_create_owner(ctx.db, ctx.moyza, {
        "owner_phone": "34698700177", "owner_name": "Otro", "owner_email": "PYTEST.offmarket.owner.moes@example.com"})
    assert created is False and client.id == ctx.owner_other.id


def test_propietario_elegido_de_la_lista(ctx):
    client, created = svc.find_or_create_owner(ctx.db, ctx.moyza, {"client_id": str(ctx.owner_same.id)})
    assert created is False and client.id == ctx.owner_same.id
    with pytest.raises(svc.OffMarketError) as error:
        svc.find_or_create_owner(ctx.db, ctx.moyza, {"client_id": str(ctx.owner_other.id)})
    assert "client_id" in error.value.field_errors


def test_propietario_datos_que_faltan(ctx):
    with pytest.raises(svc.OffMarketError) as error:
        svc.find_or_create_owner(ctx.db, ctx.moyza, {})
    assert set(error.value.field_errors) == {"owner_phone"}
    with pytest.raises(svc.OffMarketError) as error:
        svc.find_or_create_owner(ctx.db, ctx.moyza, {"owner_phone": PHONE_NEW})
    assert set(error.value.field_errors) == {"owner_name"}
    with pytest.raises(svc.OffMarketError) as error:
        svc.find_or_create_owner(ctx.db, ctx.moyza, {"owner_phone": "123", "owner_name": "X"})
    assert set(error.value.field_errors) == {"owner_phone"}


# ---------------------------------------------------------------------------
# Alta (D4, D10)
# ---------------------------------------------------------------------------

def test_alta_completa(ctx):
    prop = _create(ctx)
    ctx.db.expire_all()
    assert prop.source == PropertySource.OFF_MARKET and prop.is_off_market
    # `referencia` NULL: la ETL del CRM ni la cruza ni la archiva (D1)
    assert prop.referencia is None
    assert prop.title == prop.off_market_ref
    assert prop.status == "Activa"
    assert prop.company_id == ctx.moyza.id
    assert prop.agent_id == ctx.agents["ana"].id
    assert prop.market_entry_date == NOW and prop.fecha_alta == date(2026, 12, 18)
    assert prop.price == Decimal("150000") and prop.m2_utiles == Decimal("80.50")
    assert prop.pais == "España" and prop.cod_postal == "23001"
    assert prop.client.phone == PHONE_NEW and prop.client.name == f"{MARK} Propietario nuevo"
    d = prop.details
    assert (d.year_built, d.orientation, d.heating, d.furnished, d.exterior) == (1998, "SE", "Gas natural",
                                                                                   "partial", "exterior")
    assert (d.has_air_conditioning, d.has_pool, d.has_garden) == (True, False, None)
    assert d.community_fee == Decimal("45.50") and d.ibi == Decimal("320")
    assert (d.fees, d.exclusive, d.exclusive_months) == ("3%", True, 6)
    assert d.created_by == ctx.admin.id
    assert prop.photos == [] and prop.documents == []


def test_una_propiedad_del_crm_no_es_off_market(ctx):
    prop = _crm_property(ctx, ctx.moyza, "PYTEST-OFFMARKET-CRM")
    ctx.db.expire_all()
    assert prop.source == PropertySource.CRM and prop.is_off_market is False


def test_poblacion_con_su_grafia_oficial(ctx):
    prop = _create(ctx, city="  jaen ")
    assert prop.city == "Jaén"


def test_alta_queda_sin_revision_y_el_job_no_la_deja_pendiente(ctx):
    prop = _create(ctx)
    review_svc.register_new_properties(ctx.db, now=NOW)
    reviews = ctx.db.query(PropertyReview).filter(PropertyReview.property_id == prop.id).all()
    assert [r.status for r in reviews] == [RS.SKIPPED]
    assert ctx.db.query(Notification).filter(Notification.kind == NotificationKind.PROPERTY_REVIEW_PENDING,
                                             Notification.url.like(f"/properties/{prop.id}#%")).count() == 0


def _new_notices(env, prop):
    return env.db.query(Notification).filter(
        Notification.kind == NotificationKind.PROPERTY_NEW,
        Notification.entity_type == review_svc.NEW_ENTITY,
        Notification.entity_id == prop.id,
    ).all()


def test_aviso_a_todos_los_agentes_incluido_el_captador(ctx):
    prop = _create(ctx)
    by_user = {n.user_id: n for n in _new_notices(ctx, prop)}
    u = ctx.users
    assert u["ana"].id in by_user and u["bea"].id in by_user
    assert u["baja"].id not in by_user and ctx.admin.id not in by_user
    title = f"Inmueble off-market nuevo en MOYZA · {prop.off_market_ref}"
    assert by_user[u["ana"].id].title == title and by_user[u["bea"].id].title == title
    # Cada aviso en una empresa que el destinatario ve, con enlace que puede abrir
    assert by_user[u["ana"].id].company_id == ctx.moyza.id
    assert by_user[u["ana"].id].url == f"/properties/{prop.id}"
    assert by_user[u["bea"].id].company_id == ctx.moes.id
    assert "tab=other_company" in by_user[u["bea"].id].url and prop.off_market_ref in by_user[u["bea"].id].url


def test_el_aviso_de_siempre_sigue_sin_incluir_al_captador(ctx):
    prop = _create(ctx)
    ctx.db.query(Notification).filter(Notification.kind == NotificationKind.PROPERTY_NEW,
                                      Notification.entity_id == prop.id).delete(synchronize_session=False)
    review_svc.notify_new_property_to_all(ctx.db, prop, now=NOW)
    users = {n.user_id for n in _new_notices(ctx, prop)}
    assert ctx.users["ana"].id not in users and ctx.users["bea"].id in users
    assert all(n.title.startswith("Inmueble nuevo en MOYZA") for n in _new_notices(ctx, prop))


def test_alta_cruza_con_los_compradores_compatibles(ctx):
    prop = _create(ctx)
    ctx.db.expire_all()
    matches = ctx.db.query(PropertyBuyerMatch).filter(PropertyBuyerMatch.property_id == prop.id).all()
    assert [m.alert_id for m in matches] == [ctx.alert.id]
    assert ctx.db.query(Notification).filter(Notification.kind == NotificationKind.PROPERTY_MATCH,
                                             Notification.entity_id == prop.id,
                                             Notification.user_id == ctx.users["bea"].id).count() == 1


def test_un_fallo_del_aviso_no_rompe_el_alta(ctx, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("fallo de prueba")
    monkeypatch.setattr(review_svc, "notify_new_property_to_all", boom)
    prop = _create(ctx)
    ctx.db.expire_all()
    assert prop.id is not None and _off_market_count(ctx) == 1
    # El cruce va aparte y se hace igual
    assert ctx.db.query(PropertyBuyerMatch).filter(PropertyBuyerMatch.property_id == prop.id).count() == 1


def test_obligatorios(ctx):
    clients_before = _clients_named(ctx)
    empty = {name: "" for name in _form(ctx)}
    with pytest.raises(svc.OffMarketError) as error:
        svc.create(ctx.db, ctx.moyza, ctx.admin, empty, now=NOW)
    fields = set(error.value.field_errors)
    assert set(svc.REQUIRED) <= fields
    assert {"agent_id", "owner_phone"} <= fields
    assert error.value.message.startswith("Revisa los")
    assert _off_market_count(ctx) == 0 and _clients_named(ctx) == clients_before


@pytest.mark.parametrize("overrides, field", [
    ({"cod_postal": "2300"}, "cod_postal"),
    ({"price": "0"}, "price"),
    ({"price": "1.2.3"}, "price"),
    ({"business_type": "Permuta"}, "business_type"),
    ({"num_dormitorios": "tres"}, "num_dormitorios"),
    ({"m2_construidos": "0"}, "m2_construidos"),
    ({"orientation": "X"}, "orientation"),
    ({"furnished": "quizá"}, "furnished"),
    ({"year_built": "1200"}, "year_built"),
    ({"fees": "101", "fees_unit": "%"}, "fees"),
    ({"exclusive_months": "500"}, "exclusive_months"),
    ({"has_pool": "tal vez"}, "has_pool"),
    ({"energy_rating": "H"}, "energy_rating"),
])
def test_valores_no_validos(ctx, overrides, field):
    with pytest.raises(svc.OffMarketError) as error:
        _create(ctx, **overrides)
    assert set(error.value.field_errors) == {field}
    assert error.value.message == error.value.field_errors[field]
    assert _off_market_count(ctx) == 0


def test_cp_extranjero_no_exige_cinco_digitos(ctx):
    prop = _create(ctx, pais="Portugal", cod_postal="1000")
    assert prop.pais == "Portugal" and prop.cod_postal == "1000"


def test_meses_de_exclusiva_solo_con_exclusiva(ctx):
    prop = _create(ctx, exclusive="0", exclusive_months="6")
    assert prop.details.exclusive is False and prop.details.exclusive_months is None


def test_agente_de_otra_empresa_rechazado(ctx):
    with pytest.raises(svc.OffMarketError) as error:
        _create(ctx, agent_id=str(ctx.agents["bea"].id))
    assert error.value.field_errors == {"agent_id": "El agente seleccionado no pertenece a MOYZA"}


def test_agente_de_baja_rechazado(ctx):
    with pytest.raises(svc.OffMarketError) as error:
        _create(ctx, agent_id=str(ctx.agents["baja"].id))
    assert "dado de baja" in error.value.field_errors["agent_id"]


def test_propietario_de_otra_empresa_en_el_alta_se_anade(ctx):
    prop = _create(ctx, owner_phone=PHONE_OTHER, owner_name="")
    assert prop.client_id == ctx.owner_other.id
    assert {c.id for c in prop.client.companies} == {ctx.moyza.id, ctx.moes.id}


# ---------------------------------------------------------------------------
# Edición
# ---------------------------------------------------------------------------

def _logs(env, prop):
    from app.models.property_change_log import PropertyChangeLog
    return {log.field_name: log for log in
            env.db.query(PropertyChangeLog).filter(PropertyChangeLog.property_id == prop.id)}


def test_edicion_registra_cambios_y_no_toca_empresa_source_ni_referencia(ctx):
    from app.models.property_price_history import PropertyPriceHistory
    from app.models.property_status_history import PropertyStatusHistory

    prop = _create(ctx)
    ref = prop.off_market_ref
    form = _form(ctx, price="140.000", description=f"{MARK} Piso reformado", year_built="2001", has_pool="1",
                 client_id=str(prop.client_id), owner_phone="", owner_name="", status="Reservada",
                 # Campos que el formulario nunca debe poder cambiar
                 company_id=str(ctx.moes.id), source="crm", off_market_ref="99999", title="Otro",
                 referencia="1234")
    svc.update(ctx.db, prop, form, ctx.admin, now=NOW)
    ctx.db.expire_all()

    assert (prop.company_id, prop.source, prop.off_market_ref, prop.title, prop.referencia) == (
        ctx.moyza.id, PropertySource.OFF_MARKET, ref, ref, None)
    assert prop.price == Decimal("140000") and prop.status == "Reservada"
    assert prop.details.year_built == 2001 and prop.details.has_pool is True
    assert prop.details.updated_at == NOW

    logs = _logs(ctx, prop)
    assert set(logs) == {"price", "description", "status", "year_built", "has_pool"}
    assert (logs["has_pool"].old_value, logs["has_pool"].new_value) == ("No", "Sí")
    assert logs["year_built"].field_label == "Año de construcción"
    assert all(log.changed_by_id == ctx.admin.id for log in logs.values())
    assert ctx.db.query(PropertyPriceHistory).filter_by(property_id=prop.id).count() == 1
    assert ctx.db.query(PropertyStatusHistory).filter_by(property_id=prop.id, new_status="Reservada").count() == 1


def test_guardar_sin_cambios_no_deja_log(ctx):
    prop = _create(ctx)
    form = _form(ctx, client_id=str(prop.client_id), owner_phone="", owner_name="")
    svc.update(ctx.db, prop, form, ctx.admin, now=NOW)
    assert _logs(ctx, prop) == {}


def test_edicion_valida_como_el_alta(ctx):
    prop = _create(ctx)
    with pytest.raises(svc.OffMarketError) as error:
        svc.update(ctx.db, prop, _form(ctx, client_id=str(prop.client_id), price="", status="Inventado"),
                   ctx.admin, now=NOW)
    assert set(error.value.field_errors) == {"price", "status"}
    ctx.db.expire_all()
    assert prop.price == Decimal("150000")


def test_edicion_mantiene_un_captador_de_baja_que_ya_tenia(ctx):
    prop = _create(ctx)
    prop.agent_id = ctx.agents["baja"].id
    ctx.db.commit()
    form = _form(ctx, client_id=str(prop.client_id), agent_id=str(ctx.agents["baja"].id), zona="Norte")
    svc.update(ctx.db, prop, form, ctx.admin, now=NOW)
    assert prop.zona == "Norte"


def test_solo_se_editan_off_market(ctx):
    prop = _crm_property(ctx, ctx.moyza, "PYTEST-OFFMARKET-CRM")
    with pytest.raises(svc.OffMarketError, match="off-market"):
        svc.update(ctx.db, prop, _form(ctx), ctx.admin, now=NOW)


# ---------------------------------------------------------------------------
# Certificado energético (fase 4b, decisión 10)
# ---------------------------------------------------------------------------

def test_energy_rating_constante():
    from app.core.constants import EnergyRating
    assert EnergyRating.values() == ("A", "B", "C", "D", "E", "F", "G", "pending", "exempt")
    assert EnergyRating.is_valid("B") and EnergyRating.is_valid("pending") and not EnergyRating.is_valid("H")
    assert not EnergyRating.is_valid(None) and not EnergyRating.is_valid("b")
    assert EnergyRating.label("pending") == "En trámite" and EnergyRating.label("exempt") == "Exento"
    assert EnergyRating.label("C") == "C"
    assert EnergyRating.is_letter("G") and not EnergyRating.is_letter("pending")


def test_certificado_energetico_opcional_en_el_alta(ctx):
    sin = _create(ctx)
    assert sin.details.energy_rating is None
    con = _create(ctx, energy_rating="pending", owner_phone=PHONE_SAME, owner_name=f"{MARK} Otro dueño")
    ctx.db.expire_all()
    assert con.details.energy_rating == "pending"


def test_certificado_energetico_en_la_edicion_deja_log(ctx):
    prop = _create(ctx, energy_rating="D")
    base = dict(client_id=str(prop.client_id), owner_phone="", owner_name="")
    svc.update(ctx.db, prop, _form(ctx, energy_rating="B", **base), ctx.admin, now=NOW)
    ctx.db.expire_all()
    assert prop.details.energy_rating == "B"
    log = _logs(ctx, prop)["energy_rating"]
    assert (log.field_label, log.old_value, log.new_value) == ("Certificado energético", "D", "B")

    svc.update(ctx.db, prop, _form(ctx, energy_rating="exempt", **base), ctx.admin, now=NOW)
    svc.update(ctx.db, prop, _form(ctx, energy_rating="", **base), ctx.admin, now=NOW)
    ctx.db.expire_all()
    assert prop.details.energy_rating is None
    from app.models.property_change_log import PropertyChangeLog
    values = [(log.old_value, log.new_value) for log in ctx.db.query(PropertyChangeLog)
              .filter_by(property_id=prop.id, field_name="energy_rating").order_by(PropertyChangeLog.id)]
    assert values == [("D", "B"), ("B", "Exento"), ("Exento", None)]
