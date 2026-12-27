"""
Filtros del perfil según el tipo de inmueble (PLAN_PERFIL_FILTROS_POR_TIPO.md).

- Ascensor (D3, D4): solo se evalúa en viviendas en altura
  (`PropertyTypeGroup.with_elevator`); casas y chalets pasan siempre. El select
  se ve solo con alguno de esos tipos marcado y, oculto, conserva su valor.
- Orden del formulario (fase 2, F1-F3): lo obligatorio a la vista («Lo
  imprescindible») y lo opcional en «Más filtros», en los dos modos. Dormitorios
  es obligatorio en «vivienda» y pasa a «Más filtros» en «grupo» (solo tipos sin
  dormitorios).

    cd backend && python -m pytest tests/test_profile_elevator_types.py -q
"""
import re

import pytest

from app.models.buyer_search_criteria import BuyerSearchCriteria
from app.services import buyer_matching
from app.services.property_review_audit_service import reasons_not_matching
from tests.test_alert_search import (  # noqa: F401  (env es un fixture)
    BACKEND,
    CONTACT_PROFILE,
    _add_follow_up,
    _complete_profile,
    _detail,
    _flash,
    _property_alert,
    _save_profile,
    env,
)
from tests.test_profile_location import _criteria

BEDROOMS = ("min_bedrooms", "max_bedrooms")
MORE_FIELDS = ("min_bathrooms", "elevator", "garage", "terrace", "garage_optional", "installment_sale")


# ---------------------------------------------------------------------------
# Cruce
# ---------------------------------------------------------------------------

def _mixed_types(env):
    """Piso con ascensor, ático sin él, casa sin dato y chalet con ascensor."""
    for key, kind, lifts in (("ana", "Piso", 1), ("bea", "Atico", 0), ("cara", "Casa", None), ("moes", "Chalet", 1)):
        env.props[key].property_type = kind
        env.props[key].num_ascensores = lifts
    env.db.commit()


def _keys(env, **fields):
    criteria = BuyerSearchCriteria(max_price=1000000, **fields)
    found = {p.id for p in buyer_matching.matching_properties(env.db, criteria)}
    keys = {key for key, prop in env.props.items() if prop.id in found}
    # Las otras dos copias del cruce dicen lo mismo
    for key, prop in env.props.items():
        assert buyer_matching.criteria_matches_property(criteria, prop) is (key in keys), key
        assert (reasons_not_matching(criteria, prop) == []) is (key in keys), key
    return keys


def test_ascensor_no_descarta_las_casas(env):
    _mixed_types(env)
    assert _keys(env) == {"ana", "bea", "cara", "moes"}
    assert _keys(env, elevator=True) == {"ana", "cara", "moes"}         # fuera solo el ático sin ascensor
    assert _keys(env, elevator=False) == {"bea", "cara", "moes"}        # fuera solo el piso con ascensor
    assert _keys(env, elevator=True, property_types=["Piso", "Atico", "Casa"]) == {"ana", "cara"}


def test_ascensor_con_tipo_vacio(env):
    """Sin tipo no es vivienda en altura: pasa también en SQL (NULL no la descarta)."""
    _mixed_types(env)
    env.props["bea"].property_type = None
    env.db.commit()
    assert "bea" in _keys(env, elevator=True) and "bea" in _keys(env, elevator=False)


# ---------------------------------------------------------------------------
# Formulario
# ---------------------------------------------------------------------------

def _form(env, types, **criteria):
    """HTML del formulario del paso Perfil con esos tipos guardados."""
    fields = dict(property_type=", ".join(types), property_types=types, max_bedrooms=None)
    fields.update(criteria)
    _complete_profile(env, **fields)
    alert = _property_alert(env, "ana", "ana")
    _add_follow_up(env, env.users["ana"], alert, "SIN_RESPUESTA")
    response, html = _detail(env, env.users["ana"], alert, step="profile")
    assert response.status_code == 200
    return html.split('action="/alerts/%s/search-profile"' % alert.id)[1].split("</form>")[0]


def _names(html):
    return re.findall(r'<(?:input|select|textarea)[^>]*? name="([a-z0-9_]+)"', html)


def _details(form):
    tag, body = re.search(r"<details ([^>]*data-more-filters[^>]*)>(.*?)</details>", form, re.S).groups()
    return tag, body


def _elevator_cell(form):
    return re.search(r"<div data-elevator-field[^>]*>", form).group(0)


def test_casillas_con_ascensor(env):
    form = _form(env, ["Piso", "Casa", "Solar"], max_bedrooms=3)
    assert re.search(r'value="Piso" checked\s+data-elevator="1"', form)
    assert re.search(r'value="Solar" checked\s+data-no-bedrooms="1"', form)
    assert not re.search(r'value="Casa"[^>]*data-(elevator|no-bedrooms)', form)


