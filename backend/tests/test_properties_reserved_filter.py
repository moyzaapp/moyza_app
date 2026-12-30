"""
Filtro «Reservadas» del listado de Propiedades (PLAN_PROPIEDADES_RESERVADAS.md).

- D1, D2: cuenta las dos vías, `estado_inmueble` «Reservado» del CRM (sin
  mayúsculas ni espacios) o estado comercial manual `status` = Reservada.
- D3: se siguen proponiendo a compradores y visitando, con aviso azul.
- D4: salen de «Activas» y de las tres selecciones de trabajo (informes
  automáticos, selector de informes y «sin actividad» del Inicio).
- D5: `is_available` conserva su significado (no es «No disponible»).

Usa el entorno de test_properties_portfolio_list.py (la ruta se llama en
proceso, contra PostgreSQL dentro de una transacción que se deshace al
terminar) y le añade las reservadas del CRM.

    docker exec moyza_backend python -m pytest tests/test_properties_reserved_filter.py -q
"""
import asyncio
import json
import re
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.core.constants import PropertyStatus
from tests.test_properties_portfolio_list import TAG
from tests.test_properties_portfolio_list import _mine_titles, _page, _readonly_titles, _request, _showing, _t
from tests.test_properties_portfolio_list import db, env  # noqa: F401 (fixtures)

CARD_HREF = 'href="/properties?filtro=reservadas"'
CARD_ACTIVE = "bg-blue-50 border-blue-500 ring-2 ring-blue-100"
# Etiqueta azul de ui.badge en la fila (el chip y la ficha dicen «Reservadas»)
RESERVED_BADGE = "Reservada\n</span>"


@pytest.fixture
def crm(env):  # noqa: F811
    """Reservadas por el CRM (status Activa): dos de Ana, una de Otto y una de Mo (MOES)."""
    from app.models.property import Property

    def prop(key, company, agent, estado, status=PropertyStatus.ACTIVE):
        item = Property(
            title=f"{TAG} {key}", referencia=f"PYCART-{key}", address=f"Calle {key} 1", city="Jaén",
            zona="Centro", property_type="Piso", business_type="Venta", price=150000, status=status,
            estado_inmueble=estado, market_entry_date=datetime.utcnow() - timedelta(days=400),
            company_id=company.id, agent_id=agent.id,
        )
        env.db.add(item)
        return item

    props = SimpleNamespace(
        ana=prop("ANA-CRM", env.moyza, env.agents.ana, "Reservado"),
        ana_raro=prop("ANA-CRM2", env.moyza, env.agents.ana, "  RESERVADO "),
        otto=prop("OTTO-CRM", env.moyza, env.agents.otto, "reservado"),
        mo=prop("MO-CRM", env.moes, env.agents.mo, "Reservado"),
    )
    env.db.flush()
    return props


def _card_count(html):
    """Número que pinta la ficha «Reservadas» (None si no está)."""
    start = html.find(CARD_HREF)
    if start < 0:
        return None
    match = re.search(r'<span class="[^"]*tabular-nums[^"]*">\s*(\d+)\s*</span>', html[start:start + 3000])
    return int(match.group(1)) if match else None


def _row(html, key):
    """HTML de la fila de la tabla con ese título."""
    title = f"{TAG} {key}"
    return next(row for row in re.findall(r"<tr\b.*?</tr>", html, re.S) if re.search(re.escape(title) + r"\s*<", row))


# ---------------------------------------------------------------------------
# Modelo
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("estado, status, reservada, disponible", [
    ("Reservado", "Activa", True, True),
    ("  rEsErVaDo ", "Activa", True, True),
    (None, "Reservada", True, True),
    ("No disponible", "Reservada", True, False),
    ("No disponible", "Activa", False, False),
    ("Buen estado", "Activa", False, True),
    (None, "Activa", False, True),
    (None, None, False, True),
])
def test_propiedad_y_clausulas_dicen_lo_mismo(env, estado, status, reservada, disponible):  # noqa: F811
    from app.models.property import Property
    item = env.props.ana_act
    env.db.query(Property).filter(Property.id == item.id).update(
        {Property.estado_inmueble: estado, Property.status: status}, synchronize_session=False)
    env.db.expire_all()

    def cumple(clause):
        return env.db.query(Property.id).filter(Property.id == item.id, clause).count() == 1

    assert (item.is_reserved, item.is_available) == (reservada, disponible)
    assert cumple(Property.reserved_clause()) is reservada
    # Sin estado_inmueble (NULL) la propiedad sigue en el mercado
    assert cumple(Property.in_market_clause()) is (disponible and not reservada)


