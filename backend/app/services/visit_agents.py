"""Agentes de una visita: quién la realizó y si fue acompañado.

Reglas (PLAN_VISITAS_AGENTES.md §2.3 y decisiones §4):

- `agent_id` (principal) es obligatorio y debe pertenecer a la empresa de la
  visita (`visit.company_id`: la activa, o la elegida por un agente en vista
  unificada; no la de la propiedad, que puede ser otra,
  PLAN_VISITAS_OTRA_EMPRESA.md).
- Un usuario agente no puede elegir el principal: en el alta es él mismo y
  en la edición se conserva el que ya tenía la visita. Solo el admin lo elige.
- `companion_agent_id` es opcional, distinto del principal y puede ser de
  CUALQUIER empresa activa (un agente de MOES puede acompañar en una visita
  de MOYZA y al revés). Solo se lee si `visit_mode` es "acompanado".
- Una visita firmada o completada tiene los agentes fijados: no se lee el form.
  Excepción: el admin puede añadir, cambiar o quitar al acompañante (el
  principal sigue fijo) si el nuevo tiene firma registrada
  (PLAN_VISITAS_EDITAR_ACOMPANANTE_ADMIN.md §2, decisiones 1-3).
"""
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session
from sqlalchemy.orm import selectinload

from app.core.constants import VisitStatus
from app.models.agent import Agent
from app.models.company import Company
from app.models.user import User
from app.services.company_scope import active_agents
from app.services.company_scope import get_agent_in_company
from app.web.dependencies.auth import get_agent_from_user
from app.web.dependencies.auth import is_admin
from app.web.dependencies.company import get_active_company


VISIT_MODE_SOLO = "solo"
VISIT_MODE_ACCOMPANIED = "acompanado"

# Estados en los que los agentes ya no se pueden cambiar (decisión 9)
LOCKED_VISIT_STATUSES = VisitStatus.LOCKED

# Auditoría: el admin cambió al acompañante de una visita ya firmada
# (PLAN_VISITAS_EDITAR_ACOMPANANTE_ADMIN.md §3.1), con `event_data["action"]`
# 'added', 'changed' o 'removed' (`companion_change_action`).
COMPANION_CHANGED_BY_ADMIN_EVENT = "companion_changed_by_admin"
COMPANION_ADDED = "added"
COMPANION_CHANGED = "changed"
COMPANION_REMOVED = "removed"


class VisitAgentsError(ValueError):
    """Error de validación con mensaje listo para el flash."""


def visit_agents_locked(visit) -> bool:
    return visit is not None and visit.visit_status in LOCKED_VISIT_STATUSES


def companion_editable_by_admin(visit, user) -> bool:
    """Visita firmada o completada y usuario admin: puede cambiar al acompañante.

    PLAN_VISITAS_EDITAR_ACOMPANANTE_ADMIN.md, decisiones 1 y 2.
    """
    return visit_agents_locked(visit) and bool(is_admin(user))


def companion_change_action(previous_companion_agent_id, companion_agent_id):
    """'added', 'changed' o 'removed' según cambie el acompañante; None si no cambia."""
    if previous_companion_agent_id == companion_agent_id:
        return None
    if previous_companion_agent_id is None:
        return COMPANION_ADDED
    if companion_agent_id is None:
        return COMPANION_REMOVED
    return COMPANION_CHANGED


