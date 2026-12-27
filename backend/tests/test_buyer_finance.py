"""
Perfil económico del comprador (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §B; nómina,
pagas, edad y «Al contado» Sí/No: PLAN_SITUACION_ECONOMICA_NOMINA_EDAD.md;
«Otro comprador» Sí/No y «Vivienda»: PLAN_OTRO_COMPRADOR_SELECT_VIVIENDA.md).

Rutas y servicios en proceso contra una SQLite en memoria con los modelos
reales; mismo entorno y helpers que tests/test_alert_search.py (MOYZA y MOES,
admin, Ana y Bea, comprador Juan de Ana). Cada test parte de una base nueva.

- Se guarda desde el paso Perfil de la alerta, desde «Contactado» y desde la
  ruta antigua de compradores, en el mismo POST, y se lee en la ficha del
  comprador y en la tarjeta del interesado de la alerta.
- Todo vacío no crea fila; vaciar una existente vacía sus campos; un
  formulario sin el bloque (`fin_form`) no toca nada.
- No entra en el cruce de propiedades.
- El Excel de compradores lleva las columnas nuevas al final.
- Migración z2a3b4c5d6e7: el importe al contado pasa a Sí/No + línea en notas.
- «Otro comprador» Sin indicar / No / Sí: sin «Sí» se descarta todo lo del otro
  comprador (nombre y teléfono incluidos). Migración a3b4c5d6e7f8: las filas
  con nombre o teléfono pasan a «Sí».
- «Vivienda» primera / segunda: en la ficha y en el Excel, fuera del cruce.

    cd backend && python -m pytest tests/test_buyer_finance.py -q
"""
import asyncio
import importlib.util
import inspect
import re
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path

import pytest

from app.core.constants import FollowUpActionType
from app.services import buyer_finance_service as fin
from app.services import buyer_matching
from tests.test_alert_search import (  # noqa: F401  (env es un fixture)
    CONTACT_PROFILE,
    PROFILE,
    _add_follow_up,
    _complete_profile,
    _detail,
    _flash,
    _reload,
    _request,
    _save_profile,
    _search_alert,
    env,
)

BACKEND = Path(__file__).resolve().parent.parent

# Bloque «Situación económica» tal como lo envía el formulario
FINANCE_FORM = {
    "fin_form": "1",
    "fin_has_co_buyer": "yes",
    "fin_co_buyer_name": "  Laura Pérez ",
    "fin_co_buyer_phone": "600 112 233",
    "fin_savings": "30000",
    "fin_contract": "indefinido",
    "fin_co_buyer_contract": "temporal",
    "fin_salary": "1800",
    "fin_payments": "14",
    "fin_age": "35",
    "fin_co_buyer_salary": "1500",
    "fin_co_buyer_payments": "12",
    "fin_co_buyer_age": "33",
    "fin_financing": "en_estudio",
    "fin_home_purpose": "first",
    "fin_has_loans": "yes",
    "fin_loans_detail": "Coche: 250 €/mes\nPersonal: 100 €/mes",
    "fin_pays_cash": "yes",
    "fin_notes": "Aval de los padres",
}
EMPTY_FINANCE_FORM = {name: "" for name in FINANCE_FORM} | {"fin_form": "1"}


def _finance(env):
    from app.models.buyer_finance import BuyerFinance
    env.db.expire_all()
    return env.db.query(BuyerFinance).filter_by(buyer_id=env.buyer.id).one_or_none()


def _buyer_page(env, user=None):
    from app.web.routes.alerts import buyer_detail
    request = _request(env, user or env.admin, f"/buyers/{env.buyer.id}", query="tab=criteria")
    response = asyncio.run(buyer_detail(env.buyer.id, request, tab="criteria", db=env.db))
    assert response.status_code == 200
    return response.body.decode("utf-8")


# ---------------------------------------------------------------------------
# Servicio
# ---------------------------------------------------------------------------

