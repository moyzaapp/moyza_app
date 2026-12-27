"""
Filtros «Garaje opcional» y «Venta por cuotas» en el perfil del comprador
(PLAN_PERFIL_GARAJE_OPCIONAL_CUOTAS.md).

`buyer_search_criteria.garage_optional` / `.installment_sale`: NULL =
indiferente, True = solo propiedades con la marca manual del mismo nombre
(`properties.garage_optional` / `.installment_sale`, las pone el admin). Selects
opcionales de dos opciones, sin opción "sin". Copia de tests/test_profile_terrace.py.

    cd backend && python -m pytest tests/test_profile_property_flags.py -q
"""
import asyncio
from types import SimpleNamespace

import pytest

from app.core.constants import FlagPreference, PropertyFlag
from app.services import buyer_matching
from tests.test_alert_search import (  # noqa: F401  (env es un fixture)
    BACKEND,
    CONTACT_PROFILE,
    _add_follow_up,
    _complete_profile,
    _detail,
    _flash,
    _property_alert,
    _reload,
    _request,
    _save_profile,
    env,
)
from tests.test_profile_location import _criteria, _save_buyer_profile

FLAGS = PropertyFlag.ALL
SUMMARY = {"garage_optional": "con garaje opcional", "installment_sale": "con venta por cuotas"}
OPTION = {"garage_optional": "Requerido", "installment_sale": "Requerido"}
SELECT_ID = {"garage_optional": "GarageOptional", "installment_sale": "InstallmentSale"}


def _with_flags(env):
    """Piso Centro: garaje opcional; Casa Cara: las dos; Piso Bea: cuotas; Piso MOES: ninguna."""
    env.props["ana"].garage_optional = True
    env.props["cara"].garage_optional = True
    env.props["cara"].installment_sale = True
    env.props["bea"].installment_sale = True
    env.db.commit()


def _titles(env, **fields):
    from app.models.buyer_search_criteria import BuyerSearchCriteria
    criteria = BuyerSearchCriteria(max_price=1000000, **fields)
    return sorted(p.title for p in buyer_matching.matching_properties(env.db, criteria)
                  if p.id in {q.id for q in env.props.values()})


# ---------------------------------------------------------------------------
# Servicio
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("flag", FLAGS)
def test_opciones_del_select(flag):
    assert FlagPreference.choices(flag) == (("", "Indiferente"), ("yes", OPTION[flag]))


@pytest.mark.parametrize("raw, parsed", [
    ("yes", True), (" YES ", True), ("", None), (None, None), ("no", None), ("cualquiera", None),
])
def test_parse_flag(raw, parsed):
    assert buyer_matching.parse_flag(raw) is parsed


@pytest.mark.parametrize("flag", FLAGS)
def test_valor_del_select_y_apply_profile(flag):
    from app.models.buyer_search_criteria import BuyerSearchCriteria
    other = next(f for f in FLAGS if f != flag)
    criteria = BuyerSearchCriteria()
    assert buyer_matching.flag_value(None, flag) == "" and buyer_matching.flag_value(criteria, flag) == ""

    buyer_matching.apply_profile(criteria, **{flag: "yes"})
    assert getattr(criteria, flag) is True and buyer_matching.flag_value(criteria, flag) == "yes"
    assert getattr(criteria, other) is None and criteria.garage is None
    # Indiferente (o no enviar el campo) lo deja vacío
    buyer_matching.apply_profile(criteria, **{flag: ""})
    assert getattr(criteria, flag) is None
    buyer_matching.apply_profile(criteria, **{flag: "yes"})
    buyer_matching.apply_profile(criteria)
    assert getattr(criteria, flag) is None


def test_cruce_con_las_propiedades(env):
    _with_flags(env)
    assert _titles(env) == ["Casa Cara", "Piso Bea", "Piso Centro", "Piso MOES"]
    assert _titles(env, garage_optional=True) == ["Casa Cara", "Piso Centro"]
    assert _titles(env, installment_sale=True) == ["Casa Cara", "Piso Bea"]
    assert _titles(env, garage_optional=True, installment_sale=True) == ["Casa Cara"]


