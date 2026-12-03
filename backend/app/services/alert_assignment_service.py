"""Asignación de alertas de comprador a un agente (PLAN_ASIGNACION_ALERTAS.md).

Reglas (decisiones §4):

- Por defecto la alerta va al captador de la propiedad. Solo el admin puede
  elegir otro agente al crearla (§4-2) y reasignarla después (§4-3), y solo
  mientras está abierta (pendiente o en proceso).
- Se puede elegir cualquier agente activo de cualquier empresa activa (§4-1).
  Asignar ya **no** amplía las empresas de su ficha (la ampliación de §4-1 B
  se retiró en PLAN_LISTAS_AGENTES_POR_EMPRESA.md: la ficha sigue a su
  usuario y las listas de agentes salen de esa configuración). El agente ve
  y trabaja la alerta porque `get_allowed_companies` suma las empresas de
  las alertas que lleva y, en la vista unificada
  (PLAN_VISTA_UNIFICADA_AGENTES.md), le sale en su listado sin cambiar de
  empresa. La alerta solo cuenta en su rendimiento.
- Propiedad sin captador: se puede crear la alerta si el admin elige agente (§4-7).
- Alerta sin referencia (búsqueda general, PLAN_ALERTA_SIN_REFERENCIA.md): no
  hay captador; el admin elige el agente (obligatorio) y el agente que la crea
  queda asignado a sí mismo (`resolve_search_assignee`).
- Motivo: texto libre corto y opcional (§4-8).
- Reasignar deja la alerta pendiente y sin leer, y conserva los seguimientos
  (§4-9). Se anota en el historial y como nota automática (`REASIGNADA`) en
  los seguimientos.
- Aviso in-app `alert_assigned` solo al nuevo agente (§4-5): en el alta si no
  es el captador y siempre en la reasignación. Nunca email ni WhatsApp. El
  aviso no incluye el motivo ni dice que es una reasignación: para el agente
  la alerta es nueva (PLAN_ALERTA_COMO_NUEVA.md); el rastro solo lo ve el admin.

`resolve_assignee` y `validate_reassignment` son puras (sin base de datos)
para poder probarlas como `visit_agents.resolve_visit_agents`.

Ceder (PLAN_CEDER_COMPRADORES.md §5 y §7): el agente de una alerta abierta
puede pasársela a otro agente de la empresa de la alerta mientras su reloj
de atención no haya vencido (`can_cede`). Motivo obligatorio. Mismos efectos
que reasignar (Pendiente, sin leer, reloj de cero), con `kind = "ceded"` en
el historial, marca `ceded_at` / `ceded_by_agent_id` en la alerta, aviso
"Te han cedido un comprador" al nuevo agente y `alert_ceded` a los admins
de la empresa. El receptor ve quién se la cedió, no el motivo.
"""
import logging
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime
from typing import Callable
from typing import Optional

from sqlalchemy import func
from sqlalchemy import or_
from sqlalchemy.orm import Session
from sqlalchemy.orm import contains_eager
from sqlalchemy.orm import joinedload

from sqlalchemy.orm import selectinload

from app.core.business_calendar import business_hours_between
from app.core.config import settings
from app.core.constants import AlertStatus
from app.core.constants import FollowUpActionType
from app.models.agent import Agent
from app.models.alert_assignment_log import AlertAssignmentLog
from app.models.alert_follow_up import AlertFollowUp
from app.models.company import Company
from app.models.property_alert import PropertyAlert
from app.services import alert_view
from app.services import buyer_attention_service
from app.services.company_scope import in_company
from app.services.company_scope import scope_active_agents
from app.services.notification_service import NotificationKind
from app.services.notification_service import notify
from app.services.notification_service import notify_alert_ceded
from app.services.notification_service import users_for_agent
from app.services.visit_agents import companion_agent_groups
from app.services.visit_agents import get_agent_in_any_company
from app.web.dependencies.auth import is_admin

logger = logging.getLogger(__name__)

# Estados en los que una alerta se puede reasignar: abiertas y en reserva
# (PLAN_RESERVA_COMPRADORES.md D7: la reserva se conserva para el nuevo agente)
REASSIGNABLE_STATUSES = (AlertStatus.PENDING, AlertStatus.IN_PROGRESS, AlertStatus.RESERVED)

