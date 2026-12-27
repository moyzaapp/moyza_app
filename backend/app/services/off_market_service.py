"""Alta y edición de propiedades off-market (PLAN_PROPIEDADES_OFF_MARKET.md §3.3, fase 1).

Una propiedad off-market es una fila normal de `properties` (D1) con
`source = 'off_market'` y `referencia = NULL` (la clave de la ETL del CRM: así
ni la toca ni la archiva), más sus datos extra y encargo en
`property_off_market_details`. Solo el admin las crea y edita (D5; lo
comprueban las rutas de la fase 2).

- `next_reference` (§3.1): cinco dígitos = `companies.ref_prefix` + secuencia
  de 4 («10001»), con `SELECT … FOR UPDATE` sobre la fila de la empresa;
  salta los números que coinciden con una `referencia` del CRM de la empresa.
  La referencia va en `off_market_ref` y en `title`.
- `find_or_create_owner` (D7): el propietario se elige de la lista
  (`client_id`, de la empresa) o se busca por teléfono canónico
  (`app.core.phone`) y, si no, por email; si existe en otra empresa se añade a
  la activa (regla de `clients/create`); si no existe, se crea.
- `create` (D4, D10): valida, crea la propiedad Activa con sus detalles y
  confirma. La revisión del captador queda `skipped` en la misma transacción
  (en su savepoint), para que el job `register_new_properties` no la recoja
  como pendiente entre el alta y ese paso. Ya confirmada: aviso «Inmueble
  off-market nuevo» a todos los agentes activos, también el captador (en su
  savepoint), y cruce con compradores (`property_match_service.match_property`,
  que lleva su propio commit y nunca lanza). Ninguno de esos pasos rompe el alta.
- `update`: mismos campos, `PropertyChangeLog` como el formulario de
  Propiedades; nunca cambia empresa, `source` ni referencia.

Errores de validación: `OffMarketError`, con un mensaje para el usuario y, si
son de campos, `field_errors` {campo del formulario: mensaje} para pintarlos
junto al campo (fase 2). Los nombres de campo son los del formulario
(`FIELD_LABELS`, `DETAIL_FIELD_LABELS`, `owner_*`, `agent_id`, `client_id`).
"""
import logging
import re
from collections import namedtuple
from datetime import date
from datetime import datetime
from decimal import Decimal
from decimal import InvalidOperation
from typing import Mapping
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core import geo
from app.core.constants import BusinessType
from app.core.constants import EnergyRating
from app.core.constants import ExteriorKind
from app.core.constants import FurnishedState
from app.core.constants import PropertyOrientation
from app.core.constants import PropertyReviewStatus
from app.core.constants import PropertySource
from app.core.constants import PropertyStatus
from app.core.fees import fees_error
from app.core.fees import fees_from_form
from app.core.fees import normalize_fees
from app.core.numbers import ES_DECIMAL_HINT
from app.core.numbers import ES_DECIMAL_PATTERN
from app.core.numbers import parse_es_decimal
from app.core.phone import PHONE_ERROR_MESSAGE
from app.core.phone import PhoneValidationError
from app.core.phone import canonical_phone
from app.core.phone import phone_from_form
from app.core.phone import storage_phone
from app.models.client import Client
from app.models.company import Company
from app.models.property import Property
from app.models.property_change_log import PropertyChangeLog
from app.models.property_off_market_detail import PropertyOffMarketDetail
from app.models.property_price_history import PropertyPriceHistory
from app.models.property_review import PropertyReview
from app.models.property_status_history import PropertyStatusHistory
from app.services.company_scope import add_to_company
from app.services.company_scope import get_agent_in_company
from app.services.company_scope import get_client_in_company
from app.web.utils.property_form import extract_fields

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Constantes
# ---------------------------------------------------------------------------

# Secuencia de 4 dígitos tras el dígito de empresa (§3.1)
SEQUENCE_DIGITS = 4
SEQUENCE_MAX = 10 ** SEQUENCE_DIGITS - 1

