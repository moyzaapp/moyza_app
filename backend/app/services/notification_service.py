"""Notificaciones in-app. PLAN_DASHBOARD_INICIO.md §4.

Reglas:
- Solo dentro de la app: este módulo nunca envía emails ni WhatsApp.
- Cada notificación pertenece a un usuario y a una empresa; las consultas
  siempre filtran por las dos (un agente de MOYZA y MOES no ve las de una
  empresa con la otra activa).
- Nunca se notifica al propio actor.
- Deduplicación: misma `kind` + entidad + usuario + empresa, sin leer y de
  las últimas 24 h -> no se repite.
- Los avisos nacen de un evento ya guardado: `safe_notify` confirma en su
  propia transacción y, si falla, lo registra en el log sin romper el flujo.

Catálogo v1 (decisión §6-3). `target_reached` y `period_closed` quedan para
después; el admin no tiene campana en v1. `alert_assigned` llega con
PLAN_ASIGNACION_ALERTAS.md §2.4 (lo emite `alert_assignment_service`).
"""
import logging
from datetime import datetime
from datetime import timedelta
from typing import Iterable
from typing import Optional

from sqlalchemy import and_
from sqlalchemy import case
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.agent import Agent
from app.models.company import Company
from app.models.notification import Notification
from app.models.property_alert import PropertyAlert
from app.models.role import Role
from app.models.user import User
from app.services.company_scope import company_match

logger = logging.getLogger(__name__)

DEDUPE_HOURS = 24
RETENTION_DAYS = 90


class NotificationKind:
    VISIT_ON_MY_PROPERTY = "visit_on_my_property"
    VISIT_AS_COMPANION = "visit_as_companion"
    VISIT_COMPLETED = "visit_completed"
    VISIT_SHEET_SEND_FAILED = "visit_sheet_send_failed"
    FOLLOW_UP_DUE = "follow_up_due"
    ADMIN_NOTE_ADDED = "admin_note_added"
    ALERT_ASSIGNED = "alert_assigned"
    # Un agente cede su comprador a otro: aviso a los admins de la empresa
    # (PLAN_CEDER_COMPRADORES.md §5.2; sin campana, se ve en el Inicio del admin)
    ALERT_CEDED = "alert_ceded"
    # Compradores que requieren atención (PLAN_ALERTAS_DIAS_HABILES.md §2.3)
    BUYER_NO_ACTION = "buyer_no_action"
    # PLAN_RECORDATORIO_SIN_RESPUESTA.md: «volver a llamar» tras «Sin respuesta»
    BUYER_CALLBACK_DUE = "buyer_callback_due"
    # Regla retirada («sin avance de Primera llamada»): solo para pintar el
    # historial y resolver las antiguas
    BUYER_STAGE_STALL = "buyer_stage_stall"
    # Revisión de las propiedades nuevas por el captador
    # (PLAN_REVISION_PROPIEDADES_NUEVAS.md §4.3; los emite property_review_service).
    # violet = «propiedades nuevas» (P6)
    PROPERTY_REVIEW_PENDING = "property_review_pending"
    PROPERTY_REVIEW_FIXED = "property_review_fixed"
    # Compradores compatibles con una propiedad nueva: un aviso por agente y
    # propiedad (y empresa de la alerta) al darle el OK
    # (PLAN_COMPRADORES_COMPATIBLES_PROPIEDAD_NUEVA.md §4.4; lo emite property_match_service)
    PROPERTY_MATCH = "property_match"
    # Inmueble nuevo: a todos los agentes activos de las dos empresas (salvo el
    # captador) al detectarlo, uno por propiedad y agente, en una empresa del
    # destinatario (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §C; lo emite property_review_service)
    PROPERTY_NEW = "property_new"
    # Reserva de compradores (PLAN_RESERVA_COMPRADORES.md D5): «¿Sigue
    # buscando?» a los N días sin cruces; lo emite alert_reserve_service
    BUYER_RESERVE_REVIEW = "buyer_reserve_review"

    # Los avisos de propiedades nuevas (violet) van en su propio cuadro del
    # Inicio del agente, separados de «Novedades»
    PROPERTY_KINDS = (PROPERTY_REVIEW_PENDING, PROPERTY_REVIEW_FIXED, PROPERTY_MATCH, PROPERTY_NEW)
    # Los que exigen revisar la ficha: fondo violeta y borde izquierdo en la
    # lista, y van delante de los demás sin leer en el cuadro del Inicio
    # (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §D)
    REVIEW_KINDS = (PROPERTY_REVIEW_PENDING, PROPERTY_REVIEW_FIXED)
    # Chip tras el título, solo en los avisos de propiedades (§D, decisión 2)
    LABELS = {
        PROPERTY_REVIEW_PENDING: "Revisar ficha",
        PROPERTY_REVIEW_FIXED: "Revisar ficha",
        PROPERTY_MATCH: "Compradores",
        PROPERTY_NEW: "Inmueble nuevo",
    }

    # Icono (dashboard/components/icons.html) y tono por tipo
    STYLES = {
        VISIT_ON_MY_PROPERTY: ("home", "blue"),
        VISIT_AS_COMPANION: ("users", "blue"),
        VISIT_COMPLETED: ("document", "green"),
        VISIT_SHEET_SEND_FAILED: ("chat", "red"),
        FOLLOW_UP_DUE: ("clock", "amber"),
        ADMIN_NOTE_ADDED: ("chat", "gray"),
        ALERT_ASSIGNED: ("user", "blue"),
        ALERT_CEDED: ("users", "amber"),
        BUYER_NO_ACTION: ("inbox", "amber"),
        BUYER_CALLBACK_DUE: ("clock", "amber"),
        BUYER_STAGE_STALL: ("user", "amber"),
        PROPERTY_REVIEW_PENDING: ("clipboard", "violet"),
        PROPERTY_REVIEW_FIXED: ("clipboard", "violet"),
        PROPERTY_MATCH: ("users", "violet"),
        PROPERTY_NEW: ("home", "violet"),
        BUYER_RESERVE_REVIEW: ("user", "amber"),
    }

    @classmethod
    def style(cls, kind: str) -> tuple:
        return cls.STYLES.get(kind, ("bell", "gray"))

    @classmethod
    def emphasis(cls, kind: str) -> Optional[str]:
        """"review" si el aviso exige revisar la ficha; None en el resto."""
        return "review" if kind in cls.REVIEW_KINDS else None

    @classmethod
    def label(cls, kind: str) -> Optional[str]:
        """Texto del chip del aviso (solo `PROPERTY_KINDS`) o None."""
        return cls.LABELS.get(kind)


