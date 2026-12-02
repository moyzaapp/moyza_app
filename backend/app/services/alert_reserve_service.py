"""Reserva de compradores (PLAN_RESERVA_COMPRADORES.md).

Un comprador solvente al que hoy no se le puede ofrecer nada se aparta sin
cerrarlo: la alerta pasa a `AlertStatus.RESERVED` (D2), sale de la cola, de
«Sin gestionar», de R1/R3, del badge y de los recordatorios, y sigue entrando
al cruce con propiedades nuevas (`property_match_service.CANDIDATE_STATUSES`).

Este módulo es el ÚNICO sitio que cambia el estado a y desde `RESERVED`:

- `reserve` (D1): seguimiento «En reserva» con la nota (motivo), `reserved_at`.
- `keep_reserved` (D5): «Seguir en reserva», reinicia el plazo de revisión.
- `wake` (D3 y D4): la alerta vuelve como nueva del mismo agente
  (`assigned_at = now`, igual que una reasignación: el reloj «Sin gestionar»
  empieza de cero) y FUERA de la cola (`self_created = True`, el mecanismo de
  PLAN_ALERTA_AGENTE_SIN_COLA.md) para poder gestionarla de inmediato.
  Automático desde el cruce (`status = PENDING`, sin leer) o manual con
  «Retomar» (`status = IN_PROGRESS`). Deja `AlertAssignmentLog(kind=woken)` y
  un seguimiento del sistema `RETOMADA` que el agente ve en su historial.
- `review_due` / `run_reserve_reviews` (D5): una reserva sin ningún cruce
  durante `BUYER_RESERVE_REVIEW_DAYS` recibe el aviso «¿Sigue buscando?»
  (`NotificationKind.BUYER_RESERVE_REVIEW`), repetido cada tanto si nadie hace
  nada. `reserved_review_count` para «Requiere atención» del admin.
- `matching_count_for_alert` (D6): cuántas propiedades compatibles hay HOY
  (sugerencias de la Propuesta, dos empresas), para avisar antes de reservar.
"""
import logging
from datetime import datetime
from datetime import timedelta
from typing import Optional

from sqlalchemy import exists
from sqlalchemy.orm import Session
from sqlalchemy.orm import joinedload

from app.core.config import settings
from app.core.constants import AlertStatus
from app.core.constants import FollowUpActionType
from app.models.alert_assignment_log import AlertAssignmentLog
from app.models.alert_follow_up import AlertFollowUp
from app.models.property_alert import PropertyAlert
from app.models.property_buyer_match import PropertyBuyerMatch
from app.services import buyer_matching
from app.services.company_scope import scope_alerts
from app.services.notification_service import NotificationKind
from app.services.notification_service import notify
from app.services.notification_service import users_for_agent

logger = logging.getLogger(__name__)

# Tipo del historial de asignaciones al despertar (alert_assignment_service.KIND_LABELS)
KIND_WOKEN = "woken"

# Estados desde los que se puede reservar (abiertas)
RESERVABLE_STATUSES = (AlertStatus.PENDING, AlertStatus.IN_PROGRESS)

NOT_RESERVABLE_OPERATION = "Solo se reservan compradores de Venta con perfil de búsqueda"
RESERVED_MESSAGE = "El comprador está en reserva: retómalo para gestionarlo"


class AlertReserveError(ValueError):
    """Motivo por el que no se puede reservar, retomar o seguir en reserva."""


# ---------------------------------------------------------------------------
# Comprobaciones
# ---------------------------------------------------------------------------

def is_reserved(alert) -> bool:
    return alert is not None and alert.status == AlertStatus.RESERVED


def _is_owner_or_admin(alert, agent, is_admin: bool) -> bool:
    return bool(is_admin or (agent is not None and alert.agent_id == agent.id))


def can_reserve(alert, agent, is_admin: bool) -> Optional[str]:
    """Motivo por el que NO se puede poner en reserva, o None si se puede (D1).

    Abierta (o ya en reserva: «Seguir en reserva»), con comprador, operación
    con perfil (Venta) y perfil completo; el agente de la alerta o el admin.
    """
    if alert is None:
        return "Alerta no encontrada"
    if not _is_owner_or_admin(alert, agent, is_admin):
        return "No tienes permisos para esta alerta"
    if alert.status not in RESERVABLE_STATUSES + (AlertStatus.RESERVED,):
        return "Solo se reservan alertas abiertas"
    if alert.buyer_id is None or alert.buyer is None:
        return NOT_RESERVABLE_OPERATION
    if not buyer_matching.profile_applies(alert.business_type):
        return NOT_RESERVABLE_OPERATION
    criteria = alert.buyer.search_criteria
    if not buyer_matching.profile_is_complete(criteria):
        return "Completa el perfil del comprador antes de reservarlo"
    return None


