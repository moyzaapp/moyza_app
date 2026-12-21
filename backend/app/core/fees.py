"""
Honorarios en importe o porcentaje (PLAN_CEDER_COMPRADORES.md §2,
PLAN_VISITAS_INDICATIVO_HONORARIOS.md §2.2).

Formato guardado (columnas `property_visits.purchase_fees` y
`acquisitions.fees`): "2500" son euros (también los valores antiguos, que eran
solo dígitos) y "2,5%" un porcentaje; sin separador de miles y con coma si hay
decimales. Los valores nuevos se guardan con `normalize_fees`.

Lo usan las visitas (`PropertyVisit` y `routes/visits.py` delegan aquí sin
cambiar su API) y las captaciones (PLAN_CAPTACIONES.md §4.4), para que los dos
documentos escriban y lean los honorarios con la misma regla.

Copia literal del módulo de la rama `90-agregar-pestaña-de-captaciones`
(PLAN_PROPIEDADES_OFF_MARKET.md §3.2): aquí lo usan los honorarios del encargo
off-market (`property_off_market_details.fees`). En esta rama las visitas aún
tienen su propia copia de estas reglas (`routes/visits.py`,
`PropertyVisit.normalize_purchase_fees`); al mezclar captaciones, el archivo
es el mismo y la delegación de visitas llega con esa rama.
"""
import re
from decimal import Decimal

from app.core.numbers import format_es_decimal, parse_es_decimal

# Importe o porcentaje: dígitos con separadores opcionales y '%' final si es
# porcentaje (2500, 2.500, 2500,50, 2%, 2,5%). La regla de los separadores
# (coma decimal, punto de miles) la comprueba `fees_error`
FEES_PATTERN = re.compile(r"\d[\d.,]*%?")


def clean_fees(value) -> str:
    """Deja el importe o el porcentaje: quita '€', '+ IVA' y espacios que algunos
    agentes escriben y conserva el '%' ("2 % + IVA" -> "2%")."""
    if not value:
        return ""
    return re.sub(r"(?i)iva|€|\+|\s", "", value)


def normalize_fees(value) -> str:
    """Honorarios limpios en el formato guardado: sin separador de miles y
    con coma si hay decimales ("2.500,50" -> "2500,5"; "2,50%" -> "2,5%").
    ValueError si el número no sigue la regla española."""
    clean = clean_fees(value)
    if not clean:
        return ""
    amount = format_es_decimal(parse_es_decimal(clean.rstrip("%")), thousands=False)
    return amount + ("%" if clean.endswith("%") else "")


def fees_error(value: str):
    """Mensaje de error de unos honorarios ya limpios, o None si son válidos.

    Regla española: coma para los decimales, punto solo para los miles; "1.2"
    se rechaza por ambiguo. Un porcentaje va de 0 a 100.
    """
    if not FEES_PATTERN.fullmatch(value):
        return "Los honorarios deben ser solo el importe o el porcentaje (ej: 2500 o 2,5)"
    try:
        number = parse_es_decimal(value.rstrip("%"))
    except ValueError as error:
        return f"Revisa los honorarios: {error}"
    if value.endswith("%") and not 0 <= number <= 100:
        return "El porcentaje de honorarios debe estar entre 0 y 100"
    return None


def fees_from_form(form, field: str, unit_field: str) -> str:
    """Honorarios del formulario limpios, con el signo: "2500" (euros) o "2,5%".

    El selector `unit_field` ('€' por defecto o '%') pone el signo; si quien
    rellena escribe el '%' en el propio campo también vale. Antes de guardar
    se validan con `fees_error` y se normalizan con `normalize_fees`.
    """
    value = clean_fees(form.get(field))
    if value and form.get(unit_field) == "%" and not value.endswith("%"):
        value += "%"
    return value


def fees_unit(value) -> str:
    """Unidad de unos honorarios guardados para el selector: '€' o '%'."""
    return "%" if clean_fees(value).endswith("%") else "€"


def fees_value(value) -> Decimal | None:
    """Importe o porcentaje como Decimal, o None si está vacío o es un valor
    antiguo que no sigue la regla española ("1.2")."""
    raw = clean_fees(value).rstrip("%")
    try:
        return parse_es_decimal(raw, max_decimals=6) if raw else None
    except ValueError:
        return None


def fees_amount(value) -> str:
    """Honorarios sin signo para el input del formulario ("2500", "2,5",
    "2500,5"; sin puntos de miles para que se edite cómodo). Un valor antiguo
    no interpretable sale tal cual."""
    number = fees_value(value)
    if number is None:
        return clean_fees(value).rstrip("%")
    return format_es_decimal(number, thousands=False)


def fees_display(value) -> str | None:
    """Honorarios para documentos en formato español: '2.500 € + IVA',
    '2.500,50 € + IVA' o '2,5 % + IVA'; None si están vacíos. Un valor antiguo
    no interpretable se muestra tal cual con su signo."""
    amount = fees_amount(value)
    if not amount:
        return None
    unit = fees_unit(value)
    number = fees_value(value)
    if number is not None:
        amount = format_es_decimal(number, pad=(unit == "€"))
    return f"{amount} {unit} + IVA"