# Motivo: un input corto; lo que pase de aquí se recorta
REASON_MAX_LENGTH = 200

# Tipo de cada fila del historial (`alert_assignment_logs.kind`)
KIND_CREATED = "created"
KIND_REASSIGNED = "reassigned"
KIND_CEDED = "ceded"
# Vuelta de la reserva (la escribe alert_reserve_service.wake)
KIND_WOKEN = "woken"
KIND_LABELS = {
    KIND_CEDED: "Cedida",
    KIND_REASSIGNED: "Reasignada",
    KIND_CREATED: "Alta",
    KIND_WOKEN: "Vuelve de reserva",
}

# Texto del botón desactivado y del error al ceder fuera de plazo (§7-1)
CESSION_EXPIRED_MESSAGE = "El plazo para ceder ha vencido: pide a un administrador que la reasigne"

# Aviso de comisión del modal de ceder (§5.2)
CESSION_COMMISSION_WARNING = "Los compradores cedidos no te generan comisión en caso de venta"


class AlertAssignmentError(ValueError):
    """Error de validación con mensaje listo para el flash."""


@dataclass
class AssignmentResult:
    agent: object
    previous_agent: Optional[object] = None
    notifications: list = field(default_factory=list)
    # Fila del historial escrita por esta asignación
    log: Optional[AlertAssignmentLog] = None


def _to_int(value):
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def clean_reason(reason) -> Optional[str]:
    text = " ".join(str(reason or "").split())
    return text[:REASON_MAX_LENGTH] or None


# ---------------------------------------------------------------------------
# Lista de agentes y validación
# ---------------------------------------------------------------------------

def assignable_agents(db: Session, company_id: int) -> list[dict]:
    """Agentes elegibles (todas las empresas activas, §4-1) agrupados por empresa.

    Mismo formato y orden que el acompañante de visitas:
    [{"label": "MOYZA", "agents": [...]}, {"label": "MOYZA, MOES PREMIUM", ...}, ...].
    """
    return companion_agent_groups(db, company_id)


def resolve_assignee(
    *,
    is_admin_user: bool,
    requested_agent_id,
    owner_agent_id: Optional[int],
    lookup_any_agent: Callable,
):
    """Agente al que va una alerta nueva. Devuelve el Agent.

    - `requested_agent_id`: lo que llega del formulario (vacío = captador).
    - `owner_agent_id`: captador de la propiedad (puede faltar, §4-7).
    - `lookup_any_agent(id)`: el agente si pertenece a alguna empresa activa.

    Un usuario no admin no elige: si manda un agente distinto del captador,
    se rechaza.
    """
    requested = _to_int(requested_agent_id)

    if not is_admin_user:
        if requested is not None and requested != owner_agent_id:
            raise AlertAssignmentError("Solo un administrador puede elegir el agente de la alerta")
        agent_id = owner_agent_id
        if agent_id is None:
            raise AlertAssignmentError("La propiedad no tiene agente asignado")
    else:
        agent_id = requested if requested is not None else owner_agent_id
        if agent_id is None:
            raise AlertAssignmentError(
                "La propiedad no tiene agente asignado: elige el agente de la alerta"
            )

    agent = lookup_any_agent(agent_id)
    if agent is None:
        raise AlertAssignmentError("El agente elegido no existe, está dado de baja o no pertenece a ninguna empresa activa")
    return agent


def resolve_search_assignee(
    *,
    is_admin_user: bool,
    requested_agent_id,
    own_agent,
    lookup_any_agent: Callable,
):
    """Agente de una alerta sin referencia (búsqueda general). Devuelve el Agent.

    Sin propiedad no hay captador del que deducirlo: el admin debe elegirlo
    (cualquier agente activo, §4-1) y el agente queda asignado a sí mismo.
    Un agente que manda otro `agent_id` recibe un error, como en el alta con
    referencia.
    """
    requested = _to_int(requested_agent_id)

    if not is_admin_user:
        if own_agent is None:
            raise AlertAssignmentError("Tu usuario no tiene ficha de agente asociada")
        if requested is not None and requested != own_agent.id:
            raise AlertAssignmentError("Solo un administrador puede elegir el agente de la alerta")
        return own_agent

    if requested is None:
        raise AlertAssignmentError(
            "Sin propiedad, elige el agente que atenderá al comprador"
        )
    agent = lookup_any_agent(requested)
    if agent is None:
        raise AlertAssignmentError("El agente elegido no existe, está dado de baja o no pertenece a ninguna empresa activa")
    return agent