def can_resume(alert, agent, is_admin: bool) -> Optional[str]:
    """Motivo por el que NO se puede retomar, o None (D4)."""
    if alert is None:
        return "Alerta no encontrada"
    if not _is_owner_or_admin(alert, agent, is_admin):
        return "No tienes permisos para esta alerta"
    if not is_reserved(alert):
        return "El comprador no está en reserva"
    return None


# ---------------------------------------------------------------------------
# Transiciones
# ---------------------------------------------------------------------------

def _clean(note) -> str:
    return (note or "").strip()


def reserve(db: Session, alert, user, note, now: Optional[datetime] = None) -> AlertFollowUp:
    """Abierta -> `RESERVED` con el seguimiento «En reserva» (D1). Confirma.

    Las comprobaciones de permiso y perfil las hace la ruta con `can_reserve`;
    aquí solo se exige la nota (el motivo) y que la alerta sea reservable.
    """
    now = now or datetime.utcnow()
    text = _clean(note)
    if not text:
        raise AlertReserveError("Escribe el motivo de la reserva")
    if alert.status not in RESERVABLE_STATUSES:
        raise AlertReserveError("Solo se reservan alertas abiertas")
    follow_up = AlertFollowUp(
        alert_id=alert.id,
        action_type=FollowUpActionType.EN_RESERVA,
        notes=text,
        created_at=now,
        created_by=getattr(user, "id", None),
    )
    db.add(follow_up)
    alert.status = AlertStatus.RESERVED
    alert.reserved_at = now
    alert.reserve_reminded_at = None
    db.commit()
    logger.info("Alerta %s en reserva por el usuario %s", alert.id, getattr(user, "id", None))
    return follow_up


def keep_reserved(db: Session, alert, user, note=None, now: Optional[datetime] = None) -> AlertFollowUp:
    """«Seguir en reserva» (D5): reinicia el plazo de revisión con un seguimiento «En reserva»."""
    now = now or datetime.utcnow()
    if not is_reserved(alert):
        raise AlertReserveError("El comprador no está en reserva")
    text = _clean(note)
    follow_up = AlertFollowUp(
        alert_id=alert.id,
        action_type=FollowUpActionType.EN_RESERVA,
        notes="Sigue buscando: continúa en reserva" + (f". {text}" if text else ""),
        created_at=now,
        created_by=getattr(user, "id", None),
    )
    db.add(follow_up)
    alert.reserved_at = now
    alert.reserve_reminded_at = None
    db.commit()
    return follow_up


def _property_label(prop) -> str:
    title = (getattr(prop, "title", None) or "la propiedad").strip()
    ref = (getattr(prop, "referencia", None) or "").strip()
    return f"«{title}» ({ref})" if ref else f"«{title}»"


def wake(db: Session, alert, *, by_user=None, now: Optional[datetime] = None, prop=None,
         status: str = AlertStatus.PENDING, commit: bool = True) -> AlertFollowUp:
    """`RESERVED` -> alerta nueva del mismo agente, fuera de la cola (D3 y D4). Sin confirmar si `commit=False`.

    - `assigned_at = now`: el reloj «Sin gestionar» empieza de cero (como una
      reasignación) y la fecha de la lista es la vuelta.
    - `self_created = True`: fuera de la cola secuencial, para que el agente
      pueda hacerle seguimiento de inmediato (decisión del usuario, 2026-12-02).
    - `status`: `PENDING` y sin leer desde el cruce (el agente la ve como
      nueva); `IN_PROGRESS` y leída al retomar a mano.
    - `prop`: la propiedad nueva que la despierta (nota y motivo del historial).
    """
    now = now or datetime.utcnow()
    if not is_reserved(alert):
        raise AlertReserveError("El comprador no está en reserva")
    if prop is not None:
        reason = f"Vuelve de reserva: encaja con {_property_label(prop)}"
    else:
        who = (getattr(by_user, "full_name", None) or "").strip()
        reason = f"Retomada por {who}" if who else "Retomada"

    alert.status = status
    alert.read_at = now if status == AlertStatus.IN_PROGRESS else None
    alert.assigned_at = now
    alert.self_created = True
    alert.reserved_at = None
    alert.reserve_reminded_at = None

    db.add(AlertAssignmentLog(
        alert_id=alert.id,
        from_agent_id=alert.agent_id,
        to_agent_id=alert.agent_id,
        assigned_by=getattr(by_user, "id", None),
        reason=reason[:200],
        kind=KIND_WOKEN,
        created_at=now,
    ))
    follow_up = AlertFollowUp(
        alert_id=alert.id,
        action_type=FollowUpActionType.RETOMADA,
        notes=reason,
        created_at=now,
        created_by=getattr(by_user, "id", None),
        property_id=getattr(prop, "id", None),
    )
    db.add(follow_up)
    if commit:
        db.commit()
    logger.info("Alerta %s vuelve de reserva (%s)", alert.id, reason)
    return follow_up


# ---------------------------------------------------------------------------
# Revisión periódica (D5)
# ---------------------------------------------------------------------------

