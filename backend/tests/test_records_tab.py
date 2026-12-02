"""
Pestaña Registros de Resultados Comerciales (PLAN_CAPTACIONES_BAJADAS_MANUALES.md,
fase 2, D3 y D4): antes «Cierres», lista las captaciones, bajadas de precio y
cierres registrados a mano en el año, con columna «Tipo» (badge), chips de
filtro (`?kind=`), totales de cabecera por tipo y un modal «Registrar» con el
tipo como primer campo. `?tab=cierres` sigue llevando a la misma pestaña.
Solo el admin la ve y registra.

Integración contra la app levantada (patrón de test_closings_routes.py; se
omiten si la app no responde). Usa el año 2001, sin datos reales: crea dos
agentes de MOYZA (uno con usuario agente) y lo borra todo al final (registros,
snapshots, agentes y usuario).

Ejecución dentro del contenedor:
    docker exec moyza_backend python -m pytest tests/test_records_tab.py -q
"""
import html
import json
import re

import pytest

from tests.test_closings_routes import _flash as _raw_flash
from tests.test_commercial_results import Client
from tests.test_commercial_results import _server_up

ADMIN_EMAIL = "admin@moyza.com"
TAG = "PYTEST-REGISTROS"
AGENT_EMAIL = "pytest.registros.agente@example.com"
OTHER_EMAIL = "pytest.registros.otro@example.com"
YEAR = 2001
TAB = f"/commercial-results?tab=registros&year={YEAR}"

pytestmark = pytest.mark.skipif(not _server_up(), reason="La app no responde; tests de integración omitidos")


@pytest.fixture(scope="module")
def setup():
    from app.db.session import SessionLocal
    from app.models.agent import Agent
    from app.models.agent_performance_report import AgentPerformanceReport
    from app.models.closing import Closing
    from app.models.company import Company
    from app.models.role import Role
    from app.models.user import User

    db = SessionLocal()
    moyza = db.query(Company).filter_by(code="MOYZA").one()
    role = db.query(Role).filter(Role.name.ilike("agent")).first()
    ana = Agent(name=f"{TAG} ANA", email=AGENT_EMAIL)
    ana.companies.append(moyza)
    bea = Agent(name=f"{TAG} BEA", email=OTHER_EMAIL)
    bea.companies.append(moyza)
    user = User(email=AGENT_EMAIL, full_name=f"{TAG} usuario", hashed_password="pytest-sin-login",
                role_id=role.id if role else None, is_active=True)
    user.companies.append(moyza)
    db.add_all([ana, bea, user])
    db.commit()
    data = {"ana_id": ana.id, "bea_id": bea.id, "moyza_id": moyza.id}
    yield data

    agent_ids = [ana.id, bea.id]
    db.query(Closing).filter(Closing.agent_id.in_(agent_ids)).delete(synchronize_session=False)
    db.query(AgentPerformanceReport).filter(AgentPerformanceReport.agent_id.in_(agent_ids)).delete(synchronize_session=False)
    db.query(User).filter(User.email == AGENT_EMAIL).delete(synchronize_session=False)
    for email in (AGENT_EMAIL, OTHER_EMAIL):
        found = db.query(Agent).filter(Agent.email == email).first()
        if found:
            found.companies.clear()
            db.delete(found)
    db.commit()
    db.close()


@pytest.fixture(scope="module")
def admin():
    return Client(ADMIN_EMAIL, "MOYZA")


def _records(*agent_ids):
    from app.db.session import SessionLocal
    from app.models.closing import Closing
    db = SessionLocal()
    try:
        return db.query(Closing).filter(Closing.agent_id.in_(agent_ids)).order_by(Closing.id).all()
    finally:
        db.close()


def _flash(headers) -> str:
    """Mensaje del flash (la cookie lleva una lista JSON de {category, message})."""
    raw = _raw_flash(headers)
    return " | ".join(item["message"] for item in json.loads(raw)) if raw else ""


def _create(client, **data):
    return client.post("/commercial-results/closings", data)


def _body(client, path):
    status, body, _ = client.get(path)
    assert status == 200
    return html.unescape(body)


def _row(body, record_id):
    return body.split(f'data-closing-row="{record_id}"', 1)[1].split("</tr>", 1)[0]


def _total(body, kind):
    block = body.split(f'data-records-total="{kind}"', 1)[1].split("</div>", 1)[0]
    total = int(re.search(r'tabular-nums">(\d+)</dd>', block).group(1))
    venta, alquiler = (int(n) for n in re.findall(r'(?:venta|alquiler) <span class="tabular-nums">(\d+)</span>', block))
    shared = re.search(r'tabular-nums">(\d+)</span> compartid[oa]s? entre dos agentes', block)
    return total, venta, alquiler, int(shared.group(1)) if shared else 0


