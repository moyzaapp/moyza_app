"""
Canales de los avisos de compradores en horas hábiles (PLAN_ALERTAS_DIAS_HABILES.md §2.3,
ajustado por PLAN_RECORDATORIO_SIN_RESPUESTA.md §3.2).

- Unitario: cadencia in-app (al cruzar y cada 2 días hábiles).
- Con base de datos (transacción deshecha al terminar):
  - notificaciones `buyer_no_action` (R1): una al cruzar, sin duplicados
    durante 2 días hábiles (aunque se lea), otra pasado ese plazo;
    `buyer_callback_due` (R3): una por intento, sin repetición, el tercero
    pide cerrar y el cuarto «Sin respuesta» pasa a R1; se marcan leídas
    cuando dejan de aplicar (también las antiguas `buyer_stage_stall`);
  - job del email con un GmailService falso: no envía en sábado ni en lunes
    festivo; en día hábil, un email por agente con las secciones «Pendientes
    de volver a llamar» y «Sin gestionar»; pasada horaria solo in-app de R3;
  - «Sin actividad» (gestionada y luego nada) ya no llega al agente: ni aviso,
    ni email, ni Inicio (PLAN_SIN_ACTIVIDAD_AGENTES.md);
  - Inicio del agente y «Requiere atención» del admin con las dos reglas.
- Integración contra la app levantada (se omite si no responde): el listado
  /alerts solo muestra «Sin gestionar · N d hábiles» en las filas Pendientes sin gestión
  (2026-12-21); las de aquí están En proceso, así que no llevan badge; el detalle sí, con el vencimiento.

Ningún test envía emails reales ni WhatsApp.

    docker exec moyza_backend python -m pytest tests/test_buyer_attention_channels.py -q
"""
import os
import urllib.error
import urllib.request
from datetime import datetime
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app.core import business_calendar as bc
from app.core.constants import AlertStatus
from app.models.notification import Notification
from app.services import notification_service as ns
from app.services.notification_service import NotificationKind


def L(*args) -> datetime:
    """Hora local de Madrid -> UTC naive."""
    return bc.to_utc(datetime(*args))


# ---------------------------------------------------------------------------
# Unitario: cadencia
# ---------------------------------------------------------------------------

def test_cadencia_al_cruzar_y_cada_dos_dias_habiles():
    # Sin aviso previo del vencimiento en curso: toca
    assert ns.buyer_reminder_due(None, L(2026, 10, 16, 8, 0), 2)
    last = L(2026, 10, 16, 8, 0)   # viernes
    assert not ns.buyer_reminder_due(last, L(2026, 10, 19, 8, 0), 2)    # lunes: 1 día hábil
    assert ns.buyer_reminder_due(last, L(2026, 10, 20, 8, 0), 2)        # martes: 2
    # Con lunes festivo por medio (2/11/2026): del viernes al martes es 1 día hábil
    assert not ns.buyer_reminder_due(L(2026, 10, 30, 8, 0), L(2026, 11, 3, 8, 0), 2)
    assert ns.buyer_reminder_due(L(2026, 10, 30, 8, 0), L(2026, 11, 4, 8, 0), 2)
    # Sin repetición (0, el valor por defecto desde PLAN_RUIDO_CAMPANA.md D5): solo al cruzar
    assert ns.buyer_reminder_due(None, L(2026, 10, 16, 8, 0), 0)
    assert not ns.buyer_reminder_due(last, L(2026, 10, 20, 8, 0), 0)
    assert not ns.buyer_reminder_due(last, L(2026, 11, 20, 8, 0), 0)


# ---------------------------------------------------------------------------
# Base de datos
# ---------------------------------------------------------------------------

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
    from app.models.property_alert import PropertyAlert
    from app.models.user import User

    moyza = db.query(Company).filter_by(code="MOYZA").one()
    agent = Agent(name="PYTEST-CANAL ANA", email="pytest.canal.ana@example.com")
    agent.companies.append(moyza)
    user = User(email="pytest.canal.ana@example.com", full_name="Ana", hashed_password="x", is_active=True)
    admin = User(email="pytest.canal.admin@example.com", full_name="Admin", hashed_password="x", is_active=True)
    db.add_all([agent, user, admin])
    db.flush()
    assigned = L(2026, 10, 13, 9, 0)   # martes
    alert = PropertyAlert(company_id=moyza.id, agent_id=agent.id, lead_name="PYTEST-CANAL Comprador",
                          lead_phone="600000000", status=AlertStatus.IN_PROGRESS, created_by=admin.id,
                          created_at=assigned, assigned_at=assigned, origin="search", business_type="Venta")
    db.add(alert)
    db.flush()
    return SimpleNamespace(db=db, moyza=moyza, agent=agent, user=user, admin=admin, alert=alert)


