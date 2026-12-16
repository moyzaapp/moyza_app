"""
Visibilidad de compradores por «lo registré yo» (PLAN_COMPRADORES_CREADOR_ADMIN.md).

Para un usuario no admin, `Buyer.created_by == user.id` da acceso salvo que el
comprador tenga alertas asignadas a otros agentes y ninguna a su agente (de
cualquier status). Sin ficha de agente, solo si ninguna alerta tiene agente.
Caso real: un admin que registró y repartió compradores y luego pasó a agente.

Entorno de test_alert_search.py (SQLite en memoria, rutas en proceso):

    cd backend && python -m pytest tests/test_buyer_visibility_created_by.py -q
"""
import asyncio
from urllib.parse import urlencode

import pytest

from app.core.constants import AlertStatus
from tests.test_alert_search import (  # noqa: F401  (env es un fixture)
    _property_alert,
    _request,
    _search_alert,
    env,
)


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------

def _visible_ids(env, user):
    from app.web.routes.alerts import visible_buyers_query
    return {b.id for b in visible_buyers_query(env.db, user, env.moyza.id).all()}


def _can_access(env, user, buyer):
    from app.web.routes.alerts import can_access_buyer
    env.db.expire_all()
    return can_access_buyer(buyer, user, env.db)


def _sees(env, user, buyer):
    """Lo ve en el listado y en la ficha: las dos reglas deben coincidir."""
    listed = buyer.id in _visible_ids(env, user)
    access = _can_access(env, user, buyer)
    assert listed == access, f"listado={listed} ficha={access}"
    return listed


def _buyer(env, name, phone, creator):
    from app.models.buyer import Buyer
    buyer = Buyer(name=name, phone=phone, company_id=env.moyza.id, created_by=creator.id)
    env.db.add(buyer)
    env.db.commit()
    return buyer


def _ex_admin(env, with_agent):
    """Admin que registra un comprador, da su alerta a Bea y luego pasa a agente.

    `with_agent`: además tiene ficha de agente (mismo email) en MOYZA.
    """
    from app.models.agent import Agent
    from app.models.user import User
    user = User(email="eva@example.com", full_name="Eva", hashed_password="x", role=env.admin.role)
    user.companies.append(env.moyza)
    env.db.add(user)
    env.db.commit()
    buyer = _buyer(env, "Luis Repartido", "34600999888", user)
    alert = _search_alert(env, "bea", buyer=buyer)
    # Siendo admin lo ve todo
    assert _sees(env, user, buyer)

    user.role = env.users["ana"].role
    agent = None
    if with_agent:
        agent = Agent(name="Agente Eva", email=user.email)
        agent.companies.append(env.moyza)
        env.db.add(agent)
    env.db.commit()
    return user, agent, buyer, alert


def _reassign(env, alert, agent_key):
    from app.services import alert_assignment_service as svc
    svc.assign(env.db, alert, env.agents[agent_key], env.admin, None, is_new=False)
    env.db.commit()


# ---------------------------------------------------------------------------
# Tabla de casos del plan (a nivel de función)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("with_agent", [False, True])
def test_admin_que_pasa_a_agente_no_ve_compradores_repartidos(env, with_agent):
    user, _agent, buyer, _alert = _ex_admin(env, with_agent)
    assert not _sees(env, user, buyer)
    # Bea, la agente de la alerta, sí puede abrir la ficha
    assert _can_access(env, env.users["bea"], buyer)


def test_admin_que_pasa_a_agente_ve_el_comprador_si_tiene_una_alerta_suya(env):
    user, agent, buyer, _alert = _ex_admin(env, with_agent=True)
    from app.models.property_alert import PropertyAlert
    env.db.add(PropertyAlert(company_id=env.moyza.id, buyer_id=buyer.id, lead_name=buyer.name,
                             business_type="Venta", status=AlertStatus.PENDING, priority="NORMAL",
                             agent_id=agent.id, created_by=env.admin.id))
    env.db.commit()
    assert _sees(env, user, buyer)


def test_admin_que_pasa_a_agente_sin_ficha_ve_el_comprador_sin_alertas(env):
    user, _agent, _buyer_repartido, _alert = _ex_admin(env, with_agent=False)
    solo = _buyer(env, "Sin Alertas", "34600777666", user)
    assert _sees(env, user, solo)


def test_agente_ve_su_comprador_con_su_busqueda_pendiente(env):
    alert = _search_alert(env, "ana")
    assert alert.status == AlertStatus.PENDING
    assert _sees(env, env.users["ana"], env.buyer)


def test_agente_ve_su_comprador_aunque_otra_alerta_sea_de_otro_agente(env):
    _search_alert(env, "ana")
    _property_alert(env, "bea", "bea")
    assert _sees(env, env.users["ana"], env.buyer)