def validate_reassignment(alert, agent, *, is_admin_user: bool) -> None:
    """Comprueba que la reasignación es posible; lanza AlertAssignmentError si no."""
    if not is_admin_user:
        raise AlertAssignmentError("Solo un administrador puede reasignar alertas")
    if alert.status not in REASSIGNABLE_STATUSES:
        raise AlertAssignmentError("Solo se pueden reasignar alertas abiertas (pendientes, en proceso o en reserva)")
    if agent is None:
        raise AlertAssignmentError("El agente elegido no existe, está dado de baja o no pertenece a ninguna empresa activa")
    if agent.id == alert.agent_id:
        raise AlertAssignmentError(f"La alerta ya está asignada a {agent.name}")


def lookup_any_agent(db: Session):
    """`lookup_any_agent` para `resolve_assignee` con la sesión dada."""
    return lambda agent_id: get_agent_in_any_company(db, agent_id)


# ---------------------------------------------------------------------------
# Ceder (PLAN_CEDER_COMPRADORES.md §5 y §7)
# ---------------------------------------------------------------------------

# `since` por defecto: el corte de settings (None explícito = sin corte)
_FROM_SETTINGS = object()


def cession_window_open(alert, now: Optional[datetime] = None, since=_FROM_SETTINGS) -> bool:
    """El plazo para ceder sigue abierto (§7-1).

    Es el reloj del aviso de atención (`buyer_attention_service.alert_clock`,
    R1 «sin gestión» o R3 «volver a llamar»): abierto mientras no haya
    vencido. Una alerta sin reloj por el corte `BUYER_ATTENTION_SINCE` usa
    `BUYER_REMINDER_HOURS` horas hábiles desde la asignación. Cerrada: no.

    Con `include_stalled=True`: aunque el agente ya no vea «Sin actividad»
    (PLAN_SIN_ACTIVIDAD_AGENTES.md D1), el plazo para ceder una alerta
    gestionada sigue contando desde su última gestión, como antes.
    """
    now = now or datetime.utcnow()
    # Solo abiertas: una reserva no se cede (PLAN_RESERVA_COMPRADORES.md D7)
    if alert.status not in alert_view.OPEN_ALERT_STATUSES:
        return False
    clock_kwargs = {} if since is _FROM_SETTINGS else {"since": since}
    clock = buyer_attention_service.alert_clock(alert, now=now, include_stalled=True, **clock_kwargs)
    if clock is not None:
        return not clock.overdue
    start = alert_view.assignment_start(alert)
    if start is None:
        return False
    return business_hours_between(start, now) < settings.BUYER_REMINDER_HOURS


def can_cede(alert, agent_id, now: Optional[datetime] = None, since=_FROM_SETTINGS) -> bool:
    """El agente `agent_id` puede ceder `alert` ahora: abierta, suya y en plazo. Pura."""
    if alert is None or agent_id is None or alert.agent_id != agent_id:
        return False
    return cession_window_open(alert, now=now, since=since)


def validate_cession(alert, to_agent, *, by_agent, reason, now: Optional[datetime] = None,
                     since=_FROM_SETTINGS) -> None:
    """Comprueba que `by_agent` puede ceder `alert` a `to_agent`; lanza AlertAssignmentError si no.

    `to_agent` debe pertenecer a la empresa de la alerta (§7-2) y el motivo
    es obligatorio (§7-3).
    """
    if by_agent is None:
        raise AlertAssignmentError("Tu usuario no tiene ficha de agente asociada")
    if alert.agent_id != by_agent.id:
        raise AlertAssignmentError("Solo puedes ceder tus propios compradores")
    if alert.status not in alert_view.OPEN_ALERT_STATUSES:
        raise AlertAssignmentError("Solo se pueden ceder alertas abiertas (pendientes o en proceso)")
    if not cession_window_open(alert, now=now, since=since):
        raise AlertAssignmentError(CESSION_EXPIRED_MESSAGE)
    if to_agent is None:
        raise AlertAssignmentError("Elige el agente al que cedes el comprador")
    if to_agent.id == by_agent.id:
        raise AlertAssignmentError("No puedes cederte el comprador a ti mismo")
    if not in_company(to_agent, alert.company_id):
        company_name = alert.company.name if alert.company is not None else "la empresa de la alerta"
        raise AlertAssignmentError(f"Solo puedes ceder el comprador a agentes de {company_name}")
    if clean_reason(reason) is None:
        raise AlertAssignmentError("Indica el motivo de la cesión")