def review_days() -> int:
    return settings.BUYER_RESERVE_REVIEW_DAYS


def review_since(alert) -> Optional[datetime]:
    """Desde cuándo cuenta el plazo de revisión: el último aviso o la reserva."""
    if not is_reserved(alert):
        return None
    candidates = [d for d in (alert.reserved_at, alert.reserve_reminded_at) if d is not None]
    return max(candidates) if candidates else None


def has_match_since_reserved(db: Session, alert) -> bool:
    """¿Hubo algún cruce con una propiedad nueva desde que está en reserva?"""
    if alert.reserved_at is None:
        return False
    return db.query(
        exists().where(PropertyBuyerMatch.alert_id == alert.id,
                       PropertyBuyerMatch.created_at >= alert.reserved_at)
    ).scalar()


def review_due(db: Session, alert, now: Optional[datetime] = None, days: Optional[int] = None) -> bool:
    """¿Toca preguntar «¿Sigue buscando?»? Reservada, sin cruces desde la reserva y
    más de `days` desde la reserva o el último aviso."""
    now = now or datetime.utcnow()
    days = review_days() if days is None else days
    start = review_since(alert)
    if start is None or now - start < timedelta(days=days):
        return False
    return not has_match_since_reserved(db, alert)


def needs_review(db: Session, alert, now: Optional[datetime] = None) -> bool:
    """«Por revisar»: toca preguntar (`review_due`) o ya se preguntó y el agente aún no ha
    respondido (`reserve_reminded_at`; lo vacían «Seguir en reserva», retomar y despertar).
    Lo usan el badge del listado, los botones del detalle y «Requiere atención» del admin."""
    return is_reserved(alert) and (alert.reserve_reminded_at is not None or review_due(db, alert, now))


def reserved_alerts(db: Session, company_ids=None):
    query = (
        db.query(PropertyAlert)
        .options(joinedload(PropertyAlert.agent), joinedload(PropertyAlert.buyer))
        .filter(PropertyAlert.status == AlertStatus.RESERVED)
    )
    if company_ids is not None:
        query = scope_alerts(query, company_ids)
    return query.order_by(PropertyAlert.reserved_at, PropertyAlert.id).all()


def reserved_review_count(db: Session, company_ids, now: Optional[datetime] = None) -> int:
    """Reservas de la empresa con la revisión vencida (bloque «Requiere atención» del admin)."""
    now = now or datetime.utcnow()
    return sum(1 for alert in reserved_alerts(db, company_ids) if needs_review(db, alert, now))


def run_reserve_reviews(db: Session, now: Optional[datetime] = None) -> dict:
    """Job diario: un aviso «¿Sigue buscando?» por reserva vencida; marca `reserve_reminded_at`.

    Devuelve {"checked", "notified", "alerts"}. Nunca lanza por una alerta
    concreta: la salta y lo deja en el log.
    """
    now = now or datetime.utcnow()
    days = review_days()
    checked = notified = 0
    alert_ids = []
    for alert in reserved_alerts(db):
        checked += 1
        try:
            if not review_due(db, alert, now, days):
                continue
            elapsed = (now - alert.reserved_at).days if alert.reserved_at else days
            name = (alert.lead_name or (alert.buyer.name if alert.buyer else None) or "Comprador").strip()
            notify(
                db,
                users=users_for_agent(db, alert.agent),
                company_id=alert.company_id,
                kind=NotificationKind.BUYER_RESERVE_REVIEW,
                title=f"¿Sigue buscando? {name} lleva {elapsed} días en reserva",
                body="Sin propiedades nuevas compatibles desde que está en reserva. "
                     "Confirma si sigue buscando o cierra la alerta.",
                url=f"/alerts/{alert.id}",
                entity=("alert", alert.id),
                now=now,
            )
            alert.reserve_reminded_at = now
            notified += 1
            alert_ids.append(alert.id)
        except Exception:
            db.rollback()
            logger.exception("No se pudo revisar la reserva de la alerta %s", alert.id)
    db.commit()
    logger.info("Revisión de reservas: %s revisadas, %s avisos", checked, notified)
    return {"checked": checked, "notified": notified, "alerts": alert_ids}


# ---------------------------------------------------------------------------
# Stock compatible hoy (D6)
# ---------------------------------------------------------------------------

def matching_count_for_alert(db: Session, alert) -> int:
    """Propiedades compatibles HOY con el perfil del comprador (dos empresas), 0 si no hay perfil."""
    criteria = alert.buyer.search_criteria if alert is not None and alert.buyer is not None else None
    if criteria is None or not buyer_matching.profile_applies(alert.business_type):
        return 0
    try:
        return sum(row["count"] for row in buyer_matching.matching_summary_by_company(db, criteria))
    except Exception:
        logger.exception("No se pudieron contar las propiedades compatibles de la alerta %s", alert.id)
        return 0