# ---------------------------------------------------------------------------
# Destinatarios
# ---------------------------------------------------------------------------

def users_for_agent(db: Session, agent: Optional[Agent]) -> list:
    """Usuarios activos de una ficha de agente (mismo email, sin distinguir mayúsculas).

    Inverso de `get_agent_from_user`.
    """
    email = (getattr(agent, "email", None) or "").strip().lower()
    if not email:
        return []
    return (
        db.query(User)
        .filter(func.lower(User.email) == email, User.is_active.isnot(False))
        .order_by(User.id)
        .all()
    )


def active_agent_users(db: Session) -> list:
    """[(usuario, [ids de empresa])] de los usuarios activos con rol agente.

    Los ids son las empresas activas que el usuario ve en la app (las mismas
    que usan la campana y el Inicio: `get_allowed_companies`), con su empresa
    principal primero. Sin admins ni usuarios de baja. Para los avisos a todo
    el equipo (`property_new`, PLAN_SEIS_CAMBIOS_DICIEMBRE.md §C).
    """
    from app.web.dependencies.company import get_allowed_companies
    from app.web.dependencies.company import resolve_primary_company

    users = (
        db.query(User)
        .join(Role, Role.id == User.role_id)
        .filter(func.lower(Role.name) == "agent", User.is_active.isnot(False))
        .order_by(User.id)
        .all()
    )
    result = []
    for user in users:
        allowed = get_allowed_companies(user, db)
        if not allowed:
            continue
        primary = resolve_primary_company(user, allowed)
        ids = [c.id for c in allowed]
        if primary is not None and primary.id in ids:
            ids.remove(primary.id)
            ids.insert(0, primary.id)
        result.append((user, ids))
    return result


def admins_of_company(db: Session, company_id: int) -> list:
    """Usuarios admin con pertenencia a la empresa (avisos `alert_ceded`; el admin no tiene campana)."""
    return (
        db.query(User)
        .join(Role, Role.id == User.role_id)
        .filter(
            func.lower(Role.name) == "admin",
            User.is_active.isnot(False),
            User.companies.any(Company.id == company_id),
        )
        .order_by(User.id)
        .all()
    )


