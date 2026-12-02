"""
Reserva de compradores (PLAN_RESERVA_COMPRADORES.md): servicio, cruce, rutas y pantallas.

Con PostgreSQL dentro de una transacción externa que se deshace al terminar
(patrón de test_property_match_service.py). Escenario: Ana (MOYZA, con usuario)
lleva a Rosa (perfil completo, Venta) y a Luis (Alquiler); Bea (MOYZA, con
usuario) lleva a Marta (perfil completo); admin de MOYZA. Propiedad nueva Piso
en una población inventada que encaja con Rosa y Marta.

- Reservar: quién puede, nota y perfil obligatorios, Alquiler no; estado,
  `reserved_at`, seguimiento «En reserva»; los avisos R1/R3 quedan leídos.
- Silencio: sin reloj, fuera de la cola, del listado por defecto, del badge,
  de «sin gestionar», de la ficha del comprador (banner «en reserva»).
- Cruce: la reservada entra, despierta como nueva (PENDING, sin leer,
  `assigned_at = now`, fuera de la cola), con log `woken`, nota `RETOMADA`
  y aviso «Comprador en reserva»; idempotente.
- Retomar y seguir en reserva; revisión a los 60 días; reasignar conserva la
  reserva; cerrar desde la reserva; progresión rechazada.

    docker exec moyza_backend python -m pytest tests/test_alert_reserve.py -q
"""
import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
from starlette.requests import Request

from app.core.constants import AlertStatus
from app.core.constants import FollowUpActionType as F
from app.models.alert_assignment_log import AlertAssignmentLog
from app.models.alert_follow_up import AlertFollowUp
from app.models.notification import Notification
from app.models.property_buyer_match import PropertyBuyerMatch
from app.services import alert_reserve_service as svc
from app.services import alert_view
from app.services import buyer_attention_service
from app.services import property_match_service
from app.services.notification_service import NotificationKind
from app.web.utils.flash import FLASH_COOKIE_NAME, decode_flash


NOW = datetime(2026, 12, 2, 9, 0)
CITY = "PYTEST-RSV Villarreserva"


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
    from app.models.buyer import Buyer
    from app.models.buyer_search_criteria import BuyerSearchCriteria
    from app.models.company import Company
    from app.models.property import Property
    from app.models.property_alert import PropertyAlert
    from app.models.role import Role
    from app.models.user import User

    moyza = db.query(Company).filter_by(code="MOYZA").one()
    admin_role = db.query(Role).filter(Role.name.ilike("admin")).first()
    agent_role = db.query(Role).filter(Role.name.ilike("agent")).first()

    admin = User(email="pytest.rsv.admin@example.com", full_name="Admin RSV", hashed_password="x",
                 is_active=True, role=admin_role)
    admin.companies.append(moyza)
    users, agents = {}, {}
    for key in ("ana", "bea"):
        agents[key] = Agent(name=f"PYTEST-RSV {key.title()}", email=f"pytest.rsv.{key}@example.com", is_active=True)
        agents[key].companies.append(moyza)
        users[key] = User(email=f"pytest.rsv.{key}@example.com", full_name=key.title(), hashed_password="x",
                          is_active=True, role=agent_role)
        users[key].companies.append(moyza)
    db.add_all([admin, *users.values(), *agents.values()])
    db.flush()

    def make_alert(key, agent_key, business_type="Venta", profile=True, created=NOW - timedelta(days=3)):
        buyer = Buyer(name=f"PYTEST-RSV {key.title()}", phone="34600111222", company_id=moyza.id)
        db.add(buyer)
        db.flush()
        if profile:
            db.add(BuyerSearchCriteria(buyer_id=buyer.id, created_at=created, property_types=["Piso"],
                                       property_type="Piso", business_type="Venta", max_price=160000,
                                       max_bedrooms=3, cities=[CITY], zones=["Centro"]))
        alert = PropertyAlert(company_id=moyza.id, agent_id=agents[agent_key].id, lead_name=buyer.name,
                              lead_phone="34600111222", status=AlertStatus.IN_PROGRESS, priority="NORMAL",
                              origin="search", business_type=business_type, buyer_id=buyer.id,
                              created_by=admin.id, created_at=created, assigned_at=created, read_at=created)
        db.add(alert)
        db.flush()
        # Una gestión real desde la asignación (perfil = Contactado)
        db.add(AlertFollowUp(alert_id=alert.id, action_type=F.CONTACTADO, notes="Perfil tomado",
                             created_at=created + timedelta(hours=1), created_by=users[agent_key].id))
        db.flush()
        return alert

    alerts = {
        "rosa": make_alert("rosa", "ana"),
        "luis": make_alert("luis", "ana", business_type="Alquiler", profile=False),
        "marta": make_alert("marta", "bea"),
    }
    prop = Property(title="PYTEST-RSV Piso nuevo", referencia="RSV-1", city=CITY, zona="Centro",
                    property_type="Piso", business_type="Venta", price=150000, status="Activa",
                    num_dormitorios=3, num_banos_aseos=2, public_url="https://example.com/rsv",
                    company_id=moyza.id, agent_id=agents["bea"].id)
    db.add(prop)
    db.flush()
    db.expire_all()
    return SimpleNamespace(db=db, moyza=moyza, admin=admin, users=users, agents=agents, alerts=alerts, prop=prop)