@pytest.mark.parametrize("flag", FLAGS)
@pytest.mark.parametrize("marked", [False, True])
def test_replica_python_igual_que_sql(env, flag, marked):
    """`criteria_matches_property` da lo mismo que la consulta SQL."""
    from app.models.buyer_search_criteria import BuyerSearchCriteria
    prop = env.props["ana"]
    setattr(prop, flag, marked)
    env.db.commit()
    criteria = BuyerSearchCriteria(max_price=1000000, **{flag: True})
    assert buyer_matching.criteria_matches_property(criteria, prop) is marked
    assert (prop in buyer_matching.matching_properties(env.db, criteria)) is marked


def test_se_combinan_con_garaje_y_terraza(env):
    """El garaje del CRM y la marca «Garaje opcional» son filtros independientes."""
    _with_flags(env)
    env.props["ana"].num_garaje_aparcam = 0
    env.props["cara"].num_garaje_aparcam = 1
    env.props["ana"].num_terrazas = 1
    env.props["cara"].num_terrazas = 0
    env.db.commit()
    assert _titles(env, garage_optional=True, garage=True) == ["Casa Cara"]
    assert _titles(env, garage_optional=True, terrace=True) == ["Piso Centro"]
    assert _titles(env, garage_optional=True, garage=True, terrace=True) == []


def test_motivo_en_el_seguimiento_de_propiedades_nuevas():
    """Tercera réplica del cruce (property_review_audit_service)."""
    from app.models.buyer_search_criteria import BuyerSearchCriteria
    from app.services.property_review_audit_service import reasons_not_matching
    prop = SimpleNamespace(status="Activa", agent_id=1, pais=None, cod_postal="23001", city="Jaén", zona=None,
                           property_type="Piso", business_type="Venta", price=100000, num_dormitorios=2,
                           num_banos_aseos=1, num_ascensores=1, num_garaje_aparcam=0, num_terrazas=None,
                           garage_optional=False, installment_sale=None)
    criteria = BuyerSearchCriteria(garage_optional=True, installment_sale=True)
    assert reasons_not_matching(criteria, prop) == [
        "Garaje opcional: el perfil lo pide y la propiedad no lo tiene marcado",
        "Venta por cuotas: el perfil la pide y la propiedad no la tiene marcada",
    ]
    prop.garage_optional = prop.installment_sale = True
    assert reasons_not_matching(criteria, prop) == []


def test_resumen_con_las_marcas():
    from app.models.buyer_search_criteria import BuyerSearchCriteria
    criteria = BuyerSearchCriteria(property_type="Piso", max_price=150000, garage_optional=True)
    assert buyer_matching.criteria_summary(criteria) == "Piso · con garaje opcional · ≤ 150.000 €"
    criteria.garage = criteria.terrace = criteria.installment_sale = True
    assert buyer_matching.criteria_summary(criteria) == (
        "Piso · con garaje · con terraza · con garaje opcional · con venta por cuotas · ≤ 150.000 €")
    criteria.garage_optional = criteria.installment_sale = None
    assert buyer_matching.criteria_summary(criteria) == "Piso · con garaje · con terraza · ≤ 150.000 €"


@pytest.mark.parametrize("flag", FLAGS)
def test_cuentan_como_dato_del_perfil(flag):
    from app.web.routes.alerts import PROFILE_TEXT_FIELDS, _profile_values_present
    assert flag in PROFILE_TEXT_FIELDS
    empty = {name: None for name in (*PROFILE_TEXT_FIELDS, "province", "notes")}
    empty.update(zones=[], cities=[])
    assert not _profile_values_present({**empty, flag: ""})           # Indiferente
    assert _profile_values_present({**empty, flag: "yes"})
    # Mismo criterio en el JS del formulario
    js = (BACKEND / "app" / "static" / "js" / "search-profile.js").read_text(encoding="utf-8")
    assert f"'{flag}'" in js.split("var VALUE_NAMES = [")[1].split("]")[0]


# ---------------------------------------------------------------------------
# Rutas: paso Perfil, Contactado y ficha del comprador
# ---------------------------------------------------------------------------

def test_paso_perfil_guarda_las_marcas(env):
    _with_flags(env)
    alert = _property_alert(env, "ana", "ana")
    response = _save_profile(env, env.users["ana"], alert, form=dict(CONTACT_PROFILE, garage_optional="yes"))
    assert response.headers["location"] == f"/alerts/{alert.id}?step=proposal"
    # Solo Piso Centro: Piso Bea y Piso MOES sin la marca, Casa Cara es otro tipo
    assert _flash(response)["message"].endswith(": 1 propiedad sugerida")
    criteria = _criteria(env)
    assert criteria.garage_optional is True and criteria.installment_sale is None
    [follow_up] = _reload(env, alert).follow_ups
    assert follow_up.notes == (
        "Perfil de búsqueda: Piso · Centro, Jaen · ≤ 3 dorm · con garaje opcional · ≤ 150.000 €.")

    # Editar: cambia una marca por la otra
    _save_profile(env, env.users["ana"], alert,
                  form=dict(CONTACT_PROFILE, garage_optional="", installment_sale="yes"))
    criteria = _criteria(env)
    assert criteria.garage_optional is None and criteria.installment_sale is True