# ---------------------------------------------------------------------------
# Emisión
# ---------------------------------------------------------------------------

def notify(
    db: Session,
    *,
    users: Iterable,
    company_id: int,
    kind: str,
    title: str,
    body: Optional[str] = None,
    url: Optional[str] = None,
    actor=None,
    entity: Optional[tuple] = None,
    now: Optional[datetime] = None,
) -> list:
    """Crea una notificación por usuario (sin confirmar: solo `flush`).

    - Nunca al actor (`actor`: User o None).
    - Sin repetir: si el usuario ya tiene una sin leer de la misma `kind` y
      entidad (o del mismo título si no hay entidad) en las últimas 24 h.
    Devuelve las notificaciones creadas.
    """
    if company_id is None:
        return []
    now = now or datetime.utcnow()
    actor_id = getattr(actor, "id", None)
    entity_type, entity_id = entity if entity else (None, None)
    since = now - timedelta(hours=DEDUPE_HOURS)

    created = []
    seen = set()
    for user in users:
        user_id = getattr(user, "id", None)
        if user_id is None or user_id in seen or user_id == actor_id:
            continue
        seen.add(user_id)

        duplicate = db.query(Notification.id).filter(
            Notification.user_id == user_id,
            Notification.company_id == company_id,
            Notification.kind == kind,
            Notification.read_at.is_(None),
            Notification.created_at >= since,
        )
        if entity_type:
            duplicate = duplicate.filter(
                Notification.entity_type == entity_type,
                Notification.entity_id == entity_id,
            )
        else:
            duplicate = duplicate.filter(Notification.title == title)
        if duplicate.first() is not None:
            continue

        notification = Notification(
            user_id=user_id,
            company_id=company_id,
            kind=kind,
            title=title[:255],
            body=body[:500] if body else None,
            url=url,
            actor_user_id=actor_id,
            entity_type=entity_type,
            entity_id=entity_id,
            created_at=now,
        )
        db.add(notification)
        created.append(notification)

    if created:
        db.flush()
    return created


def safe_notify(db: Session, **kwargs) -> list:
    """`notify` + commit; si algo falla, rollback y log (el evento ya está guardado)."""
    try:
        created = notify(db, **kwargs)
        db.commit()
        return created
    except Exception:
        db.rollback()
        logger.exception("No se pudo crear la notificación %s", kwargs.get("kind"))
        return []


def _visit_place(visit) -> str:
    # `subject`: la propiedad del inventario o la externa escrita a mano
    prop = visit.subject
    title = prop.title if prop is not None and prop.title else "Propiedad"
    return f"{title} · visitante: {visit.visitor_name}" if visit.visitor_name else title


def _visit_company_id(visit) -> int:
    """Empresa de la visita (PLAN_VISITAS_OTRA_EMPRESA.md); la de la propiedad si falta."""
    if getattr(visit, "company_id", None) is not None or visit.property is None:
        return visit.company_id
    return visit.property.company_id


def _visit_url(visit) -> str:
    """Ficha de la propiedad si es de la empresa de la visita; si no, Visitas.

    Una visita cruzada (propiedad de otra empresa) se avisa en la empresa de
    la visita, donde la ficha de la propiedad puede no abrirse. Una visita a
    una propiedad externa no tiene ficha de propiedad: Visitas.
    """
    prop = visit.property
    if prop is not None and prop.company_id == _visit_company_id(visit):
        return f"/properties/{prop.id}"
    return "/visits"