# Año de construcción admitido: de MIN_YEAR_BUILT al año en curso + YEAR_BUILT_AHEAD
# (obra nueva sobre plano)
MIN_YEAR_BUILT = 1500
YEAR_BUILT_AHEAD = 5

EXCLUSIVE_MONTHS_MAX = 120
HEATING_MAX = 100
OWNER_NAME_MAX = 200
AMOUNT_MAX = Decimal("99999999.99")  # Numeric(10, 2)

# Campos de `properties` que maneja el formulario off-market (nombre -> etiqueta).
# Los que no están aquí no los toca nunca: `company_id`, `source`,
# `off_market_ref`, `title`, `referencia`, `codigo`, `public_url`, `fecha_alta`
# (la fija el alta), los del informe automático…
FIELD_LABELS = {
    "property_type": "Tipo de inmueble",
    "business_type": "Operación",
    "price": "Precio",
    "moneda": "Moneda",
    "estado_inmueble": "Estado del inmueble",
    "situacion": "Situación",
    "m2_utiles": "M2 útiles",
    "m2_construidos": "M2 construidos",
    # Solo la etiqueta: el formulario off-market no la pide (PLAN_M2_PARCELA_ETL.md, D2.2)
    "m2_parcela": "M2 parcela",
    "planta": "Planta",
    "num_dormitorios": "Dormitorios",
    "num_banos_aseos": "Baños y aseos",
    "num_salones": "Salones",
    "num_terrazas": "Terrazas",
    "num_armarios": "Armarios",
    "num_garaje_aparcam": "Garaje / Aparcamiento",
    "num_ascensores": "Ascensores",
    "num_despachos": "Despachos",
    "num_locales": "Locales",
    "llaves": "Llaves",
    "mandato_acuerdo": "Mandato / Acuerdo",
    "ref_catastral": "Ref. catastral",
    "description": "Descripción",
    "address": "Dirección",
    "city": "Población",
    "zona": "Zona",
    "cod_postal": "Código postal",
    "pais": "País",
    "agent_id": "Agente",
    "client_id": "Propietario",
    "status": "Estado",
}

# Campos de `extract_fields` (formulario de Propiedades) que se reutilizan tal cual
_EXTRACTED = (
    "property_type", "business_type", "moneda", "estado_inmueble", "situacion", "m2_utiles", "m2_construidos",
    "planta", "num_dormitorios", "num_banos_aseos", "num_salones", "num_terrazas", "num_armarios",
    "num_garaje_aparcam", "num_ascensores", "num_despachos", "num_locales", "llaves", "mandato_acuerdo",
    "ref_catastral", "zona", "cod_postal", "pais",
)

DETAIL_FIELD_LABELS = {
    "year_built": "Año de construcción",
    "orientation": "Orientación",
    "heating": "Calefacción",
    "has_air_conditioning": "Aire acondicionado",
    "furnished": "Amueblado",
    "exterior": "Exterior / interior",
    "has_pool": "Piscina",
    "has_garden": "Jardín",
    "has_storage": "Trastero",
    "community_fee": "Gastos de comunidad (€/mes)",
    "ibi": "IBI (€/año)",
    "energy_rating": "Certificado energético",
    "fees": "Honorarios",
    "exclusive": "Exclusiva",
    "exclusive_months": "Meses de exclusiva",
    "internal_notes": "Notas internas",
}

# Encargo y notas internas: solo los ve el admin (D8). La ficha quita estos campos
# del «Historial de cambios» para un agente (routes/properties.property_detail)
ADMIN_ONLY_DETAIL_FIELDS = frozenset({"fees", "exclusive", "exclusive_months", "internal_notes"})

_BOOLEAN_DETAILS = ("has_air_conditioning", "has_pool", "has_garden", "has_storage", "exclusive")
_TRUE = {"1", "true", "on", "si", "sí", "yes", "y"}
_FALSE = {"0", "false", "off", "no", "n"}