def _follow_ups(env, alert, kind=None):
    query = env.db.query(AlertFollowUp).filter(AlertFollowUp.alert_id == alert.id)
    if kind:
        query = query.filter(AlertFollowUp.action_type == kind)
    return query.order_by(AlertFollowUp.id).all()


def _reserve(env, key="rosa", user=None, note="Compra en 6 meses, espera vender la suya", now=NOW):
    alert = env.alerts[key]
    svc.reserve(env.db, alert, user or env.users["ana"], note, now=now)
    env.db.expire_all()
    return env.alerts[key]


# ---------------------------------------------------------------------------
# Reservar
# ---------------------------------------------------------------------------

def test_can_reserve(ctx):
    rosa, luis = ctx.alerts["rosa"], ctx.alerts["luis"]
    assert svc.can_reserve(rosa, ctx.agents["ana"], False) is None
    assert svc.can_reserve(rosa, None, True) is None
    assert "permisos" in svc.can_reserve(rosa, ctx.agents["bea"], False)
    assert svc.can_reserve(luis, ctx.agents["ana"], False) == svc.NOT_RESERVABLE_OPERATION
    rosa.buyer.search_criteria.max_bedrooms = None
    assert "perfil" in svc.can_reserve(rosa, ctx.agents["ana"], False)
    rosa.buyer.search_criteria.max_bedrooms = 3
    rosa.status = AlertStatus.COMPLETED
    assert "abiertas" in svc.can_reserve(rosa, ctx.agents["ana"], False)


def test_reserve_estado_seguimiento_y_avisos(ctx):
    rosa = ctx.alerts["rosa"]
    with pytest.raises(svc.AlertReserveError, match="motivo"):
        svc.reserve(ctx.db, rosa, ctx.users["ana"], "   ", now=NOW)
    # Un aviso R1 sin leer de esa alerta queda leído al reservar (la alerta deja de estar abierta)
    ctx.db.add(Notification(user_id=ctx.users["ana"].id, company_id=ctx.moyza.id,
                            kind=NotificationKind.BUYER_NO_ACTION, title="x", entity_type="alert",
                            entity_id=rosa.id, created_at=NOW - timedelta(days=1)))
    ctx.db.flush()
    rosa = _reserve(ctx)
    assert rosa.status == AlertStatus.RESERVED
    assert rosa.reserved_at == NOW and rosa.reserve_reminded_at is None
    [fu] = _follow_ups(ctx, rosa, F.EN_RESERVA)
    assert fu.notes.startswith("Compra en 6 meses") and fu.created_by == ctx.users["ana"].id
    from app.services.notification_service import resolve_buyer_notifications
    resolve_buyer_notifications(ctx.db, alert_ids=[rosa.id], now=NOW)
    pending = ctx.db.query(Notification).filter(Notification.entity_id == rosa.id,
                                                Notification.kind == NotificationKind.BUYER_NO_ACTION).one()
    assert pending.read_at is not None


# ---------------------------------------------------------------------------
# Silencio
# ---------------------------------------------------------------------------

