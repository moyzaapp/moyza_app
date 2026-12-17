from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, Numeric, SmallInteger, String, Text
from sqlalchemy.orm import relationship

from app.db.base import Base


class BuyerFinance(Base):
    """Situación económica del comprador (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §B;
    nómina, pagas, edad y «Al contado» Sí/No: PLAN_SITUACION_ECONOMICA_NOMINA_EDAD.md;
    «Otro comprador» Sí/No y «Vivienda»: PLAN_OTRO_COMPRADOR_SELECT_VIVIENDA.md).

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

    # ¿Hay otro comprador? (PLAN_OTRO_COMPRADOR_SELECT_VIVIENDA.md): NULL = sin
    # indicar, False = no, True = sí. Sin «Sí» no se guarda nada del otro comprador.
    has_co_buyer = Column(Boolean, nullable=True)

    # Otro comprador (pareja, familiar…): nombre y teléfono, no es un Buyer
    co_buyer_name = Column(String, nullable=True)
    co_buyer_phone = Column(String, nullable=True)

    # Ahorro disponible (€)
    savings = Column(Numeric, nullable=True)

    # Contrato del comprador y del otro comprador: `ContractType`
    contract = Column(String, nullable=True)
    co_buyer_contract = Column(String, nullable=True)

    # Nómina (€/mes), nº de pagas (12 o 14) y edad (18..70) del comprador
    salary = Column(Numeric, nullable=True)
    payments = Column(SmallInteger, nullable=True)
    age = Column(SmallInteger, nullable=True)

    # Lo mismo del otro comprador: solo se guarda con `has_co_buyer` = True
    co_buyer_salary = Column(Numeric, nullable=True)
    co_buyer_payments = Column(SmallInteger, nullable=True)
    co_buyer_age = Column(SmallInteger, nullable=True)

    # Financiación: `FinancingStatus`
    financing = Column(String, nullable=True)

    # Vivienda: `HomePurpose` ("first" primera / "second" segunda / NULL sin indicar)
    home_purpose = Column(String, nullable=True)

    # Préstamos: NULL = sin indicar, False = no tiene, True = sí tiene (detalle en texto libre)
    has_loans = Column(Boolean, nullable=True)
    loans_detail = Column(Text, nullable=True)

    # Al contado (puede pagar sin hipoteca): NULL = sin indicar, False = no, True = sí
    pays_cash = Column(Boolean, nullable=True)

    notes = Column(Text, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    buyer = relationship("Buyer", back_populates="finance")