# D10: obligatorios (además de agente y propietario)
REQUIRED = ("property_type", "business_type", "price", "address", "city", "cod_postal", "m2_construidos",
            "num_dormitorios", "num_banos_aseos", "description")

REQUIRED_MESSAGES = {
    "property_type": "Elige el tipo de inmueble",
    "business_type": "Elige la operación",
    "price": "Escribe el precio",
    "address": "Escribe la dirección",
    "city": "Escribe la población",
    "cod_postal": "Escribe el código postal",
    "m2_construidos": "Escribe los m² construidos",
    "num_dormitorios": "Indica los dormitorios",
    "num_banos_aseos": "Indica los baños",
    "description": "Escribe la descripción",
}

CP_PATTERN = re.compile(r"\d{5}")
# Decimal "de máquina" (lo que envía un <input type="number">): 1234 o 1234.5
_MACHINE_DECIMAL = re.compile(r"\d+(?:\.\d{1,2})?")


class OffMarketError(ValueError):
    """Error de validación del alta o la edición off-market.

    `message`: texto para el flash o la cabecera del formulario.
    `field_errors`: {campo del formulario: mensaje} para pintar junto a cada campo.
    """

    def __init__(self, message: str, field_errors: Optional[Mapping[str, str]] = None):
        super().__init__(message)
        self.message = message
        self.field_errors = dict(field_errors or {})


def _raise_fields(errors: dict):
    if len(errors) == 1:
        message = next(iter(errors.values()))
    else:
        message = f"Revisa los {len(errors)} campos marcados."
    raise OffMarketError(message, errors)


# ---------------------------------------------------------------------------
# Referencia interna (§3.1)
# ---------------------------------------------------------------------------

def next_reference(db: Session, company) -> str:
    """Siguiente referencia off-market de la empresa: «10001», «10002»… (MOYZA), «20001»… (MOES).

    Bloquea la fila de la empresa (`SELECT … FOR UPDATE`) hasta el commit de
    quien llama, para que dos altas a la vez no saquen el mismo número. La
    secuencia sigue a la mayor `off_market_ref` de la empresa (no rellena
    huecos) y salta los números que coinciden con una `referencia` del CRM de
    la empresa. `OffMarketError` si la empresa no tiene prefijo, si el prefijo
    no es de un dígito o si se agota la secuencia.
    """
    company_id = getattr(company, "id", company)
    locked = db.query(Company).filter(Company.id == company_id).with_for_update().one()
    prefix = locked.ref_prefix
    if prefix is None:
        raise OffMarketError(
            f"{locked.name} no tiene prefijo de referencia off-market: no se pueden dar de alta "
            "propiedades off-market en esta empresa."
        )
    if not 1 <= prefix <= 9:
        raise OffMarketError(f"El prefijo de referencia de {locked.name} ({prefix}) debe ser un único dígito del 1 al 9.")

    head = str(prefix)
    length = 1 + SEQUENCE_DIGITS

    def in_range(column):
        return (func.length(column) == length) & column.like(f"{head}%")

    own_refs = {
        ref for (ref,) in
        db.query(Property.off_market_ref)
        .filter(Property.company_id == company_id, in_range(Property.off_market_ref))
    }
    crm_refs = {
        ref for (ref,) in
        db.query(func.trim(Property.referencia))
        .filter(Property.company_id == company_id, in_range(func.trim(Property.referencia)))
    }
    used_numbers = [int(ref[1:]) for ref in own_refs if ref[1:].isdigit()]
    number = max(used_numbers, default=0) + 1
    while number <= SEQUENCE_MAX:
        candidate = f"{head}{number:0{SEQUENCE_DIGITS}d}"
        if candidate not in crm_refs and candidate not in own_refs:
            return candidate
        number += 1
    raise OffMarketError(
        f"Se han agotado las referencias off-market de {locked.name} ({head}0001–{head}{SEQUENCE_MAX})."
    )


