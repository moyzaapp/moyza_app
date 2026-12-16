"""
Filtro de terraza en el perfil del comprador (PLAN_PERFIL_DORMITORIOS_TERRAZA.md, fase 2).

`buyer_search_criteria.terrace`: NULL = indiferente, True = con terraza
(`num_terrazas >= 1`; una propiedad sin el dato o con 0 cuenta como sin
terraza, igual que el garaje). Select opcional de dos opciones: no existe
"Sin terraza". Copia de tests/test_profile_garage.py.

    cd backend && python -m pytest tests/test_profile_terrace.py -q
"""
import asyncio
from types import SimpleNamespace

import pytest

from app.core.constants import TerracePreference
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


def _with_terraces(env):
    """Propiedades del entorno con distintas terrazas (Piso MOES sin dato)."""
    env.props["ana"].num_terrazas = 1       # Piso Centro
    env.props["bea"].num_terrazas = 0       # Piso Bea
    env.props["cara"].num_terrazas = 2      # Casa Cara (otro tipo)
    env.props["moes"].num_terrazas = None   # Piso MOES
    env.db.commit()


def _titles(env, terrace):
    from app.models.buyer_search_criteria import BuyerSearchCriteria
    criteria = BuyerSearchCriteria(max_price=1000000, terrace=terrace)
    return sorted(p.title for p in buyer_matching.matching_properties(env.db, criteria))


# ---------------------------------------------------------------------------
# Servicio
# ---------------------------------------------------------------------------

def test_opciones_del_select():
    assert TerracePreference.choices() == (("", "Indiferente"), ("yes", "Con terraza"))


@pytest.mark.parametrize("raw, parsed", [
    ("yes", True), (" YES ", True), ("", None), (None, None), ("no", None), ("cualquiera", None),
])
def test_parse_terrace(raw, parsed):
    assert buyer_matching.parse_terrace(raw) is parsed


def test_valor_del_select_y_apply_profile():
    from app.models.buyer_search_criteria import BuyerSearchCriteria
    criteria = BuyerSearchCriteria()
    assert buyer_matching.terrace_value(None) == "" and buyer_matching.terrace_value(criteria) == ""

    buyer_matching.apply_profile(criteria, terrace="yes")
    assert criteria.terrace is True and buyer_matching.terrace_value(criteria) == "yes"
    # Indiferente (o no enviar el campo) lo deja vacío
    buyer_matching.apply_profile(criteria, terrace="")
    assert criteria.terrace is None
    buyer_matching.apply_profile(criteria, terrace="yes")
    buyer_matching.apply_profile(criteria)
    assert criteria.terrace is None


def test_cruce_con_las_propiedades(env):
    _with_terraces(env)
    assert _titles(env, None) == ["Casa Cara", "Piso Bea", "Piso Centro", "Piso MOES"]
    # Con terraza: 1 o más; sin dato (Piso MOES) o 0 (Piso Bea) no salen
    assert _titles(env, True) == ["Casa Cara", "Piso Centro"]


@pytest.mark.parametrize("terraces, expected", [(None, False), (0, False), (1, True), (2, True)])
def test_replica_python_igual_que_sql(env, terraces, expected):
    """`criteria_matches_property` da lo mismo que la consulta SQL."""
    from app.models.buyer_search_criteria import BuyerSearchCriteria
    prop = env.props["ana"]
    prop.num_terrazas = terraces
    env.db.commit()
    criteria = BuyerSearchCriteria(max_price=1000000, terrace=True)
    assert buyer_matching.criteria_matches_property(criteria, prop) is expected
    assert (prop in buyer_matching.matching_properties(env.db, criteria)) is expected


def test_terraza_y_garaje_se_combinan(env):
    from app.models.buyer_search_criteria import BuyerSearchCriteria
    _with_terraces(env)
    env.props["ana"].num_garaje_aparcam = 0
    env.props["cara"].num_garaje_aparcam = 1
    env.db.commit()
    criteria = BuyerSearchCriteria(max_price=1000000, terrace=True, garage=True)
    assert [p.title for p in buyer_matching.matching_properties(env.db, criteria)] == ["Casa Cara"]


def test_motivo_en_el_seguimiento_de_propiedades_nuevas():
    """Tercera réplica del cruce (property_review_audit_service)."""
    from app.models.buyer_search_criteria import BuyerSearchCriteria
    from app.services.property_review_audit_service import reasons_not_matching
    prop = SimpleNamespace(status="Activa", agent_id=1, pais=None, cod_postal="23001", city="Jaén", zona=None,
                           property_type="Piso", business_type="Venta", price=100000, num_dormitorios=2,
                           num_banos_aseos=1, num_ascensores=1, num_garaje_aparcam=0, num_terrazas=None)
    criteria = BuyerSearchCriteria(terrace=True)
    assert reasons_not_matching(criteria, prop) == ["Terraza: el perfil la pide y la propiedad tiene sin dato terrazas"]
    prop.num_terrazas = 1
    assert reasons_not_matching(criteria, prop) == []


