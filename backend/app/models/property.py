import datetime

from sqlalchemy import Column
from sqlalchemy import Integer
from sqlalchemy import SmallInteger
from sqlalchemy import String
from sqlalchemy import ForeignKey
from sqlalchemy import Text
from sqlalchemy import Numeric
from sqlalchemy import Date
from sqlalchemy import DateTime
from sqlalchemy import Boolean
from sqlalchemy import Index
from sqlalchemy import and_
from sqlalchemy import func
from sqlalchemy import or_

from sqlalchemy.orm import relationship

from app.core import geo
from app.core.address import street_only
from app.core.constants import PropertyFileKind
from app.core.constants import PropertySource
from app.core.constants import PropertyStatus
from app.db.base import Base


class Property(Base):

    __tablename__ = "properties"
    __table_args__ = (
        # Listado y tarjeta «Off-market» (PLAN_PROPIEDADES_OFF_MARKET.md §3.2)
        Index("ix_properties_company_source", "company_id", "source"),
        # Referencia interna única por empresa (NULL en las del CRM)
        Index("uq_properties_company_off_market_ref", "company_id", "off_market_ref", unique=True),
    )

    id = Column(Integer, primary_key=True, index=True)

    # Identificadores de la tabla externa de propiedades.
    # Por ahora `referencia` es informativa: no se usa como clave de
    # sincronización ni tiene restricción de unicidad.
    referencia = Column(String, index=True, nullable=True)

    codigo = Column(String, nullable=True)

    ref_catastral = Column(String, nullable=True)

    # Enlace a la ficha en la web de la empresa
    # (PLAN_ENVIO_PROPIEDAD_COMPRADOR.md §4.1). Lo trae la ETL del CRM y se
    # puede corregir en el formulario. Es la única fuente del enlace: vacío =
    # la app no muestra enlace ni ofrece enviar la propiedad. Leer con
    # app/services/property_link.property_public_url.
    public_url = Column(String(500), nullable=True)

    title = Column(String, nullable=False) # referencia

    # Origen (PLAN_PROPIEDADES_OFF_MARKET.md D1): `PropertySource.CRM` (ETL o
    # formulario de siempre) u `OFF_MARKET` (sección Off-Market del admin).
    source = Column(String(12), nullable=False, default=PropertySource.CRM,
                    server_default=PropertySource.CRM)

    # Referencia interna de una off-market (§3.1): cinco dígitos, el prefijo de
    # la empresa (`companies.ref_prefix`) y una secuencia de 4 («10001»). Se
    # copia en `title` para que todo lo que pinta la referencia siga igual;
    # `referencia` queda NULL. Única por empresa. NULL en las del CRM.
    off_market_ref = Column(String(12), nullable=True)

    address = Column(String) #direccion

    city = Column(String) #poblacion

    property_type = Column(String, default="Casa") #tipo_inmueble

    business_type = Column(String, default="Venta") #operacion

    price = Column(Numeric) #precio

    status = Column(String, default=PropertyStatus.ACTIVE)

    description = Column(Text) #observaciones

    fair_price = Column(Numeric, nullable=True)

    market_entry_date = Column(DateTime, default=datetime.datetime.utcnow) #fecha_alta

    # Estado de conservación del inmueble (Nuevo, A reformar...).
    # No confundir con `status`, que es el estado comercial.
    estado_inmueble = Column(String, nullable=True)

    situacion = Column(String, nullable=True)

    pais = Column(String, nullable=True)

    zona = Column(String, nullable=True)

    cod_postal = Column(String(5), nullable=True)

    moneda = Column(String(3), nullable=False, default="EUR", server_default="EUR")

    m2_utiles = Column(Numeric(10, 2), nullable=True)

    m2_construidos = Column(Numeric(10, 2), nullable=True)

    # Superficie de la parcela según el CRM (PLAN_M2_PARCELA_ETL.md); 0 = no aplica.
    # En terrenos y solares suele ser la única informada
    m2_parcela = Column(Numeric(10, 2), nullable=True)

    planta = Column(String, nullable=True)

    num_dormitorios = Column(SmallInteger, nullable=True)

    num_banos_aseos = Column(SmallInteger, nullable=True)

    num_salones = Column(SmallInteger, nullable=True)

    num_terrazas = Column(SmallInteger, nullable=True)

    num_armarios = Column(SmallInteger, nullable=True)

    num_garaje_aparcam = Column(SmallInteger, nullable=True)

    num_ascensores = Column(SmallInteger, nullable=True)

    num_despachos = Column(SmallInteger, nullable=True)

    num_locales = Column(SmallInteger, nullable=True)

    llaves = Column(Text, nullable=True)

    mandato_acuerdo = Column(Text, nullable=True)

    fecha_alta = Column(Date, nullable=True)

    # Empresa propietaria del inmueble (MOYZA o MOES). Una propiedad
    # pertenece siempre a una sola empresa.
    company_id = Column(
        Integer,
        ForeignKey("companies.id"),
        nullable=False,
        index=True
    )

    client_id = Column(
        Integer,
        ForeignKey("clients.id")
    )

    agent_id = Column(
        Integer,
        ForeignKey("agents.id")
    )

    auto_send_report = Column(
        Boolean,
        default=False
    )

    # Marcas manuales del admin (PLAN_PROPIEDADES_MARCAS_GARAJE_CUOTAS.md D1,
    # `PropertyFlag`): el CRM no tiene estos datos y el ETL no las escribe.
    garage_optional = Column(Boolean, nullable=False, default=False, server_default="false")

    installment_sale = Column(Boolean, nullable=False, default=False, server_default="false")

    report_frequency = Column(
        String,
        nullable=True
    )

    report_day = Column(
        Integer,
        nullable=True
    )

    report_hour = Column(
        Integer,
        nullable=True
    )

    company = relationship(
        "Company",
        back_populates="properties"
    )

    client = relationship(
        "Client",
        back_populates="properties"
    )

    agent = relationship(
        "Agent",
        back_populates="properties"
    )

    interactions = relationship(
        "PropertyInteraction",
        backref="property"
    )

    visits = relationship(
        "PropertyVisit",
        back_populates="property"
    )

    # Revisión de la ficha por el captador (PLAN_REVISION_PROPIEDADES_NUEVAS.md
    # §4.1): una por propiedad; None = la app aún no la ha registrado
    review = relationship(
        "PropertyReview",
        back_populates="property",
        uselist=False,
        passive_deletes=True,
    )

    # Off-market (PLAN_PROPIEDADES_OFF_MARKET.md §3.2): datos extra y encargo
    # (1:1) y fotos/documentos. Solo las tiene una propiedad off-market; la
    # base borra las filas con la propiedad (ON DELETE CASCADE).
    details = relationship(
        "PropertyOffMarketDetail",
        back_populates="property",
        uselist=False,
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    files = relationship(
        "PropertyFile",
        back_populates="property",
        order_by="(PropertyFile.kind, PropertyFile.position, PropertyFile.id)",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    @property
    def is_off_market(self) -> bool:
        return self.source == PropertySource.OFF_MARKET

    # Fotos (en el orden de la galería) y documentos, filtrados de `files`
    # para que lo recién añadido en la sesión se vea sin recargar
    @property
    def photos(self) -> list:
        return sorted((f for f in self.files if f.kind == PropertyFileKind.PHOTO),
                      key=lambda f: (f.position or 0, f.id or 0))

    @property
    def documents(self) -> list:
        return sorted((f for f in self.files if f.kind == PropertyFileKind.DOCUMENT),
                      key=lambda f: (f.created_at is None, f.created_at, f.id or 0))

    @property
    def cover_photo(self):
        """La portada; si ninguna lo es, la primera foto; sin fotos, None."""
        photos = self.photos
        return next((f for f in photos if f.is_cover), photos[0] if photos else None)

    # -----------------------------------------------------------------
    # Disponibilidad: una propiedad es "No disponible" cuando su
    # estado_inmueble (texto libre) dice "No disponible", sin importar
    # mayúsculas ni espacios. Se sigue pudiendo visitar y proponer con su
    # aviso; las selecciones de trabajo la excluyen (`in_market_clause`).
    # -----------------------------------------------------------------

    NOT_AVAILABLE_STATE = "no disponible"

    @classmethod
    def not_available_clause(cls):
        """Condición SQL: la propiedad está marcada como No disponible."""
        return func.lower(func.trim(cls.estado_inmueble)) == cls.NOT_AVAILABLE_STATE

    @classmethod
    def available_clause(cls):
        """Condición SQL: la propiedad NO está marcada como No disponible."""
        return or_(cls.estado_inmueble.is_(None), ~cls.not_available_clause())

    @property
    def is_available(self):
        return (self.estado_inmueble or "").strip().lower() != self.NOT_AVAILABLE_STATE

    # -----------------------------------------------------------------
    # Reservada (PLAN_PROPIEDADES_RESERVADAS.md): dos vías y ninguna se
    # pierde (D2). El CRM manda «Reservado» en estado_inmueble (el status
    # sigue en Activa) y el admin puede poner a mano el estado comercial
    # `status` = Reservada. `is_available` no cambia (D5): solo dice si la
    # propiedad está marcada "No disponible".
    # -----------------------------------------------------------------

    RESERVED_STATE = "reservado"

    @classmethod
    def reserved_state_clause(cls):
        """Condición SQL: el CRM la da por reservada (estado_inmueble «Reservado»).

        Con `coalesce` para que negarla (`~`) no pierda las que no tienen
        estado_inmueble: en SQL, NOT NULL sigue siendo NULL.
        """
        return func.lower(func.trim(func.coalesce(cls.estado_inmueble, ""))) == cls.RESERVED_STATE

    @classmethod
    def reserved_clause(cls):
        """Condición SQL: reservada por el CRM o a mano (`status` Reservada, D2)."""
        return or_(cls.reserved_state_clause(), cls.status == PropertyStatus.RESERVED)

    @classmethod
    def in_market_clause(cls):
        """Condición SQL: ni No disponible ni reservada por ninguna de las dos vías.

        Es la de «Activas» y la de las selecciones de trabajo (informes
        automáticos, selector de informes y «sin actividad», D4). Mira también
        el `status` porque el selector de informes no filtra por él.
        """
        return and_(
            cls.available_clause(),
            ~cls.reserved_state_clause(),
            or_(cls.status.is_(None), cls.status != PropertyStatus.RESERVED),
        )

    @classmethod
    def is_reserved_state(cls, estado_inmueble, status) -> bool:
        """`reserved_clause` en Python, para filas sueltas que no son un `Property`."""
        return (estado_inmueble or "").strip().lower() == cls.RESERVED_STATE or status == PropertyStatus.RESERVED

    @property
    def is_reserved(self) -> bool:
        return self.is_reserved_state(self.estado_inmueble, self.status)

    # -----------------------------------------------------------------
    # Provincia (PLAN_PERFIL_UBICACION.md): no hay columna; se deduce de
    # los dos primeros dígitos del código postal español. Sin CP válido, o
    # si el país no es España (vacío cuenta como España), no hay provincia.
    # -----------------------------------------------------------------

    @property
    def provincia(self):
        return geo.provincia_for(self.pais, self.cod_postal)

    # Dirección para mostrar en la app: solo la calle, sin lo que sigue a la
    # primera coma (app/core/address.py). La completa sigue en `address`
    # (formulario, PDF, WhatsApp, buscadores).
    @property
    def street(self) -> str:
        return street_only(self.address)