def test_valores_del_formulario_limpios():
    values = fin.values_from_form(FINANCE_FORM)
    assert values["co_buyer_name"] == "Laura Pérez"
    assert values["co_buyer_phone"] == "34600112233"
    assert values["savings"] == Decimal(30000) and values["pays_cash"] is True
    assert (values["contract"], values["co_buyer_contract"], values["financing"]) == (
        "indefinido", "temporal", "en_estudio")
    assert values["has_loans"] is True and values["loans_detail"].startswith("Coche")
    assert (values["salary"], values["payments"], values["age"]) == (Decimal(1800), 14, 35)
    assert (values["co_buyer_salary"], values["co_buyer_payments"], values["co_buyer_age"]) == (
        Decimal(1500), 12, 33)
    assert values["has_co_buyer"] is True and values["home_purpose"] == "first"


@pytest.mark.parametrize("form, expected", [
    # Sin nada (o solo valores no válidos): None
    (EMPTY_FINANCE_FORM, None),
    ({"fin_form": "1", "fin_savings": "-5", "fin_contract": "fijo", "fin_has_loans": ""}, None),
    # «No tiene» vacía el detalle
    ({"fin_form": "1", "fin_has_loans": "no", "fin_loans_detail": "Coche"},
     {"has_loans": False, "loans_detail": None}),
    # Otro comprador sin indicar: se descarta todo lo suyo, nombre y teléfono incluidos
    ({"fin_form": "1", "fin_co_buyer_name": "Laura", "fin_co_buyer_contract": "temporal",
      "fin_co_buyer_salary": "1500", "fin_co_buyer_payments": "14", "fin_co_buyer_age": "40",
      "fin_co_buyer_phone": "600112233", "fin_savings": "1000"},
     {"has_co_buyer": None, "co_buyer_name": None, "co_buyer_contract": None, "co_buyer_salary": None,
      "co_buyer_payments": None, "co_buyer_age": None, "co_buyer_phone": None, "savings": Decimal(1000)}),
    # Solo datos del otro comprador sin indicar «Sí»: nada que guardar
    ({"fin_form": "1", "fin_co_buyer_name": "Laura", "fin_co_buyer_phone": "600112233",
      "fin_co_buyer_salary": "1500", "fin_co_buyer_age": "40"}, None),
    # «No»: se guarda el No y se descarta todo lo del otro comprador
    ({"fin_form": "1", "fin_has_co_buyer": "no", "fin_co_buyer_name": "Laura",
      "fin_co_buyer_phone": "600112233", "fin_co_buyer_contract": "temporal", "fin_co_buyer_age": "40"},
     {"has_co_buyer": False, "co_buyer_name": None, "co_buyer_phone": None,
      "co_buyer_contract": None, "co_buyer_age": None}),
    # «Sí» sin nombre: se guardan teléfono y datos
    ({"fin_form": "1", "fin_has_co_buyer": "yes", "fin_co_buyer_phone": "600112233",
      "fin_co_buyer_contract": "temporal"},
     {"has_co_buyer": True, "co_buyer_name": None, "co_buyer_phone": "34600112233",
      "co_buyer_contract": "temporal"}),
    # «Sí» a secas también es un dato
    ({"fin_form": "1", "fin_has_co_buyer": "yes"}, {"has_co_buyer": True}),
    # Valor no válido: sin indicar
    ({"fin_form": "1", "fin_has_co_buyer": "si", "fin_co_buyer_name": "Laura"}, None),
    # Vivienda: primera / segunda / no válida
    ({"fin_form": "1", "fin_home_purpose": "first"}, {"home_purpose": "first"}),
    ({"fin_form": "1", "fin_home_purpose": "second"}, {"home_purpose": "second"}),
    ({"fin_form": "1", "fin_home_purpose": "third"}, None),
    ({"fin_form": "1", "fin_home_purpose": "", "fin_age": "30"}, {"home_purpose": None, "age": 30}),
    # Importe con decimales: entero
    ({"fin_form": "1", "fin_salary": "1500.6"}, {"salary": Decimal(1501)}),
    # Al contado: Sí / No / sin indicar
    ({"fin_form": "1", "fin_pays_cash": "no"}, {"pays_cash": False}),
    ({"fin_form": "1", "fin_pays_cash": "yes"}, {"pays_cash": True}),
    ({"fin_form": "1", "fin_pays_cash": "", "fin_age": "30"}, {"pays_cash": None, "age": 30}),
])
def test_valores_vacios_y_reglas(form, expected):
    values = fin.values_from_form(form)
    if expected is None:
        assert values is None
    else:
        for key, value in expected.items():
            assert values[key] == value


