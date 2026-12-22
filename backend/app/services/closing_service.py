"""Alta y borrado de cierres registrados a mano, de uno o de dos agentes.

PLAN_CIERRES_DOS_AGENTES.md. Un cierre compartido son dos registros de
`closings`, uno por agente, con el mismo `pair_key` y `shared_with_agent_id`
cruzado: la métrica sigue contando registros por agente (cada uno suma 1 y el
equipo, la suma), y la pantalla los trata como una sola operación. Se crean y
se borran siempre juntos, y cada cambio refresca los snapshots congelados de
los agentes afectados (`PerformanceReportService.refresh_manual_snapshot`).

Agentes de cualquier empresa (PLAN_CIERRES_ENTRE_EMPRESAS.md): cada registro
se guarda con la empresa de su agente (`company_for`), así que un cierre
entre un agente de MOYZA y uno de MOES PREMIUM son dos registros de empresas
distintas; cada agente suma 1 en la suya y el cierre sale en la pestaña
Cierres de las dos.

Captaciones y bajadas a mano (PLAN_CAPTACIONES_BAJADAS_MANUALES.md): el
mismo alta y borrado sirve para los tres tipos (`ManualResultKind`); el tipo
se guarda en `Closing.kind` y decide qué indicador se refresca en los
snapshots (`PerformanceReportService.refresh_manual_snapshot`).
"""
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from typing import Optional

from sqlalchemy.orm import Session

from app.core.constants import BusinessType
from app.core.constants import ManualResultKind
from app.models.agent import Agent
from app.models.closing import Closing
from app.models.property import Property
from app.services.company_scope import scope_properties
from app.services.performance_report_service import PerformanceReportService
from app.services.visit_agents import get_agent_in_any_company

MAX_AGENTS = 2


class ClosingError(ValueError):
    """Datos del cierre no válidos; el mensaje se muestra tal cual al admin."""


@dataclass
class DeletedClosing:
    """Lo que queda de un cierre borrado (los registros ya no existen)."""

    closed_on: date
    agent_ids: list
    # Tipo del registro borrado (`ManualResultKind`)
    kind: str = ManualResultKind.CIERRE

    @property
    def shared(self) -> bool:
        return len(self.agent_ids) > 1


def _refresh_snapshots(db: Session, affected) -> None:
    """Refresca los snapshots de cada `(kind, company_id, agent_id, closed_on, created_at)` con la empresa del registro.

    Un registro entre empresas (PLAN_CIERRES_ENTRE_EMPRESAS.md) toca el
    snapshot de cada agente en su empresa; el tipo decide el indicador.
    `created_at` decide la semana del snapshot que se refresca
    (PLAN_CAPTACIONES_HORA_REGISTRO.md, D5).
    """
    services = {}
    for kind, company_id, agent_id, closed_on, created_at in affected:
        if company_id not in services:
            services[company_id] = PerformanceReportService(db, company_id)
        services[company_id].refresh_manual_snapshot(
            ManualResultKind.indicator(kind), agent_id, closed_on, created_at
        )


def company_for(agent: Agent, company_id: int) -> int:
    """Empresa del registro de cierre de `agent` (PLAN_CIERRES_ENTRE_EMPRESAS.md, D2).

    La activa (`company_id`) si el agente pertenece a ella; si no, la empresa
    activa del agente con menor id. El agente llega validado por
    `get_agent_in_any_company`, así que tiene al menos una.
    """
    company_ids = sorted(c.id for c in agent.companies if c.is_active)
    if company_id in company_ids:
        return company_id
    return company_ids[0]


