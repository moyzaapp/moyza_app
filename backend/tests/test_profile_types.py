"""
Varios tipos de inmueble en el perfil del comprador.

`buyer_search_criteria.property_types` (lista) manda; `property_type` guarda
su texto ("Piso, Casa") y sigue valiendo solo en los perfiles anteriores. En
el formulario son casillas `property_types`; el campo único `property_type`
de antes se sigue aceptando. Mismo entorno que tests/test_profile_elevator.py.

    cd backend && python -m pytest tests/test_profile_types.py -q
"""
import pytest

from app.core.constants import PropertyTypeGroup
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
    _save_profile,
    env,
)
from tests.test_profile_location import _criteria, _save_buyer_profile


def _new(**fields):
    from app.models.buyer_search_criteria import BuyerSearchCriteria
    return BuyerSearchCriteria(**fields)


def _titles(env, criteria):
    return sorted(p.title for p in buyer_matching.matching_properties(env.db, criteria))


# ---------------------------------------------------------------------------
# Servicio
# ---------------------------------------------------------------------------

def test_clean_types():
    assert buyer_matching.clean_types([" Piso ", "", None, "Casa", "Piso"]) == ["Piso", "Casa"]
    assert buyer_matching.clean_types(None) == [] and buyer_matching.clean_types([]) == []


def test_profile_types_lista_y_perfil_antiguo():
    assert buyer_matching.profile_types(None) == []
    assert buyer_matching.profile_types(_new()) == []
    assert buyer_matching.profile_types(_new(property_types=["Piso", "Casa"], property_type="Piso, Casa")) == ["Piso", "Casa"]
    # Perfil anterior a la lista: solo el tipo único
    assert buyer_matching.profile_types(_new(property_type="Chalet")) == ["Chalet"]


def test_apply_profile_guarda_lista_y_texto():
    criteria = _new()
    buyer_matching.apply_profile(criteria, property_types=["Piso", "Casa", "Piso", ""])
    assert criteria.property_types == ["Piso", "Casa"] and criteria.property_type == "Piso, Casa"

    # El campo único de antes sigue valiendo si no llega la lista
    buyer_matching.apply_profile(criteria, property_type="Chalet")
    assert criteria.property_types == ["Chalet"] and criteria.property_type == "Chalet"

    # La lista manda sobre el campo único
    buyer_matching.apply_profile(criteria, property_type="Chalet", property_types=["Piso"])
    assert criteria.property_types == ["Piso"]

    # Sin tipos: cualquier tipo
    buyer_matching.apply_profile(criteria)
    assert criteria.property_types is None and criteria.property_type is None


def test_cruce_con_las_propiedades(env):
    # Entorno: tres pisos (Centro, Bea, MOES) y una casa (Casa Cara)
    env.props["cara"].property_type = "Casa"
    env.db.commit()
    assert _titles(env, _new(max_price=1000000)) == ["Casa Cara", "Piso Bea", "Piso Centro", "Piso MOES"]
    assert _titles(env, _new(max_price=1000000, property_types=["Casa"])) == ["Casa Cara"]
    assert _titles(env, _new(max_price=1000000, property_types=["Piso"])) == ["Piso Bea", "Piso Centro", "Piso MOES"]
    assert len(_titles(env, _new(max_price=1000000, property_types=["Piso", "Casa"]))) == 4
    assert _titles(env, _new(max_price=1000000, property_types=["Local"])) == []
    # Perfil antiguo con el tipo único
    assert _titles(env, _new(max_price=1000000, property_type="Casa")) == ["Casa Cara"]


def test_resumen_y_minimo():
    criteria = _new(property_types=["Piso", "Casa"], property_type="Piso, Casa", max_price=150000)
    assert buyer_matching.criteria_summary(criteria) == "Piso, Casa · ≤ 150.000 €"
    labels = buyer_matching.PROFILE_MINIMUM_LABELS
    assert labels[0] not in buyer_matching.missing_profile_fields(criteria)
    assert labels[0] in buyer_matching.missing_profile_fields(_new(max_price=150000))
    assert labels[0] not in buyer_matching.missing_profile_fields(_new(property_type="Piso", max_price=150000))