def test_silencio(ctx):
    from app.services.buyer_reminder_service import get_pending_buyers_by_agent
    from app.web.routes.alerts import effective_alert_statuses
    rosa = _reserve(ctx)
    later = NOW + timedelta(days=10)
    assert buyer_attention_service.alert_clock(rosa, now=later, include_stalled=True) is None
    assert buyer_attention_service.find_buyers_needing_attention(ctx.db, agent_id=ctx.agents["ana"].id, now=later) == []
    assert (ctx.agents["ana"].id, ctx.moyza.id) not in get_pending_buyers_by_agent(ctx.db, 48, now=later) or all(
        row["alert_id"] != rosa.id
        for row in get_pending_buyers_by_agent(ctx.db, 48, now=later).get((ctx.agents["ana"].id, ctx.moyza.id), []))
    queue = alert_view.agent_open_alerts_ordered(ctx.agents["ana"].id, ctx.db, ctx.moyza.id)
    assert rosa.id not in {a.id for a in queue}
    assert rosa.id not in alert_view.get_locked_alert_ids(ctx.agents["ana"].id, ctx.db, ctx.moyza.id)
    assert AlertStatus.RESERVED not in effective_alert_statuses([], "")
    assert AlertStatus.RESERVED not in alert_view.OPEN_ALERT_STATUSES
    # Ceder: no (es para abiertas); reasignar: sí
    from app.services import alert_assignment_service as assignment
    assert not assignment.can_cede(rosa, ctx.agents["ana"].id, now=later)
    assignment.validate_reassignment(rosa, ctx.agents["bea"], is_admin_user=True)


def test_reasignar_conserva_la_reserva(ctx):
    from app.services import alert_assignment_service as assignment
    rosa = _reserve(ctx)
    assignment.assign(ctx.db, rosa, ctx.agents["bea"], by_user=ctx.admin, reason="vacaciones",
                      is_new=False, now=NOW + timedelta(days=1))
    ctx.db.flush()
    assert rosa.status == AlertStatus.RESERVED
    assert rosa.agent_id == ctx.agents["bea"].id and rosa.reserved_at == NOW


# ---------------------------------------------------------------------------
# Cruce y despertar
# ---------------------------------------------------------------------------

def _matches(env):
    return env.db.query(PropertyBuyerMatch).filter(PropertyBuyerMatch.property_id == env.prop.id).all()


def _match_notifications(env):
    return (env.db.query(Notification)
            .filter(Notification.kind == NotificationKind.PROPERTY_MATCH, Notification.entity_id == env.prop.id)
            .order_by(Notification.id).all())


def test_cruce_despierta_la_reserva(ctx):
    rosa = _reserve(ctx)
    assert rosa.id in {a.id for a in property_match_service.candidate_alerts(ctx.db, ctx.prop)}
    when = NOW + timedelta(days=20)
    created = property_match_service.match_property(ctx.db, ctx.prop, when, actor=ctx.users["bea"])
    ctx.db.expire_all()
    rosa = ctx.alerts["rosa"]
    assert {m.alert_id for m in created} == {rosa.id, ctx.alerts["marta"].id}
    # Vuelve como nueva de Ana, fuera de la cola, con el reloj de cero
    assert rosa.status == AlertStatus.PENDING and rosa.read_at is None
    assert rosa.assigned_at == when and rosa.self_created is True
    assert rosa.reserved_at is None and rosa.reserve_reminded_at is None
    assert rosa.agent_id == ctx.agents["ana"].id
    [log] = ctx.db.query(AlertAssignmentLog).filter(AlertAssignmentLog.alert_id == rosa.id,
                                                      AlertAssignmentLog.kind == svc.KIND_WOKEN).all()
    assert "Vuelve de reserva" in log.reason and "RSV-1" in log.reason
    [note] = _follow_ups(ctx, rosa, F.RETOMADA)
    assert note.property_id == ctx.prop.id and "PYTEST-RSV Piso nuevo" in note.notes
    # Reloj R1 «Sin gestionar» desde la vuelta; fuera de la cola de Ana
    clock = buyer_attention_service.alert_clock(rosa, now=when + timedelta(hours=1))
    assert clock is not None and clock.never_managed and clock.since == when
    assert rosa.id not in alert_view.get_locked_alert_ids(ctx.agents["ana"].id, ctx.db, ctx.moyza.id)
    # Aviso a Ana con el texto de reserva; Bea (captadora que dio el OK) no se avisa a sí misma
    [notif] = _match_notifications(ctx)
    assert notif.user_id == ctx.users["ana"].id
    assert notif.title.startswith("Comprador en reserva: encaja con una propiedad nueva")
    # Idempotente: una segunda pasada no vuelve a tocarla
    assert property_match_service.match_property(ctx.db, ctx.prop, when + timedelta(days=1), actor=ctx.admin) == []
    ctx.db.expire_all()
    assert ctx.alerts["rosa"].assigned_at == when