def notify_visit_signed(db: Session, visit, actor=None) -> list:
    """Hoja de visita firmada: al captador si no participó y al acompañante.

    Antes se avisaba al crear la visita (`notify_visit_created`); desde
    PLAN_SEIS_CAMBIOS_DICIEMBRE.md §E se avisa al guardar la firma del
    cliente (o al completar el alta antigua sin ficha), con los mismos
    textos: un borrador no avisa a nadie. Para no repetir, usar
    `notify_visit_signed_once`.

    `visit_on_my_property`: el captador no es ni el principal ni el acompañante.
    Va a la empresa de la propiedad (la del captador), con la ficha de su
    propiedad, también si la visita la registró otra empresa.
    `visit_as_companion`: hay acompañante; va a la empresa de la visita.
    Una visita a una propiedad externa no tiene captador: solo el aviso al
    acompañante.
    """
    try:
        prop = visit.property
        visitor_agent = visit.signing_agent
        visitor_name = visitor_agent.name if visitor_agent is not None else "Otro agente"
        created = []

        owner = prop.agent if prop is not None else None
        if owner is not None and owner.id not in visit.participating_agent_ids:
            created += notify(
                db,
                users=users_for_agent(db, owner),
                company_id=prop.company_id,
                kind=NotificationKind.VISIT_ON_MY_PROPERTY,
                title=f"{visitor_name} visitó tu inmueble",
                body=_visit_place(visit),
                url=f"/properties/{prop.id}",
                actor=actor,
                entity=("visit", visit.id),
            )

        if visit.companion_agent is not None:
            created += notify(
                db,
                users=users_for_agent(db, visit.companion_agent),
                company_id=_visit_company_id(visit),
                kind=NotificationKind.VISIT_AS_COMPANION,
                title=f"{visitor_name} registró una visita contigo como acompañante",
                body=_visit_place(visit),
                url=_visit_url(visit),
                actor=actor,
                entity=("visit", visit.id),
            )

        db.commit()
        return created
    except Exception:
        db.rollback()
        logger.exception("No se pudieron crear las notificaciones de la visita %s", getattr(visit, "id", None))
        return []


# Auditoría de la visita: ya se mandó «Visita en tu propiedad» / acompañante
VISIT_SIGNED_NOTIFIED_EVENT = "signed_notified"


def notify_visit_signed_once(db: Session, visit, actor=None, request=None) -> list:
    """`notify_visit_signed` una sola vez por visita.

    Lo marca el evento de auditoría `signed_notified` (no hay columna): si ya
    existe no se avisa de nuevo (una segunda firma, un reintento). Nunca
    rompe la firma: los errores quedan en el log.
    """
    from app.models.visit_audit_log import VisitAuditLog
    from app.services.visit_audit_service import log_visit_event

    try:
        already = (
            db.query(VisitAuditLog.id)
            .filter(
                VisitAuditLog.visit_id == visit.id,
                VisitAuditLog.event_type == VISIT_SIGNED_NOTIFIED_EVENT,
            )
            .first()
        )
    except Exception:
        db.rollback()
        logger.exception("No se pudo comprobar el aviso de la visita firmada %s", getattr(visit, "id", None))
        return []
    if already is not None:
        return []

    created = notify_visit_signed(db, visit, actor=actor)
    try:
        log_visit_event(
            visit=visit,
            event_type=VISIT_SIGNED_NOTIFIED_EVENT,
            db=db,
            request=request,
            user_id=getattr(actor, "id", None),
            event_data={"notifications": len(created)},
        )
    except Exception:
        db.rollback()
        logger.exception("No se pudo registrar el aviso de la visita firmada %s", getattr(visit, "id", None))
    return created


def notify_visit_completed(db: Session, visit, actor=None, sent: bool = True) -> list:
    """Ficha firmada (y enviada si `sent`): al agente principal y al acompañante, en la empresa de la visita.

    También en una visita a una propiedad externa (sin propiedad del inventario).
    """
    try:
        users = users_for_agent(db, visit.signing_agent) + users_for_agent(db, visit.companion_agent)
        created = notify(
            db,
            users=users,
            company_id=_visit_company_id(visit),
            kind=NotificationKind.VISIT_COMPLETED,
            title="Ficha de visita firmada y enviada" if sent else "Ficha de visita firmada",
            body=_visit_place(visit),
            url=_visit_url(visit),
            actor=actor,
            entity=("visit", visit.id),
        )
        db.commit()
        return created
    except Exception:
        db.rollback()
        logger.exception("No se pudo notificar la visita completada %s", getattr(visit, "id", None))
        return []