def _items(ctx, now):
    from app.services.buyer_attention_service import find_buyers_needing_attention
    return find_buyers_needing_attention(ctx.db, agent_id=ctx.agent.id, now=now)


def _run(ctx, now):
    return ns.run_buyer_attention(ctx.db, _items(ctx, now), now=now, repeat_business_days=2)


def _mine(ctx, kind=None):
    query = ctx.db.query(Notification).filter(Notification.user_id == ctx.user.id)
    if kind:
        query = query.filter(Notification.kind == kind)
    return query.order_by(Notification.created_at, Notification.id).all()


def _follow_up(ctx, action_type, when):
    from app.models.alert_follow_up import AlertFollowUp
    ctx.db.add(AlertFollowUp(alert_id=ctx.alert.id, action_type=action_type, created_at=when, created_by=ctx.user.id))
    ctx.db.flush()
    ctx.db.expire(ctx.alert, ["follow_ups"])


def test_notifica_al_cruzar_y_cada_dos_dias_habiles(ctx):
    # Jueves 8:00: aún no ha vencido (vence el jueves 9:00)
    assert _run(ctx, L(2026, 10, 15, 8, 0)) == 0
    # Viernes 8:00: una
    assert _run(ctx, L(2026, 10, 16, 8, 0)) == 1
    [first] = _mine(ctx, NotificationKind.BUYER_NO_ACTION)
    assert first.title == "Comprador sin gestionar · PYTEST-CANAL Comprador"
    assert "hábiles sin gestionar" in first.body and "venció el jueves 15/10 a las 09:00" in first.body
    assert first.url == f"/alerts/{ctx.alert.id}"
    assert (first.entity_type, first.entity_id) == ("alert", ctx.alert.id)
    # Antes de 2 días hábiles no se repite, ni aunque la haya leído
    assert _run(ctx, L(2026, 10, 16, 15, 0)) == 0
    ns.mark_read(ctx.db, ctx.user.id, ctx.moyza.id, ids=[first.id], now=L(2026, 10, 16, 16, 0))
    assert _run(ctx, L(2026, 10, 19, 8, 0)) == 0
    # Martes 8:00: 2 días hábiles desde la anterior -> otra
    assert _run(ctx, L(2026, 10, 20, 8, 0)) == 1
    assert _run(ctx, L(2026, 10, 21, 8, 0)) == 0
    # Jueves 8:00: otra, y la del martes sin leer queda superada
    assert _run(ctx, L(2026, 10, 22, 8, 0)) == 1
    notes = _mine(ctx, NotificationKind.BUYER_NO_ACTION)
    assert len(notes) == 3
    assert [n.read_at is None for n in notes] == [False, False, True]
    assert ns.unread_count(ctx.db, ctx.user.id, ctx.moyza.id) == 1


def test_por_defecto_un_aviso_por_vencimiento_sin_repeticion(ctx):
    """PLAN_RUIDO_CAMPANA.md D5: con el valor por defecto (0) R1 avisa al cruzar
    y no se repite; tras una gestión y un nuevo vencimiento vuelve a avisar una vez."""
    def run(now):
        return ns.run_buyer_attention(ctx.db, _items(ctx, now), now=now)   # repeat por defecto (settings)

    assert run(L(2026, 10, 16, 8, 0)) == 1          # viernes: cruza el umbral
    assert run(L(2026, 10, 20, 8, 0)) == 0          # martes: 2 días hábiles después, no repite
    assert run(L(2026, 10, 30, 8, 0)) == 0          # dos semanas después, tampoco
    assert len(_mine(ctx, NotificationKind.BUYER_NO_ACTION)) == 1
    # Gestión real: se resuelve y, aunque pasen 48 h hábiles sin nada, ya no hay
    # aviso «Comprador sin actividad» (PLAN_SIN_ACTIVIDAD_AGENTES.md D1)
    _follow_up(ctx, "CONTACTADO", L(2026, 10, 30, 9, 0))
    assert run(L(2026, 10, 30, 10, 0)) == 0
    assert run(L(2026, 11, 4, 10, 0)) == 0          # mié 4/11 (lunes 2/11 festivo): antes avisaba
    assert run(L(2026, 11, 10, 10, 0)) == 0
    assert len(_mine(ctx, NotificationKind.BUYER_NO_ACTION)) == 1