# ---------------------------------------------------------------------------
# Ficha, filtro y contadores
# ---------------------------------------------------------------------------

def test_contador_con_las_dos_vias_y_fuera_de_activas(env, crm):  # noqa: F811
    response, html = _page(env, env.users.ana)
    # Las dos del CRM (una con mayúsculas y espacios) y la del estado comercial
    assert response.context["reserved_count"] == 3
    assert _card_count(html) == 3
    # No cuentan en Activas ni en No disponibles, pero sí en la cartera
    assert response.context["active_count"] == 1
    assert response.context["not_available_count"] == 1
    assert response.context["portfolio_count"] == 6
    assert _t("ANA-CRM", "ANA-CRM2", "ANA-RES") <= _mine_titles(response)
    # Ficha sin marcar, entre Activas y No disponibles
    assert CARD_ACTIVE not in html
    hrefs = [html.index(f'href="/properties?filtro={f}"') for f in ("activas", "reservadas", "no_disponible")]
    assert hrefs == sorted(hrefs)

    response, _ = _page(env, env.users.ana, filtro="activas")
    assert _mine_titles(response) == _t("ANA-ACT")


def test_filtro_reservadas_del_agente_solo_las_suyas(env, crm):  # noqa: F811
    response, html = _page(env, env.users.ana, filtro="reservadas")
    assert response.context["filtro"] == "reservadas"
    assert _mine_titles(response) == _t("ANA-CRM", "ANA-CRM2", "ANA-RES")
    # Ficha marcada, chip azul, «Quitar filtro» y filtro conservado al buscar
    assert CARD_ACTIVE in html
    assert _showing(html) == "Reservadas · 3"
    chip = html[html.index("Mostrando:"):]
    assert "bg-blue-100 text-blue-800" in chip[:chip.index("Reservadas")]
    assert "Quitar filtro" in html
    assert 'name="filtro" value="reservadas"' in html

    response, html = _page(env, env.users.ana, filtro="reservadas", search="PYCART-ANA-CRM2")
    assert _mine_titles(response) == _t("ANA-CRM2")
    # El contador de la ficha no depende de la búsqueda
    assert _card_count(html) == 3


def test_filtro_reservadas_del_admin_toda_la_empresa(env, crm):  # noqa: F811
    response, html = _page(env, env.users.admin, filtro="reservadas", search=TAG)
    # Las de MOYZA de cualquier agente; ni las de MOES ni las No disponibles
    assert _mine_titles(response) == _t("ANA-CRM", "ANA-CRM2", "ANA-RES", "OTTO-CRM", "OTTO-RES")
    assert _showing(html) == "Reservadas · 5"
    assert _card_count(html) == response.context["reserved_count"] >= 5


def test_sin_reservadas_la_ficha_sigue_y_la_tabla_lo_explica(env):  # noqa: F811
    env.props.ana_res.status = PropertyStatus.PAUSED
    env.db.flush()
    response, html = _page(env, env.users.ana, filtro="reservadas")
    assert response.context["properties"] == []
    assert _card_count(html) == 0
    assert "No hay propiedades reservadas" in html


# ---------------------------------------------------------------------------
# Etiqueta azul de la fila
# ---------------------------------------------------------------------------

def test_etiqueta_de_fila_sin_duplicar_el_estado_reservada(env, crm):  # noqa: F811
    _, html = _page(env, env.users.ana)
    fila_crm = _row(html, "ANA-CRM")
    assert "Activa\n</span>" in fila_crm and fila_crm.count(RESERVED_BADGE) == 1
    assert "bg-blue-100 text-blue-800" in fila_crm
    # Con el estado comercial Reservada, solo el badge de estado
    assert _row(html, "ANA-RES").count(RESERVED_BADGE) == 1
    assert RESERVED_BADGE not in _row(html, "ANA-ACT")
    assert RESERVED_BADGE not in _row(html, "ANA-NOD")


def test_etiqueta_en_las_pestanas_de_solo_lectura(env, crm):  # noqa: F811
    response, html = _page(env, env.users.ana, tab="others", search=TAG)
    rows = {p["title"]: p for p in response.context["other_properties"]}
    assert rows[f"{TAG} OTTO-CRM"]["is_reserved"] is True
    assert rows[f"{TAG} OTTO-CRM"]["is_available"] is True
    assert rows[f"{TAG} OTTO-RES"]["is_reserved"] is True
    assert rows[f"{TAG} OTTO-NOD"]["is_reserved"] is False
    for key in ("OTTO-CRM", "OTTO-RES"):
        assert _row(html, key).count(RESERVED_BADGE) == 1
    assert RESERVED_BADGE not in _row(html, "OTTO-NOD")

    response, html = _page(env, env.users.ana, tab="other_company", company_id=env.moes.id, search=TAG)
    assert f"{TAG} MO-CRM" in _readonly_titles(response)
    assert _row(html, "MO-CRM").count(RESERVED_BADGE) == 1