# ---------------------------------------------------------------------------
# Propietario (D7)
# ---------------------------------------------------------------------------

OwnerMatch = namedtuple("OwnerMatch", "client name phone email")


def _clean(value) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def find_owner_by_phone(db: Session, phone) -> Optional[Client]:
    """Cliente con ese teléfono (número completo, canónico), de cualquier empresa, o None.

    Los teléfonos de clientes están en texto libre: se comparan en Python con
    `phone_lookup_service.phone_candidates` (admite dos números en el mismo
    campo), como «Consultar teléfono». Con varios, el de id más bajo.
    Sirve también al aviso «ya existe» del formulario (fase 2).
    """
    from app.services.phone_lookup_service import phone_candidates

    target = canonical_phone(phone)
    if not target:
        return None
    for client_id, stored in db.query(Client.id, Client.phone).order_by(Client.id):
        if target in phone_candidates(stored):
            return db.get(Client, client_id)
    return None


def _owner_phone(data: Mapping) -> Optional[str]:
    """Teléfono del propietario en el formato guardado, o None si no viene.

    Admite los campos del selector con prefijo (`owner_phone_country_code`,
    `owner_phone_number`, `owner_phone_country_code_other`, `phone_macros.html`)
    o un valor ya compuesto en `owner_phone`. PhoneValidationError si no vale.
    """
    if data.get("owner_phone_number") is not None or data.get("owner_phone_country_code") is not None:
        return phone_from_form(data.get("owner_phone_country_code"), data.get("owner_phone_number"),
                               other_code=data.get("owner_phone_country_code_other"))
    raw = _clean(data.get("owner_phone"))
    if raw is None:
        return None
    phone = storage_phone(raw)
    if phone is None:
        raise PhoneValidationError()
    return phone


def _match_owner(db: Session, company, data: Mapping):
    """(OwnerMatch, errores) sin escribir nada.

    - `client_id`: el propietario elegido de la lista; tiene que ser de la empresa.
    - Si no, teléfono obligatorio: se busca por teléfono y luego por email
      (el email es único en `clients`: si ya existe hay que reutilizarlo);
      sin coincidencia, nombre obligatorio para crearlo.
    """
    errors = {}
    client_id = _clean(data.get("client_id"))
    if client_id is not None:
        client = None
        if client_id.isdigit():
            client = get_client_in_company(db, int(client_id), company.id)
        if client is None:
            errors["client_id"] = f"El propietario seleccionado no pertenece a {company.name}"
        return OwnerMatch(client, None, None, None), errors

    try:
        phone = _owner_phone(data)
    except PhoneValidationError as error:
        errors["owner_phone"] = str(error) or PHONE_ERROR_MESSAGE
        phone = None
    else:
        if phone is None:
            errors["owner_phone"] = "Escribe el teléfono del propietario o elige uno de la lista"
    email = _clean(data.get("owner_email"))
    if email is not None and ("@" not in email or len(email) > 255):
        errors["owner_email"] = "Revisa el email del propietario"
        email = None
    name = _clean(data.get("owner_name"))

    client = find_owner_by_phone(db, phone) if phone else None
    if client is None and email:
        client = db.query(Client).filter(func.lower(Client.email) == email.lower()).first()
    if client is None and phone and not name:
        errors["owner_name"] = "Escribe el nombre del propietario"
    if name is not None and len(name) > OWNER_NAME_MAX:
        errors["owner_name"] = f"El nombre no puede pasar de {OWNER_NAME_MAX} caracteres"
    return OwnerMatch(client, name, phone, email), errors


def _apply_owner(db: Session, company, match: OwnerMatch):
    """(cliente, creado): reutiliza el existente (añadiéndolo a la empresa si
    hace falta, como `clients/create`) o crea uno nuevo en la empresa. Sin commit."""
    if match.client is not None:
        if add_to_company(db, match.client, company.id):
            logger.info("Propietario %s añadido a %s desde el alta off-market", match.client.id, company.code)
        return match.client, False
    client = Client(name=match.name, phone=match.phone, email=match.email, status="Activo")
    db.add(client)
    add_to_company(db, client, company.id)
    db.flush()
    return client, True