@pytest.mark.parametrize("field, raw, expected", [
    ("salary", "2000", Decimal(2000)), ("salary", "0", Decimal(0)), ("salary", "-1", None),
    ("salary", "1000000000", None), ("salary", "mucho", None), ("salary", " ", None),
    ("payments", "12", 12), ("payments", "14", 14), ("payments", "13", None), ("payments", "", None),
    ("age", "18", 18), ("age", "70", 70), ("age", "17", None), ("age", "71", None),
    ("age", "35.5", None), ("age", "", None),
])
def test_nomina_pagas_y_edad(field, raw, expected):
    for prefix in ("", "co_buyer_"):
        form = {"fin_form": "1", "fin_has_co_buyer": "yes", "fin_co_buyer_name": "Laura",
                f"fin_{prefix}{field}": raw}
        assert fin.values_from_form(form)[prefix + field] == expected


def test_resumen_solo_con_datos():
    from app.models.buyer_finance import BuyerFinance
    assert fin.summary(None) == []
    assert fin.summary(BuyerFinance()) == []
    finance = BuyerFinance(**fin.values_from_form(FINANCE_FORM))
    assert fin.summary(finance) == [
        ("Contrato", "Indefinido"),
        ("Nómina", "1.800 €/mes"),
        ("Pagas", "14 pagas"),
        ("Edad", "35 años"),
        ("Ahorro", "30.000 €"),
        ("Al contado", "Sí"),
        ("Financiación", "En estudio"),
        ("Vivienda", "Primera vivienda"),
        ("Préstamos", "Sí tiene"),
        ("Detalle de préstamos", "Coche: 250 €/mes\nPersonal: 100 €/mes"),
        ("Otro comprador", "Laura Pérez · +34 600 112 233"),
        ("Datos otro comprador", "Temporal · 1.500 €/mes · 12 pagas · 33 años"),
        ("Notas", "Aval de los padres"),
    ]
    assert fin.summary(BuyerFinance(has_loans=False, financing="no_ha_comenzado", pays_cash=False,
                                    home_purpose="second", has_co_buyer=False)) == [
        ("Al contado", "No"), ("Financiación", "No ha comenzado"), ("Vivienda", "Segunda vivienda"),
        ("Préstamos", "No tiene"), ("Otro comprador", "No")]
    # Del otro comprador, solo las partes informadas
    assert fin.summary(BuyerFinance(has_co_buyer=True, co_buyer_name="Laura", co_buyer_age=40)) == [
        ("Otro comprador", "Laura"), ("Datos otro comprador", "40 años")]
    # «Sí» sin nombre ni teléfono; «Sí» solo con teléfono
    assert fin.summary(BuyerFinance(has_co_buyer=True)) == [("Otro comprador", "Sí")]
    assert fin.summary(BuyerFinance(has_co_buyer=True, co_buyer_phone="34600112233")) == [
        ("Otro comprador", "+34 600 112 233")]
    # Sin indicar con datos antiguos (anteriores a la migración): nombre · teléfono
    assert fin.summary(BuyerFinance(co_buyer_name="Laura", co_buyer_phone="34600112233")) == [
        ("Otro comprador", "Laura · +34 600 112 233")]


