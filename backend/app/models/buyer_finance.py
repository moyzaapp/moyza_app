from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import relationship

from app.db.base import Base


class BuyerFinance(Base):
    """Situación económica del comprador (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §B).

    Una fila por comprador (1:1, `Buyer.finance`), todos los campos opcionales.
    Son datos de la persona, no de la búsqueda: NO entran en el cruce de
    propiedades (`buyer_matching` no lee esta tabla). Se rellenan en el bloque
    plegado «Situación económica (opcional)» del formulario del perfil y se
    guardan con `buyer_finance_service.store_from_form`.
    """

    __tablename__ = "buyer_finances"

    id = Column(Integer, primary_key=True, index=True)

    buyer_id = Column(
        Integer,
        ForeignKey("buyers.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,  # una situación económica por comprador
    )

    # Otro comprador (pareja, familiar…): solo nombre y teléfono, no es un Buyer
    co_buyer_name = Column(String, nullable=True)
    co_buyer_phone = Column(String, nullable=True)

    # Ahorro disponible (€)
    savings = Column(Numeric, nullable=True)

    # Contrato del comprador y del otro comprador: `ContractType`
    contract = Column(String, nullable=True)
    co_buyer_contract = Column(String, nullable=True)

    # Financiación: `FinancingStatus`
    financing = Column(String, nullable=True)

    # Préstamos: NULL = sin indicar, False = no tiene, True = sí tiene (detalle en texto libre)
    has_loans = Column(Boolean, nullable=True)
    loans_detail = Column(Text, nullable=True)

    # Al contado (€): lo que puede pagar sin hipoteca
    cash_amount = Column(Numeric, nullable=True)

    notes = Column(Text, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    buyer = relationship("Buyer", back_populates="finance")