def find_or_create_owner(db: Session, company, data: Mapping):
    """Propietario del formulario off-market: `(cliente, creado)` (D7).

    `data`: `client_id` (elegido de la lista) o `owner_phone` (o los campos
    del selector con prefijo) + `owner_name` y `owner_email` opcional.
    Existente (por teléfono canónico o, si no, por email) -> se reutiliza y,
    si es de otra empresa, se añade a esta; si no, se crea en esta empresa.
    `OffMarketError` con `field_errors` si faltan datos. Sin commit (flush).
    """
    match, errors = _match_owner(db, company, data)
    if errors:
        _raise_fields(errors)
    return _apply_owner(db, company, match)


# ---------------------------------------------------------------------------
# Lectura del formulario
# ---------------------------------------------------------------------------

def _decimal(value) -> Decimal:
    """Importe escrito en formato español («120.000», «2.500,50») o de máquina
    («120000.5», lo que manda un input numérico). ValueError si no es ninguno."""
    raw = str(value).strip().replace(" ", "").replace("€", "")
    if ES_DECIMAL_PATTERN.fullmatch(raw):
        return parse_es_decimal(raw)
    if _MACHINE_DECIMAL.fullmatch(raw):
        return Decimal(raw)
    raise ValueError(ES_DECIMAL_HINT)


def _amount(form, name, label, errors, positive=False) -> Optional[Decimal]:
    raw = _clean(form.get(name))
    if raw is None:
        return None
    try:
        number = _decimal(raw)
    except (ValueError, InvalidOperation):
        errors[name] = f"{label}: {ES_DECIMAL_HINT}"
        return None
    if number < 0 or (positive and number == 0):
        errors[name] = f"{label} debe ser mayor que cero" if positive else f"{label} no puede ser negativo"
        return None
    if number > AMOUNT_MAX:
        errors[name] = f"{label} es demasiado grande"
        return None
    return number


def _boolean(form, name, errors) -> Optional[bool]:
    raw = _clean(form.get(name))
    if raw is None:
        return None
    value = raw.lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    errors[name] = f"{DETAIL_FIELD_LABELS[name]}: elige Sí o No"
    return None


def _integer(form, name, label, errors, low, high) -> Optional[int]:
    raw = _clean(form.get(name))
    if raw is None:
        return None
    try:
        number = int(raw)
    except ValueError:
        errors[name] = f"{label} debe ser un número entero"
        return None
    if not low <= number <= high:
        errors[name] = f"{label} debe estar entre {low} y {high}"
        return None
    return number


def _choice(form, name, choices_cls, errors) -> Optional[str]:
    raw = _clean(form.get(name))
    if raw is None:
        return None
    if not choices_cls.is_valid(raw):
        errors[name] = f"{DETAIL_FIELD_LABELS[name]}: opción no válida"
        return None
    return raw


def _field_key(message: str) -> Optional[str]:
    """Campo al que se refiere un mensaje de `extract_fields` («Dormitorios debe ser…»)."""
    from app.web.utils import property_form as pf

    all_labels = {**pf.TEXT_FIELDS, **{k: v[0] for k, v in pf.LIMITED_TEXT_FIELDS.items()},
                  **pf.DECIMAL_FIELDS, **pf.COUNT_FIELDS, **pf.DATE_FIELDS}
    for name, label in sorted(all_labels.items(), key=lambda item: -len(item[1])):
        if message.startswith(label):
            return name
    return None