def test_cruce_mixto_lo_dice_en_el_titulo(ctx):
    # Rosa y Marta son de agentes distintos: Ana solo tiene a Rosa (reserva) y Bea solo a Marta
    rosa = _reserve(ctx)
    ctx.alerts["marta"].agent_id = ctx.agents["ana"].id
    ctx.db.flush()
    property_match_service.match_property(ctx.db, ctx.prop, NOW + timedelta(days=1), actor=ctx.admin)
    [notif] = _match_notifications(ctx)
    assert "2 compradores encajan" in notif.title and "(1 en reserva)" in notif.title


# ---------------------------------------------------------------------------
# Retomar, seguir en reserva y revisión
# ---------------------------------------------------------------------------

def test_retomar_manual(ctx):
    rosa = _reserve(ctx)
    assert "no está en reserva" in svc.can_resume(ctx.alerts["marta"], None, True)
    assert "permisos" in svc.can_resume(rosa, ctx.agents["bea"], False)
    when = NOW + timedelta(days=5)
    svc.wake(ctx.db, rosa, by_user=ctx.users["ana"], now=when, status=AlertStatus.IN_PROGRESS)
    ctx.db.expire_all()
    rosa = ctx.alerts["rosa"]
    assert rosa.status == AlertStatus.IN_PROGRESS and rosa.read_at == when and rosa.assigned_at == when
    assert rosa.self_created is True and rosa.reserved_at is None
    [note] = _follow_ups(ctx, rosa, F.RETOMADA)
    assert note.notes == "Retomada por Ana"
    with pytest.raises(svc.AlertReserveError):
        svc.wake(ctx.db, rosa, by_user=ctx.users["ana"], now=when)


def test_seguir_en_reserva_y_revision(ctx, monkeypatch):
    rosa = _reserve(ctx)
    monkeypatch.setattr(svc.settings, "BUYER_RESERVE_REVIEW_DAYS", 60)
    assert not svc.review_due(ctx.db, rosa, NOW + timedelta(days=59))
    assert svc.review_due(ctx.db, rosa, NOW + timedelta(days=60))
    # Con un cruce desde la reserva no toca revisar
    ctx.db.add(PropertyBuyerMatch(property_id=ctx.prop.id, alert_id=rosa.id, agent_id=rosa.agent_id,
                                  company_id=ctx.moyza.id, created_at=NOW + timedelta(days=2)))
    ctx.db.flush()
    assert not svc.review_due(ctx.db, rosa, NOW + timedelta(days=60))
    ctx.db.query(PropertyBuyerMatch).filter(PropertyBuyerMatch.alert_id == rosa.id).delete()
    ctx.db.flush()

    # Job: un aviso, marca reserve_reminded_at, no repite al día siguiente, sí a los 60 días
    result = svc.run_reserve_reviews(ctx.db, now=NOW + timedelta(days=61))
    assert rosa.id in result["alerts"]
    ctx.db.expire_all()
    rosa = ctx.alerts["rosa"]
    assert rosa.reserve_reminded_at == NOW + timedelta(days=61)
    reviews = (ctx.db.query(Notification)
               .filter(Notification.kind == NotificationKind.BUYER_RESERVE_REVIEW, Notification.entity_id == rosa.id)
               .all())
    assert len(reviews) == 1 and reviews[0].user_id == ctx.users["ana"].id and "¿Sigue buscando?" in reviews[0].title
    assert rosa.id not in svc.run_reserve_reviews(ctx.db, now=NOW + timedelta(days=62))["alerts"]
    # Preguntado y sin respuesta: sigue «por revisar» para el admin y el listado
    assert svc.needs_review(ctx.db, rosa, NOW + timedelta(days=62))
    assert svc.reserved_review_count(ctx.db, ctx.moyza.id, now=NOW + timedelta(days=62)) >= 1
    assert rosa.id in svc.run_reserve_reviews(ctx.db, now=NOW + timedelta(days=122))["alerts"]
    assert svc.reserved_review_count(ctx.db, ctx.moyza.id, now=NOW + timedelta(days=200)) >= 1

    # Seguir en reserva reinicia el plazo
    svc.keep_reserved(ctx.db, rosa, ctx.users["ana"], "Sigue sin prisa", now=NOW + timedelta(days=123))
    ctx.db.expire_all()
    rosa = ctx.alerts["rosa"]
    assert rosa.status == AlertStatus.RESERVED and rosa.reserved_at == NOW + timedelta(days=123)
    assert rosa.reserve_reminded_at is None
    assert len(_follow_ups(ctx, rosa, F.EN_RESERVA)) == 2
    assert not svc.review_due(ctx.db, rosa, NOW + timedelta(days=150))