# ---------------------------------------------------------------------------
# Guardar desde la alerta y leer en la ficha
# ---------------------------------------------------------------------------

def test_guardar_desde_el_perfil_de_la_alerta_y_leer_en_la_ficha(env):
    alert = _search_alert(env, "ana")
    response = _save_profile(env, env.users["ana"], alert, form=PROFILE | FINANCE_FORM)
    assert _flash(response)["category"] == "success"

    finance = _finance(env)
    assert finance is not None and finance.co_buyer_name == "Laura Pérez"
    assert float(finance.savings) == 30000 and finance.pays_cash is True
    assert finance.has_loans is True and finance.financing == "en_estudio"
    assert (float(finance.salary), finance.payments, finance.age) == (1800, 14, 35)
    assert (float(finance.co_buyer_salary), finance.co_buyer_payments, finance.co_buyer_age) == (1500, 12, 33)
    # No va en la nota del seguimiento: el resumen del perfil sigue igual
    stored = _reload(env, alert)
    assert [f.action_type for f in stored.follow_ups] == [FollowUpActionType.CONTACTADO]
    assert "Laura" not in stored.follow_ups[0].notes and "30.000" not in stored.follow_ups[0].notes

    # Ficha del comprador: resumen en la cabecera y bloque abierto en el formulario
    html = _buyer_page(env)
    assert "Situación económica" in html
    assert "Laura Pérez · +34 600 112 233" in html and "30.000 €" in html
    assert "1.800 €/mes" in html and "Temporal · 1.500 €/mes · 12 pagas · 33 años" in html
    assert 'name="fin_savings"' in html and 'value="30000"' in html
    assert 'name="fin_salary"' in html and 'value="1800"' in html
    assert '<option value="14" selected>14</option>' in html and '<option value="35" selected>35</option>' in html
    assert '<option value="yes" selected>Sí</option>' in html
    assert '<option value="first" selected>Primera vivienda</option>' in html
    assert 'name="fin_has_co_buyer"' in html and "data-fin-co-select" in html
    # Con datos guardados, el bloque del otro comprador sale desplegado
    assert '<div data-fin-co-fields class="sm:col-span-2">' in html
    assert "data-finance open" in html

    # Tarjeta del interesado de la alerta (agente de la alerta y admin)
    for user in (env.users["ana"], env.admin):
        _, detail = _detail(env, user, alert)
        assert "Situación económica" in detail and "En estudio" in detail and "Sí tiene" in detail


def test_vacio_no_crea_fila_y_la_ficha_no_pinta_el_resumen(env):
    alert = _search_alert(env, "ana")
    response = _save_profile(env, env.users["ana"], alert, form=PROFILE | EMPTY_FINANCE_FORM)
    assert _flash(response)["category"] == "success"
    assert _finance(env) is None
    html = _buyer_page(env)
    # El bloque del formulario sale plegado y sin resumen
    assert 'name="fin_form"' in html and "data-finance open" not in html
    assert ">Situación económica</h3>" not in html