# ---------------------------------------------------------------------------
# Rutas
# ---------------------------------------------------------------------------

def _multi(form, types):
    """Formulario con las casillas de tipo marcadas (sin el campo único)."""
    form = dict(form)
    form.pop("property_type", None)
    form["property_types"] = list(types)
    return form


def test_paso_perfil_guarda_varios_tipos(env):
    env.props["cara"].property_type = "Casa"
    env.props["cara"].price = 140000
    env.props["cara"].num_dormitorios = 3
    env.db.commit()
    alert = _property_alert(env, "ana", "ana")
    response = _save_profile(env, env.users["ana"], alert, form=_multi(CONTACT_PROFILE, ["Piso", "Casa"]))
    assert _flash(response)["category"] == "success"
    criteria = _criteria(env)
    assert criteria.property_types == ["Piso", "Casa"] and criteria.property_type == "Piso, Casa"
    [follow_up] = _reload(env, alert).follow_ups
    assert follow_up.notes.startswith("Perfil de búsqueda: Piso, Casa · ")


def test_paso_perfil_sin_tipo_falta_el_minimo(env):
    alert = _property_alert(env, "ana", "ana")
    response = _save_profile(env, env.users["ana"], alert, form=_multi(CONTACT_PROFILE, []))
    assert _flash(response)["category"] == "error"
    assert _criteria(env) is None or not buyer_matching.profile_types(_criteria(env))


def test_campo_unico_de_antes_sigue_funcionando(env):
    alert = _property_alert(env, "ana", "ana")
    response = _save_profile(env, env.users["ana"], alert, form=dict(CONTACT_PROFILE))
    assert _flash(response)["category"] == "success"
    assert _criteria(env).property_types == [CONTACT_PROFILE["property_type"]]


def test_ficha_del_comprador_guarda_varios_tipos(env):
    form = _multi(dict(CONTACT_PROFILE, business_type="Venta"), ["Casa", "Piso"])
    response = _save_buyer_profile(env, env.admin, form)
    assert _flash(response) == {"category": "success", "message": "Perfil de búsqueda guardado"}
    assert _criteria(env).property_types == ["Casa", "Piso"]


# ---------------------------------------------------------------------------
# Render y migración
# ---------------------------------------------------------------------------

def test_formulario_con_casillas_de_tipo(env):
    _complete_profile(env)
    criteria = _criteria(env)
    criteria.property_types, criteria.property_type = ["Piso", "Antiguo"], "Piso, Antiguo"
    env.db.commit()
    alert = _property_alert(env, "ana", "ana")
    _add_follow_up(env, env.users["ana"], alert, "SIN_RESPUESTA")
    response, html = _detail(env, env.users["ana"], alert, step="profile")
    assert response.status_code == 200
    group = html.split('<fieldset id="spPropertyType"')[1].split("</fieldset>")[0]
    assert 'name="property_type"' not in html                      # ya no hay desplegable
    assert 'name="property_types" value="Piso" checked' in group
    # Un tipo guardado que ya no está en el inventario sigue saliendo, marcado
    assert 'name="property_types" value="Antiguo" checked' in group
    assert "puedes marcar varios" in group and 'id="spTypesError"' in group


def test_migracion_property_types():
    path = BACKEND / "alembic" / "versions" / "o1v2a3b4c5d6_criteria_property_types.py"
    text = path.read_text(encoding="utf-8")
    assert "revision = 'o1v2a3b4c5d6'" in text and "down_revision = 'n0u1z2a3b4c5'" in text
    assert "sa.Column('property_types', sa.JSON(), nullable=True)" in text