@pytest.mark.parametrize("flag", FLAGS)
def test_contactado_guarda_las_marcas(env, flag):
    alert = _property_alert(env, "ana", "ana")
    response = _add_follow_up(env, env.users["ana"], alert, "CONTACTADO", form={**CONTACT_PROFILE, flag: "yes"})
    assert _flash(response)["category"] == "success"
    assert {f: getattr(_criteria(env), f) for f in FLAGS} == {f: (True if f == flag else None) for f in FLAGS}


@pytest.mark.parametrize("flag", FLAGS)
def test_ficha_del_comprador_guarda_las_marcas(env, flag):
    form = {**CONTACT_PROFILE, "business_type": "Venta", flag: "yes"}
    response = _save_buyer_profile(env, env.admin, form)
    assert _flash(response) == {"category": "success", "message": "Perfil de búsqueda guardado"}
    assert {f: getattr(_criteria(env), f) for f in FLAGS} == {f: (True if f == flag else None) for f in FLAGS}


# ---------------------------------------------------------------------------
# Render del formulario, chips de la ficha y migración
# ---------------------------------------------------------------------------

def test_formulario_con_los_dos_selects(env):
    _complete_profile(env, garage_optional=True)
    alert = _property_alert(env, "ana", "ana")
    _add_follow_up(env, env.users["ana"], alert, "SIN_RESPUESTA")
    response, html = _detail(env, env.users["ana"], alert, step="profile")
    assert response.status_code == 200
    for flag in FLAGS:
        select = html.split(f'<select id="sp{SELECT_ID[flag]}" name="{flag}"')[1].split("</select>")[0]
        assert "required" not in select.split(">")[0]                    # opcional
        saved = flag == "garage_optional"
        assert f'<option value="" {"" if saved else "selected"}>Indiferente</option>' in select
        assert f'<option value="yes" {"selected" if saved else ""}>{OPTION[flag]}</option>' in select
        assert f'<label for="sp{SELECT_ID[flag]}"' in html
        # El modal de seguimiento lleva sus propios selects
        assert f'id="fu{SELECT_ID[flag]}" name="{flag}"' in html
    # En «Más filtros» (tras el precio), justo debajo de Garaje / Terraza
    order = [html.index(f'id="sp{name}"') for name in ("MinPrice", "Garage", "Terrace", "GarageOptional",
                                                       "InstallmentSale")]
    assert order == sorted(order)


def test_chips_en_la_ficha_del_comprador(env):
    """Sin alerta abierta la ficha enseña el perfil en chips (criteria_parts)."""
    from app.web.routes.alerts import buyer_detail
    _complete_profile(env, garage_optional=True, installment_sale=True)
    request = _request(env, env.admin, f"/buyers/{env.buyer.id}")
    response = asyncio.run(buyer_detail(env.buyer.id, request, tab="criteria", db=env.db))
    assert response.status_code == 200
    page = response.body.decode("utf-8")
    for text in SUMMARY.values():
        assert f'<span class="rounded-lg bg-gray-100 px-2.5 py-1 text-xs text-gray-700">{text}</span>' in page


def test_migracion_y_columnas(env):
    from sqlalchemy import inspect
    path = BACKEND / "alembic" / "versions" / "f8a9b0c1d2e3_buyer_criteria_property_flags.py"
    text = path.read_text(encoding="utf-8")
    assert "revision = 'f8a9b0c1d2e3'" in text and "down_revision = 'e7f8a9b0c1d2'" in text
    columns = {c["name"]: c for c in inspect(env.db.connection()).get_columns("buyer_search_criteria")}
    for flag in FLAGS:
        assert f"add_column('buyer_search_criteria', sa.Column('{flag}', sa.Boolean(), nullable=True))" in text
        assert str(columns[flag]["type"]) == "BOOLEAN" and columns[flag]["nullable"]