def test_actualizar_y_vaciar(env):
    alert = _search_alert(env, "ana")
    _save_profile(env, env.users["ana"], alert, form=PROFILE | FINANCE_FORM)
    created = _finance(env)
    first_id = created.id

    # Actualizar: «No tiene» vacía el detalle; «Otro comprador» = «No» descarta todo lo suyo
    update = FINANCE_FORM | {"fin_has_loans": "no", "fin_has_co_buyer": "no", "fin_savings": "45000",
                             "fin_pays_cash": "no", "fin_age": "", "fin_home_purpose": "second"}
    _save_profile(env, env.users["ana"], alert, form=PROFILE | update)
    finance = _finance(env)
    assert finance.id == first_id
    assert finance.has_loans is False and finance.loans_detail is None
    assert finance.has_co_buyer is False and finance.home_purpose == "second"
    assert (finance.co_buyer_name, finance.co_buyer_phone, finance.co_buyer_contract) == (None, None, None)
    assert (finance.co_buyer_salary, finance.co_buyer_payments, finance.co_buyer_age) == (None, None, None)
    assert float(finance.savings) == 45000 and finance.pays_cash is False and finance.age is None
    assert ("Otro comprador", "No") in fin.summary(finance)
    # Con «No», el bloque del otro comprador sale oculto y el select en «No»
    html = _buyer_page(env)
    assert '<div data-fin-co-fields class="sm:col-span-2 hidden">' in html
    select = re.search(r'name="fin_has_co_buyer".*?</select>', html, re.S).group(0)
    assert '<option value="no" selected>No</option>' in select

    # Vaciar: la fila se conserva con todo vacío y no se pinta nada
    _save_profile(env, env.users["ana"], alert, form=PROFILE | EMPTY_FINANCE_FORM)
    finance = _finance(env)
    assert finance is not None and finance.id == first_id
    assert all(getattr(finance, field) is None for field in fin.FIELDS)
    assert fin.summary(finance) == []
    assert ">Situación económica</h3>" not in _buyer_page(env)


def test_formulario_sin_el_bloque_no_toca_nada(env):
    alert = _search_alert(env, "ana")
    _save_profile(env, env.users["ana"], alert, form=PROFILE | FINANCE_FORM)
    # Mismo perfil sin `fin_form` (p. ej. un formulario que no pinta el bloque)
    _save_profile(env, env.users["ana"], alert, form=PROFILE)
    finance = _finance(env)
    assert finance.co_buyer_name == "Laura Pérez" and float(finance.savings) == 30000


def test_contactado_guarda_la_situacion_economica(env):
    alert = _search_alert(env, "ana")
    response = _add_follow_up(env, env.users["ana"], alert, "CONTACTADO", notes="Hablado",
                              form=CONTACT_PROFILE | {"profile_notes": ""} | FINANCE_FORM)
    assert _flash(response)["category"] == "success"
    finance = _finance(env)
    assert finance is not None and finance.contract == "indefinido"
    note = _reload(env, alert).follow_ups[0].notes
    assert "Laura" not in note


def test_otro_seguimiento_no_toca_la_situacion_economica(env):
    """El fieldset del perfil del modal va desactivado salvo con «Contactado»:
    aunque llegaran los campos, otra etapa no los guarda."""
    alert = _search_alert(env, "ana")
    _add_follow_up(env, env.users["ana"], alert, "SIN_RESPUESTA", form=FINANCE_FORM)
    assert _finance(env) is None


def test_perfil_opcional_vacio_guarda_solo_la_situacion_economica(env):
    """Alerta sin operación (perfil opcional): sin datos del perfil, la parte
    económica se guarda sola, sin seguimiento."""
    alert = _search_alert(env, "ana", business_type=None)
    form = {"business_type": ""} | FINANCE_FORM
    response = _save_profile(env, env.users["ana"], alert, form=form)
    assert _flash(response) == {
        "category": "success",
        "message": "Situación económica de Juan Comprador guardada; el perfil sigue vacío",
    }
    assert _finance(env).financing == "en_estudio"
    assert _reload(env, alert).follow_ups == []
    # Sin nada de nada: como antes, nada que guardar
    response = _save_profile(env, env.users["ana"], alert, form={"business_type": ""} | FINANCE_FORM)
    assert _flash(response)["category"] == "info"


