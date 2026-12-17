"""Situación económica del comprador (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §B,
PLAN_SITUACION_ECONOMICA_NOMINA_EDAD.md y PLAN_OTRO_COMPRADOR_SELECT_VIVIENDA.md).

Datos de la persona en `buyer_finances` (1:1 con `buyers`), todos opcionales:
del comprador contrato, nómina (€/mes), nº de pagas (12/14) y edad (18..70);
ahorro, «Al contado» (Sí/No), financiación, «Vivienda» (primera / segunda),
préstamos (+ detalle); «Otro comprador» (Sin indicar / No / Sí) y, solo con
«Sí», su nombre, teléfono, contrato, nómina, pagas y edad; y notas. NO entran
en el cruce de propiedades: `buyer_matching` no importa este módulo ni lee la
tabla.

Se rellenan en el bloque plegado «Situación económica (opcional)» del
formulario del perfil (`components/search_profile_form.html`), con nombres
`fin_*` para no chocar con los del perfil, y se guardan en el mismo POST
(`store_from_form`). El bloque lleva el campo oculto `fin_form`: sin él (un
formulario que no pinta el bloque, o el fieldset del modal desactivado) no se
toca nada, para no vaciar los datos guardados por error.

Vaciar: si el formulario llega con todo vacío y el comprador ya tenía fila, se
vacían sus campos (la fila se conserva con su `created_at`; `has_data` dice si
hay algo que mostrar). Si no tenía fila, no se crea.
"""
from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy.orm import Session

from app.core.constants import (AGE_MAX, AGE_MIN, CashPreference, CoBuyerPreference, ContractType, FinancingStatus,
                                HomePurpose, LoansPreference, PaymentsCount)
from app.core.phone import phone_display, storage_phone
from app.models.buyer import Buyer
from app.models.buyer_finance import BuyerFinance
from app.web.template_env import eur

# Campo oculto que dice que el formulario trae el bloque económico
FORM_MARKER = "fin_form"

# Columnas de la tabla que se editan desde el formulario (nombre del campo = `fin_` + columna)
FIELDS = (
    "co_buyer_name", "co_buyer_phone", "savings", "contract", "co_buyer_contract",
    "salary", "payments", "age", "co_buyer_salary", "co_buyer_payments", "co_buyer_age",
    "financing", "has_loans", "loans_detail", "pays_cash", "notes", "has_co_buyer", "home_purpose",
)
AMOUNT_FIELDS = ("savings", "salary", "co_buyer_salary")
# Todo lo del otro comprador: se descarta si «Otro comprador» no es «Sí»
# (PLAN_OTRO_COMPRADOR_SELECT_VIVIENDA.md, decisión 2)
CO_BUYER_FIELDS = ("co_buyer_name", "co_buyer_phone", "co_buyer_contract", "co_buyer_salary",
                   "co_buyer_payments", "co_buyer_age")
# Importes: hasta 999.999.999 € (evita valores absurdos por un error de tecleo)
MAX_AMOUNT = 999_999_999


def form_name(field: str) -> str:
    return f"fin_{field}"


def _text(value) -> Optional[str]:
    text = str(value or "").strip()
    return text or None


def _amount(value) -> Optional[Decimal]:
    """Importe entero en euros (>= 0); vacío, negativo o no numérico -> None."""
    text = _text(value)
    if text is None:
        return None
    try:
        number = round(float(text.replace(",", ".")))
    except (TypeError, ValueError, OverflowError):
        return None
    if number < 0 or number > MAX_AMOUNT:
        return None
    return Decimal(number)


def _choice(value, valid) -> Optional[str]:
    text = _text(value)
    return text if text is not None and valid(text) else None


def _payments(value) -> Optional[int]:
    """Nº de pagas: 12 o 14; otro valor -> None (sin indicar)."""
    text = _text(value)
    return int(text) if text in PaymentsCount.values() else None


def _age(value) -> Optional[int]:
    """Edad entera entre AGE_MIN y AGE_MAX; fuera de rango o no numérica -> None."""
    text = _text(value)
    if text is None or not text.isdigit():
        return None
    age = int(text)
    return age if AGE_MIN <= age <= AGE_MAX else None


def parse_cash(value) -> Optional[bool]:
    """«Al contado»: "yes" -> True, "no" -> False, otro -> None (sin indicar)."""
    return {CashPreference.YES: True, CashPreference.NO: False}.get(_text(value) or "")


def parse_co_buyer(value) -> Optional[bool]:
    """«Otro comprador»: "yes" -> True, "no" -> False, otro -> None (sin indicar)."""
    return {CoBuyerPreference.YES: True, CoBuyerPreference.NO: False}.get(_text(value) or "")


def parse_loans(value) -> Optional[bool]:
    """«Préstamos»: "yes" -> True, "no" -> False, otro -> None (sin indicar)."""
    return {LoansPreference.YES: True, LoansPreference.NO: False}.get(_text(value) or "")