@pytest.fixture(scope="module")
def records(admin, setup):
    """Una captación compartida (Venta), una bajada (Alquiler) y un cierre (Venta) en 2001."""
    cases = [
        ({"kind": "captacion", "agent_id": setup["ana_id"], "agent_id_2": setup["bea_id"],
          "closed_on": f"{YEAR}-02-10", "business_type": "Venta", "notes": "Exclusiva firmada"},
         f"Captación de {TAG} ANA y {TAG} BEA registrada (10/02/{YEAR})"),
        ({"kind": "bajada", "agent_id": setup["ana_id"], "closed_on": f"{YEAR}-03-05",
          "business_type": "Alquiler"}, f"Bajada de {TAG} ANA registrada (05/03/{YEAR})"),
        ({"kind": "cierre", "agent_id": setup["bea_id"], "closed_on": f"{YEAR}-04-20",
          "business_type": "Venta"}, f"Cierre de {TAG} BEA registrado (20/04/{YEAR})"),
    ]
    for data, message in cases:
        status, _, headers = _create(admin, **data)
        # Sin chip (return_kind vacío) se vuelve a Todos, al año del registro
        assert status == 302 and headers.get("location") == TAB
        assert _flash(headers) == message
    found = _records(setup["ana_id"], setup["bea_id"])
    by_kind = {}
    for record in found:
        by_kind.setdefault(record.kind, []).append(record)
    return by_kind


def test_alta_de_captacion_y_bajada_desde_el_formulario(records, setup):
    captaciones = records["captacion"]
    assert len(captaciones) == 2                     # un registro por agente
    assert {c.agent_id for c in captaciones} == {setup["ana_id"], setup["bea_id"]}
    assert captaciones[0].pair_key and captaciones[0].pair_key == captaciones[1].pair_key
    assert captaciones[0].notes == "Exclusiva firmada"
    (bajada,) = records["bajada"]
    assert (bajada.agent_id, bajada.business_type, str(bajada.closed_on)) == (setup["ana_id"], "Alquiler", f"{YEAR}-03-05")
    (cierre,) = records["cierre"]
    assert cierre.agent_id == setup["bea_id"]


def test_pestana_lista_los_tres_tipos_con_badge(admin, records):
    body = _body(admin, TAB)
    assert 'id="closingsTitle"' in body and ">Registros</h2>" in body
    assert 'aria-selected="true"' in body.split('href="/commercial-results?tab=registros"', 1)[1].split(">", 1)[0]
    captacion = records["captacion"][0]                # la fila es la del Agente 1 (id menor)
    rows = re.findall(r'data-closing-row="(\d+)"', body)
    assert str(records["captacion"][1].id) not in rows
    # Más reciente primero: cierre (abril), bajada (marzo), captación (febrero)
    expected = [str(records[k][0].id) for k in ("cierre", "bajada", "captacion")]
    assert [r for r in rows if r in expected] == expected
    for kind, label, tone in (("captacion", "Captación", "green"), ("bajada", "Bajada", "amber"), ("cierre", "Cierre", "blue")):
        row = _row(body, records[kind][0].id)
        assert f'data-record-kind="{kind}"' in body.split(f'data-closing-row="{records[kind][0].id}"', 1)[1].split(">", 1)[0]
        assert f"bg-{tone}-100 text-{tone}-800" in row and re.search(rf"</span>{label}\s*</span>", row)
    shared_row = _row(body, captacion.id)
    assert f"con {TAG} BEA" in shared_row and "Exclusiva firmada" in shared_row
    # Borrado con el texto del tipo
    assert "¿Eliminar la captación?" in shared_row
    assert f"Se eliminará la captación de {TAG} ANA y {TAG} BEA del 10/02/{YEAR} (Venta)." in shared_row
    assert "en la métrica Bajadas" in _row(body, records["bajada"][0].id)
    # Chips y modal
    for kind, chip in (("captacion", "Captaciones"), ("bajada", "Bajadas"), ("cierre", "Cierres")):
        assert f'href="{TAB}&kind={kind}"' in body and f">{chip}</a>" in body
    modal = body.split('id="closingModal"', 1)[1].split("</form>", 1)[0]
    kind_select = modal.split('id="closing_kind"', 1)[1].split("</select>", 1)[0]
    assert '<option value="" selected>Elige el tipo</option>' in kind_select
    assert re.findall(r'<option value="(\w+)"', kind_select) == ["captacion", "bajada", "cierre"]
    assert modal.index('id="closing_kind"') < modal.index('id="closing_agent"')
    assert '<input type="hidden" name="return_kind" value="">' in modal