def test_ventana_del_agente_excluye_sin_actividad(ctx):
    """PLAN_RUIDO_CAMPANA.md D1: la ventana de inicio del agente muestra solo
    «sin gestionar» (nunca gestionado) y «volver a llamar»; un comprador parado
    tras una gestión (R1 «sin actividad») no sale. Desde
    PLAN_SIN_ACTIVIDAD_AGENTES.md tampoco llega a `get_pending_buyers_by_agent`
    (email); solo con `include_stalled=True` (admin)."""
    from app.models.alert_follow_up import AlertFollowUp
    from app.models.property_alert import PropertyAlert
    from app.services.buyer_reminder_service import get_pending_buyers_by_agent
    from app.services.dashboard_service import DashboardService

    stalled = PropertyAlert(company_id=ctx.moyza.id, agent_id=ctx.agent.id, lead_name="PYTEST-CANAL Parado",
                            status=AlertStatus.IN_PROGRESS, created_by=ctx.admin.id,
                            created_at=L(2026, 10, 13, 9, 0), assigned_at=L(2026, 10, 13, 9, 0), origin="search")
    ctx.db.add(stalled)
    ctx.db.flush()
    ctx.db.add(AlertFollowUp(alert_id=stalled.id, action_type="CONTACTADO",
                             created_at=L(2026, 10, 13, 12, 0), created_by=ctx.user.id))
    ctx.db.flush()
    now = L(2026, 10, 16, 12, 30)

    raw = get_pending_buyers_by_agent(ctx.db, 48, now=now, company_id=ctx.moyza.id, agent_id=ctx.agent.id)
    raw_names = {b["buyer_name"]: b for b in raw.get((ctx.agent.id, ctx.moyza.id), [])}
    assert "PYTEST-CANAL Parado" not in raw_names
    assert raw_names["PYTEST-CANAL Comprador"]["never_managed"] is True
    # La vista del admin sí la ve como «Sin actividad»
    from app.services.buyer_attention_service import find_buyers_needing_attention
    stalled_items = [i for i in find_buyers_needing_attention(ctx.db, agent_id=ctx.agent.id, now=now,
                                                              include_stalled=True)
                     if i.alert.id == stalled.id]
    assert [(i.rule, i.never_managed, i.rule_label) for i in stalled_items] == [("no_action", False, "Sin actividad")]

    rows = DashboardService(ctx.db, ctx.moyza.id).pending_buyers_for_agent(ctx.agent.id, now=now)
    names = {r["buyer_name"] for r in rows}
    assert "PYTEST-CANAL Comprador" in names          # nunca gestionado: sí
    assert "PYTEST-CANAL Parado" not in names          # parado tras una gestión: no


def test_sin_respuesta_resuelve_r1_y_otra_gestion_resuelve_r3(ctx):
    assert _run(ctx, L(2026, 10, 16, 8, 0)) == 1
    # «Sin respuesta» el viernes 10:00: R1 deja de aplicar (se marca leída) y pasa a R3
    _follow_up(ctx, "SIN_RESPUESTA", L(2026, 10, 16, 10, 0))
    assert ns.resolve_buyer_notifications(ctx.db, alert_ids=[ctx.alert.id], now=L(2026, 10, 16, 10, 5)) == 1
    assert ns.unread_count(ctx.db, ctx.user.id, ctx.moyza.id) == 0
    assert _run(ctx, L(2026, 10, 19, 8, 0)) == 0          # vence el lunes 10:00
    assert _run(ctx, L(2026, 10, 19, 10, 0)) == 1
    [callback] = _mine(ctx, NotificationKind.BUYER_CALLBACK_DUE)
    assert callback.title == "Vuelve a llamar · PYTEST-CANAL Comprador"
    # Contactado: R3 ya no aplica
    _follow_up(ctx, "CONTACTADO", L(2026, 10, 19, 11, 0))
    assert ns.resolve_buyer_notifications(ctx.db, alert_ids=[ctx.alert.id], now=L(2026, 10, 19, 11, 5)) == 1
    assert ns.unread_count(ctx.db, ctx.user.id, ctx.moyza.id) == 0