def notify_visit_sheet_failed(db: Session, visit, actor=None) -> list:
    """WhatsApp de la ficha en ERROR: al agente principal (el admin lo ve en "Requiere atención").

    También en una visita a una propiedad externa (sin propiedad del inventario).
    """
    try:
        created = notify(
            db,
            users=users_for_agent(db, visit.signing_agent),
            company_id=_visit_company_id(visit),
            kind=NotificationKind.VISIT_SHEET_SEND_FAILED,
            title="No se pudo enviar la ficha de visita por WhatsApp",
            body=_visit_place(visit) + (f" · {visit.phone}" if visit.phone else ""),
            url="/visits",
            actor=actor,
            entity=("visit", visit.id),
        )
        db.commit()
        return created
    except Exception:
        db.rollback()
        logger.exception("No se pudo notificar el envío fallido de la visita %s", getattr(visit, "id", None))
        return []


def notify_admin_note(db: Session, *, agent, company_id: int, period, report=None, actor=None) -> list:
    """Observación del admin guardada en Resultados Comerciales."""
    url = f"/dashboard?period_type={period.period_type}&period_start={period.start_str}"
    return safe_notify(
        db,
        users=users_for_agent(db, agent),
        company_id=company_id,
        kind=NotificationKind.ADMIN_NOTE_ADDED,
        title=f"Nueva observación del administrador · {period.label}",
        body=None,
        url=url,
        actor=actor,
        entity=("performance_report", report.id) if report is not None and report.id else None,
    )


def notify_alert_ceded(db: Session, alert, from_agent, to_agent, *, reason=None, actor=None,
                       log=None, now: Optional[datetime] = None) -> list:
    """Cesión de un comprador: `alert_ceded` a todos los admins de la empresa (sin confirmar).

    "{A} ha cedido el comprador {nombre} a {B}", con el motivo en el cuerpo y
    enlace al detalle. La entidad es la fila del historial (si llega) para que
    dos cesiones seguidas de la misma alerta no se dedupliquen entre sí.
    """
    company_id = alert.company_id
    if company_id is None:
        return []
    from_name = from_agent.name if from_agent is not None else "Un agente"
    to_name = to_agent.name if to_agent is not None else "otro agente"
    entity = ("alert_assignment_log", log.id) if log is not None and log.id else ("alert", alert.id)
    return notify(
        db,
        users=admins_of_company(db, company_id),
        company_id=company_id,
        kind=NotificationKind.ALERT_CEDED,
        title=f"{from_name} ha cedido el comprador {alert.lead_name or 'Comprador'} a {to_name}",
        body=f"Motivo: {reason}" if reason else None,
        url=f"/alerts/{alert.id}",
        actor=actor,
        entity=entity,
        now=now,
    )


# ---------------------------------------------------------------------------
# Job diario: compradores que requieren atención (horas hábiles)
# ---------------------------------------------------------------------------

def buyer_kind(rule: str) -> str:
    """Tipo de notificación de una regla de `buyer_attention_service`."""
    from app.services.buyer_attention_service import RULE_CALLBACK
    return NotificationKind.BUYER_CALLBACK_DUE if rule == RULE_CALLBACK else NotificationKind.BUYER_NO_ACTION


# Tipos que `resolve_buyer_notifications` revisa. `buyer_stage_stall` es de la
# regla retirada «sin avance»: ya no se crea, solo se resuelve si queda alguno.
BUYER_KINDS = (NotificationKind.BUYER_NO_ACTION, NotificationKind.BUYER_CALLBACK_DUE,
               NotificationKind.BUYER_STAGE_STALL)


def buyer_reminder_due(last_created_at: Optional[datetime], now: datetime, repeat_business_days: int) -> bool:
    """¿Toca avisar otra vez de R1? Cadencia de la campana (decisión 7).

    `last_created_at`: el último aviso de esa alerta y regla **del vencimiento
    en curso** (creado desde `due_at`), o None si aún no hay ninguno. Se
    avisa al cruzar el umbral; con `repeat_business_days` > 0 se repite cuando
    han pasado al menos esos días hábiles desde el último aviso, y con 0 (por
    defecto, PLAN_RUIDO_CAMPANA.md D5) no se repite: un aviso por vencimiento.
    """
    from app.core.business_calendar import business_hours_between

    if last_created_at is None:
        return True
    if repeat_business_days <= 0:
        return False
    return business_hours_between(last_created_at, now) >= repeat_business_days * 24