# ---------------------------------------------------------------------------
# Tipos sin dormitorios: terrenos, solares, locales, garajes, naves, oficinas y
# negocios (PLAN_PERFIL_TERRENOS_LOCALES.md, D1-D3; PLAN_PERFIL_FILTROS_POR_TIPO.md, D1)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name, expected", [
    ("Terreno", True), ("terreno rústico", True), ("LOCAL COMERCIAL", True), ("Local", True),
    ("Solar", True), ("Solar urbano", True), ("Parcela", True), ("Suelo urbano", True),
    ("Lócal", True),                                  # sin distinguir acentos
    # Tipos reales del CRM (PLAN_PERFIL_FILTROS_POR_TIPO.md, D1); garaje, nave, oficina
    # y negocio entran desde el 2026-12-26
    ("Local Com.", True), ("Terreno Urbano", True), ("Terreno Rústico", True), ("Terreno Urbanizable", True),
    ("Terreno Industrial", True), ("Parc. Ind.", True), ("Garaje", True), ("Nave Industrial", True),
    ("Oficina", True), ("Negocio", True),
    # Fuera del grupo: viviendas, finca (muchas llevan casa), edificio, hotel, habitación, trastero
    ("Piso", False), ("Casa", False), ("Chalet", False), ("Atico", False), ("Duplex", False),
    ("Apartamento", False), ("Planta Baja", False), ("Palacete", False), ("Finca Rúst.", False),
    ("Edificio", False), ("Hotel", False), ("Complejo Hotelero", False), ("Habitación", False),
    ("Trastero", False), ("", False), ("   ", False), (None, False),
    # «Localidad» contiene «local» y entra en el grupo: se acepta a sabiendas porque
    # no es un tipo de inmueble real del CRM (la regla es «contiene la palabra», D1)
    ("Localidad", True),
])
def test_grupo_sin_dormitorios(name, expected):
    assert PropertyTypeGroup.without_bedrooms(name) is expected


def test_textos_del_grupo():
    assert PropertyTypeGroup.NO_BEDROOMS_KEYWORDS == (
        "terreno", "suelo", "parcela", "parc", "solar", "local", "garaje", "nave", "oficina", "negocio")
    assert PropertyTypeGroup.NO_BEDROOMS_TEXT == "terrenos, solares, locales, garajes, naves, oficinas y negocios"
    assert PropertyTypeGroup.ELEVATOR_KEYWORDS == (
        "piso", "atico", "duplex", "apartamento", "estudio", "loft", "planta baja", "habitacion")


@pytest.mark.parametrize("name, expected", [
    ("Piso", True), ("PISO", True), ("Atico", True), ("Ático", True), ("Duplex", True), ("Dúplex", True),
    ("Apartamento", True), ("Apartamentos Turísticos", True), ("Estudio", True), ("Loft", True),
    ("Planta Baja", True), ("Habitación", True),
    ("Casa", False), ("Chalet", False), ("Villa", False), ("Adosado", False), ("Bungalow", False),
    ("Palacete", False), ("Edificio", False), ("Hotel", False), ("Complejo Hotelero", False),
    ("Finca Rúst.", False), ("Solar", False), ("Local Com.", False), ("Garaje", False), ("Parc. Ind.", False),
    ("", False), ("   ", False), (None, False),
])
def test_grupo_con_ascensor(name, expected):
    """PLAN_PERFIL_FILTROS_POR_TIPO.md, D2: viviendas en altura, con los tipos reales del CRM."""
    assert PropertyTypeGroup.with_elevator(name) is expected


@pytest.mark.parametrize("types, relaxed, m2", [
    ([], False, False),
    (None, False, False),
    (["Terreno"], True, True),
    (["Local comercial", "Parcela"], True, True),
    (["Garaje", "Oficina"], True, True),
    (["Piso", "Local"], False, True),                 # mezcla: regla normal, pero con m²
    (["Piso", "Casa"], False, False),
    (["Terreno", ""], True, True),                    # vacíos no cuentan
])
def test_regla_relajada_y_m2(types, relaxed, m2):
    assert buyer_matching.types_without_bedrooms(types) is relaxed
    assert buyer_matching.m2_applies(types) is m2