def test_r3_un_aviso_por_intento_y_el_cuarto_ya_no_avisa(ctx):
    kind = NotificationKind.BUYER_CALLBACK_DUE
    # 1er «Sin respuesta» el viernes 16 a las 17:00 -> vence el lunes 19 a las 17:00
    _follow_up(ctx, "SIN_RESPUESTA", L(2026, 10, 16, 17, 0))
    assert _run(ctx, L(2026, 10, 19, 16, 0)) == 0
    assert _run(ctx, L(2026, 10, 19, 17, 15)) == 1
    [first] = _mine(ctx, kind)
    assert first.title == "Vuelve a llamar · PYTEST-CANAL Comprador"
    assert first.body.startswith("Intento 1 de 3 sin respuesta desde el viernes 16/10 a las 17:00")
    assert "venció el lunes 19/10 a las 17:00" in first.body
    # Sin repetición del mismo intento, ni pasados 2 días hábiles
    assert _run(ctx, L(2026, 10, 20, 8, 0)) == 0
    assert _run(ctx, L(2026, 10, 22, 8, 0)) == 0
    # 2º intento: aviso nuevo y el anterior sin leer queda superado
    _follow_up(ctx, "SIN_RESPUESTA", L(2026, 10, 22, 9, 0))
    assert _run(ctx, L(2026, 10, 23, 9, 15)) == 1
    # 3º intento: pide cerrar
    _follow_up(ctx, "SIN_RESPUESTA", L(2026, 10, 23, 10, 0))
    assert _run(ctx, L(2026, 10, 26, 10, 15)) == 1
    notes = _mine(ctx, kind)
    assert len(notes) == 3
    assert [n.read_at is None for n in notes] == [False, False, True]
    assert "Intento 3 de 3" in notes[-1].body and "cierra la alerta como «Sin interés»" in notes[-1].body
    assert _run(ctx, L(2026, 10, 27, 10, 15)) == 0
    # 4º «Sin respuesta»: ya no hay R3. Antes caía en R1 «sin actividad» a las
    # 48 h hábiles; desde PLAN_SIN_ACTIVIDAD_AGENTES.md D1 el agente no recibe nada
    _follow_up(ctx, "SIN_RESPUESTA", L(2026, 10, 26, 11, 0))
    assert ns.resolve_buyer_notifications(ctx.db, alert_ids=[ctx.alert.id], now=L(2026, 10, 26, 11, 5)) == 1
    assert _run(ctx, L(2026, 10, 27, 11, 15)) == 0
    assert _run(ctx, L(2026, 10, 28, 11, 0)) == 0
    assert _run(ctx, L(2026, 11, 10, 11, 0)) == 0
    assert len(_mine(ctx, kind)) == 3
    assert _mine(ctx, NotificationKind.BUYER_NO_ACTION) == []
    assert ns.unread_count(ctx.db, ctx.user.id, ctx.moyza.id) == 0


