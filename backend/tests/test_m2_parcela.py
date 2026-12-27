"""
Superficie de la parcela en la app (PLAN_M2_PARCELA_ETL.md, D2).

- D2.1: columna `properties.m2_parcela` Numeric(10,2) nullable y su migración.
- D2.2: etiqueta «M2 parcela» en las tres tablas; el formulario Off-Market no la
  pide ni la borra.
- D2.3: campo «M2 parcela» en el modal Editar, con su `data-m2-parcela` y su
  historial al guardar.
- D2.4: «m² parcela» en el detalle, detrás de los construidos; 0 no se pinta.
- D2.5: superficie del perfil = la primera de construidos, útiles y parcela
  que no sea NULL ni 0, igual en las tres copias del cruce (SQL, réplica
  Python y motivos del seguimiento).

Rutas en proceso contra PostgreSQL dentro de una transacción que se deshace
(helpers de test_properties_edit_modal.py). Datos con la marca PYTEST-PARCELA.

    docker exec moyza_backend python -m pytest tests/test_m2_parcela.py -q
"""
import asyncio
import re
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.models.buyer_search_criteria import BuyerSearchCriteria
from app.services import buyer_matching
from app.services.property_review_audit_service import reasons_not_matching
from tests.test_properties_edit_modal import (  # noqa: F401  (db y env son fixtures)
    _edit_form,
    _flash,
    _list_html,
    _logs,
    _off_market_form,
    _post_update,
    _reload,
    _request,
    _row,
    db,
    env,
)


MARK = "PYTEST-PARCELA"
BACKEND = Path(__file__).resolve().parents[1]
NO_DATA = "sin dato (ni construidos, ni útiles, ni parcela)"


@pytest.fixture
def land(env):
    """Terreno de Ana como llega del CRM: construidos y útiles a 0, 9.000 m² de parcela."""
    from app.models.property import Property
    prop = Property(title=f"{MARK} Terreno", address="Camino Viejo 1", city="Jaén", zona="Centro",
                    property_type="Terreno", business_type="Venta", price=60000, status="Activa", moneda="EUR",
                    pais="España", m2_construidos=0, m2_utiles=0, m2_parcela=9000,
                    company_id=env.moyza.id, agent_id=env.ana.id, client_id=env.client.id)
    env.db.add(prop)
    env.db.flush()
    env.db.expire_all()
    return prop


def _detail_html(env, prop):
    from app.web.routes.properties import property_detail
    request = _request(env, env.admin, f"/properties/{prop.id}")
    response = asyncio.run(property_detail(prop.id, request, db=env.db))
    assert response.status_code == 200
    return response.body.decode("utf-8")


# ---------------------------------------------------------------------------
# D2.1 y D2.2: columna, migración y etiquetas
# ---------------------------------------------------------------------------

def test_columna_y_migracion(db):
    from sqlalchemy import inspect
    text = (BACKEND / "alembic" / "versions" / "a9b0c1d2e3f4_property_m2_parcela.py").read_text(encoding="utf-8")
    assert "revision = 'a9b0c1d2e3f4'" in text and "down_revision = 'f8a9b0c1d2e3'" in text
    columns = {c["name"]: c for c in inspect(db.connection()).get_columns("properties")}
    column = columns["m2_parcela"]
    assert str(column["type"]) == "NUMERIC(10, 2)" and column["nullable"]


def test_etiquetas():
    from app.services import off_market_service
    from app.web.routes.properties import _FIELD_LABELS
    from app.web.utils import property_form
    for labels in (_FIELD_LABELS, off_market_service.FIELD_LABELS, property_form.DECIMAL_FIELDS):
        assert labels["m2_parcela"] == "M2 parcela"
    # Off-Market: solo la etiqueta
    assert "m2_parcela" not in off_market_service._EXTRACTED
    assert "m2_parcela" not in off_market_service.REQUIRED


@pytest.mark.parametrize("raw, value, errors", [
    ("9000.50", Decimal("9000.50"), []), ("9000,5", Decimal("9000.5"), []), ("0", Decimal("0"), []),
    ("", None, []), ("abc", None, ["M2 parcela debe ser un número"]),
    ("-1", None, ["M2 parcela no puede ser negativo"]),
])
def test_extract_fields(raw, value, errors):
    from app.web.utils.property_form import extract_fields
    values, found = extract_fields({"m2_parcela": raw})
    assert found == errors and values.get("m2_parcela") == value


# ---------------------------------------------------------------------------
# D2.3: modal Editar
# ---------------------------------------------------------------------------

def test_modal_con_el_campo(env, land):
    html = _list_html(env, env.admin)
    assert 'data-m2-parcela="9000.00"' in _row(html, f"{MARK} Terreno")
    assert 'data-m2-parcela=""' in _row(html, env.props.normal.title)     # NULL: vacío

    features = html[html.index('data-crm-block="features"'):]
    features = features[:features.index("</details>")]
    assert re.search(r'<label for="m2_parcela"[^>]*>\s*M2 parcela\s*</label>', features)
    order = [features.index(f'name="{name}"') for name in ("m2_utiles", "m2_construidos", "m2_parcela", "planta")]
    assert order == sorted(order)
    # El JS lo rellena desde el data-*
    assert '"m2_parcela"' in html.split("const PROPERTY_FIELDS = [")[1].split("];")[0]


