"""
Perfil económico del comprador (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §B).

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

    cd backend && python -m pytest tests/test_buyer_finance.py -q
"""
import asyncio
import inspect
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
    "fin_co_buyer_name": "  Laura Pérez ",
    "fin_co_buyer_phone": "600 112 233",
    "fin_savings": "30000",
    "fin_contract": "indefinido",
    "fin_co_buyer_contract": "temporal",
    "fin_financing": "en_estudio",
    "fin_has_loans": "yes",
    "fin_loans_detail": "Coche: 250 €/mes\nPersonal: 100 €/mes",
    "fin_cash_amount": "120000",
    "fin_notes": "Nómina de 2.000 €",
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
    assert values["savings"] == Decimal(30000) and values["cash_amount"] == Decimal(120000)
    assert (values["contract"], values["co_buyer_contract"], values["financing"]) == (
        "indefinido", "temporal", "en_estudio")
    assert values["has_loans"] is True and values["loans_detail"].startswith("Coche")


@pytest.mark.parametrize("form, expected", [
    # Sin nada (o solo valores no válidos): None
    (EMPTY_FINANCE_FORM, None),
    ({"fin_form": "1", "fin_savings": "-5", "fin_contract": "fijo", "fin_has_loans": ""}, None),
    # «No tiene» vacía el detalle
    ({"fin_form": "1", "fin_has_loans": "no", "fin_loans_detail": "Coche"},
     {"has_loans": False, "loans_detail": None}),
    # Contrato del otro comprador sin nombre: se descarta
    ({"fin_form": "1", "fin_co_buyer_contract": "temporal", "fin_savings": "1000"},
     {"co_buyer_contract": None, "savings": Decimal(1000)}),
    # Importe con decimales: entero
    ({"fin_form": "1", "fin_cash_amount": "1500.6"}, {"cash_amount": Decimal(1501)}),
])
def test_valores_vacios_y_reglas(form, expected):
    values = fin.values_from_form(form)
    if expected is None:
        assert values is None
    else:
        for key, value in expected.items():
            assert values[key] == value


def test_resumen_solo_con_datos():
    from app.models.buyer_finance import BuyerFinance
    assert fin.summary(None) == []
    assert fin.summary(BuyerFinance()) == []
    finance = BuyerFinance(**fin.values_from_form(FINANCE_FORM))
    assert fin.summary(finance) == [
        ("Otro comprador", "Laura Pérez · +34 600 112 233"),
        ("Contrato", "Indefinido"),
        ("Contrato otro comprador", "Temporal"),
        ("Ahorro", "30.000 €"),
        ("Al contado", "120.000 €"),
        ("Financiación", "En estudio"),
        ("Préstamos", "Sí tiene"),
        ("Detalle de préstamos", "Coche: 250 €/mes\nPersonal: 100 €/mes"),
        ("Notas", "Nómina de 2.000 €"),
    ]
    assert fin.summary(BuyerFinance(has_loans=False, financing="no_ha_comenzado")) == [
        ("Financiación", "No ha comenzado"), ("Préstamos", "No tiene")]


# ---------------------------------------------------------------------------
# Guardar desde la alerta y leer en la ficha
# ---------------------------------------------------------------------------

def test_guardar_desde_el_perfil_de_la_alerta_y_leer_en_la_ficha(env):
    alert = _search_alert(env, "ana")
    response = _save_profile(env, env.users["ana"], alert, form=PROFILE | FINANCE_FORM)
    assert _flash(response)["category"] == "success"

    finance = _finance(env)
    assert finance is not None and finance.co_buyer_name == "Laura Pérez"
    assert float(finance.savings) == 30000 and float(finance.cash_amount) == 120000
    assert finance.has_loans is True and finance.financing == "en_estudio"
    # No va en la nota del seguimiento: el resumen del perfil sigue igual
    stored = _reload(env, alert)
    assert [f.action_type for f in stored.follow_ups] == [FollowUpActionType.CONTACTADO]
    assert "Laura" not in stored.follow_ups[0].notes and "30.000" not in stored.follow_ups[0].notes

    # Ficha del comprador: resumen en la cabecera y bloque abierto en el formulario
    html = _buyer_page(env)
    assert "Situación económica" in html
    assert "Laura Pérez · +34 600 112 233" in html and "30.000 €" in html and "120.000 €" in html
    assert 'name="fin_savings"' in html and 'value="30000"' in html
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

    # Actualizar: «No tiene» vacía el detalle; nombre borrado descarta el contrato del otro
    update = FINANCE_FORM | {"fin_has_loans": "no", "fin_co_buyer_name": "", "fin_savings": "45000"}
    _save_profile(env, env.users["ana"], alert, form=PROFILE | update)
    finance = _finance(env)
    assert finance.id == first_id
    assert finance.has_loans is False and finance.loans_detail is None
    assert finance.co_buyer_name is None and finance.co_buyer_contract is None
    assert float(finance.savings) == 45000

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
                                       "max_bedrooms", "min_bathrooms", "elevator", "garage", "notes")}
    request = _request(env, env.admin, f"/buyers/{env.buyer.id}/search-criteria", "POST", form=form)
    response = asyncio.run(save_search_criteria(env.buyer.id, request, agent_id=env.agents["ana"].id,
                                                db=env.db, **fields))
    assert _flash(response)["category"] == "success"
    assert float(_finance(env).cash_amount) == 120000


def test_formulario_en_el_paso_perfil_y_en_el_modal(env):
    alert = _search_alert(env, "ana")
    _, html = _detail(env, env.users["ana"], alert, step="profile")
    # Paso Perfil (sp) y modal de seguimiento (fu): ids distintos en la misma página
    for prefix in ("sp", "fu"):
        assert f'id="{prefix}FinSavings"' in html and f'id="{prefix}FinLoansDetail"' in html
    assert html.count('name="fin_form"') == 2
    assert "Situación económica" in html and "Sí tiene" in html and "No ha comenzado" in html


# ---------------------------------------------------------------------------
# No entra en el cruce
# ---------------------------------------------------------------------------

def test_el_cruce_no_cambia_con_la_situacion_economica(env):
    from app.models.buyer_finance import BuyerFinance
    criteria = _complete_profile(env, max_price=200000)
    before = [p.id for p in buyer_matching.matching_properties(env.db, criteria)]
    by_prop_before = {k: buyer_matching.criteria_matches_property(criteria, p) for k, p in env.props.items()}

    env.db.add(BuyerFinance(buyer_id=env.buyer.id, savings=1, cash_amount=1, has_loans=True,
                            contract="en_paro", financing="no_ha_comenzado"))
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
        "Otro comprador", "Tel. otro comprador", "Ahorro", "Contrato", "Contrato otro comprador",
        "Financiación", "Préstamos", "Detalle préstamos", "Al contado", "Notas económicas",
    ]
    row = {h: c for h, c in zip(headers, ws[2])}
    assert row["Nombre"].value == "Juan Comprador"
    assert row["Otro comprador"].value == "Laura Pérez"
    assert row["Ahorro"].value == 30000 and row["Ahorro"].number_format == "#,##0"
    assert row["Al contado"].value == 120000 and row["Al contado"].number_format == "#,##0"
    assert (row["Contrato"].value, row["Contrato otro comprador"].value) == ("Indefinido", "Temporal")
    assert (row["Financiación"].value, row["Préstamos"].value) == ("En estudio", "Sí tiene")
    assert row["Notas económicas"].value == "Nómina de 2.000 €"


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