def test_pasada_horaria_solo_r3_y_sin_email(ctx):
    from app.models.property_alert import PropertyAlert
    from app.services.buyer_reminder_service import run_buyer_callback_notifications
    # ctx.alert sin gestión (R1 vencida) y otra con «Sin respuesta» vencido (R3)
    other = PropertyAlert(company_id=ctx.moyza.id, agent_id=ctx.agent.id, lead_name="PYTEST-CANAL Volver",
                          status=AlertStatus.IN_PROGRESS, created_by=ctx.admin.id,
                          created_at=L(2026, 10, 13, 9, 0), assigned_at=L(2026, 10, 13, 9, 0), origin="search")
    ctx.db.add(other)
    ctx.db.flush()
    from app.models.alert_follow_up import AlertFollowUp
    ctx.db.add(AlertFollowUp(alert_id=other.id, action_type="SIN_RESPUESTA",
                             created_at=L(2026, 10, 15, 12, 0), created_by=ctx.user.id))
    ctx.db.flush()
    run_buyer_callback_notifications(ctx.db, now=L(2026, 10, 16, 12, 15))
    mine = _mine(ctx)
    assert [(n.kind, n.entity_id) for n in mine] == [(NotificationKind.BUYER_CALLBACK_DUE, other.id)]
    # La pasada diaria posterior no lo duplica y añade el R1 de la otra
    _job(ctx, L(2026, 10, 19, 8, 0))
    kinds = sorted((n.kind, n.entity_id) for n in _mine(ctx))
    assert kinds == sorted([(NotificationKind.BUYER_CALLBACK_DUE, other.id),
                            (NotificationKind.BUYER_NO_ACTION, ctx.alert.id)])


def test_antiguas_de_sin_avance_se_resuelven(ctx):
    old = Notification(user_id=ctx.user.id, company_id=ctx.moyza.id, kind=NotificationKind.BUYER_STAGE_STALL,
                       title="Comprador sin avanzar · PYTEST", entity_type="alert", entity_id=ctx.alert.id,
                       created_at=L(2026, 10, 16, 8, 0))
    ctx.db.add(old)
    ctx.db.flush()
    now = L(2026, 10, 16, 9, 0)
    assert ns.resolve_buyer_notifications(ctx.db, alert_ids=[ctx.alert.id], now=now) == 1
    ctx.db.refresh(old)
    assert old.read_at == now
    # Se sigue pintando en el historial
    assert ns.serialize(old)["tone"] == "amber"


def test_inicio_agente_y_admin_con_las_dos_reglas(ctx):
    from app.models.alert_follow_up import AlertFollowUp
    from app.models.property_alert import PropertyAlert
    from app.services.dashboard_service import DashboardService
    from app.services.dashboard_service import attention_summary

    last = PropertyAlert(company_id=ctx.moyza.id, agent_id=ctx.agent.id, lead_name="PYTEST-CANAL Tercero",
                         status=AlertStatus.IN_PROGRESS, created_by=ctx.admin.id,
                         created_at=L(2026, 10, 13, 9, 0), assigned_at=L(2026, 10, 13, 9, 0), origin="search")
    ctx.db.add(last)
    ctx.db.flush()
    for day in (13, 14, 15):
        ctx.db.add(AlertFollowUp(alert_id=last.id, action_type="SIN_RESPUESTA",
                                 created_at=L(2026, 10, day, 12, 0), created_by=ctx.user.id))
    ctx.db.flush()
    now = L(2026, 10, 16, 12, 30)
    svc = DashboardService(ctx.db, ctx.moyza.id)

    rows = svc.pending_buyers_for_agent(ctx.agent.id, now=now)
    by_name = {r["buyer_name"]: r for r in rows}
    assert by_name["PYTEST-CANAL Comprador"]["rule"] == "no_action"
    assert by_name["PYTEST-CANAL Comprador"]["text"].endswith("hábiles sin gestionar")
    callback = by_name["PYTEST-CANAL Tercero"]
    assert callback["rule"] == "callback" and callback["is_last_attempt"] and callback["tone"] == "red"
    assert callback["text"] == "Tercer intento sin respuesta · cierra la alerta (Sin interés)"
    assert callback["since_label"] == "jueves 15/10 a las 12:00"
    assert attention_summary(rows) == "1 pendiente de volver a llamar · 1 sin gestionar"

    [group] = [g for g in svc.pending_buyers_by_agent([ctx.agent], now=now) if g["agent_id"] == ctx.agent.id]
    assert (group["count"], group["callback"], group["no_action"], group["last_attempt"]) == (2, 1, 1, 1)
    items = [i for i in svc.attention([ctx.agent], [group], now)
             if i["href"] == f"/alerts?agent_id={ctx.agent.id}" and i["icon"] == "user"]
    assert items[0]["tone"] == "red"
    assert items[0]["title"] == "PYTEST-CANAL ANA · 2 compradores requieren atención"
    assert "1 pendiente de volver a llamar · 1 sin gestionar" in items[0]["text"]
    assert "tercer intento" in items[0]["text"]