def loans_value(finance: Optional[BuyerFinance]) -> str:
    """Valor del select «Préstamos» para un registro guardado."""
    if finance is None or finance.has_loans is None:
        return LoansPreference.ANY
    return LoansPreference.YES if finance.has_loans else LoansPreference.NO


def form_has_finance(form) -> bool:
    """¿Trae el formulario el bloque «Situación económica»?"""
    return form is not None and form.get(FORM_MARKER) is not None


def values_from_form(form) -> Optional[dict]:
    """Valores limpios del bloque económico, o None si todo va vacío.

    - Importes enteros >= 0 (`savings`, nóminas); pagas 12|14; edad 18..70.
    - Contratos, financiación y vivienda solo con valores válidos.
    - Préstamos: «No tiene» vacía el detalle.
    - Otro comprador: nombre, teléfono, contrato, nómina, pagas y edad solo
      con «Otro comprador» = «Sí»; con «No» o sin indicar se descartan
      todos (el JS los oculta).
    """
    get = (lambda field: form.get(form_name(field)))
    values = {
        "co_buyer_name": _text(get("co_buyer_name")),
        "co_buyer_phone": None,
        "savings": _amount(get("savings")),
        "contract": _choice(get("contract"), ContractType.is_valid),
        "co_buyer_contract": _choice(get("co_buyer_contract"), ContractType.is_valid),
        "salary": _amount(get("salary")),
        "payments": _payments(get("payments")),
        "age": _age(get("age")),
        "co_buyer_salary": _amount(get("co_buyer_salary")),
        "co_buyer_payments": _payments(get("co_buyer_payments")),
        "co_buyer_age": _age(get("co_buyer_age")),
        "financing": _choice(get("financing"), FinancingStatus.is_valid),
        "has_loans": parse_loans(get("has_loans")),
        "loans_detail": _text(get("loans_detail")),
        "pays_cash": parse_cash(get("pays_cash")),
        "notes": _text(get("notes")),
        "has_co_buyer": parse_co_buyer(get("has_co_buyer")),
        "home_purpose": _choice(get("home_purpose"), HomePurpose.is_valid),
    }
    phone = _text(get("co_buyer_phone"))
    # Formato guardado como el del comprador si es utilizable; si no, tal cual
    values["co_buyer_phone"] = (storage_phone(phone) or phone) if phone else None
    if values["has_loans"] is False:
        values["loans_detail"] = None
    if values["has_co_buyer"] is not True:
        for field in CO_BUYER_FIELDS:
            values[field] = None
    if all(value is None for value in values.values()):
        return None
    return values


def has_data(finance: Optional[BuyerFinance]) -> bool:
    return finance is not None and any(getattr(finance, field) is not None for field in FIELDS)


def store(db: Session, buyer: Buyer, values: Optional[dict], now: Optional[datetime] = None) -> bool:
    """Crea, actualiza o vacía la situación económica del comprador (sin commit).

    `values`: de `values_from_form` (None = todo vacío). Devuelve True si
    cambió algo. Todo vacío sin fila: no se crea. Todo vacío con fila: se
    vacían sus campos.
    """
    now = now or datetime.utcnow()
    finance = buyer.finance
    if values is None:
        if not has_data(finance):
            return False
        values = {field: None for field in FIELDS}
    if finance is None:
        finance = BuyerFinance(buyer_id=buyer.id, created_at=now)
        db.add(finance)
        buyer.finance = finance
    changed = False
    for field in FIELDS:
        new = values.get(field)
        old = getattr(finance, field)
        if field in AMOUNT_FIELDS:
            same = (old is None and new is None) or (
                old is not None and new is not None and Decimal(old) == Decimal(new))
        else:
            same = old == new
        if not same:
            setattr(finance, field, new)
            changed = True
    if changed:
        finance.updated_at = now
    return changed


def store_from_form(db: Session, buyer: Optional[Buyer], form, now: Optional[datetime] = None) -> bool:
    """Guarda el bloque económico de un formulario del perfil (sin commit).

    Sin comprador o sin el bloque en el formulario (`fin_form`), no toca nada.
    """
    if buyer is None or not form_has_finance(form):
        return False
    return store(db, buyer, values_from_form(form), now)


# ---------------------------------------------------------------------------
# Vistas y Excel
# ---------------------------------------------------------------------------

def _loans_text(finance: BuyerFinance) -> Optional[str]:
    if finance.has_loans is None:
        return None
    return "Sí tiene" if finance.has_loans else "No tiene"


def _cash_text(finance: BuyerFinance) -> Optional[str]:
    if finance.pays_cash is None:
        return None
    return "Sí" if finance.pays_cash else "No"


def _co_buyer_text(finance: BuyerFinance) -> Optional[str]:
    """Fila «Otro comprador»: «No», nombre · teléfono, o «Sí» si no hay ninguno.

    Sin indicar (NULL) con nombre o teléfono (datos anteriores a la migración
    a3b4c5d6e7f8, que no deberían quedar): nombre · teléfono.
    """
    if finance.has_co_buyer is False:
        return "No"
    who = " · ".join(
        part for part in (finance.co_buyer_name, phone_display(finance.co_buyer_phone) or None) if part
    )
    if finance.has_co_buyer:
        return who or "Sí"
    return who or None


