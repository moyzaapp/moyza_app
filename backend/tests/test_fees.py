"""
Honorarios compartidos por visitas y captaciones (`app.core.fees`,
PLAN_CAPTACIONES.md §4.4).

Los mismos casos que tests/test_visit_purchase_fees.py, ahora contra las
funciones comunes, más la lectura del formulario con otros nombres de campo
(los de la captación: `fees` + `fees_unit`). Sin base de datos.

Copia de la rama `90-agregar-pestaña-de-captaciones` para los honorarios del
encargo off-market (PLAN_PROPIEDADES_OFF_MARKET.md §3.2), sin el test de que
las visitas delegan en el módulo: esa delegación solo existe en aquella rama.

    docker exec moyza_backend python -m pytest tests/test_fees.py -q
"""
import pytest

from app.core.fees import clean_fees
from app.core.fees import fees_amount
from app.core.fees import fees_display
from app.core.fees import fees_error
from app.core.fees import fees_from_form
from app.core.fees import fees_unit
from app.core.fees import normalize_fees


@pytest.mark.parametrize("raw, expected", [
    ("2500", "2500"),
    ("€ 2.500 + IVA", "2.500"),
    ("2 % + IVA", "2%"),
    ("2,5%", "2,5%"),
    (None, ""),
])
def test_clean_fees_conserva_el_porcentaje(raw, expected):
    assert clean_fees(raw) == expected


@pytest.mark.parametrize("stored, unit, amount, display", [
    ("2500", "€", "2500", "2.500 € + IVA"),
    ("2500,5", "€", "2500,5", "2.500,50 € + IVA"),
    ("2%", "%", "2", "2 % + IVA"),
    ("2,5%", "%", "2,5", "2,5 % + IVA"),
    ("3%", "%", "3", "3 % + IVA"),
    ("6000", "€", "6000", "6.000 € + IVA"),
    # Antiguos: punto de miles escrito a mano, y uno ambiguo que se muestra tal cual
    ("2.500", "€", "2500", "2.500 € + IVA"),
    ("1.2", "€", "1.2", "1.2 € + IVA"),
    (None, "€", "", None),
])
def test_unidad_importe_y_texto(stored, unit, amount, display):
    assert fees_unit(stored) == unit
    assert fees_amount(stored) == amount
    assert fees_display(stored) == display


@pytest.mark.parametrize("form, expected", [
    ({"fees": "2500"}, "2500"),
    ({"fees": "2500", "fees_unit": "€"}, "2500"),
    ({"fees": "3", "fees_unit": "%"}, "3%"),
    ({"fees": "3 %", "fees_unit": "%"}, "3%"),
    # El '%' escrito en el campo vale aunque el selector diga €
    ({"fees": "3%", "fees_unit": "€"}, "3%"),
    ({"fees": "", "fees_unit": "%"}, ""),
])
def test_fees_from_form_con_los_campos_de_la_captacion(form, expected):
    assert fees_from_form(form, "fees", "fees_unit") == expected


def test_fees_from_form_con_los_campos_de_visitas():
    form = {"purchase_fees": "2,5", "purchase_fees_unit": "%"}
    assert fees_from_form(form, "purchase_fees", "purchase_fees_unit") == "2,5%"


@pytest.mark.parametrize("value", ["2500", "2.500", "2500,50", "2.500,50", "1,2", "0%", "2%", "2,5%", "100%"])
def test_honorarios_validos(value):
    assert fees_error(value) is None


@pytest.mark.parametrize("value", ["101%", "150%", "100,5%"])
def test_porcentaje_fuera_de_rango(value):
    assert fees_error(value) == "El porcentaje de honorarios debe estar entre 0 y 100"


@pytest.mark.parametrize("value", ["1.2", "1.2%", "1.2.3%", "2.50", "2,555", "12.34.5"])
def test_separador_decimal_ambiguo(value):
    assert fees_error(value).startswith("Revisa los honorarios")


@pytest.mark.parametrize("value", ["abc", "%", "2%%", "%2"])
def test_formato_no_valido(value):
    assert fees_error(value).startswith("Los honorarios deben ser")


@pytest.mark.parametrize("raw, stored", [
    ("2500", "2500"),
    ("2.500", "2500"),
    ("2.500,50", "2500,5"),
    ("2,50%", "2,5%"),
    ("2 % + IVA", "2%"),
    ("", ""),
])
def test_normalize_fees(raw, stored):
    assert normalize_fees(raw) == stored


def test_normalize_rechaza_el_separador_ambiguo():
    with pytest.raises(ValueError):
        normalize_fees("1.2")