def test_alerta_cerrada_se_resuelve_en_la_pasada_del_job(ctx):
    assert _run(ctx, L(2026, 10, 16, 8, 0)) == 1
    ctx.alert.status = AlertStatus.COMPLETED
    ctx.db.flush()
    now = L(2026, 10, 19, 8, 0)
    resolved = ns.resolve_buyer_notifications(ctx.db, items=_items(ctx, now), now=now)
    assert resolved >= 1
    assert ns.unread_count(ctx.db, ctx.user.id, ctx.moyza.id) == 0


class FakeGmail:
    """GmailService de mentira: guarda lo que se habría enviado."""

    def __init__(self):
        self.sent = []

    def send_email(self, to, subject, html_body):
        self.sent.append(SimpleNamespace(to=to, subject=subject, body=html_body))
        return True


def _job(ctx, now):
    from app.services.buyer_reminder_service import run_buyer_reminders
    gmail = FakeGmail()
    summary = run_buyer_reminders(ctx.db, gmail, 48, now=now)
    return summary, [m for m in gmail.sent if m.to == ctx.agent.email]


@pytest.mark.parametrize("now", [L(2026, 10, 17, 8, 0), L(2026, 11, 2, 8, 0)], ids=["sabado", "lunes-festivo"])
def test_job_no_envia_en_dia_no_habil(ctx, now):
    summary, mine = _job(ctx, now)
    assert summary["business_day"] is False
    assert summary["emails"] == [] and mine == []
    assert _mine(ctx) == []


def test_job_en_dia_habil_un_email_con_dos_secciones(ctx):
    from app.models.property_alert import PropertyAlert
    # Segundo comprador con un «Sin respuesta» vencido: va a «Pendientes de volver a llamar»
    callback = PropertyAlert(company_id=ctx.moyza.id, agent_id=ctx.agent.id, lead_name="PYTEST-CANAL Volver",
                             lead_phone="+34611222333", status=AlertStatus.IN_PROGRESS, created_by=ctx.admin.id,
                             created_at=L(2026, 10, 13, 9, 0), assigned_at=L(2026, 10, 13, 9, 0), origin="search")
    ctx.db.add(callback)
    ctx.db.flush()
    from app.models.alert_follow_up import AlertFollowUp
    ctx.db.add(AlertFollowUp(alert_id=callback.id, action_type="SIN_RESPUESTA",
                             created_at=L(2026, 10, 14, 17, 0), created_by=ctx.user.id))
    ctx.db.flush()

    summary, mine = _job(ctx, L(2026, 10, 16, 8, 0))   # viernes
    assert summary["business_day"] is True
    assert len(mine) == 1
    email = mine[0]
    assert email.subject.endswith("2 comprador(es) requieren atención")
    assert "Pendientes de volver a llamar (1)" in email.body and "Sin gestionar (1)" in email.body
    assert email.body.index("Pendientes de volver a llamar") < email.body.index("Sin gestionar (1)")
    # Sección «Sin gestionar» sin la columna «Situación» (PLAN_SIN_ACTIVIDAD_AGENTES.md D4)
    assert "<th" in email.body and "Situación" not in email.body
    assert "sin actividad" not in email.body.lower()
    assert "PYTEST-CANAL Comprador" in email.body and "PYTEST-CANAL Volver" in email.body
    assert "Intento 1 de 3" in email.body
    assert "horas hábiles" in email.body
    assert "Sin avance" not in email.body and "Primera" not in email.body
    [entry] = [e for e in summary["emails"] if e["to"] == ctx.agent.email]
    assert entry["no_action"] == ["PYTEST-CANAL Comprador"]
    assert entry["callback"] == ["PYTEST-CANAL Volver"]
    # En la misma pasada, los avisos in-app (uno por alerta)
    kinds = sorted(n.kind for n in _mine(ctx))
    assert kinds == [NotificationKind.BUYER_CALLBACK_DUE, NotificationKind.BUYER_NO_ACTION]