def _to_int(value):
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def resolve_visit_agents(
    form,
    *,
    is_admin_user: bool,
    current_agent,
    lookup_agent,
    lookup_any_agent,
    fixed_agent_id=None,
    company_name=None,
    principal_locked=False,
    require_companion_signature=False,
    current_companion_agent_id=None,
    signing_agent_id=None,
):
    """Valida los agentes enviados en el form y devuelve (agent_id, companion_agent_id).

    - `current_agent`: ficha de agente del usuario logueado (o None).
    - `lookup_agent(agent_id)`: devuelve el agente si pertenece a la empresa
      de la visita, o None. Valida al principal.
    - `lookup_any_agent(agent_id)`: devuelve el agente si existe en alguna
      empresa activa, sin filtrar por la activa, o None. Valida al acompañante.
    - `fixed_agent_id`: principal que un usuario no admin no puede cambiar
      (el de la visita en edición). Si es None, el principal es su agente.
    - `company_name`: nombre de la empresa de la visita para el mensaje de
      error del principal (sin él, "la empresa activa").
    - `principal_locked`: visita firmada editada por el admin; el principal
      es `fixed_agent_id` también para él y no se vuelve a validar (es el
      nombre que firmó el cliente, PLAN_VISITAS_EDITAR_ACOMPANANTE_ADMIN.md §3.1).
    - `require_companion_signature`: un acompañante distinto de
      `current_companion_agent_id` debe tener firma registrada en disco
      (decisión 3); el actual se conserva aunque no la tenga.
    - `signing_agent_id`: quien firma la ficha cuando la visita no tiene
      principal registrado (visitas antiguas: el captador); el acompañante
      tampoco puede ser él.

    Lanza VisitAgentsError con el mensaje para el usuario.
    """
    if principal_locked:
        agent_id = fixed_agent_id
    elif is_admin_user:
        agent_id = _to_int(form.get("agent_id"))
        if agent_id is None:
            raise VisitAgentsError("Selecciona el agente que realizó la visita")
    elif fixed_agent_id is not None:
        # Edición por un agente: el principal no cambia, venga lo que venga
        agent_id = fixed_agent_id
    else:
        if current_agent is None:
            raise VisitAgentsError(
                "Tu usuario no está vinculado a una ficha de agente; no puedes registrar visitas"
            )
        # Se ignora cualquier agent_id del form: nadie registra a nombre de otro
        agent_id = current_agent.id

    if not principal_locked and lookup_agent(agent_id) is None:
        raise VisitAgentsError(
            f"El agente de la visita no pertenece a {company_name or 'la empresa activa'}"
        )

    companion_agent_id = None
    if (form.get("visit_mode") or VISIT_MODE_SOLO) == VISIT_MODE_ACCOMPANIED:
        companion_agent_id = _to_int(form.get("companion_agent_id"))
        if companion_agent_id is None:
            raise VisitAgentsError("Selecciona el agente acompañante")
        if companion_agent_id in (agent_id, signing_agent_id):
            raise VisitAgentsError("El agente acompañante debe ser distinto del que realizó la visita")
        companion = lookup_any_agent(companion_agent_id)
        if companion is None:
            raise VisitAgentsError("El agente acompañante no existe, está dado de baja o ya no pertenece a ninguna empresa")
        if (
            require_companion_signature
            and companion_agent_id != current_companion_agent_id
            and not companion.has_signature_file
        ):
            raise VisitAgentsError(
                f"{companion.name} no tiene firma registrada. Regístrala desde Agentes o elige otro acompañante"
            )

    return agent_id, companion_agent_id


def parse_visit_agents(form, request, db, property_item, visit=None, locked=False, company=None):
    """Agentes de la visita a partir del form, con el contexto de la petición.

    `property_item` se recibe para mantener la firma del plan; el principal
    se valida contra la empresa de la visita (`company`; por defecto la de
    `visit` o, en el alta, la activa), que puede no ser la de la propiedad.
    Si `locked` (firmada o completada): un usuario no admin recibe los
    agentes actuales sin leer el form; el admin conserva el principal y puede
    cambiar al acompañante, que si es nuevo debe tener firma registrada
    (PLAN_VISITAS_EDITAR_ACOMPANANTE_ADMIN.md §3.1). Un form del admin sin
    `visit_mode` (bloque de solo lectura) también conserva los actuales: que
    falte el campo no quita al acompañante.
    """
    user = request.state.user
    admin_edits_companion = (
        locked and companion_editable_by_admin(visit, user) and "visit_mode" in form
    )
    if locked and visit is not None and not admin_edits_companion:
        return visit.agent_id, visit.companion_agent_id

    if company is None:
        company = visit.company if visit is not None and visit.company is not None else get_active_company(request)
    company_id = company.id

    def lookup_agent(agent_id):
        return get_agent_in_company(db, agent_id, company_id)

    def lookup_any_agent(agent_id):
        agent = get_agent_in_any_company(db, agent_id)
        # El acompañante ya fijado en la visita se conserva aunque esté dado
        # de baja (PLAN_BAJA_USUARIOS.md §4.3); solo no se le pueden asignar nuevas.
        if agent is None and visit is not None and agent_id == visit.companion_agent_id:
            return visit.companion_agent
        return agent

    return resolve_visit_agents(
        form,
        is_admin_user=bool(is_admin(user)),
        current_agent=get_agent_from_user(user, db),
        lookup_agent=lookup_agent,
        lookup_any_agent=lookup_any_agent,
        fixed_agent_id=visit.agent_id if visit is not None else None,
        company_name=company.name,
        principal_locked=admin_edits_companion,
        require_companion_signature=admin_edits_companion,
        current_companion_agent_id=visit.companion_agent_id if visit is not None else None,
        signing_agent_id=(
            visit.signing_agent.id if visit is not None and visit.signing_agent is not None else None
        ),
    )


# ---------------------------------------------------------------------------
# Acompañante de cualquier empresa
# ---------------------------------------------------------------------------