def test_ruta_antigua_de_compradores(env):
    from app.web.routes.alerts import save_search_criteria
    form = PROFILE | {"business_type": "Venta"} | FINANCE_FORM
    fields = {k: form.get(k) for k in ("property_type", "business_type", "min_price", "max_price", "min_bedrooms",
                                       "max_bedrooms", "min_bathrooms", "elevator", "garage", "terrace",
                                       "garage_optional", "installment_sale", "notes")}
    request = _request(env, env.admin, f"/buyers/{env.buyer.id}/search-criteria", "POST", form=form)
    response = asyncio.run(save_search_criteria(env.buyer.id, request, agent_id=env.agents["ana"].id,
                                                db=env.db, **fields))
    assert _flash(response)["category"] == "success"
    finance = _finance(env)
    assert finance.pays_cash is True and finance.payments == 14 and finance.co_buyer_age == 33
    assert finance.has_co_buyer is True and finance.home_purpose == "first"


def test_formulario_en_el_paso_perfil_y_en_el_modal(env):
    alert = _search_alert(env, "ana")
    _, html = _detail(env, env.users["ana"], alert, step="profile")
    # Paso Perfil (sp) y modal de seguimiento (fu): ids distintos en la misma página
    for prefix in ("sp", "fu"):
        for field in ("FinSavings", "FinLoansDetail", "FinSalary", "FinPayments", "FinAge", "FinCash",
                      "FinCoSalary", "FinCoPayments", "FinCoAge", "FinCoBuyer", "FinHome", "FinCoName",
                      "FinCoPhone"):
            assert f'id="{prefix}{field}"' in html
    assert html.count('name="fin_form"') == 2
    assert "Situación económica" in html and "Sí tiene" in html and "No ha comenzado" in html
    assert "Primera vivienda" in html and "Segunda vivienda" in html
    assert "Pareja, familiar… que compra también" in html and "Datos del otro comprador" in html
    # Sin datos, el bloque del otro comprador sale oculto
    assert html.count('<div data-fin-co-fields class="sm:col-span-2 hidden">') == 2
    # Orden del bloque (decisión 6): financiación, vivienda, préstamos, detalle,
    # otro comprador (select) y sus datos, notas
    order = [html.index(f'id="sp{field}"') for field in (
        "FinFinancing", "FinHome", "FinLoans", "FinLoansDetail", "FinCoBuyer", "FinCoName", "FinCoPhone",
        "FinCoContract", "FinCoSalary", "FinCoPayments", "FinCoAge", "FinNotes")]
    assert order == sorted(order)


# ---------------------------------------------------------------------------
# No entra en el cruce
# ---------------------------------------------------------------------------

def test_el_cruce_no_cambia_con_la_situacion_economica(env):
    from app.models.buyer_finance import BuyerFinance
    criteria = _complete_profile(env, max_price=200000)
    before = [p.id for p in buyer_matching.matching_properties(env.db, criteria)]
    by_prop_before = {k: buyer_matching.criteria_matches_property(criteria, p) for k, p in env.props.items()}

    env.db.add(BuyerFinance(buyer_id=env.buyer.id, savings=1, pays_cash=True, has_loans=True,
                            contract="en_paro", financing="no_ha_comenzado", salary=1, payments=14, age=18))
    env.db.commit()
    env.db.expire_all()
    assert [p.id for p in buyer_matching.matching_properties(env.db, criteria)] == before
    assert {k: buyer_matching.criteria_matches_property(criteria, p) for k, p in env.props.items()} == by_prop_before

    # Ni el cruce ni sus resúmenes leen la tabla
    source = inspect.getsource(buyer_matching)
    assert "finance" not in source.lower() and "BuyerFinance" not in source


# ---------------------------------------------------------------------------
# Excel de compradores
# ---------------------------------------------------------------------------