def test_agente_ve_su_comprador_sin_alertas(env):
    assert _sees(env, env.users["ana"], env.buyer)


def test_agente_deja_de_ver_su_comprador_si_reasignan_su_unica_alerta(env):
    alert = _search_alert(env, "ana")
    _reassign(env, alert, "bea")
    assert alert.agent_id == env.agents["bea"].id
    assert not _sees(env, env.users["ana"], env.buyer)

    # Bea: ficha sí (alerta suya); listado solo cuando inicie la gestión
    assert _can_access(env, env.users["bea"], env.buyer)
    assert env.buyer.id not in _visible_ids(env, env.users["bea"])
    alert.status = AlertStatus.IN_PROGRESS
    env.db.commit()
    assert env.buyer.id in _visible_ids(env, env.users["bea"])


# Caso «alerta sin agente (agent_id NULL)» de la tabla del plan: la regla lo
# contempla (NULL no cuenta como otro agente), pero `property_alerts.agent_id`
# es NOT NULL en el modelo y en la migración inicial, así que no se puede crear
# ese dato en la base de test ni existe en producción.


def test_alertas_de_otra_empresa_tambien_cuentan(env):
    """Las alertas se miran sin acotar por empresa, como en `can_access_buyer`."""
    from app.models.property_alert import PropertyAlert
    env.db.add(PropertyAlert(company_id=env.moes.id, buyer_id=env.buyer.id, lead_name=env.buyer.name,
                             business_type="Venta", status=AlertStatus.PENDING, priority="NORMAL",
                             agent_id=env.agents["bea"].id, created_by=env.admin.id))
    env.db.commit()
    assert not _sees(env, env.users["ana"], env.buyer)


def test_admin_lo_ve_todo(env):
    alert = _search_alert(env, "ana")
    _reassign(env, alert, "bea")
    user, _agent, buyer, _alert = _ex_admin(env, with_agent=False)
    ids = _visible_ids(env, env.admin)
    assert {env.buyer.id, buyer.id} <= ids
    assert _can_access(env, env.admin, env.buyer) and _can_access(env, env.admin, buyer)


def test_otras_condiciones_no_cambian_perfil_asignado(env):
    """Perfil de búsqueda con mi agente: lo veo aunque la alerta sea de otro."""
    from app.models.buyer_search_criteria import BuyerSearchCriteria
    alert = _search_alert(env, "ana")
    _reassign(env, alert, "bea")
    env.db.add(BuyerSearchCriteria(buyer_id=env.buyer.id, business_type="Venta",
                                   agent_id=env.agents["ana"].id))
    env.db.commit()
    assert _sees(env, env.users["ana"], env.buyer)


# ---------------------------------------------------------------------------
# Extremo a extremo
# ---------------------------------------------------------------------------

def test_pestana_compradores_no_lista_al_comprador_del_ex_admin(env):
    from app.web.routes.alerts import alerts_page
    user, _agent, buyer, _alert = _ex_admin(env, with_agent=True)
    own = _buyer(env, "Propio Eva", "34600555444", user)

    def listed(u):
        request = _request(env, u, "/alerts", query=urlencode({"tab": "buyers"}))
        response = asyncio.run(alerts_page(request, q="", status_filter=[], agent_id=None, page=None,
                                           per_page=None, b_q="", b_page=None, attention=None, db=env.db))
        return {b.id for b in response.context["buyers"]}

    ids = listed(user)
    assert buyer.id not in ids
    assert own.id in ids
    assert buyer.id in listed(env.admin)


def test_buscador_de_compradores_no_devuelve_al_comprador_del_ex_admin(env):
    import json
    from app.web.routes.alerts import search_buyers
    user, _agent, buyer, _alert = _ex_admin(env, with_agent=False)
    own = _buyer(env, "Luis Propio", "34600333222", user)

    def found(u):
        request = _request(env, u, "/alerts/search-buyers", query=urlencode({"q": "Luis"}))
        response = asyncio.run(search_buyers(request, q="Luis", db=env.db))
        return {r["id"] for r in json.loads(response.body)["results"]}

    assert found(user) == {own.id}
    assert found(env.admin) == {buyer.id, own.id}


def test_ficha_del_comprador_del_ex_admin_denegada(env):
    from app.web.routes.alerts import buyer_detail
    user, _agent, buyer, _alert = _ex_admin(env, with_agent=True)
    request = _request(env, user, f"/buyers/{buyer.id}")
    response = asyncio.run(buyer_detail(buyer.id, request, tab="criteria", db=env.db))
    assert response.status_code == 302 and response.headers["location"] == "/alerts"
