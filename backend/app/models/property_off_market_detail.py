"""Datos extra y encargo de una propiedad off-market.

PLAN_PROPIEDADES_OFF_MARKET.md D8, D9 y §3.2. Una fila por propiedad
(`property_id` único, ON DELETE CASCADE): lo que la ficha off-market tiene y
`properties` no (año, orientación, extras, gastos) y el encargo (honorarios,
exclusiva, notas internas). Todo opcional: lo obligatorio del alta (D10) vive
en `properties`. Lo escribe solo `app/services/off_market_service.py`.

Enumeraciones en core/constants.py: `PropertyOrientation`, `FurnishedState`,
`ExteriorKind`. Los honorarios van en el formato de `app.core.fees` («2500»
euros o «3%»).
"""
from datetime import datetime

from sqlalchemy import Boolean
from sqlalchemy import Column
from sqlalchemy import DateTime
from sqlalchemy import ForeignKey
from sqlalchemy import Integer
from sqlalchemy import Numeric
from sqlalchemy import SmallInteger
from sqlalchemy import String
from sqlalchemy import Text
from sqlalchemy.orm import relationship

from app.db.base import Base


class PropertyOffMarketDetail(Base):

    __tablename__ = "property_off_market_details"

    id = Column(Integer, primary_key=True, index=True)

    property_id = Column(
        Integer,
        ForeignKey("properties.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )

    # --- Datos extra (D9) ---
    year_built = Column(SmallInteger, nullable=True)

    # PropertyOrientation: N, S, E, O, NE, NO, SE, SO
    orientation = Column(String(2), nullable=True)

    # Texto corto: «Gas natural», «Central», «Bomba de calor»…
    heating = Column(String(100), nullable=True)

    has_air_conditioning = Column(Boolean, nullable=True)

    # FurnishedState: yes / no / partial
    furnished = Column(String(10), nullable=True)

    # ExteriorKind: exterior / interior
    exterior = Column(String(10), nullable=True)

    has_pool = Column(Boolean, nullable=True)
    has_garden = Column(Boolean, nullable=True)
    has_storage = Column(Boolean, nullable=True)

    # Gastos de comunidad (€/mes) e IBI (€/año)
    community_fee = Column(Numeric(10, 2), nullable=True)
    ibi = Column(Numeric(10, 2), nullable=True)

    # Certificado energético (fase 4b): EnergyRating, «A»…«G», «pending»
    # (en trámite) o «exempt» (exento); NULL = sin aportar
    energy_rating = Column(String(12), nullable=True)

    # --- Encargo (D8) ---
    # Formato de app.core.fees: «2500» (euros) o «3%»
    fees = Column(String(20), nullable=True)
    exclusive = Column(Boolean, nullable=True)
    exclusive_months = Column(SmallInteger, nullable=True)
    internal_notes = Column(Text, nullable=True)

    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=True)

    property = relationship("Property", back_populates="details")
    created_by_user = relationship("User", foreign_keys=[created_by])