def test_totales_por_tipo(admin, records):
    body = _body(admin, TAB)
    assert _total(body, "captacion") == (1, 1, 0, 1)   # compartida: cuenta 1 operación
    assert _total(body, "bajada") == (1, 0, 1, 0)
    assert _total(body, "cierre") == (1, 1, 0, 0)
    assert "1 compartida entre dos agentes" in re.sub(r"<[^>]+>", "", body.split('data-records-total="captacion"', 1)[1].split("</div>", 1)[0])
    # Con chip, los totales siguen siendo de los tres tipos
    filtered = _body(admin, f"{TAB}&kind=bajada")
    assert _total(filtered, "captacion") == (1, 1, 0, 1)


def test_chip_filtra_por_tipo(admin, records):
    body = _body(admin, f"{TAB}&kind=captacion")
    rows = re.findall(r'data-closing-row="(\d+)"', body)
    assert rows == [str(records["captacion"][0].id)]
    chips = body.split('aria-label="Filtrar registros por tipo"', 1)[1].split("</div>", 1)[0]
    active = re.findall(r'<a href="([^"]+)"\s+aria-current="true"', chips)
    assert active == [f"{TAB}&kind=captacion"]
    # El año conserva el chip y el modal llega con el tipo elegido
    assert f'href="/commercial-results?tab=registros&year={YEAR + 1}&kind=captacion"' in body
    modal = body.split('id="closingModal"', 1)[1].split("</form>", 1)[0]
    assert '<option value="captacion" selected>Captación</option>' in modal
    assert '<input type="hidden" name="return_kind" value="captacion">' in modal

    assert re.findall(r'data-closing-row="(\d+)"', _body(admin, f"{TAB}&kind=bajada")) == [str(records["bajada"][0].id)]
    # Tipo desconocido: Todos
    assert len(re.findall(r'data-closing-row="(\d+)"', _body(admin, f"{TAB}&kind=otro"))) == 3


def test_vacios_con_y_sin_chip(admin, setup):
    assert "Aún no hay registros en 2000" in _body(admin, "/commercial-results?tab=registros&year=2000")
    body = _body(admin, "/commercial-results?tab=registros&year=2000&kind=captacion")
    assert "No hay captaciones en 2000" in body
    assert "No hay bajadas de precio en 2000" in _body(admin, "/commercial-results?tab=registros&year=2000&kind=bajada")


def test_alias_cierres_lleva_a_registros(admin, records):
    body = _body(admin, f"/commercial-results?tab=cierres&year={YEAR}")
    assert ">Registros</h2>" in body
    rows = re.findall(r'data-closing-row="(\d+)"', body)
    assert str(records["bajada"][0].id) in rows and str(records["cierre"][0].id) in rows


def test_registrar_y_borrar_desde_un_chip_vuelve_al_chip(admin, setup, records):
    status, _, headers = _create(admin, kind="bajada", agent_id=setup["bea_id"], closed_on=f"{YEAR}-06-01",
                                 business_type="Venta", return_kind="captacion")
    # Desde un chip se vuelve al chip del tipo registrado, para ver la fila nueva
    assert status == 302 and headers.get("location") == f"{TAB}&kind=bajada"
    new = [r for r in _records(setup["bea_id"]) if r.kind == "bajada"]
    assert len(new) == 1
    # Error de validación: vuelve al chip desde el que se intentó
    status, _, headers = _create(admin, kind="bajada", agent_id="", closed_on=f"{YEAR}-06-01",
                                 business_type="Venta", return_kind="bajada")
    assert headers.get("location") == "/commercial-results?tab=registros&kind=bajada"
    assert "Elige un agente activo" in _flash(headers)

    status, _, headers = admin.post(f"/commercial-results/closings/{new[0].id}/delete", {"return_kind": "bajada"})
    assert status == 302 and headers.get("location") == f"{TAB}&kind=bajada"
    assert _flash(headers) == "Bajada eliminada"
    assert [r for r in _records(setup["bea_id"]) if r.kind == "bajada"] == []


def test_agente_no_ve_la_pestana_ni_registra(setup):
    agent = Client(AGENT_EMAIL, "MOYZA")
    for path in (TAB, f"/commercial-results?tab=cierres&year={YEAR}"):
        status, body, headers = agent.get(path)
        assert status == 302 and headers.get("location") == "/alerts"
        assert 'data-modal-open="closingModal"' not in body
    status, _, headers = _create(agent, kind="captacion", agent_id=setup["ana_id"], closed_on=f"{YEAR}-07-01",
                                 business_type="Venta")
    assert status == 302 and headers.get("location") == "/alerts"
    assert not [r for r in _records(setup["ana_id"]) if str(r.closed_on) == f"{YEAR}-07-01"]