def test_editar_guarda_la_parcela_con_historial(env):
    prop = env.props.normal
    response = _post_update(env, env.admin, prop, _edit_form(prop, m2_parcela="1200.50"))
    assert _flash(response)["category"] == "success"
    prop = _reload(env, prop)
    assert prop.m2_parcela == Decimal("1200.50")
    [log] = _logs(env, prop, ["m2_parcela"])
    assert (log.field_label, log.old_value or "", log.new_value) == ("M2 parcela", "", "1200.50")

    # Reenviar el mismo valor (lo que pinta el data-*) no apunta nada
    _post_update(env, env.admin, prop, _edit_form(prop, m2_parcela=str(prop.m2_parcela)))
    assert len(_logs(env, prop, ["m2_parcela"])) == 1


def test_editar_off_market_no_borra_la_parcela(env):
    from app.services import off_market_service as svc
    env.moyza.ref_prefix = 1
    prop = svc.create(env.db, env.moyza, env.admin, _off_market_form(env, city=f"{MARK} Villanueva"))
    prop.m2_parcela = 700
    env.db.commit()
    svc.update(env.db, prop, _off_market_form(env, city=f"{MARK} Villanueva", price="140.000"), env.admin)
    assert _reload(env, prop).m2_parcela == 700
    assert _logs(env, prop, ["m2_parcela"]) == []


# ---------------------------------------------------------------------------
# D2.4: detalle
# ---------------------------------------------------------------------------

def test_detalle_muestra_la_parcela(env, land):
    html = _detail_html(env, land)
    assert "9,000 m² parcela" in html
    assert "m² construidos" not in html and "m² útiles" not in html       # a 0 no salen

    land.m2_construidos = 120
    env.db.commit()
    html = _detail_html(env, land)
    assert html.index("120 m² construidos") < html.index("9,000 m² parcela")

    land.m2_parcela = 0
    env.db.commit()
    assert "m² parcela" not in _detail_html(env, land)


# ---------------------------------------------------------------------------
# D2.5: cruce de m² (las tres copias)
# ---------------------------------------------------------------------------

SURFACES = [
    # construidos, útiles, parcela -> superficie
    (0, 0, 9000, 9000),
    (None, None, 9000, 9000),
    (0, None, 9000, 9000),
    (0, 450, 9000, 450),        # útiles antes que parcela
    (600, 450, 9000, 600),      # construidos manda
    (600, 0, 0, 600),
    (0, 0, 0, None),
    (None, None, None, None),
    (0, None, None, None),
]


@pytest.mark.parametrize("built, useful, plot, expected", SURFACES)
def test_property_surface(built, useful, plot, expected):
    def dec(value):
        return None if value is None else Decimal(value).quantize(Decimal("0.01"))
    prop = SimpleNamespace(m2_construidos=dec(built), m2_utiles=dec(useful), m2_parcela=dec(plot))
    assert buyer_matching.property_surface(prop) == expected


@pytest.mark.parametrize("built, useful, plot, surface", SURFACES)
@pytest.mark.parametrize("low, high", [(500, None), (None, 500), (400, 1000), (5000, 10000)])
def test_las_tres_copias_coinciden(env, land, built, useful, plot, surface, low, high):
    land.m2_construidos, land.m2_utiles, land.m2_parcela = built, useful, plot
    env.db.commit()
    criteria = BuyerSearchCriteria(property_types=["Terreno"], min_m2=low, max_m2=high)
    expected = surface is not None and (low is None or surface >= low) and (high is None or surface <= high)
    assert (land.id in {p.id for p in buyer_matching.matching_properties(env.db, criteria)}) is expected
    assert buyer_matching.criteria_matches_property(criteria, land) is expected
    assert (reasons_not_matching(criteria, land) == []) is expected


def test_terreno_a_cero_no_cumple_un_perfil_con_solo_maximo(env, land):
    """El fallo que arregla D2.5: 0 m² cumplía cualquier máximo."""
    criteria = BuyerSearchCriteria(property_types=["Terreno"], max_m2=1000)
    land.m2_parcela = 0
    env.db.commit()
    assert land not in buyer_matching.matching_properties(env.db, criteria)
    assert not buyer_matching.criteria_matches_property(criteria, land)
    assert reasons_not_matching(criteria, land) == [f"Superficie: {NO_DATA} supera el máximo 1.000 m²"]


def test_motivo_con_la_parcela(env, land):
    criteria = BuyerSearchCriteria(property_types=["Terreno"], min_m2=10000)
    assert reasons_not_matching(criteria, land) == [
        "Superficie: 9.000 m² por debajo del mínimo 10.000 m²"]
    criteria = BuyerSearchCriteria(property_types=["Terreno"], max_m2=1000)
    assert reasons_not_matching(criteria, land) == ["Superficie: 9.000 m² supera el máximo 1.000 m²"]


def test_perfil_sin_tipos_del_grupo_no_mira_la_parcela(env):
    """D3 de PLAN_PERFIL_TERRENOS_LOCALES.md: en un perfil de Piso los m² no filtran."""
    prop = env.props.normal
    prop.m2_construidos, prop.m2_parcela = 0, 50
    env.db.commit()
    criteria = BuyerSearchCriteria(property_types=["Piso"], min_m2=500)
    assert prop in buyer_matching.matching_properties(env.db, criteria)
    assert buyer_matching.criteria_matches_property(criteria, prop)
    assert reasons_not_matching(criteria, prop) == []