def _co_buyer_export(finance: BuyerFinance) -> str:
    """Columna «Otro comprador» del Excel: el nombre, o «Sí»/«No» si está indicado."""
    if finance.co_buyer_name:
        return finance.co_buyer_name
    if finance.has_co_buyer is None:
        return ""
    return "Sí" if finance.has_co_buyer else "No"


def _salary_text(value) -> Optional[str]:
    return f"{eur(value)}/mes" if value is not None else None


def _payments_text(value) -> Optional[str]:
    return f"{value} pagas" if value is not None else None


def _age_text(value) -> Optional[str]:
    return f"{value} años" if value is not None else None


def summary(finance: Optional[BuyerFinance]) -> list:
    """[(etiqueta, valor)] con los campos informados, en el orden de la ficha.

    Lista vacía sin datos (las vistas no pintan el bloque). Importes con
    separador de miles y «€». Primero el comprador (con «Vivienda» tras
    «Financiación»), luego préstamos, el otro comprador («No», «Sí» o nombre ·
    teléfono, y una fila con sus datos unidos por « · ») y al final las notas
    (PLAN_SITUACION_ECONOMICA_NOMINA_EDAD.md §3.3 y
    PLAN_OTRO_COMPRADOR_SELECT_VIVIENDA.md §3.3).
    """
    if not has_data(finance):
        return []
    contracts = ContractType.labels()
    co_buyer_data = " · ".join(part for part in (
        contracts.get(finance.co_buyer_contract),
        _salary_text(finance.co_buyer_salary),
        _payments_text(finance.co_buyer_payments),
        _age_text(finance.co_buyer_age),
    ) if part)
    rows = [
        ("Contrato", contracts.get(finance.contract)),
        ("Nómina", _salary_text(finance.salary)),
        ("Pagas", _payments_text(finance.payments)),
        ("Edad", _age_text(finance.age)),
        ("Ahorro", eur(finance.savings) if finance.savings is not None else None),
        ("Al contado", _cash_text(finance)),
        ("Financiación", FinancingStatus.labels().get(finance.financing)),
        ("Vivienda", HomePurpose.labels().get(finance.home_purpose)),
        ("Préstamos", _loans_text(finance)),
        ("Detalle de préstamos", finance.loans_detail),
        ("Otro comprador", _co_buyer_text(finance)),
        ("Datos otro comprador", co_buyer_data or None),
        ("Notas", finance.notes),
    ]
    return [(label, value) for label, value in rows if value]


# (cabecera, ancho) de las columnas del Excel de compradores, tras las del perfil:
# comprador, otro comprador y el resto (PLAN_SITUACION_ECONOMICA_NOMINA_EDAD.md §3.3;
# «Vivienda» tras «Financiación»: PLAN_OTRO_COMPRADOR_SELECT_VIVIENDA.md §3.3)
EXPORT_COLUMNS = [
    ("Contrato", 14), ("Nómina", 12), ("Pagas", 8), ("Edad", 8),
    ("Otro comprador", 24), ("Tel. otro comprador", 16), ("Contrato otro comprador", 16),
    ("Nómina otro comprador", 14), ("Pagas otro comprador", 10), ("Edad otro comprador", 10),
    ("Ahorro", 14), ("Al contado", 10), ("Financiación", 16), ("Vivienda", 16), ("Préstamos", 12),
    ("Detalle préstamos", 32), ("Notas económicas", 40),
]
# Posición (0..) de los importes dentro de EXPORT_COLUMNS: nóminas y ahorro (la
# columna «Vivienda» va detrás de todos, así que no los desplaza)
EXPORT_AMOUNT_OFFSETS = (1, 7, 10)


def _number(value) -> Optional[float]:
    return float(value) if value is not None else None


def export_columns() -> list:
    return list(EXPORT_COLUMNS)


def export_values(finance: Optional[BuyerFinance]) -> list:
    """Celdas del Excel en el orden de `EXPORT_COLUMNS` (importes, pagas y
    edades como número; «Otro comprador» con el nombre, o «Sí»/«No» si está
    indicado y no hay nombre). Sin situación económica, todas vacías."""
    if finance is None:
        return [None] * len(EXPORT_COLUMNS)
    contracts = ContractType.labels()
    return [
        contracts.get(finance.contract, ""),
        _number(finance.salary),
        finance.payments,
        finance.age,
        _co_buyer_export(finance),
        finance.co_buyer_phone or "",
        contracts.get(finance.co_buyer_contract, ""),
        _number(finance.co_buyer_salary),
        finance.co_buyer_payments,
        finance.co_buyer_age,
        _number(finance.savings),
        _cash_text(finance) or "",
        FinancingStatus.labels().get(finance.financing, ""),
        HomePurpose.labels().get(finance.home_purpose, ""),
        _loans_text(finance) or "",
        finance.loans_detail or "",
        finance.notes or "",
    ]