# ---------------------------------------------------------------------------
# Rutas
# ---------------------------------------------------------------------------

def _request(env, user, path, method="GET", form=None, query=""):
    body = urlencode(form or {}, doseq=True).encode()
    headers = [(b"host", b"testserver")]
    if form is not None:
        headers.append((b"content-type", b"application/x-www-form-urlencoded"))

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    return Request({
        "type": "http", "method": method, "scheme": "http", "server": ("testserver", 80),
        "path": path, "root_path": "", "query_string": query.encode(), "headers": headers,
        "state": {"user": user, "company": env.moyza, "allowed_companies": [env.moyza],
                  "company_ids": [env.moyza.id], "unified_view": False},
    }, receive)


def _flash(response):
    cookie = response.headers.get("set-cookie", "")
    if f"{FLASH_COOKIE_NAME}=" not in cookie:
        return None
    raw = cookie.split(f"{FLASH_COOKIE_NAME}=", 1)[1].split(";", 1)[0].strip('"')
    return decode_flash(raw)[0]


def _follow_up(env, user, alert, action_type, notes=""):
    from app.web.routes.alerts import add_follow_up
    request = _request(env, user, f"/alerts/{alert.id}/follow-up", "POST",
                       form={"action_type": action_type, "notes": notes})
    return asyncio.run(add_follow_up(alert.id, request, action_type=action_type, notes=notes,
                                     next_action_date=None, db=env.db))


def _detail_html(env, user, alert):
    from app.web.routes.alerts import alert_detail
    request = _request(env, user, f"/alerts/{alert.id}")
    response = asyncio.run(alert_detail(alert.id, request, step=None, confirm_property=None, company=None, db=env.db))
    assert response.status_code == 200, _flash(response)
    return response.body.decode()


def test_ruta_reservar(ctx):
    rosa = ctx.alerts["rosa"]
    # Sin nota
    response = _follow_up(ctx, ctx.users["ana"], rosa, F.EN_RESERVA, "")
    assert _flash(response)["message"] == "Escribe el motivo de la reserva"
    # Alquiler
    response = _follow_up(ctx, ctx.users["ana"], ctx.alerts["luis"], F.EN_RESERVA, "motivo")
    assert _flash(response)["message"] == svc.NOT_RESERVABLE_OPERATION
    # Otro agente
    response = _follow_up(ctx, ctx.users["bea"], rosa, F.EN_RESERVA, "motivo")
    assert response.status_code in (302, 303) and "permisos" in _flash(response)["message"]
    # Ana reserva
    response = _follow_up(ctx, ctx.users["ana"], rosa, F.EN_RESERVA, "Compra en 6 meses")
    assert response.headers["location"] == "/alerts"
    assert "en reserva" in _flash(response)["message"]
    ctx.db.expire_all()
    rosa = ctx.alerts["rosa"]
    assert rosa.status == AlertStatus.RESERVED
    # Progresión sobre la reserva: rechazada; seguir en reserva y cerrar: permitidos
    response = _follow_up(ctx, ctx.users["ana"], rosa, F.SIN_RESPUESTA, "x")
    assert "retómalo" in _flash(response)["message"]
    response = _follow_up(ctx, ctx.users["ana"], rosa, F.EN_RESERVA, "sigue")
    assert "sigue en reserva" in _flash(response)["message"]
    response = _follow_up(ctx, ctx.admin, rosa, F.SIN_INTERES, "ya compró")
    ctx.db.expire_all()
    assert ctx.alerts["rosa"].status == AlertStatus.COMPLETED