def test_apply_profile_guarda_m2_solo_con_tipos_del_grupo():
    """D3: m² solo si algún tipo marcado es del grupo; si no, NULL (un valor oculto nunca filtra)."""
    criteria = _new()
    buyer_matching.apply_profile(criteria, property_types=["Terreno"], min_m2="500", max_m2="1000")
    assert (criteria.min_m2, criteria.max_m2) == (500, 1000)
    buyer_matching.apply_profile(criteria, property_types=["Piso", "Local"], min_m2="80", max_m2="")
    assert (criteria.min_m2, criteria.max_m2) == (80, None)
    # Con Piso solo: los m² enviados (y los ya guardados) quedan NULL
    buyer_matching.apply_profile(criteria, property_types=["Piso"], min_m2="500", max_m2="1000")
    assert (criteria.min_m2, criteria.max_m2) == (None, None)
    # Sin enviar los m² también se vacían
    buyer_matching.apply_profile(criteria, property_types=["Terreno"], min_m2="500")
    buyer_matching.apply_profile(criteria, property_types=["Terreno"])
    assert (criteria.min_m2, criteria.max_m2) == (None, None)


@pytest.mark.parametrize("fields, summary", [
    (dict(property_types=["Terreno"], cities=["Jaén"], min_m2=500, min_price=50000),
     "Terreno · Jaén · ≥ 500 m² · ≥ 50.000 €"),
    (dict(property_types=["Local"], max_m2=1000, max_price=200000), "Local · ≤ 1.000 m² · ≤ 200.000 €"),
    (dict(property_types=["Parcela"], min_m2=500, max_m2=1000), "Parcela · 500-1.000 m²"),
    (dict(property_types=["Solar"], min_m2=750, max_m2=750), "Solar · 750 m²"),
    # Tras los dormitorios
    (dict(property_types=["Piso", "Local"], max_bedrooms=3, min_m2=1200, max_price=300000),
     "Piso, Local · ≤ 3 dorm · ≥ 1.200 m² · ≤ 300.000 €"),
    # m² antiguos en un perfil sin tipos del grupo: ni filtran ni salen
    (dict(property_types=["Piso"], min_m2=80, max_price=150000), "Piso · ≤ 150.000 €"),
])
def test_resumen_con_m2(fields, summary):
    """D5: tramo de m² tras los dormitorios, enteros con separador de miles."""
    assert buyer_matching.criteria_summary(_new(**fields)) == summary


def test_cruce_con_m2(env):
    """D4: construidos o, si faltan, útiles; sin ninguno no cumple. Solo con tipos del grupo."""
    for key, kind in (("ana", "Local"), ("bea", "Local"), ("cara", "Local"), ("moes", "Local")):
        env.props[key].property_type = kind
    env.props["ana"].m2_construidos = 600      # útiles 50: manda construidos
    env.props["bea"].m2_construidos = None     # útiles 200
    env.props["cara"].m2_construidos = None
    env.props["cara"].m2_utiles = None         # sin superficie
    env.props["moes"].m2_construidos = 450     # útiles 60
    env.db.commit()
    assert _titles(env, _new(property_types=["Local"], min_m2=300)) == ["Piso Centro", "Piso MOES"]
    assert _titles(env, _new(property_types=["Local"], max_m2=500)) == ["Piso Bea", "Piso MOES"]
    assert _titles(env, _new(property_types=["Local"], min_m2=200, max_m2=500)) == ["Piso Bea", "Piso MOES"]
    assert _titles(env, _new(property_types=["Local"])) == ["Casa Cara", "Piso Bea", "Piso Centro", "Piso MOES"]
    # Perfil sin tipos del grupo con m² antiguos: no filtran
    assert len(_titles(env, _new(min_m2=100000))) == 4