def parse_form(form: Mapping) -> tuple:
    """(valores de `properties`, valores de detalles, errores) del formulario off-market.

    No mira la base: agente y propietario los valida `create` / `update`.
    Obligatorios (D10), CP de 5 dígitos en España, números y enumeraciones;
    la población con su grafía oficial (`normalize_city`) y el país vacío
    como España. Un campo ausente o vacío queda en None (se puede limpiar).
    """
    errors = {}

    extracted, extract_errors = extract_fields(form)
    for message in extract_errors:
        errors.setdefault(_field_key(message) or "form", message)
    values = {name: extracted.get(name) for name in _EXTRACTED}

    # Tipo y operación son obligatorios: `extract_fields` les pone un valor por
    # defecto si llegan vacíos, así que se mira el formulario tal cual
    for name in ("property_type", "business_type"):
        if _clean(form.get(name)) is None:
            errors[name] = REQUIRED_MESSAGES[name]
    if "business_type" not in errors and not BusinessType.is_valid(values["business_type"]):
        errors["business_type"] = "Elige Venta o Alquiler"

    values["price"] = _amount(form, "price", "Precio", errors, positive=True)
    values["address"] = _clean(form.get("address"))
    values["city"] = geo.normalize_city(form.get("city")) or None
    values["description"] = _clean(form.get("description"))
    values["pais"] = geo.normalize_country(values["pais"])
    # Marcas manuales «Garaje opcional» / «Venta por cuotas» (casillas del
    # subapartado «Marcas de la app»; sin marcar = False, como el modal de
    # Propiedades; PLAN_PROPIEDADES_FORMULARIO_EDITAR.md D4)
    from app.web.routes.properties import flag_values_from_form
    values.update(flag_values_from_form(form))

    for name in REQUIRED:
        if values.get(name) is None and name not in errors:
            errors[name] = REQUIRED_MESSAGES[name]

    cp = values.get("cod_postal")
    if cp is not None and "cod_postal" not in errors and geo.is_spain(values["pais"]) and not CP_PATTERN.fullmatch(cp):
        errors["cod_postal"] = "El código postal debe tener 5 dígitos"
    if values.get("m2_construidos") is not None and values["m2_construidos"] <= 0 and "m2_construidos" not in errors:
        errors["m2_construidos"] = "Los m² construidos deben ser mayores que cero"

    # --- Detalles (D8, D9) ---
    details = {
        "year_built": _integer(form, "year_built", DETAIL_FIELD_LABELS["year_built"], errors,
                               MIN_YEAR_BUILT, date.today().year + YEAR_BUILT_AHEAD),
        "orientation": _choice(form, "orientation", PropertyOrientation, errors),
        "furnished": _choice(form, "furnished", FurnishedState, errors),
        "exterior": _choice(form, "exterior", ExteriorKind, errors),
        "energy_rating": _choice(form, "energy_rating", EnergyRating, errors),
        "community_fee": _amount(form, "community_fee", DETAIL_FIELD_LABELS["community_fee"], errors),
        "ibi": _amount(form, "ibi", DETAIL_FIELD_LABELS["ibi"], errors),
        "exclusive_months": _integer(form, "exclusive_months", DETAIL_FIELD_LABELS["exclusive_months"], errors,
                                     1, EXCLUSIVE_MONTHS_MAX),
        "internal_notes": _clean(form.get("internal_notes")),
    }
    for name in _BOOLEAN_DETAILS:
        details[name] = _boolean(form, name, errors)

    heating = _clean(form.get("heating"))
    if heating is not None and len(heating) > HEATING_MAX:
        errors["heating"] = f"Calefacción: como mucho {HEATING_MAX} caracteres"
        heating = None
    details["heating"] = heating

    fees = fees_from_form(form, "fees", "fees_unit")
    if fees:
        error = fees_error(fees)
        if error:
            errors["fees"] = error
            fees = None
        else:
            fees = normalize_fees(fees)
    details["fees"] = fees or None

    # Los meses solo tienen sentido con exclusiva
    if details["exclusive"] is not True:
        details["exclusive_months"] = None
        errors.pop("exclusive_months", None)

    return values, details, errors


