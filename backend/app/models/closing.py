"""Cierres registrados a mano por el administrador.

PLAN_CIERRES_MANUALES_Y_DIRECCIONES.md §2.1. Un cierre es la firma o venta
de una propiedad; hasta que exista una sección de operaciones, el admin lo
apunta aquí. Un registro por cierre y por agente: es el resultado que cuenta
la métrica "Cierres" (`PerformanceReportService._indicator_spec("cierres")`).

Cierre compartido (PLAN_CIERRES_DOS_AGENTES.md): dos registros, uno por
agente, con el mismo `pair_key` y cada uno con `shared_with_agent_id`
apuntando al otro. Cada agente suma 1 cierre; la pantalla los pinta como una
sola operación y se dan de alta y de baja juntos (`app.services.closing_service`).

Captaciones y bajadas a mano (PLAN_CAPTACIONES_BAJADAS_MANUALES.md): la
misma tabla guarda los tres tipos de resultado manual en `kind`
(`ManualResultKind`: cierre, captación, bajada). Cada tipo cuenta en su
indicador mientras esté en `performance_report_service.MANUAL_INDICATORS`.

Hora de registro (PLAN_CAPTACIONES_HORA_REGISTRO.md): la semana comercial de
un registro la decide su *momento* (`closing_moment_sql`, gemela de
`business_week.record_moment`): `created_at` si se registró el mismo día de
`closed_on` (hora de Madrid) y, si no, `closed_on` a las 14:00 de Madrid. Mes
y año siguen por `closed_on`.
"""
from datetime import datetime
from datetime import timedelta

from sqlalchemy import Column
from sqlalchemy import Date
from sqlalchemy import DateTime
from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import Interval
from sqlalchemy import String
from sqlalchemy import Text
from sqlalchemy import case
from sqlalchemy import cast
from sqlalchemy import func
from sqlalchemy import literal
from sqlalchemy.orm import relationship

from app.core.business_calendar import MADRID
from app.core.config import settings
from app.db.base import Base


class Closing(Base):

    __tablename__ = "closings"
    __table_args__ = (
        Index("ix_closings_company_kind_agent_closed_on", "company_id", "kind", "agent_id", "closed_on"),
        Index("ix_closings_pair_key", "pair_key"),
    )

    id = Column(Integer, primary_key=True, index=True)

    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)

    agent_id = Column(Integer, ForeignKey("agents.id"), nullable=False)

    # Tipo de resultado (`ManualResultKind`): "cierre", "captacion" o "bajada"
    kind = Column(String, nullable=False, default="cierre", server_default="cierre")

    # Cierre compartido: el otro agente (su registro lleva el mismo `pair_key`)
    shared_with_agent_id = Column(
        Integer,
        ForeignKey("agents.id", ondelete="SET NULL"),
        nullable=True,
    )

    # UUID común a los dos registros de un cierre compartido; NULL si es de un agente
    pair_key = Column(String(36), nullable=True)

    # "Venta" / "Alquiler" (BusinessType), como `properties.business_type`
    business_type = Column(String, nullable=False)

    # Fecha de la firma (sin hora): decide el período en que cuenta
    closed_on = Column(Date, nullable=False)

    # Opcional: la propiedad puede no estar en el CRM o borrarse después
    property_id = Column(
        Integer,
        ForeignKey("properties.id", ondelete="SET NULL"),
        nullable=True,
    )

    notes = Column(Text, nullable=True)

    created_by = Column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    agent = relationship("Agent", foreign_keys=[agent_id])
    shared_with_agent = relationship("Agent", foreign_keys=[shared_with_agent_id])
    property = relationship("Property")
    creator = relationship("User")


def closing_moment_sql():
    """Expresión SQL (timestamp UTC naive) del momento del registro (PostgreSQL).

    Gemela de `business_week.record_moment` (PLAN_CAPTACIONES_HORA_REGISTRO.md,
    D1 y D4): si la fecha de Madrid de `created_at` es `closed_on` (registrado
    el mismo día), `created_at`; si no, `closed_on` a la hora de inicio de la
    semana (`settings.WEEK_START_HOUR`, 14:00) de Madrid pasada a UTC.

    `timezone(zona, timestamp sin zona)` interpreta el valor en esa zona y
    devuelve `timestamptz`; `timezone(zona, timestamptz)` lo pasa a hora de
    pared de esa zona (sin zona). Así no depende de la zona de la sesión.
    """
    madrid = MADRID.key
    local_created = func.timezone(madrid, func.timezone("UTC", Closing.created_at))
    same_day = cast(local_created, Date) == Closing.closed_on
    # La hora sale de la configuración, como `business_week.start_hour()`
    local_fallback = cast(Closing.closed_on, DateTime) + literal(
        timedelta(hours=settings.WEEK_START_HOUR), Interval
    )
    fallback = func.timezone("UTC", func.timezone(madrid, local_fallback))
    return case((same_day, Closing.created_at), else_=fallback)