def test_resumen_con_terraza():
    from app.models.buyer_search_criteria import BuyerSearchCriteria
    criteria = BuyerSearchCriteria(property_type="Piso", max_price=150000, terrace=True)
    assert buyer_matching.criteria_summary(criteria) == "Piso · con terraza · ≤ 150.000 €"
    criteria.garage = True
    assert buyer_matching.criteria_summary(criteria) == "Piso · con garaje · con terraza · ≤ 150.000 €"
    criteria.terrace = None
    assert "terraza" not in buyer_matching.criteria_summary(criteria)


def test_la_terraza_cuenta_como_dato_del_perfil():
    from app.web.routes.alerts import PROFILE_TEXT_FIELDS, _profile_values_present
    assert "terrace" in PROFILE_TEXT_FIELDS
    empty = {name: None for name in (*PROFILE_TEXT_FIELDS, "province", "notes")}
    empty.update(zones=[], cities=[])
    assert not _profile_values_present(dict(empty, terrace=""))           # Indiferente
    assert _profile_values_present(dict(empty, terrace="yes"))


# ---------------------------------------------------------------------------
# Rutas: paso Perfil, Contactado y ficha del comprador
# ---------------------------------------------------------------------------

def test_paso_perfil_guarda_la_terraza(env):
    _with_terraces(env)
    alert = _property_alert(env, "ana", "ana")
    response = _save_profile(env, env.users["ana"], alert, form=dict(CONTACT_PROFILE, terrace="yes"))
    assert response.headers["location"] == f"/alerts/{alert.id}?step=proposal"
    # Solo Piso Centro: Piso Bea con 0 terrazas, Piso MOES sin dato, Casa Cara es otro tipo
    assert _flash(response)["message"].endswith(": 1 propiedad sugerida")
    assert _criteria(env).terrace is True
    [follow_up] = _reload(env, alert).follow_ups
    assert follow_up.notes == "Perfil de búsqueda: Piso · Centro, Jaen · ≤ 3 dorm · con terraza · ≤ 150.000 €."

    # Editar a Indiferente lo deja vacío
    _save_profile(env, env.users["ana"], alert, form=dict(CONTACT_PROFILE, terrace=""))
    assert _criteria(env).terrace is None


def test_contactado_guarda_la_terraza(env):
    alert = _property_alert(env, "ana", "ana")
    response = _add_follow_up(env, env.users["ana"], alert, "CONTACTADO", form=dict(CONTACT_PROFILE, terrace="yes"))
    assert _flash(response)["category"] == "success"
    assert _criteria(env).terrace is True


def test_ficha_del_comprador_guarda_la_terraza(env):
    form = dict(CONTACT_PROFILE, business_type="Venta", terrace="yes")
    response = _save_buyer_profile(env, env.admin, form)
    assert _flash(response) == {"category": "success", "message": "Perfil de búsqueda guardado"}
    assert _criteria(env).terrace is True


# ---------------------------------------------------------------------------
# Render del formulario, chip de la ficha y migración
# ---------------------------------------------------------------------------

def test_formulario_con_select_de_terraza(env):
    _complete_profile(env, terrace=True)
    alert = _property_alert(env, "ana", "ana")
    _add_follow_up(env, env.users["ana"], alert, "SIN_RESPUESTA")
    response, html = _detail(env, env.users["ana"], alert, step="profile")
    assert response.status_code == 200
    select = html.split('<select id="spTerrace" name="terrace"')[1].split("</select>")[0]
    assert "required" not in select.split(">")[0]                        # opcional
    assert '<option value="" >Indiferente</option>' in select
    assert '<option value="yes" selected>Con terraza</option>' in select
    assert "Sin terraza" not in html
    assert '<label for="spTerrace"' in html
    # El modal de seguimiento lleva su propio select
    assert 'id="fuTerrace" name="terrace"' in html


def test_chip_con_terraza_en_la_ficha_del_comprador(env):
    """Sin alerta abierta la ficha enseña el perfil en chips (criteria_parts)."""
    from app.web.routes.alerts import buyer_detail
    _complete_profile(env, terrace=True)
    request = _request(env, env.admin, f"/buyers/{env.buyer.id}")
    response = asyncio.run(buyer_detail(env.buyer.id, request, tab="criteria", db=env.db))
    assert response.status_code == 200
    page = response.body.decode("utf-8")
    assert '<span class="rounded-lg bg-gray-100 px-2.5 py-1 text-xs text-gray-700">con terraza</span>' in page


def test_migracion_terrace():
    path = BACKEND / "alembic" / "versions" / "y1z2a3b4c5d6_criteria_terrace.py"
    text = path.read_text(encoding="utf-8")
    assert "revision = 'y1z2a3b4c5d6'" in text and "down_revision = 'x0y1z2a3b4c5'" in text
    assert "add_column('buyer_search_criteria', sa.Column('terrace', sa.Boolean(), nullable=True))" in text