def _agent_errors(db: Session, company, agent_id_raw, current_agent_id=None):
    """(agente, errores): de la empresa y activo (un agente de baja solo puede
    seguir como captador de lo que ya tenía, PLAN_BAJA_USUARIOS.md §4.3)."""
    raw = _clean(agent_id_raw)
    if raw is None:
        return None, {"agent_id": "Elige el agente captador"}
    agent = get_agent_in_company(db, int(raw), company.id) if raw.isdigit() else None
    if agent is None:
        return None, {"agent_id": f"El agente seleccionado no pertenece a {company.name}"}
    if agent.is_active is False and agent.id != current_agent_id:
        return None, {"agent_id": f"{agent.name} está dado de baja y no puede ser el captador"}
    return agent, {}


# ---------------------------------------------------------------------------
# Alta (D4)
# ---------------------------------------------------------------------------

def off_market_notice_title(prop) -> str:
    company_name = prop.company.name if prop.company is not None else "otra empresa"
    return f"Inmueble off-market nuevo en {company_name} · {prop.title}"


def create(db: Session, company, user, form: Mapping, now: Optional[datetime] = None) -> Property:
    """Da de alta una propiedad off-market en `company` (la activa del admin, D3).

    Valida todo antes de escribir (OffMarketError con `field_errors`), saca la
    referencia, crea o reutiliza el propietario y crea la propiedad Activa con
    sus detalles. La revisión queda `skipped` en la misma transacción (D4: no
    pasa por la revisión del captador). Tras el commit, aviso a todos los
    agentes (también el captador) y cruce con compradores; ninguno rompe el alta.
    """
    now = now or datetime.utcnow()
    try:
        values, details, errors = parse_form(form)
        agent, agent_errors = _agent_errors(db, company, form.get("agent_id"))
        errors.update(agent_errors)
        owner, owner_errors = _match_owner(db, company, form)
        errors.update(owner_errors)
        if errors:
            _raise_fields(errors)

        reference = next_reference(db, company)
        client, _created = _apply_owner(db, company, owner)

        prop = Property(
            source=PropertySource.OFF_MARKET,
            off_market_ref=reference,
            title=reference,
            referencia=None,
            status=PropertyStatus.ACTIVE,
            market_entry_date=now,
            fecha_alta=now.date(),
            company_id=company.id,
            agent_id=agent.id,
            client_id=client.id,
            **values,
        )
        prop.details = PropertyOffMarketDetail(created_by=getattr(user, "id", None), created_at=now, **details)
        db.add(prop)
        db.flush()

        # Revisión `skipped` en la misma transacción: si el job la viera sin
        # fila entre el commit y este paso, la registraría como pendiente
        try:
            with db.begin_nested():
                db.add(PropertyReview(property_id=prop.id, agent_id=prop.agent_id,
                                      status=PropertyReviewStatus.SKIPPED, rounds=0, created_at=now))
        except Exception:
            logger.exception("No se pudo marcar sin revisión la propiedad off-market %s", prop.id)

        db.commit()
    except Exception:
        db.rollback()
        raise

    logger.info("Propiedad off-market %s creada en %s (id %s)", reference, company.code, prop.id)
    _after_create(db, prop, user, now)
    return prop


def _after_create(db: Session, prop: Property, user, now: datetime) -> None:
    """Aviso «Inmueble off-market nuevo» y cruce con compradores (ya confirmada el alta)."""
    from app.services import property_review_service

    try:
        with db.begin_nested():
            property_review_service.notify_new_property_to_all(
                db, prop, now=now, actor=user, include_captador=True, title=off_market_notice_title(prop))
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("No se pudo avisar a los agentes de la propiedad off-market %s", prop.id)

    # `match_property` confirma lo suyo y nunca lanza (deshace y deja log); el
    # `try` cubre un fallo inesperado antes de entrar
    try:
        from app.services import property_match_service
        property_match_service.match_property(db, prop, now, actor=user)
    except Exception:
        db.rollback()
        logger.exception("No se pudieron cruzar compradores con la propiedad off-market %s", prop.id)