def get_agent_in_any_company(db: Session, agent_id: int):
    """Agente activo que pertenece al menos a una empresa activa, sin mirar la activa.

    Los dados de baja no reciben trabajo nuevo (PLAN_BAJA_USUARIOS.md §4.3).
    """
    return (
        active_agents(db.query(Agent))
        .filter(Agent.id == agent_id, Agent.companies.any(Company.is_active.is_(True)))
        .first()
    )


def companion_agent_groups(db: Session, active_company_id: int) -> list[dict]:
    """Agentes de todas las empresas activas para el select de acompañante.

    Cada agente aparece una sola vez, agrupado por el conjunto de empresas a
    las que pertenece: "MOYZA", "MOES PREMIUM" o "MOYZA, MOES PREMIUM". Así
    no hay dos opciones con el mismo valor y se ve de un vistazo de qué
    empresa es cada uno. Orden: primero los grupos que incluyen la empresa
    activa (solo ella y luego compartidos) y después el resto.

    Devuelve [{"label": str, "agents": [Agent, ...]}, ...].
    """
    companies = (
        db.query(Company)
        .filter(Company.is_active.is_(True))
        .order_by(Company.id)
        .all()
    )
    names = {c.id: c.name for c in companies}

    # Solo activos: los dados de baja no reciben trabajo nuevo (PLAN_BAJA_USUARIOS.md §4.3)
    agents = (
        active_agents(db.query(Agent))
        .options(selectinload(Agent.companies))
        .filter(Agent.companies.any(Company.is_active.is_(True)))
        .order_by(Agent.name)
        .all()
    )

    groups: dict[tuple, list] = {}
    for agent in agents:
        key = tuple(sorted(c.id for c in agent.companies if c.id in names))
        groups.setdefault(key, []).append(agent)

    # `active_company_id`: la empresa de la visita (sus agentes, primero)
    ordered = sorted(groups, key=lambda ids: (active_company_id not in ids, len(ids), ids))
    return [
        {"label": ", ".join(names[i] for i in ids), "agents": groups[ids]}
        for ids in ordered
    ]


def agent_groups_by_company(db: Session, active_company_id: int,
                            exclude_agent_id: Optional[int] = None) -> list[dict]:
    """Agentes activos agrupados por empresa, un grupo por empresa activa y cada agente una sola vez (2026-12-21).

    Para reasignar, ceder y la baja de agentes: «MOYZA» y «MOES PREMIUM», sin
    el grupo combinado «MOYZA, MOES PREMIUM» de `companion_agent_groups` (que
    sigue en visitas). El agente de las dos empresas va al grupo de la empresa
    principal de su usuario (la de Usuarios); sin usuario o sin principal, al
    de la empresa activa si pertenece a ella, y si no al de su primera empresa.
    Primero la empresa activa, luego el resto por id; sin grupos vacíos y sin
    `exclude_agent_id` (el cedente o el agente que se da de baja).

    Devuelve [{"label": str, "agents": [Agent, ...], "company_id": int}, ...].
    """
    companies = (
        db.query(Company)
        .filter(Company.is_active.is_(True))
        .order_by(Company.id)
        .all()
    )
    # Solo activos: los dados de baja no reciben trabajo nuevo (PLAN_BAJA_USUARIOS.md §4.3)
    agents = (
        active_agents(db.query(Agent))
        .options(selectinload(Agent.companies))
        .filter(Agent.companies.any(Company.is_active.is_(True)))
        .order_by(Agent.name)
        .all()
    )
    if exclude_agent_id is not None:
        agents = [a for a in agents if a.id != exclude_agent_id]

    # Empresa principal del usuario de cada ficha (mismo email, como `users_for_agent`)
    emails = {(a.email or "").strip().lower() for a in agents if (a.email or "").strip()}
    primary_by_email: dict[str, int] = {}
    if emails:
        rows = (
            db.query(func.lower(User.email), User.primary_company_id)
            .filter(func.lower(User.email).in_(emails), User.is_active.isnot(False),
                    User.primary_company_id.isnot(None))
            .order_by(User.id)
            .all()
        )
        for email, primary_id in rows:
            primary_by_email.setdefault(email, primary_id)

    active_ids = {c.id for c in companies}
    members: dict[int, list] = {c.id: [] for c in companies}
    for agent in agents:
        own = sorted(c.id for c in agent.companies if c.id in active_ids)
        if not own:
            continue
        primary = primary_by_email.get((agent.email or "").strip().lower())
        if primary in own:
            home = primary
        elif active_company_id in own:
            home = active_company_id
        else:
            home = own[0]
        members[home].append(agent)

    ordered = sorted(companies, key=lambda c: (c.id != active_company_id, c.id))
    return [
        {"label": c.name, "agents": members[c.id], "company_id": c.id}
        for c in ordered if members[c.id]
    ]