def _buyer_notification_text(item) -> tuple[str, str]:
    """(título, cuerpo) del aviso de una regla vencida.

    R1 solo llega como «Comprador sin gestionar · Nombre»: los `items` del job
    ya no traen «Sin actividad» (PLAN_SIN_ACTIVIDAD_AGENTES.md §3.3).
    """
    name = item.alert.lead_name or "Comprador"
    if item.is_callback:
        body = (f"Intento {item.attempts} de {item.max_attempts} sin respuesta desde el {item.since_label}"
                f" · venció el {item.due_label}.")
        if item.is_last_attempt:
            body += " Tercer intento: cierra la alerta como «Sin interés» si no contesta."
        else:
            body += " Vuelve a llamar y registra el seguimiento."
        return f"Vuelve a llamar · {name}", body
    return (f"Comprador {item.rule_label.lower()} · {name}",
            f"{item.text} · venció el {item.due_label}. Registra un seguimiento.")


def run_buyer_attention(db: Session, items: Iterable, now: Optional[datetime] = None,
                        repeat_business_days: Optional[int] = None) -> int:
    """Una notificación por alerta vencida (`items` de `find_buyers_needing_attention`).

    - R3 «volver a llamar» (`buyer_callback_due`): **una por intento**, sin
      repetición. El intento lo marca el último «Sin respuesta» (`item.since`):
      si ya hay un aviso de esa alerta creado desde entonces, no se crea otro.
      Un «Sin respuesta» nuevo abre el intento siguiente y su propio aviso.
    - R1 «sin gestión» (`buyer_no_action`): deduplicación por alerta +
      vencimiento (`due_at`): solo cuentan los avisos creados desde `due_at`
      (los de un ciclo anterior, antes de una gestión o una reasignación, no).
      Se avisa al cruzar el umbral y, solo si `repeat_business_days` > 0,
      otra vez cuando han pasado esos días hábiles desde el último aviso, lo
      haya leído o no (por defecto 0: un aviso por vencimiento,
      PLAN_RUIDO_CAMPANA.md D5). Al repetir, el aviso anterior que siga sin
      leer se marca leído para que no se acumulen.

    Como una alerta solo cae en una regla, nunca recibe dos avisos distintos a
    la vez. Devuelve cuántas se crearon. Solo in-app: sin email ni WhatsApp.
    """
    from app.core.config import settings

    now = now or datetime.utcnow()
    repeat = settings.BUYER_REMINDER_REPEAT_BUSINESS_DAYS if repeat_business_days is None else repeat_business_days
    created = 0
    for item in items:
        alert = item.alert
        kind = buyer_kind(item.rule)
        try:
            users = []
            for user in users_for_agent(db, alert.agent):
                same = db.query(func.max(Notification.created_at)).filter(
                    Notification.user_id == user.id,
                    Notification.company_id == alert.company_id,
                    Notification.kind == kind,
                    Notification.entity_type == "alert",
                    Notification.entity_id == alert.id,
                )
                if item.is_callback:
                    if same.filter(Notification.created_at >= item.since).scalar() is None:
                        users.append(user)
                elif buyer_reminder_due(same.filter(Notification.created_at >= item.due_at).scalar(), now, repeat):
                    users.append(user)
            if not users:
                continue
            # El aviso anterior de la alerta que siga sin leer (otro intento, o
            # el R1 de hace 2 días hábiles) queda superado por el nuevo
            db.query(Notification).filter(
                Notification.user_id.in_([u.id for u in users]),
                Notification.company_id == alert.company_id,
                Notification.kind.in_(BUYER_KINDS),
                Notification.entity_type == "alert",
                Notification.entity_id == alert.id,
                Notification.read_at.is_(None),
            ).update({Notification.read_at: now}, synchronize_session=False)
            title, body = _buyer_notification_text(item)
            created += len(notify(
                db,
                users=users,
                company_id=alert.company_id,
                kind=kind,
                title=title,
                body=body,
                url=f"/alerts/{alert.id}",
                entity=("alert", alert.id),
                now=now,
            ))
        except Exception:
            logger.exception("Error notificando comprador sin atender de la alerta %s", alert.id)
    db.commit()
    return created