def cession_agents(db: Session, company_id: int, exclude_agent_id: Optional[int] = None) -> list:
    """Agentes activos de la empresa a los que se puede ceder (sin el propio cedente), por nombre.

    Sin los dados de baja (PLAN_BAJA_USUARIOS.md §4.3).
    """
    query = (
        scope_active_agents(db.query(Agent), company_id)
        .options(selectinload(Agent.companies))
        .order_by(Agent.name)
    )
    if exclude_agent_id is not None:
        query = query.filter(Agent.id != exclude_agent_id)
    return query.all()


def assignable_agents_for_cession(db: Session, company_id: int,
                                  exclude_agent_id: Optional[int] = None) -> list[dict]:
    """`cession_agents` en el formato de grupos de `assign_fields` (un solo grupo: la empresa).

    El grupo lleva `company_id`: el listado de la vista unificada junta los
    grupos de varias empresas y el JS solo deja elegir los de la alerta.
    """
    agents = cession_agents(db, company_id, exclude_agent_id)
    if not agents:
        return []
    company = db.get(Company, company_id)
    return [{"label": company.name if company is not None else "", "agents": agents, "company_id": company_id}]



# ---------------------------------------------------------------------------
# Asignación
# ---------------------------------------------------------------------------

def reassignment_note(previous_agent, agent, by_user, reason: Optional[str]) -> str:
    previous_name = previous_agent.name if previous_agent is not None else "sin agente"
    by_name = getattr(by_user, "full_name", None) or getattr(by_user, "email", None) or "administrador"
    note = f"Reasignada de {previous_name} a {agent.name} por {by_name}"
    return f"{note}: {reason}" if reason else note


def cession_note(previous_agent, agent, reason: Optional[str]) -> str:
    """Nota de seguimiento de una cesión: 'Cedida de A a B por A: motivo'."""
    previous_name = previous_agent.name if previous_agent is not None else "sin agente"
    note = f"Cedida de {previous_name} a {agent.name} por {previous_name}"
    return f"{note}: {reason}" if reason else note


def is_self_assignment(agent, by_user) -> bool:
    """True si `by_user` no es admin y es el usuario de `agent` (por email).

    Es el caso de la alerta que crea el propio agente
    (PLAN_ALERTA_AGENTE_SIN_COLA.md): queda fuera de su cola secuencial.
    """
    agent_email = (getattr(agent, "email", None) or "").strip().lower()
    user_email = (getattr(by_user, "email", None) or "").strip().lower()
    return bool(agent_email) and agent_email == user_email and not is_admin(by_user)