def test_ruta_retomar_y_seguir(ctx):
    from app.web.routes.alerts import keep_alert_reserved, resume_alert
    rosa = _reserve(ctx)
    request = _request(ctx, ctx.users["bea"], f"/alerts/{rosa.id}/resume", "POST", form={})
    response = asyncio.run(resume_alert(rosa.id, request, db=ctx.db))
    assert "permisos" in _flash(response)["message"]
    request = _request(ctx, ctx.users["ana"], f"/alerts/{rosa.id}/reserve-keep", "POST", form={"notes": "ok"})
    response = asyncio.run(keep_alert_reserved(rosa.id, request, notes="ok", db=ctx.db))
    assert "sigue en reserva" in _flash(response)["message"]
    request = _request(ctx, ctx.admin, f"/alerts/{rosa.id}/resume", "POST", form={})
    response = asyncio.run(resume_alert(rosa.id, request, db=ctx.db))
    assert "retomado" in _flash(response)["message"]
    ctx.db.expire_all()
    assert ctx.alerts["rosa"].status == AlertStatus.IN_PROGRESS


def test_detalle_y_ficha(ctx):
    rosa = ctx.alerts["rosa"]
    html = _detail_html(ctx, ctx.users["ana"], rosa)
    for text in ("Reserva (aparta la alerta)", '<option value="EN_RESERVA">En reserva</option>',
                 'id="followUpReserveHint"', "const NOTE_REQUIRED_STAGES", "Hoy hay 1 propiedad compatible"):
        assert text in html, text
    # Alquiler: sin grupo Reserva
    assert "Reserva (aparta la alerta)" not in _detail_html(ctx, ctx.users["ana"], ctx.alerts["luis"])

    _reserve(ctx)
    html = _detail_html(ctx, ctx.users["ana"], rosa)
    for text in ('id="reserveBanner"', "Retomar comprador", "Seguir en reserva o cerrar", "Motivo: Compra en 6 meses",
                 "/alerts/%d/resume" % rosa.id, 'label="Reserva (aparta la alerta)"'):
        assert text in html, text
    assert '<optgroup label="Seguimiento">' not in html
    assert "Seguir en reserva</option>" in html

    # Ficha del comprador: banner «en reserva» en lugar de «Crear búsqueda»
    from app.web.routes.alerts import buyer_detail
    request = _request(ctx, ctx.users["ana"], f"/buyers/{rosa.buyer_id}")
    response = asyncio.run(buyer_detail(rosa.buyer_id, request, tab="alerts", db=ctx.db))
    html = response.body.decode()
    assert "está en reserva" in html and 'data-modal-open="createSearchModal"' not in html
    assert ">En reserva<" in html


def test_listado_tarjeta_filtro_y_badge(ctx):
    from app.web.routes.alerts import alerts_page
    _reserve(ctx)
    request = _request(ctx, ctx.admin, "/alerts", query="status_filter=RESERVED")
    response = asyncio.run(alerts_page(request, q="", status_filter=["RESERVED"], agent_id=None, attention=None,
                                       b_q="", page=None, b_page=None, per_page=None, db=ctx.db))
    html = response.body.decode()
    assert 'value="RESERVED"' in html and "status_filter=RESERVED" in html
    rosa = ctx.alerts["rosa"]
    assert f'href="/alerts/{rosa.id}"' in html and "desde el 02/12/2026" in html
    # Vista por defecto (abiertas): la alerta reservada no sale (el comprador sí, en su tabla)
    request = _request(ctx, ctx.admin, "/alerts")
    response = asyncio.run(alerts_page(request, q="", status_filter=[], agent_id=None, attention=None,
                                       b_q="", page=None, b_page=None, per_page=None, db=ctx.db))
    assert f'href="/alerts/{rosa.id}"' not in response.body.decode()