def resolve_buyer_notifications(db: Session, items: Optional[Iterable] = None, alert_ids=None,
                                now: Optional[datetime] = None) -> int:
    """Marca leídas las notificaciones de compradores que ya no aplican.

    Una notificación de `buyer_no_action` / `buyer_callback_due` sin leer deja
    de aplicar si la alerta ya no tiene esa regla vencida (se cerró, se
    gestionó, se reasignó o se borró) o si su reloj se reinició después de
    crearla (otro «Sin respuesta» abre un intento nuevo). Las antiguas
    `buyer_stage_stall` ya no aplican nunca, ni los «Comprador sin actividad»
    (`find_buyers_needing_attention` ya no los trae, PLAN_SIN_ACTIVIDAD_AGENTES.md
    §3.3). No se borran: quedan en el historial como
    leídas y dejan de contar en la campana.

    - Con `items` (la pasada completa del job): revisa todas.
    - Con `alert_ids` (tras gestionar una alerta): solo las de esas alertas,
      y recalcula su estado.
    Devuelve cuántas se marcaron.
    """
    from app.services.buyer_attention_service import find_buyers_needing_attention

    now = now or datetime.utcnow()
    query = db.query(Notification).filter(
        Notification.kind.in_(BUYER_KINDS),
        Notification.entity_type == "alert",
        Notification.read_at.is_(None),
    )
    if alert_ids is not None:
        alert_ids = [int(i) for i in alert_ids]
        if not alert_ids:
            return 0
        query = query.filter(Notification.entity_id.in_(alert_ids))
        if items is None:
            items = find_buyers_needing_attention(db, now=now, alert_ids=alert_ids)
    elif items is None:
        items = find_buyers_needing_attention(db, now=now)

    current = {(item.alert.id, buyer_kind(item.rule)): item for item in items}
    recipients = {}
    stale_ids = []
    for notification in query.all():
        item = current.get((notification.entity_id, notification.kind))
        if item is not None and notification.created_at >= item.due_at:
            agent_id = item.alert.agent_id
            if agent_id not in recipients:
                recipients[agent_id] = {u.id for u in users_for_agent(db, item.alert.agent)}
            if notification.user_id in recipients[agent_id]:
                continue
        stale_ids.append(notification.id)

    if stale_ids:
        db.query(Notification).filter(Notification.id.in_(stale_ids)).update(
            {Notification.read_at: now}, synchronize_session=False
        )
    db.commit()
    return len(stale_ids)


def safe_resolve_buyer_notifications(db: Session, alert_id, now: Optional[datetime] = None) -> int:
    """`resolve_buyer_notifications` de una alerta tras gestionarla; nunca rompe el flujo.

    `alert_id`: un id o una lista de ids (reasignación múltiple, una sola pasada).
    """
    alert_ids = [alert_id] if isinstance(alert_id, int) else list(alert_id)
    try:
        return resolve_buyer_notifications(db, alert_ids=alert_ids, now=now)
    except Exception:
        db.rollback()
        logger.exception("No se pudieron revisar los avisos de comprador de la alerta %s", alert_id)
        return 0


def cleanup_read(db: Session, now: Optional[datetime] = None, days: int = RETENTION_DAYS) -> int:
    """Borra las notificaciones leídas hace más de `days` días."""
    cutoff = (now or datetime.utcnow()) - timedelta(days=days)
    deleted = (
        db.query(Notification)
        .filter(Notification.read_at.isnot(None), Notification.read_at < cutoff)
        .delete(synchronize_session=False)
    )
    db.commit()
    return deleted


# ---------------------------------------------------------------------------
# Lectura
# ---------------------------------------------------------------------------

def _scoped(db: Session, user_id: int, company_id):
    """Notificaciones del usuario en la empresa o, con una lista de ids, en
    cualquiera de ellas (vista unificada, PLAN_VISTA_UNIFICADA_AGENTES.md fase C)."""
    return db.query(Notification).filter(
        Notification.user_id == user_id,
        company_match(Notification.company_id, company_id),
    )


def _by_kinds(query, kinds=None, exclude_kinds=None):
    """Solo (`kinds`) o sin (`exclude_kinds`) ciertos tipos: el Inicio del agente
    separa los avisos de propiedades nuevas (`NotificationKind.PROPERTY_KINDS`)
    del resto de «Novedades»."""
    if kinds:
        query = query.filter(Notification.kind.in_(list(kinds)))
    if exclude_kinds:
        query = query.filter(Notification.kind.notin_(list(exclude_kinds)))
    return query


def unread_count(db: Session, user_id: int, company_id, kinds=None, exclude_kinds=None) -> int:
    query = _scoped(db, user_id, company_id).filter(Notification.read_at.is_(None))
    return _by_kinds(query, kinds, exclude_kinds).count()