def assign(
    db: Session,
    alert,
    agent,
    by_user,
    reason=None,
    *,
    is_new: bool,
    now: Optional[datetime] = None,
    kind: Optional[str] = None,
) -> AssignmentResult:
    """Asigna `alert` a `agent` (sin confirmar: solo `flush`).

    `is_new`: alta de la alerta (ya añadida a la sesión). Si no, es una
    reasignación ya validada con `validate_reassignment` o, con
    `kind=KIND_CEDED`, una cesión validada con `validate_cession` (usa `cede`).
    """
    now = now or datetime.utcnow()
    kind = KIND_CREATED if is_new else (kind or KIND_REASSIGNED)
    reason = clean_reason(reason)
    prop = alert.property
    # Empresa de la alerta; una búsqueda general (PLAN_ALERTA_SIN_REFERENCIA.md)
    # no tiene propiedad ni, por tanto, captador
    company_id = alert.company_id if alert.company_id is not None else (
        prop.company_id if prop is not None else None
    )
    owner_agent_id = prop.agent_id if prop is not None else None

    result = AssignmentResult(agent=agent)

    previous_agent = None if is_new else alert.agent
    result.previous_agent = previous_agent

    alert.agent = agent
    alert.assigned_at = now
    alert.assigned_by = getattr(by_user, "id", None)
    alert.assignment_reason = reason
    # Fuera de la cola si la crea el propio agente (PLAN_ALERTA_AGENTE_SIN_COLA.md
    # D1); al reasignarla o cederla entra en la cola del nuevo agente (D4).
    alert.self_created = is_new and is_self_assignment(agent, by_user)

    if not is_new:
        alert.previous_agent = previous_agent
        # Para el nuevo agente es una alerta nueva (§4-9). Una reserva sigue
        # en reserva (PLAN_RESERVA_COMPRADORES.md D7): no le llena la cola
        # y sigue cruzando con propiedades nuevas
        alert.read_at = None
        if alert.status != AlertStatus.RESERVED:
            alert.status = AlertStatus.PENDING
        # Distintivo «Cedido»: solo si el agente actual la recibió por cesión
        if kind == KIND_CEDED:
            alert.ceded_at = now
            alert.ceded_by_agent_id = previous_agent.id if previous_agent is not None else None
        else:
            alert.ceded_at = None
            alert.ceded_by_agent_id = None

    db.flush()  # alert.id para el historial y la notificación

    result.log = AlertAssignmentLog(
        alert_id=alert.id,
        from_agent_id=previous_agent.id if previous_agent is not None else None,
        to_agent_id=agent.id,
        assigned_by=getattr(by_user, "id", None),
        reason=reason,
        kind=kind,
        created_at=now,
    )
    db.add(result.log)

    if not is_new:
        note = (
            cession_note(previous_agent, agent, reason) if kind == KIND_CEDED
            else reassignment_note(previous_agent, agent, by_user, reason)
        )
        db.add(AlertFollowUp(
            alert_id=alert.id,
            action_type=FollowUpActionType.REASIGNADA,
            notes=note,
            created_at=now,
            created_by=by_user.id,
        ))

    if not is_new or agent.id != owner_agent_id:
        title = (
            f"Te han cedido un comprador: {alert.lead_name or 'Comprador'}" if kind == KIND_CEDED
            else f"Te han asignado un comprador: {alert.lead_name or 'Comprador'}"
        )
        result.notifications = _notify_assigned(db, alert, agent, by_user, company_id, now, title=title)

    db.flush()
    return result


def cede(db: Session, alert, to_agent, by_user, reason, *, now: Optional[datetime] = None) -> AssignmentResult:
    """Cede `alert` a `to_agent` (ya validado con `validate_cession`; solo `flush`).

    Igual que una reasignación (`assign` con `kind="ceded"`) más el aviso
    `alert_ceded` a los admins de la empresa. Un fallo del aviso no deshace
    la cesión.
    """
    now = now or datetime.utcnow()
    result = assign(db, alert, to_agent, by_user, reason, is_new=False, now=now, kind=KIND_CEDED)
    try:
        with db.begin_nested():
            result.notifications += notify_alert_ceded(
                db, alert, result.previous_agent, to_agent,
                reason=clean_reason(reason), actor=by_user, log=result.log, now=now,
            )
    except Exception:
        logger.exception("No se pudo avisar a los admins de la cesión de la alerta %s", alert.id)
    return result


def alert_subject(alert) -> str:
    """Texto corto de qué trata la alerta: el título de la propiedad o la búsqueda."""
    prop = alert.property
    if prop is not None:
        return prop.title or "Propiedad"
    if alert.business_type:
        return f"Búsqueda general · {alert.business_type}"
    return "Búsqueda general"