def test_excel_incluye_las_columnas(env):
    from openpyxl import load_workbook
    from app.models.buyer_finance import BuyerFinance
    from app.services.buyer_export_service import build_buyers_workbook

    env.buyer.created_at = datetime(2026, 12, 1, 10, 0)
    env.db.add(BuyerFinance(buyer_id=env.buyer.id, **fin.values_from_form(FINANCE_FORM)))
    env.db.commit()

    content = build_buyers_workbook(env.db, env.moyza, date(2026, 12, 1), date(2026, 12, 1))
    ws = load_workbook(BytesIO(content)).active
    headers = [c.value for c in ws[1]]
    assert headers[:12][-1] == "Notas"
    assert headers[12:] == [
        "Contrato", "Nómina", "Pagas", "Edad",
        "Otro comprador", "Tel. otro comprador", "Contrato otro comprador",
        "Nómina otro comprador", "Pagas otro comprador", "Edad otro comprador",
        "Ahorro", "Al contado", "Financiación", "Vivienda", "Préstamos", "Detalle préstamos",
        "Notas económicas",
    ]
    row = {h: c for h, c in zip(headers, ws[2])}
    assert row["Nombre"].value == "Juan Comprador"
    assert row["Otro comprador"].value == "Laura Pérez"
    for header, value in (("Ahorro", 30000), ("Nómina", 1800), ("Nómina otro comprador", 1500)):
        assert row[header].value == value and row[header].number_format == "#,##0"
    assert (row["Pagas"].value, row["Edad"].value) == (14, 35)
    assert (row["Pagas otro comprador"].value, row["Edad otro comprador"].value) == (12, 33)
    assert row["Pagas"].number_format == "General" and row["Edad"].number_format == "General"
    assert row["Al contado"].value == "Sí" and row["Al contado"].number_format == "General"
    assert (row["Contrato"].value, row["Contrato otro comprador"].value) == ("Indefinido", "Temporal")
    assert (row["Financiación"].value, row["Préstamos"].value) == ("En estudio", "Sí tiene")
    assert row["Notas económicas"].value == "Aval de los padres"
    assert row["Vivienda"].value == "Primera vivienda"


def test_excel_otro_comprador_si_no_sin_nombre():
    from app.models.buyer_finance import BuyerFinance
    column = [header for header, _ in fin.EXPORT_COLUMNS].index("Otro comprador")
    vivienda = [header for header, _ in fin.EXPORT_COLUMNS].index("Vivienda")
    assert fin.EXPORT_COLUMNS[vivienda - 1][0] == "Financiación"
    cases = (
        (BuyerFinance(has_co_buyer=True, co_buyer_name="Laura"), "Laura"),
        (BuyerFinance(has_co_buyer=True, co_buyer_phone="34600112233"), "Sí"),
        (BuyerFinance(has_co_buyer=False), "No"),
        (BuyerFinance(savings=1), ""),
    )
    for finance, expected in cases:
        assert fin.export_values(finance)[column] == expected
    assert fin.export_values(BuyerFinance(home_purpose="second"))[vivienda] == "Segunda vivienda"
    # Los importes siguen en su sitio
    assert [fin.EXPORT_COLUMNS[i][0] for i in fin.EXPORT_AMOUNT_OFFSETS] == [
        "Nómina", "Nómina otro comprador", "Ahorro"]


def test_excel_sin_situacion_economica_deja_las_celdas_vacias(env):
    from openpyxl import load_workbook
    from app.services.buyer_export_service import build_buyers_workbook

    env.buyer.created_at = datetime(2026, 12, 1, 10, 0)
    env.db.commit()
    ws = load_workbook(BytesIO(build_buyers_workbook(env.db, env.moyza, date(2026, 12, 1), date(2026, 12, 1)))).active
    assert all(cell.value in (None, "") for cell in ws[2][12:])


# ---------------------------------------------------------------------------
# Migración
# ---------------------------------------------------------------------------

def test_migracion_encadenada():
    text = (BACKEND / "alembic" / "versions" / "x0y1z2a3b4c5_buyer_finances.py").read_text(encoding="utf-8")
    assert "revision = 'x0y1z2a3b4c5'" in text and "down_revision = 'w9x0y1z2a3b4'" in text
    assert "ondelete='CASCADE'" in text and "'buyer_finances'" in text
    migration = _salary_migration()
    assert (migration.revision, migration.down_revision) == ("z2a3b4c5d6e7", "y1z2a3b4c5d6")
    migration = _co_buyer_migration()
    assert (migration.revision, migration.down_revision) == ("a3b4c5d6e7f8", "z2a3b4c5d6e7")