# ---------------------------------------------------------------------------
# D3: buscadores y sugerencias, con aviso
# ---------------------------------------------------------------------------

def test_buscador_de_alertas_indica_la_reservada(env, crm):  # noqa: F811
    from app.web.routes.alerts import search_properties
    response = asyncio.run(search_properties(
        _request(env, env.users.ana), q=f"{TAG} ANA", alert_id=None, db=env.db))
    results = {r["title"]: r for r in json.loads(response.body)["results"]}
    for key, reservada, disponible in (("ANA-CRM", True, True), ("ANA-RES", True, True),
                                       ("ANA-ACT", False, True), ("ANA-NOD", False, False)):
        item = results[f"{TAG} {key}"]
        assert (item["reserved"], item["available"]) == (reservada, disponible)


def test_se_sigue_sugiriendo_al_comprador_con_aviso_en_la_tarjeta(env, crm):  # noqa: F811
    from app.models.buyer_search_criteria import BuyerSearchCriteria
    from app.services import buyer_matching
    from app.web.template_env import templates

    criteria = BuyerSearchCriteria(property_type="Piso", business_type="Venta", max_price=200000, zones=["Centro"])
    titles = {p.title for p in buyer_matching.matching_properties(env.db, criteria, env.moyza.id)}
    assert f"{TAG} ANA-CRM" in titles

    card = templates.env.get_template("components/property_card.html").module.property_card
    assert RESERVED_BADGE in card(crm.ana)
    assert RESERVED_BADGE not in card(env.props.ana_act)


def test_seleccionar_propiedad_para_visita_avisa_de_la_reservada(env, crm):  # noqa: F811
    from app.web.routes.visits import select_property
    html = asyncio.run(select_property(_request(env, env.users.ana), db=env.db)).body.decode("utf-8")

    def card(prop):
        start = html.index(f'href="/visits/new/{prop.id}"')
        return html[start:html.index("</a>", start)]

    assert RESERVED_BADGE in card(crm.ana)
    assert RESERVED_BADGE in card(env.props.ana_res)
    assert RESERVED_BADGE not in card(env.props.ana_act)


# ---------------------------------------------------------------------------
# D4: fuera de las tres selecciones de trabajo
# ---------------------------------------------------------------------------

def test_informes_automaticos_no_incluyen_las_reservadas(env, crm):  # noqa: F811
    from sqlalchemy.orm import Session
    from app.jobs import scheduler

    ahora = datetime(2026, 12, 10, 9, 0)
    for item in (env.props.ana_act, env.props.ana_res, env.props.ana_nod, crm.ana, crm.ana_raro):
        item.auto_send_report = True
        item.report_frequency, item.report_day, item.report_hour = "MONTHLY", ahora.day, ahora.hour
    env.db.commit()

    enviados = []

    def session():
        return Session(bind=env.db.get_bind(), autoflush=False, join_transaction_mode="create_savepoint")

    with patch.object(scheduler, "SessionLocal", session), patch.object(scheduler, "datetime") as reloj, \
            patch.object(scheduler, "ReportJobService") as servicio:
        reloj.now.return_value = ahora
        servicio.return_value.execute.side_effect = lambda p: enviados.append(p.title) or True
        scheduler.check_automatic_reports()

    assert {t for t in enviados if t.startswith(TAG)} == _t("ANA-ACT")


def test_selector_de_informes_no_ofrece_las_reservadas(env, crm):  # noqa: F811
    from app.web.routes.reports import reports_page
    for user, esperadas in (
        (env.users.ana, _t("ANA-ACT", "ANA-PAU", "ANA-VEN", "ANA-ARC")),
        (env.users.admin, _t("ANA-ACT", "ANA-PAU", "ANA-VEN", "ANA-ARC", "OTTO-VEN")),
    ):
        response = asyncio.run(reports_page(_request(env, user), db=env.db))
        assert _mine_titles(response) == esperadas


def test_sin_actividad_del_inicio_no_incluye_las_reservadas(env, crm):  # noqa: F811
    from app.services.dashboard_service import DashboardService
    env.props.ana_act.market_entry_date = datetime.utcnow() - timedelta(days=400)
    env.db.flush()
    cartera = DashboardService(env.db, env.moyza.id).portfolio(env.agents.ana)
    assert [p.title for p in cartera["stale"]] == [f"{TAG} ANA-ACT"]
    assert cartera["stale_total"] == 1