def test_job_no_avisa_ni_lista_las_alertas_gestionadas(ctx):
    """PLAN_SIN_ACTIVIDAD_AGENTES.md D1 y D4: una alerta gestionada y luego
    parada más de 48 h hábiles no crea `buyer_no_action` ni sale en el email;
    la nunca gestionada sí, en la sección «Sin gestionar»."""
    from app.models.alert_follow_up import AlertFollowUp
    from app.models.property_alert import PropertyAlert

    stalled = PropertyAlert(company_id=ctx.moyza.id, agent_id=ctx.agent.id, lead_name="PYTEST-CANAL Parado",
                            status=AlertStatus.IN_PROGRESS, created_by=ctx.admin.id,
                            created_at=L(2026, 10, 13, 9, 0), assigned_at=L(2026, 10, 13, 9, 0), origin="search")
    ctx.db.add(stalled)
    ctx.db.flush()
    ctx.db.add(AlertFollowUp(alert_id=stalled.id, action_type="CONTACTADO",
                             created_at=L(2026, 10, 13, 12, 0), created_by=ctx.user.id))
    ctx.db.flush()

    summary, mine = _job(ctx, L(2026, 10, 19, 8, 0))   # lunes: más de 48 h hábiles desde el Contactado
    [email] = mine
    assert "Sin gestionar (1)" in email.body and "PYTEST-CANAL Comprador" in email.body
    assert "PYTEST-CANAL Parado" not in email.body
    assert "sin actividad" not in email.body.lower()
    [entry] = [e for e in summary["emails"] if e["to"] == ctx.agent.email]
    assert entry["no_action"] == ["PYTEST-CANAL Comprador"]
    notes = _mine(ctx, NotificationKind.BUYER_NO_ACTION)
    assert [(n.entity_id, n.title) for n in notes] == [(ctx.alert.id, "Comprador sin gestionar · PYTEST-CANAL Comprador")]


def test_avisos_sin_actividad_que_queden_se_marcan_leidos(ctx):
    """§3.3: un «Comprador sin actividad» sin leer de antes del cambio deja de
    aplicar y la siguiente pasada lo marca leído."""
    _follow_up(ctx, "CONTACTADO", L(2026, 10, 13, 12, 0))
    old = Notification(user_id=ctx.user.id, company_id=ctx.moyza.id, kind=NotificationKind.BUYER_NO_ACTION,
                       title="Comprador sin actividad · PYTEST-CANAL Comprador", entity_type="alert",
                       entity_id=ctx.alert.id, created_at=L(2026, 10, 16, 8, 0))
    ctx.db.add(old)
    ctx.db.flush()
    now = L(2026, 10, 19, 8, 0)
    assert ns.resolve_buyer_notifications(ctx.db, items=_items(ctx, now), now=now) >= 1
    ctx.db.refresh(old)
    assert old.read_at == now


def test_email_escapa_el_nombre():
    from app.services.buyer_reminder_service import _build_email_body
    body = _build_email_body("Ana", [{
        "buyer_name": "<b>X</b>", "buyer_phone": "600", "rule": "no_action", "business_hours_elapsed": 50,
        "elapsed_label": "2 d 2 h", "due_label": "martes 20/10 a las 12:00",
    }], 48)
    assert "&lt;b&gt;X&lt;/b&gt;" in body and "<b>X</b>" not in body
    assert "Sin avance" not in body and "Pendientes de volver a llamar" not in body


# ---------------------------------------------------------------------------
# Integración: listado y detalle (app levantada)
# ---------------------------------------------------------------------------

BASE_URL = os.getenv("MOYZA_TEST_BASE_URL", "http://localhost:8000")
ADMIN_EMAIL = os.getenv("MOYZA_TEST_ADMIN_EMAIL", "admin@moyza.com")
TAG = "PYTEST-AVISO-HABIL"


def _server_up() -> bool:
    try:
        urllib.request.urlopen(BASE_URL + "/", timeout=3)
        return True
    except Exception:
        return False


def _get(path, company="MOYZA"):
    from app.core.security import create_access_token
    token = create_access_token({"sub": ADMIN_EMAIL})
    req = urllib.request.Request(BASE_URL + path)
    req.add_header("Cookie", f"access_token={token}; active_company={company}")
    try:
        resp = urllib.request.urlopen(req, timeout=20)
        return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