# ---------------------------------------------------------------------------
# Edición
# ---------------------------------------------------------------------------

def _display(name: str, value) -> str:
    """Valor legible de un campo de detalles para el log de cambios."""
    if value is None or value == "":
        return ""
    if isinstance(value, bool):
        return "Sí" if value else "No"
    if name == "orientation":
        return PropertyOrientation.label(value)
    if name == "furnished":
        return FurnishedState.label(value)
    if name == "exterior":
        return ExteriorKind.label(value)
    if name == "energy_rating":
        return EnergyRating.label(value)
    return str(value).strip()


def _same(old, new) -> bool:
    if isinstance(old, (int, float, Decimal)) and not isinstance(old, bool) and new is not None \
            and not isinstance(new, bool):
        try:
            return Decimal(str(old)) == Decimal(str(new))
        except InvalidOperation:
            pass
    return _display("", old) == _display("", new)


def update(db: Session, prop: Property, form: Mapping, user, now: Optional[datetime] = None) -> Property:
    """Edita una propiedad off-market con los mismos campos que el alta.

    Nunca cambia `company_id`, `source`, `off_market_ref`, `title` ni
    `referencia`. Cliente y captador tienen que ser de la empresa de la
    propiedad. `status` es opcional (si llega, se valida y queda en el
    historial de estados). Precio y estado al historial de siempre y cada
    campo cambiado a `PropertyChangeLog` (como `update_property`).
    """
    from app.web.routes.properties import _build_change_logs

    now = now or datetime.utcnow()
    if prop is None or not prop.is_off_market:
        raise OffMarketError("Solo se pueden editar aquí las propiedades off-market.")
    company = prop.company
    user_id = getattr(user, "id", None)

    try:
        values, details, errors = parse_form(form)
        agent, agent_errors = _agent_errors(db, company, form.get("agent_id"), current_agent_id=prop.agent_id)
        errors.update(agent_errors)
        owner, owner_errors = _match_owner(db, company, form)
        errors.update(owner_errors)
        status = _clean(form.get("status"))
        if status is not None and not PropertyStatus.is_valid(status):
            errors["status"] = "Estado de propiedad no válido"
        if errors:
            _raise_fields(errors)

        client, _created = _apply_owner(db, company, owner)
        new_values = {**values, "agent_id": agent.id, "client_id": client.id}
        if status is not None:
            new_values["status"] = status

        old_price, old_status = prop.price, prop.status
        logs = [log for log in _build_change_logs(prop, new_values, user_id, db)
                if not _same(getattr(prop, log.field_name, None), new_values[log.field_name])]
        for log in logs:
            log.field_label = FIELD_LABELS.get(log.field_name, log.field_label)
        for name, value in new_values.items():
            setattr(prop, name, value)

        detail = prop.details
        if detail is None:
            detail = PropertyOffMarketDetail(created_by=user_id, created_at=now)
            prop.details = detail
        for name, value in details.items():
            old = getattr(detail, name, None)
            if not _same(old, value):
                logs.append(PropertyChangeLog(
                    property_id=prop.id,
                    field_name=name,
                    field_label=DETAIL_FIELD_LABELS[name],
                    old_value=_display(name, old) or None,
                    new_value=_display(name, value) or None,
                    changed_by_id=user_id,
                ))
            setattr(detail, name, value)
        detail.updated_at = now

        if old_price is None or Decimal(str(old_price)) != values["price"]:
            db.add(PropertyPriceHistory(property_id=prop.id, old_price=old_price, new_price=values["price"],
                                        reason="Actualización manual"))
        if status is not None and old_status != status:
            db.add(PropertyStatusHistory(property_id=prop.id, old_status=old_status, new_status=status,
                                         changed_by=user_id))
        for log in logs:
            db.add(log)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return prop