def create_closing(
    db: Session,
    company_id: int,
    agent_ids,
    business_type: str,
    closed_on: date,
    property_id: Optional[int] = None,
    notes: Optional[str] = None,
    created_by: Optional[int] = None,
    kind: str = ManualResultKind.CIERRE,
) -> list:
    """Registra un cierre, captación o bajada (`kind`) de uno o dos agentes y devuelve sus registros (Agente 1 primero).

    Los agentes deben ser distintos y activos, de cualquier empresa activa
    (PLAN_CIERRES_ENTRE_EMPRESAS.md); cada registro lleva la empresa de su
    agente (`company_for`). La propiedad, opcional, de la empresa activa
    (`company_id`). Con dos agentes se crean dos registros con la
    misma fecha, operación, propiedad, nota y `created_at`, el mismo
    `pair_key` y cada uno apuntando al otro. La fecha llega ya validada (no
    futura) por quien llama. Lanza `ClosingError` si algo no cuadra.
    """
    if not ManualResultKind.is_valid(kind):
        raise ClosingError("Indica el tipo de registro")

    ids = [agent_id for agent_id in agent_ids if agent_id]
    if not ids:
        raise ClosingError("Elige un agente activo")
    if len(ids) > MAX_AGENTS:
        raise ClosingError("Un registro puede ser de dos agentes como máximo")
    if len(set(ids)) != len(ids):
        raise ClosingError("Los dos agentes deben ser distintos")

    agents = [get_agent_in_any_company(db, agent_id) for agent_id in ids]
    if any(agent is None for agent in agents):
        raise ClosingError("Elige un agente activo")

    if not BusinessType.is_valid(business_type):
        raise ClosingError("Indica si es de Venta o de Alquiler")

    if property_id is not None:
        prop = scope_properties(db.query(Property), company_id).filter(Property.id == property_id).first()
        if prop is None:
            raise ClosingError("La propiedad no pertenece a la empresa activa")

    shared = len(agents) == 2
    pair_key = str(uuid.uuid4()) if shared else None
    created_at = datetime.utcnow()
    closings = []
    for index, agent in enumerate(agents):
        partner = agents[1 - index] if shared else None
        closings.append(Closing(
            company_id=company_for(agent, company_id),
            agent_id=agent.id,
            kind=kind,
            shared_with_agent_id=partner.id if partner else None,
            pair_key=pair_key,
            business_type=business_type,
            closed_on=closed_on,
            property_id=property_id,
            notes=(notes or "").strip() or None,
            created_by=created_by,
            created_at=created_at,
        ))
    db.add_all(closings)
    db.commit()
    _refresh_snapshots(db, [(c.kind, c.company_id, c.agent_id, c.closed_on, c.created_at) for c in closings])
    return closings


def delete_closing(db: Session, company_id: int, closing_id: int) -> DeletedClosing:
    """Borra un cierre de la empresa y, si es compartido, también el registro del otro agente.

    El registro pulsado debe ser de la empresa activa; su pareja se busca por
    `pair_key` sin filtrar por empresa, porque en un cierre entre empresas
    está en la otra (PLAN_CIERRES_ENTRE_EMPRESAS.md, D4). Refresca los
    snapshots de los agentes afectados, cada uno con la empresa de su
    registro. Lanza `ClosingError` si el cierre no existe en la empresa.
    """
    closing = (
        db.query(Closing)
        .filter(Closing.id == closing_id, Closing.company_id == company_id)
        .first()
    )
    if closing is None:
        raise ClosingError("Registro no encontrado en la empresa activa")

    records = [closing]
    if closing.pair_key:
        records = (
            db.query(Closing)
            .filter(Closing.pair_key == closing.pair_key)
            .order_by(Closing.id)
            .all()
        )
    # Fecha por registro: la de la pareja es la misma, pero no se da por hecho
    affected = [
        (record.kind, record.company_id, record.agent_id, record.closed_on, record.created_at)
        for record in records
    ]
    for record in records:
        db.delete(record)
    db.commit()

    _refresh_snapshots(db, affected)
    return DeletedClosing(
        closed_on=affected[0][3],
        agent_ids=[agent_id for _, _, agent_id, _, _ in affected],
        kind=affected[0][0],
    )