@pytest.mark.parametrize("types, shown", [
    (["Piso"], True), (["Piso", "Casa"], True), (["Casa"], False), (["Casa", "Chalet"], False), (["Solar"], False),
])
def test_select_de_ascensor_segun_el_tipo(env, types, shown):
    form = _form(env, types, elevator=True)
    assert _elevator_cell(form) == ("<div data-elevator-field>" if shown else '<div data-elevator-field class="hidden">')
    # Oculto conserva y envía el valor guardado: ni se vacía ni va deshabilitado
    select = form.split('<select id="spElevator" name="elevator"')[1].split("</select>")[0]
    assert " disabled " not in select.split(" class=")[0] + " "
    assert '<option value="yes" selected>Con ascensor</option>' in select


def _summary(body):
    """Texto visible del título del desplegable (sin lo que va oculto)."""
    text = re.search(r"<summary.*?<span>(.*?)<svg", body, re.S).group(1)
    text = re.sub(r'<span[^>]* class="hidden">.*?</span>', "", text, flags=re.S)
    return " ".join(re.sub(r"<[^>]+>", "", text).split())


def _assert_layout(form, body, inside, title):
    """Orden de todo el formulario, con `inside` dentro de «Más filtros»."""
    assert _names(body) == list(inside)
    essential = ["business_type", *(() if inside[:2] == BEDROOMS else BEDROOMS),
                 "min_m2", "max_m2", "min_price", "max_price", "notes"]
    order = [*essential, *inside, "fin_form"]
    names = _names(form)
    assert [n for n in names if n in order] == order            # cada campo, una sola vez
    assert names.index("property_types") < names.index("business_type")
    assert form.index("Lo imprescindible</h3>") < form.index("data-geo-cascade")
    assert _summary(body) == title


@pytest.mark.parametrize("types, title", [
    (["Piso"], "Más filtros · baños, ascensor, garaje, terraza…"),
    (["Piso", "Casa"], "Más filtros · baños, ascensor, garaje, terraza…"),
    (["Piso", "Solar"], "Más filtros · baños, ascensor, garaje, terraza…"),
    (["Casa"], "Más filtros · baños, garaje, terraza…"),
    ([], "Más filtros · baños, garaje, terraza…"),
])
def test_modo_vivienda_dormitorios_fuera_del_desplegable(env, types, title):
    form = _form(env, types, max_bedrooms=3)
    tag, body = _details(form)
    # Los dormitorios guardados están a la vista: no abren el desplegable
    assert "hidden" not in tag and not tag.strip().endswith("open")
    _assert_layout(form, body, MORE_FIELDS, title)
    # Sin Ascensor al lado, Baños ocupa la fila entera
    wide = '<div data-bathrooms-field class="sm:col-span-2">' in body
    assert wide is ("ascensor" not in title)


@pytest.mark.parametrize("types", [["Solar"], ["Solar", "Local Com."], ["Garaje"]])
def test_modo_grupo_dormitorios_dentro_del_desplegable(env, types):
    form = _form(env, types)
    tag, body = _details(form)
    assert "hidden" not in tag and not tag.strip().endswith("open")
    _assert_layout(form, body, BEDROOMS + MORE_FIELDS, "Más filtros · dormitorios, baños, garaje, terraza…")
    assert "<div data-bathrooms-field>" in body                 # en la fila de Dormitorios


@pytest.mark.parametrize("types", [["Solar"], ["Casa"], ["Piso"]])
@pytest.mark.parametrize("saved", [
    dict(min_bathrooms=1), dict(garage=True), dict(terrace=True), dict(garage_optional=True),
    dict(installment_sale=True),
])
def test_desplegable_abierto_si_algo_tiene_valor(env, types, saved):
    tag, _ = _details(_form(env, types, **saved))
    assert tag.strip().endswith("open")


@pytest.mark.parametrize("types, saved, opened", [
    (["Solar"], dict(min_bedrooms=0), True), (["Solar"], dict(max_bedrooms=2), True),
    (["Casa"], dict(min_bedrooms=2), False),
    # El ascensor oculto no abre: se abriría sin que se viera ningún campo relleno
    (["Piso"], dict(elevator=False), True), (["Casa"], dict(elevator=True), False),
    (["Solar"], dict(elevator=True), False),
])
def test_desplegable_solo_cuenta_lo_que_se_ve_dentro(env, types, saved, opened):
    tag, _ = _details(_form(env, types, **saved))
    assert tag.strip().endswith("open") is opened


def test_el_valor_oculto_del_ascensor_se_conserva_al_guardar(env):
    form = dict(CONTACT_PROFILE, elevator="yes")
    form.pop("property_type")
    form["property_types"] = ["Casa"]
    response = _save_profile(env, env.users["ana"], _property_alert(env, "ana", "ana"), form=form)
    assert _flash(response)["category"] == "success"
    assert _criteria(env).elevator is True


def test_js_filtros_por_tipo():
    source = (BACKEND / "app" / "static" / "js" / "search-profile.js").read_text(encoding="utf-8")
    for text in ("function elevatorApplies(root)", "hasAttribute('data-elevator')", "[data-elevator-field]",
                 "function syncMode(root)", "[data-bedrooms-field]", "[data-bathrooms-field]", "[data-more-filters]",
                 "[data-more-body]", "[data-more-bedrooms]", "if (changed && moreFilled(details)) details.open = true"):
        assert text in source, text