def recent(db: Session, user_id: int, company_id, limit: int = 8, kinds=None, exclude_kinds=None,
           priority_kinds=None) -> list:
    """Las últimas `limit`, con las no leídas primero.

    `priority_kinds`: entre las no leídas, esos tipos van delante del resto (el
    cuadro «Propiedades nuevas» del Inicio pone las revisiones de ficha antes
    que los «Inmueble nuevo» y los de compradores, para que no se queden fuera
    del cuadro; PLAN_SEIS_CAMBIOS_DICIEMBRE.md §D). Las leídas siguen por fecha.
    """
    order = [Notification.read_at.isnot(None)]
    if priority_kinds:
        order.append(case(
            (and_(Notification.read_at.is_(None), Notification.kind.in_(list(priority_kinds))), 0),
            else_=1,
        ))
    order.append(Notification.created_at.desc())
    return (
        _by_kinds(_scoped(db, user_id, company_id), kinds, exclude_kinds)
        .order_by(*order)
        .limit(limit)
        .all()
    )


def page(db: Session, user_id: int, company_id, status: str = "all", page_number: int = 1, per_page: int = 25):
    """(notificaciones, total) de una página; `status`: all | unread | read."""
    query = _scoped(db, user_id, company_id)
    if status == "unread":
        query = query.filter(Notification.read_at.is_(None))
    elif status == "read":
        query = query.filter(Notification.read_at.isnot(None))
    total = query.count()
    items = (
        query.order_by(Notification.created_at.desc())
        .offset((max(page_number, 1) - 1) * per_page)
        .limit(per_page)
        .all()
    )
    return items, total


def get_for_user(db: Session, notification_id: int, user_id: int, company_id) -> Optional[Notification]:
    return _scoped(db, user_id, company_id).filter(Notification.id == notification_id).first()


def mark_read(db: Session, user_id: int, company_id, ids=None, all_: bool = False,
              now: Optional[datetime] = None) -> int:
    """Marca como leídas las indicadas (o todas) del usuario en la empresa (o
    empresas). Devuelve cuántas."""
    query = _scoped(db, user_id, company_id).filter(Notification.read_at.is_(None))
    if not all_:
        ids = [int(i) for i in (ids or []) if str(i).isdigit()]
        if not ids:
            return 0
        query = query.filter(Notification.id.in_(ids))
    count = query.update({Notification.read_at: now or datetime.utcnow()}, synchronize_session=False)
    db.commit()
    return count


def serialize(notification: Notification, with_company: bool = False) -> dict:
    """Forma de la campana, el Inicio y /notifications.

    `with_company`: añade `company` ({name, primary_color}) para el distintivo
    de empresa cuando el usuario ve varias a la vez (vista unificada); si no,
    `company` es None.
    `emphasis`: "review" en los avisos que exigen revisar la ficha (fondo
    violeta y borde izquierdo); None en el resto. `label`: texto del chip
    tras el título en los avisos de propiedades; None en el resto
    (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §D).
    """
    icon, tone = NotificationKind.style(notification.kind)
    company = notification.company if with_company else None
    return {
        "id": notification.id,
        "kind": notification.kind,
        "title": notification.title,
        "body": notification.body,
        "url": f"/notifications/{notification.id}/open",
        "icon": icon,
        "tone": tone,
        "emphasis": NotificationKind.emphasis(notification.kind),
        "label": NotificationKind.label(notification.kind),
        "created_at": notification.created_at.isoformat() + "Z" if notification.created_at else None,
        "when": _madrid_label(notification.created_at),
        "read": notification.read_at is not None,
        "company": {"name": company.name, "primary_color": company.primary_color or "#000000"} if company else None,
    }


def _madrid_label(value: Optional[datetime]) -> str:
    """UTC naive -> 'dd/mm/aaaa HH:MM' en hora de Madrid."""
    if value is None:
        return ""
    from zoneinfo import ZoneInfo
    local = value.replace(tzinfo=ZoneInfo("UTC")).astimezone(ZoneInfo("Europe/Madrid"))
    return local.strftime("%d/%m/%Y %H:%M")


def safe_redirect_url(url: Optional[str], default: str = "/notifications") -> str:
    """Solo rutas internas ("/algo", no "//dominio")."""
    if url and url.startswith("/") and not url.startswith("//") and "\\" not in url:
        return url
    return default