@pytest.fixture
def live_callback_alert(live_alert):
    """Otra alerta del mismo agente con tres «Sin respuesta» vencidos (tercer intento)."""
    from app.db.session import SessionLocal
    from app.models.alert_follow_up import AlertFollowUp
    from app.models.property_alert import PropertyAlert

    session = SessionLocal()
    assigned = live_alert.assigned_at
    alert = PropertyAlert(company_id=live_alert.company_id, agent_id=live_alert.agent_id,
                          lead_name=f"{TAG} Volver", status=AlertStatus.IN_PROGRESS,
                          created_by=live_alert.created_by, created_at=assigned, assigned_at=assigned,
                          origin="search", business_type="Venta")
    session.add(alert)
    session.flush()
    for days in (3, 2, 1):
        session.add(AlertFollowUp(alert_id=alert.id, action_type="SIN_RESPUESTA", created_by=live_alert.created_by,
                                  created_at=assigned + timedelta(days=days)))
    session.commit()
    yield alert
    session.delete(session.get(PropertyAlert, alert.id))
    session.commit()
    session.close()


@pytest.fixture
def live_alert():
    if not _server_up():
        pytest.skip(f"La app no responde en {BASE_URL}; tests de integración omitidos")
    from app.db.session import SessionLocal
    from app.models.agent import Agent
    from app.models.company import Company
    from app.models.property_alert import PropertyAlert
    from app.models.user import User
    from app.services.company_scope import scope_agents

    session = SessionLocal()
    moyza = session.query(Company).filter_by(code="MOYZA").one()
    agent = scope_agents(session.query(Agent), moyza.id).order_by(Agent.id).first()
    admin = session.query(User).filter(User.email == ADMIN_EMAIL).first()
    if agent is None or admin is None:
        session.close()
        pytest.skip("Sin agente en MOYZA o sin admin")
    # Asignada hace un mes (vencida seguro, sea cual sea el día), pero no antes
    # del corte de la app levantada (`Settings.BUYER_ATTENTION_SINCE`, el valor
    # real: el de `settings` lo anula conftest)
    from app.core.config import Settings
    from app.services.buyer_attention_service import attention_since
    now = datetime.utcnow().replace(microsecond=0)
    assigned = now - timedelta(days=30)
    cutoff = attention_since(Settings.BUYER_ATTENTION_SINCE)
    if cutoff is not None and assigned < cutoff:
        assigned = cutoff + timedelta(minutes=1)
    # La de «volver a llamar» lleva su último «Sin respuesta» a los 3 días
    if bc.business_hours_between(assigned + timedelta(days=3), now) < 25:
        session.close()
        pytest.skip("El corte de avisos es demasiado reciente para que las alertas de prueba hayan vencido")
    alert = PropertyAlert(company_id=moyza.id, agent_id=agent.id, lead_name=f"{TAG} Comprador",
                          status=AlertStatus.IN_PROGRESS, created_by=admin.id, created_at=assigned,
                          assigned_at=assigned, origin="search", business_type="Venta")
    session.add(alert)
    session.commit()
    yield alert
    session.delete(session.get(PropertyAlert, alert.id))
    session.commit()
    session.close()


def test_listado_y_detalle_muestran_horas_habiles(live_alert):
    # La alerta está En proceso: sin badge en la fila (solo Pendientes sin gestión, 2026-12-21); el detalle sí
    status, html = _get(f"/alerts?q={TAG}")
    assert status == 200
    assert f"{TAG} Comprador" in html
    assert "Sin gestionar · " not in html and "Venció el " not in html

    status, html = _get(f"/alerts/{live_alert.id}")
    assert status == 200
    assert "Sin gestionar · " in html
    assert "Venció el " in html


def test_listado_y_detalle_volver_a_llamar(live_callback_alert):
    # La alerta está En proceso: sin badge en la fila (solo Pendientes sin gestión, 2026-12-21); el detalle sí
    status, html = _get(f"/alerts?q={TAG}")
    assert status == 200
    assert f"{TAG} Comprador" in html
    assert "Volver a llamar · intento" not in html
    assert "Sin avance" not in html

    status, html = _get(f"/alerts/{live_callback_alert.id}")
    assert status == 200
    assert "Volver a llamar · intento 3 de 3" in html
    assert "Venció el " in html and "Sin respuesta desde el " in html
    assert "cierra la alerta como «Sin interés»" in html