def _notify_assigned(db: Session, alert, agent, by_user, company_id, now, title=None) -> list:
    """`alert_assigned` al nuevo agente; un fallo no deshace la asignación.

    Cuerpo: solo el título de la propiedad o, en una búsqueda sin propiedad,
    "Búsqueda general · {operación}". El motivo de la asignación no se envía
    al agente (PLAN_ALERTA_COMO_NUEVA.md): se guarda en la alerta y en el
    historial, que solo ve el admin.
    """
    body = alert_subject(alert)
    try:
        with db.begin_nested():
            return notify(
                db,
                users=users_for_agent(db, agent),
                company_id=company_id,
                kind=NotificationKind.ALERT_ASSIGNED,
                title=title or f"Te han asignado un comprador: {alert.lead_name or 'Comprador'}",
                body=body,
                url=f"/alerts/{alert.id}",
                actor=by_user,
                entity=("alert", alert.id),
                now=now,
            )
    except Exception:
        logger.exception("No se pudo notificar la asignación de la alerta %s", alert.id)
        return []


# ---------------------------------------------------------------------------
# Historial para el admin (PLAN_CEDER_COMPRADORES.md §5.2, página
# /alerts/assignments y bloque "Cesiones recientes" del Inicio)
# ---------------------------------------------------------------------------

def history_query(db: Session, company_id: int, *, start: Optional[datetime] = None,
                  end: Optional[datetime] = None, agent_id: Optional[int] = None,
                  kind: Optional[str] = None):
    """Filas del historial de las alertas de la empresa, de la más reciente a la más antigua.

    `start` (incluido) y `end` (excluido) en UTC naive; `agent_id` filtra por
    agente de origen o de destino; `kind` por tipo (`KIND_LABELS`).
    """
    query = (
        db.query(AlertAssignmentLog)
        .join(PropertyAlert, PropertyAlert.id == AlertAssignmentLog.alert_id)
        .filter(PropertyAlert.company_id == company_id)
    )
    if start is not None:
        query = query.filter(AlertAssignmentLog.created_at >= start)
    if end is not None:
        query = query.filter(AlertAssignmentLog.created_at < end)
    if agent_id is not None:
        query = query.filter(or_(
            AlertAssignmentLog.from_agent_id == agent_id,
            AlertAssignmentLog.to_agent_id == agent_id,
        ))
    if kind:
        query = query.filter(AlertAssignmentLog.kind == kind)
    return query


def with_history_details(query):
    """Carga alerta, agentes y usuario de cada fila (sin consultas por fila al pintar)."""
    return (
        query
        .options(
            contains_eager(AlertAssignmentLog.alert),
            joinedload(AlertAssignmentLog.from_agent),
            joinedload(AlertAssignmentLog.to_agent),
            joinedload(AlertAssignmentLog.assigned_by_user),
        )
        .order_by(AlertAssignmentLog.created_at.desc(), AlertAssignmentLog.id.desc())
    )


def cession_summary(db: Session, company_id: int, *, start: Optional[datetime] = None,
                    end: Optional[datetime] = None) -> list[dict]:
    """Cesiones por agente en el período: [{agent_id, name, ceded, received}].

    De más a menos cesiones hechas y, a igualdad, recibidas. Solo agentes con
    alguna cesión; los agentes borrados no cuentan.
    """
    base = history_query(db, company_id, start=start, end=end, kind=KIND_CEDED)
    ceded = dict(
        base.with_entities(AlertAssignmentLog.from_agent_id, func.count(AlertAssignmentLog.id))
        .filter(AlertAssignmentLog.from_agent_id.isnot(None))
        .group_by(AlertAssignmentLog.from_agent_id)
        .all()
    )
    received = dict(
        base.with_entities(AlertAssignmentLog.to_agent_id, func.count(AlertAssignmentLog.id))
        .filter(AlertAssignmentLog.to_agent_id.isnot(None))
        .group_by(AlertAssignmentLog.to_agent_id)
        .all()
    )
    ids = set(ceded) | set(received)
    if not ids:
        return []
    names = dict(db.query(Agent.id, Agent.name).filter(Agent.id.in_(ids)).all())
    rows = [
        {"agent_id": i, "name": names.get(i, "Agente eliminado"),
         "ceded": ceded.get(i, 0), "received": received.get(i, 0)}
        for i in ids
    ]
    rows.sort(key=lambda r: (-r["ceded"], -r["received"], r["name"]))
    return rows


def recent_cessions(db: Session, company_id: int, *, since: datetime, limit: int) -> list:
    """Últimas cesiones de la empresa desde `since` (filas del historial con su alerta)."""
    query = history_query(db, company_id, start=since, kind=KIND_CEDED)
    return with_history_details(query).limit(limit).all()