def _load_migration(filename):
    path = BACKEND / "alembic" / "versions" / filename
    spec = importlib.util.spec_from_file_location(f"mig_{filename[:12]}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _salary_migration():
    return _load_migration("z2a3b4c5d6e7_buyer_finances_salary_age.py")


def _co_buyer_migration():
    return _load_migration("a3b4c5d6e7f8_buyer_finances_co_buyer_home.py")


def test_migracion_otro_comprador_marca_si_con_nombre_o_telefono():
    """a3b4c5d6e7f8 sobre una tabla mínima: añade las columnas y pone «Sí» en
    las filas con nombre o teléfono del otro comprador; el resto, sin indicar.
    Solo SQL (vale la ruta `--sql`)."""
    import sqlalchemy as sa
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    module = _co_buyer_migration()
    source = inspect.getsource(module.upgrade)
    assert "for " not in source and "fetchall" not in source

    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE buyer_finances (id INTEGER PRIMARY KEY, co_buyer_name VARCHAR, "
                             "co_buyer_phone VARCHAR, notes TEXT)"))
        conn.execute(sa.text("INSERT INTO buyer_finances (id, co_buyer_name, co_buyer_phone, notes) VALUES "
                             "(1, 'Laura', NULL, NULL), (2, NULL, '34600112233', NULL), "
                             "(3, 'Laura', '34600112233', NULL), (4, NULL, NULL, 'Nada')"))
        with Operations.context(MigrationContext.configure(conn)):
            module.upgrade()
        rows = conn.execute(sa.text(
            "SELECT id, has_co_buyer, home_purpose FROM buyer_finances ORDER BY id")).fetchall()
    assert [tuple(r) for r in rows] == [(1, 1, None), (2, 1, None), (3, 1, None), (4, None, None)]


@pytest.mark.parametrize("amount, expected", [
    (Decimal("50000"), "Al contado: 50.000 €"),
    (Decimal("1234567"), "Al contado: 1.234.567 €"),
    (Decimal("999"), "Al contado: 999 €"),
    (Decimal("1500.5"), "Al contado: 1.501 €"),
    (60000, "Al contado: 60.000 €"),
])
def test_migracion_formato_de_la_nota(amount, expected):
    assert _salary_migration().cash_note(amount) == expected


def test_migracion_convierte_el_importe_al_contado():
    """`convert_cash` sobre una tabla mínima: > 0 -> Sí + línea en notas;
    0 -> No sin tocar las notas; sin importe -> sin cambios."""
    import sqlalchemy as sa
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE buyer_finances (id INTEGER PRIMARY KEY, cash_amount NUMERIC, "
                             "notes TEXT, pays_cash BOOLEAN)"))
        conn.execute(sa.text("INSERT INTO buyer_finances (id, cash_amount, notes) VALUES "
                             "(1, 50000, NULL), (2, 120000, 'Pre-aprobación pedida  '), (3, 0, 'Sin ahorro'), "
                             "(4, NULL, 'Nada'), (5, 7000, '')"))
        assert _salary_migration().convert_cash(conn) == 4
        rows = conn.execute(sa.text("SELECT id, pays_cash, notes FROM buyer_finances ORDER BY id")).fetchall()
    assert [tuple(r) for r in rows] == [
        (1, 1, "Al contado: 50.000 €"),
        (2, 1, "Pre-aprobación pedida\nAl contado: 120.000 €"),
        (3, 0, "Sin ahorro"),
        (4, None, "Nada"),
        (5, 1, "Al contado: 7.000 €"),
    ]
