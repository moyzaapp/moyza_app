"""
Captaciones y bajadas registradas a mano, como los cierres
(PLAN_CAPTACIONES_BAJADAS_MANUALES.md, fase 1).

- `closing_service.create_closing(..., kind=)` guarda el tipo en los dos
  registros (uno o dos agentes, de cualquier empresa: cada registro en la
  empresa de su agente) y `delete_closing` devuelve el tipo borrado.
- La métrica de captaciones y bajadas cuenta solo esos registros mientras el
  indicador esté en `MANUAL_INDICATORS` (D2); sin la clave vuelve el cálculo
  automático (propiedades del CRM e histórico de precios).
- `refresh_manual_snapshot` recalcula los snapshots congelados del
  indicador: captaciones y bajadas también la semana.
- La lupa lista los registros manuales (D6) y la actividad reciente del
  admin los pinta como «Captación · …» y «Bajada · …» (D5).
- Hora de registro (PLAN_CAPTACIONES_HORA_REGISTRO.md): en la semana
  comercial decide el momento del registro (`closing_moment_sql`, igual que
  `business_week.record_moment`); mes y año, `closed_on`. Fechas y horas de
  registro fijas: no dependen del reloj real.

Con base de datos (se omiten si no hay conexión), dentro de una transacción
externa que se deshace al terminar: no dejan datos.

Ejecución dentro del contenedor:
    docker exec moyza_backend python -m pytest tests/test_manual_results.py -q
"""
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.core.constants import ManualResultKind
from app.core.constants import PeriodType
from app.models.agent import Agent
from app.models.agent_performance_report import AgentPerformanceReport
from app.core import business_week
from app.core.config import settings
from app.models.closing import Closing
from app.models.closing import closing_moment_sql
from app.models.property import Property
from app.models.property_price_history import PropertyPriceHistory
from app.services import closing_service
from app.services import performance_report_service
from app.services.closing_service import ClosingError
from app.services.dashboard_service import DashboardService
from app.services.performance_report_service import MANUAL_INDICATORS
from app.services.performance_report_service import PerformanceReportService


MARCH = (datetime(2025, 3, 1), datetime(2025, 3, 31, 23, 59, 59))
# Semana ANTIGUA del lunes 10 al domingo 16 de marzo de 2025 (snapshot congelado
# antes de la semana comercial; PLAN_SEIS_CAMBIOS_DICIEMBRE.md §A, decisión 4)
WEEK = (datetime(2025, 3, 10), datetime(2025, 3, 16, 23, 59, 59))
# Semana comercial del viernes 7 mar 14:00 al viernes 14 mar 13:59:59 Madrid (UTC+1)
BUSINESS_WEEK = (datetime(2025, 3, 7, 13, 0), datetime(2025, 3, 14, 12, 59, 59))
# La siguiente: del viernes 14 mar 14:00 al viernes 21 mar 13:59:59 Madrid
NEXT_BUSINESS_WEEK = (datetime(2025, 3, 14, 13, 0), datetime(2025, 3, 21, 12, 59, 59))
APRIL = (datetime(2025, 4, 1), datetime(2025, 4, 30, 23, 59, 59))
FRI_14 = date(2025, 3, 14)


# ---------------------------------------------------------------------------
# Sin base de datos
# ---------------------------------------------------------------------------

def test_tipos_etiquetas_e_indicadores():
    assert ManualResultKind.values() == ("captacion", "bajada", "cierre")
    assert ManualResultKind.is_valid("bajada") and not ManualResultKind.is_valid("venta")
    assert not ManualResultKind.is_valid(None)
    assert [ManualResultKind.label(k) for k in ManualResultKind.values()] == [
        "Captación", "Bajada de precio", "Cierre",
    ]
    assert [ManualResultKind.indicator(k) for k in ManualResultKind.values()] == [
        "captaciones_crm", "bajadas", "cierres",
    ]
    # El interruptor, hoy: los tres indicadores son manuales
    assert MANUAL_INDICATORS == {"captaciones_crm": "captacion", "bajadas": "bajada", "cierres": "cierre"}


def test_frase_de_la_regla_manual_y_automatica(monkeypatch):
    agent, company = SimpleNamespace(name="Laura"), SimpleNamespace(name="MOYZA")
    rule = PerformanceReportService.indicator_rule_text

    assert "captaciones registradas por el administrador" in rule("captaciones_crm", agent, *MARCH, company)
    assert "bajadas de precio registradas por el administrador" in rule("bajadas", agent, *MARCH, company)
    assert "registrados por el administrador" in rule("cierres", agent, *MARCH, company)

    # Mes: sin la aclaración de la hora de registro
    for indicator in ("captaciones_crm", "bajadas", "cierres"):
        assert "hora de registro" not in rule(indicator, agent, *MARCH, company)

    monkeypatch.setattr(performance_report_service, "MANUAL_INDICATORS", {"cierres": "cierre"})
    assert "fecha de entrada al mercado" in rule("captaciones_crm", agent, *MARCH, company)
    assert "cambios de precio a la baja" in rule("bajadas", agent, *MARCH, company)


def test_frase_de_la_regla_manual_en_semana_comercial():
    """PLAN_CAPTACIONES_HORA_REGISTRO.md: en una semana comercial la frase
    aclara que el registro del mismo día cuenta por su hora de registro."""
    agent, company = SimpleNamespace(name="Laura"), SimpleNamespace(name="MOYZA")
    rule = PerformanceReportService.indicator_rule_text
    week = business_week.week_bounds(business_week.week_start_for_date(date(2026, 12, 18)))
    note = "un registro hecho el mismo día de su fecha cuenta por la hora de registro (corte: viernes 14:00)"

    for indicator in ("captaciones_crm", "bajadas", "cierres"):
        text = rule(indicator, agent, *week, company)
        assert note in text, indicator
        assert "Laura" in text and "MOYZA" in text
    # Días de la semana (viernes 18 a jueves 24) seguidos de la aclaración
    assert "con fecha entre el 18 y el 24 de diciembre de 2026; un registro hecho" in rule(
        "captaciones_crm", agent, *week, company)
    # Una semana antigua (lunes 00:00 UTC) no lleva la aclaración
    legacy = (datetime(2026, 11, 23), datetime(2026, 11, 29, 23, 59, 59))
    assert "hora de registro" not in rule("captaciones_crm", agent, *legacy, company)


# ---------------------------------------------------------------------------
# Base de datos (transacción externa deshecha al terminar)
# ---------------------------------------------------------------------------

@pytest.fixture
def db():
    from sqlalchemy.orm import Session
    from app.db.session import engine
    try:
        connection = engine.connect()
    except Exception as e:  # pragma: no cover - depende del entorno
        pytest.skip(f"Sin base de datos: {e}")
    transaction = connection.begin()
    session = Session(bind=connection, autoflush=False, join_transaction_mode="create_savepoint")
    yield session
    session.close()
    transaction.rollback()
    connection.close()


@pytest.fixture
def ctx(db):
    """MOYZA y MOES; Ana y Bea en MOYZA, Mía solo en MOES y una propiedad de Ana en MOYZA."""
    from app.models.company import Company
    from app.models.user import User

    moyza = db.query(Company).filter_by(code="MOYZA").one()
    moes = db.query(Company).filter_by(code="MOES").one()
    user = db.query(User).order_by(User.id).first()
    if user is None:
        pytest.skip("Sin usuarios en la base de datos")

    def agent(name, company):
        found = Agent(name=f"PYTEST-MANUAL {name}", email=f"pytest.manual.{name.lower()}@example.com")
        found.companies.append(company)
        db.add(found)
        return found

    ana, bea, mia = agent("ANA", moyza), agent("BEA", moyza), agent("MIA", moes)
    db.flush()
    prop = Property(title="PYTEST-MANUAL PISO", referencia="PYT-MAN-1", city="Jaén", company_id=moyza.id,
                    agent_id=ana.id, business_type="Venta", market_entry_date=datetime(2025, 3, 11), price=100000)
    db.add(prop)
    db.flush()
    return SimpleNamespace(db=db, moyza=moyza, moes=moes, user=user, ana=ana, bea=bea, mia=mia, prop=prop)


def _create(ctx, kind, agent_ids, closed_on=date(2025, 3, 12), business_type="Venta", company=None, **kwargs):
    return closing_service.create_closing(ctx.db, (company or ctx.moyza).id, agent_ids, business_type, closed_on,
                                          created_by=ctx.user.id, kind=kind, **kwargs)


def _metrics(ctx, agent, company=None, bounds=MARCH):
    return PerformanceReportService(ctx.db, (company or ctx.moyza).id).calculate_metrics(agent.id, *bounds)


def _locked(ctx, agent, period_type, bounds, company=None, **metrics):
    report = AgentPerformanceReport(
        agent_id=agent.id, company_id=(company or ctx.moyza).id, period_type=period_type,
        period_start=bounds[0], period_end=bounds[1], is_locked=True, locked_at=datetime(2025, 4, 1, 3, 0),
        admin_notes="Nota", **metrics,
    )
    ctx.db.add(report)
    ctx.db.flush()
    return report


@pytest.mark.parametrize("kind, indicator", [("captacion", "captaciones_crm"), ("bajada", "bajadas")])
def test_alta_y_borrado_de_un_agente(ctx, kind, indicator):
    (record,) = _create(ctx, kind, [ctx.ana.id], business_type="Alquiler", property_id=ctx.prop.id, notes=" Nota ")
    assert (record.kind, record.company_id, record.notes, record.pair_key) == (kind, ctx.moyza.id, "Nota", None)

    m = _metrics(ctx, ctx.ana)
    sale_key, rent_key = performance_report_service.BREAKDOWN_KEYS[indicator]
    assert (m[indicator], m[sale_key], m[rent_key]) == (1, 0, 1)
    # Cada tipo cuenta solo en su indicador
    others = {"captaciones_crm", "bajadas", "cierres"} - {indicator}
    assert all(m[other] == 0 for other in others)

    deleted = closing_service.delete_closing(ctx.db, ctx.moyza.id, record.id)
    assert (deleted.kind, deleted.agent_ids, deleted.shared) == (kind, [ctx.ana.id], False)
    assert deleted.closed_on == date(2025, 3, 12)
    assert _metrics(ctx, ctx.ana)[indicator] == 0


@pytest.mark.parametrize("kind, indicator", [("captacion", "captaciones_crm"), ("bajada", "bajadas")])
def test_alta_y_borrado_de_dos_agentes(ctx, kind, indicator):
    first, second = _create(ctx, kind, [ctx.ana.id, ctx.bea.id])
    assert first.kind == second.kind == kind
    assert first.pair_key and first.pair_key == second.pair_key
    assert (first.shared_with_agent_id, second.shared_with_agent_id) == (ctx.bea.id, ctx.ana.id)
    # Cada agente suma 1 (D4)
    assert _metrics(ctx, ctx.ana)[indicator] == _metrics(ctx, ctx.bea)[indicator] == 1

    deleted = closing_service.delete_closing(ctx.db, ctx.moyza.id, second.id)
    assert deleted.kind == kind and deleted.shared and sorted(deleted.agent_ids) == sorted([ctx.ana.id, ctx.bea.id])
    assert ctx.db.query(Closing).filter(Closing.agent_id.in_([ctx.ana.id, ctx.bea.id])).count() == 0


@pytest.mark.parametrize("kind, indicator", [("captacion", "captaciones_crm"), ("bajada", "bajadas")])
def test_entre_empresas_cada_registro_en_la_de_su_agente(ctx, kind, indicator):
    ana_record, mia_record = _create(ctx, kind, [ctx.ana.id, ctx.mia.id])
    assert (ana_record.company_id, mia_record.company_id) == (ctx.moyza.id, ctx.moes.id)
    assert _metrics(ctx, ctx.ana)[indicator] == 1
    assert _metrics(ctx, ctx.mia, company=ctx.moes)[indicator] == 1
    # Mía no es de MOYZA: allí no suma
    assert _metrics(ctx, ctx.mia)[indicator] == 0

    # Borrar desde MOES quita los dos
    deleted = closing_service.delete_closing(ctx.db, ctx.moes.id, mia_record.id)
    assert deleted.shared and deleted.kind == kind
    assert _metrics(ctx, ctx.ana)[indicator] == 0


def test_tipo_no_valido(ctx):
    for kind in ("", "venta", None):
        with pytest.raises(ClosingError, match="Indica el tipo de registro"):
            _create(ctx, kind, [ctx.ana.id])
    assert ctx.db.query(Closing).filter(Closing.agent_id == ctx.ana.id).count() == 0


def test_por_defecto_es_cierre(ctx):
    (record,) = closing_service.create_closing(ctx.db, ctx.moyza.id, [ctx.ana.id], "Venta", date(2025, 3, 12))
    assert record.kind == ManualResultKind.CIERRE
    assert _metrics(ctx, ctx.ana)["cierres"] == 1


def test_lo_automatico_no_suma_mientras_sea_manual(ctx):
    # La propiedad entra al mercado en marzo y baja de precio: no cuenta
    ctx.db.add(PropertyPriceHistory(property_id=ctx.prop.id, old_price=100, new_price=90,
                                    created_at=datetime(2025, 3, 12)))
    ctx.db.flush()
    m = _metrics(ctx, ctx.ana)
    assert (m["captaciones_crm"], m["bajadas"]) == (0, 0)

    _create(ctx, "captacion", [ctx.ana.id])
    m = _metrics(ctx, ctx.ana)
    assert (m["captaciones_crm"], m["bajadas"]) == (1, 0)


def test_interruptor_sin_la_clave_vuelve_lo_automatico(ctx, monkeypatch):
    ctx.db.add(PropertyPriceHistory(property_id=ctx.prop.id, old_price=100, new_price=90,
                                    created_at=datetime(2025, 3, 12)))
    ctx.db.flush()
    _create(ctx, "captacion", [ctx.ana.id], business_type="Alquiler")
    _create(ctx, "captacion", [ctx.ana.id], business_type="Alquiler")
    _create(ctx, "bajada", [ctx.ana.id])

    monkeypatch.setattr(performance_report_service, "MANUAL_INDICATORS", {"cierres": "cierre"})
    m = _metrics(ctx, ctx.ana)
    # Cuentan la propiedad y su bajada del CRM; los registros manuales, no
    assert (m["captaciones_crm"], m["captaciones_venta"], m["captaciones_alquiler"]) == (1, 1, 0)
    assert m["bajadas"] == 1

    svc = PerformanceReportService(ctx.db, ctx.moyza.id)
    rows = svc.indicator_rows("captaciones_crm", ctx.ana.id, *MARCH)
    assert [r["id"] for r in rows] == [ctx.prop.id] and "manual" not in rows[0]
    # Con el indicador automático no se recalculan sus snapshots
    _locked(ctx, ctx.ana, PeriodType.MONTHLY, MARCH, captaciones_crm=7)
    assert svc.refresh_manual_snapshot("captaciones_crm", ctx.ana.id, date(2025, 3, 12)) == []


def test_refresco_del_snapshot_semanal_mensual_y_anual_de_captaciones(ctx):
    week = _locked(ctx, ctx.ana, PeriodType.WEEKLY, WEEK, captaciones_crm=3, captaciones_venta=3,
                   captaciones_alquiler=0, bajadas=2, cierres=1, hojas_visita=4)
    month = _locked(ctx, ctx.ana, PeriodType.MONTHLY, MARCH, captaciones_crm=5, bajadas=2)
    year = _locked(ctx, ctx.ana, PeriodType.YEARLY, (datetime(2025, 1, 1), datetime(2025, 12, 31, 23, 59, 59)),
                   captaciones_crm=9)
    # Otra semana y otra empresa: no se tocan
    other_week = _locked(ctx, ctx.ana, PeriodType.WEEKLY, (datetime(2025, 3, 3), datetime(2025, 3, 9, 23, 59, 59)),
                         captaciones_crm=6)
    moes_week = _locked(ctx, ctx.ana, PeriodType.WEEKLY, WEEK, company=ctx.moes, captaciones_crm=8)

    (record,) = _create(ctx, "captacion", [ctx.ana.id], closed_on=date(2025, 3, 12), business_type="Alquiler")

    # Solo cuenta lo manual: una captación de alquiler
    assert (week.captaciones_crm, week.captaciones_venta, week.captaciones_alquiler) == (1, 0, 1)
    assert (month.captaciones_crm, year.captaciones_crm) == (1, 1)
    # El resto del snapshot se conserva
    assert (week.bajadas, week.cierres, week.hojas_visita, week.admin_notes) == (2, 1, 4, "Nota")
    assert week.is_locked and week.locked_at == datetime(2025, 4, 1, 3, 0)
    assert (other_week.captaciones_crm, moes_week.captaciones_crm) == (6, 8)

    # La URL de ese lunes abre ahora la semana comercial que lo contiene (viernes 7
    # a jueves 13), sin snapshot: se calcula en vivo y también ve la captación
    svc = PerformanceReportService(ctx.db, ctx.moyza.id)
    period = svc.period(PeriodType.WEEKLY, "2025-03-10")
    assert (period.start, period.end) == BUSINESS_WEEK
    metrics, report = svc.metrics_for_period(ctx.ana.id, period)
    assert report is None and metrics["captaciones_crm"] == 1

    closing_service.delete_closing(ctx.db, ctx.moyza.id, record.id)
    assert (week.captaciones_crm, month.captaciones_crm, year.captaciones_crm) == (0, 0, 0)


def test_refresco_del_snapshot_de_la_semana_comercial(ctx):
    """El viernes cuenta en la semana que empieza ese viernes a las 14:00; el
    jueves, en la anterior. Los dos snapshots se recalculan cada uno con lo suyo."""
    week = _locked(ctx, ctx.ana, PeriodType.WEEKLY, BUSINESS_WEEK, captaciones_crm=5)
    previous = _locked(ctx, ctx.ana, PeriodType.WEEKLY,
                       (datetime(2025, 2, 28, 13, 0), datetime(2025, 3, 7, 12, 59, 59)), captaciones_crm=5)

    _create(ctx, "captacion", [ctx.ana.id], closed_on=date(2025, 3, 7))    # viernes
    assert (week.captaciones_crm, previous.captaciones_crm) == (1, 5)
    _create(ctx, "captacion", [ctx.ana.id], closed_on=date(2025, 3, 6))    # jueves
    assert (week.captaciones_crm, previous.captaciones_crm) == (1, 1)
    _create(ctx, "captacion", [ctx.ana.id], closed_on=date(2025, 3, 13))   # jueves siguiente
    assert week.captaciones_crm == 2

    # La tarjeta de esa semana (cualquier día de viernes a jueves en la URL) lee el snapshot
    svc = PerformanceReportService(ctx.db, ctx.moyza.id)
    for day in ("2025-03-07", "2025-03-10", "2025-03-13"):
        period = svc.period(PeriodType.WEEKLY, day)
        assert (period.start, period.end) == BUSINESS_WEEK
        metrics, report = svc.metrics_for_period(ctx.ana.id, period)
        assert report is week and metrics["captaciones_crm"] == 2


def test_refresco_del_snapshot_semanal_de_bajadas_y_cierres_sin_semana(ctx):
    week = _locked(ctx, ctx.ana, PeriodType.WEEKLY, WEEK, bajadas=4, cierres=2)
    _create(ctx, "bajada", [ctx.ana.id, ctx.bea.id])
    assert (week.bajadas, week.bajadas_venta) == (1, 1)

    # Cierres no tiene objetivo semanal: su semana no se recalcula
    _create(ctx, "cierre", [ctx.ana.id])
    assert week.cierres == 2


def test_filas_de_la_lupa_y_csv(ctx):
    from app.web.routes.commercial_results import METRIC_CSV_COLUMNS
    from app.web.routes.commercial_results import _is_manual_metric

    _create(ctx, "captacion", [ctx.ana.id, ctx.bea.id], closed_on=date(2025, 3, 20),
            property_id=ctx.prop.id, notes="Exclusiva")
    _create(ctx, "captacion", [ctx.ana.id], closed_on=date(2025, 3, 5), business_type="Alquiler")
    _create(ctx, "bajada", [ctx.ana.id], closed_on=date(2025, 3, 7))

    svc = PerformanceReportService(ctx.db, ctx.moyza.id)
    rows = svc.indicator_rows("captaciones_crm", ctx.ana.id, *MARCH)
    assert len(rows) == svc.calculate_metrics(ctx.ana.id, *MARCH)["captaciones_crm"] == 2
    first = rows[0]
    assert first["manual"] is True
    assert (first["record_kind"], first["record_label"]) == ("captacion", "Captación")
    assert (first["date"], first["kind"], first["notes"]) == (date(2025, 3, 20), "venta", "Exclusiva")
    assert first["shared_with"] == "PYTEST-MANUAL BEA"
    assert (first["property_id"], first["property_ref"], first["property_title"]) == (
        ctx.prop.id, "PYT-MAN-1", "PYTEST-MANUAL PISO",
    )
    assert rows[1]["property_id"] is None and rows[1]["kind"] == "alquiler"

    (bajada,) = svc.indicator_rows("bajadas", ctx.ana.id, *MARCH)
    assert (bajada["record_label"], bajada["date"]) == ("Bajada de precio", date(2025, 3, 7))

    # CSV: las columnas de los registros manuales
    assert _is_manual_metric("captaciones_crm") and _is_manual_metric("bajadas")
    columns = METRIC_CSV_COLUMNS["cierres"]
    assert [value(first) for _, value in columns][:3] == ["20/03/2025", "Venta", "PYTEST-MANUAL BEA"]


def test_actividad_reciente_del_admin(ctx):
    now = datetime.utcnow()
    today = now.date()
    _create(ctx, "captacion", [ctx.ana.id, ctx.bea.id], closed_on=today, property_id=ctx.prop.id)
    _create(ctx, "bajada", [ctx.ana.id], closed_on=today, business_type="Alquiler")
    _create(ctx, "cierre", [ctx.ana.id], closed_on=today)
    # La propiedad «captada» por el CRM hoy y su bajada no salen (D5)
    ctx.prop.market_entry_date = now - timedelta(minutes=1)
    ctx.db.add(PropertyPriceHistory(property_id=ctx.prop.id, old_price=100, new_price=90,
                                    created_at=now - timedelta(minutes=1)))
    ctx.db.flush()

    svc = DashboardService(ctx.db, ctx.moyza.id)
    events = [e for e in svc.activity_feed(now=now + timedelta(seconds=5)) if "PYTEST-MANUAL" in e["text"]
              or "PYTEST-MANUAL" in e["title"]]
    by_kind = {}
    for event in events:
        by_kind.setdefault(event["kind"], []).append(event)

    assert set(by_kind) == {"captacion", "bajada", "closing"}
    (captacion,) = by_kind["captacion"]       # un evento por operación compartida
    assert captacion["title"] == "Captación · PYTEST-MANUAL PISO"
    assert captacion["text"].startswith("PYTEST-MANUAL ANA y PYTEST-MANUAL BEA · Venta · captada el ")
    assert (captacion["icon"], captacion["tone"]) == ("home", "gray")
    (bajada,) = by_kind["bajada"]
    assert bajada["title"] == "Bajada · Alquiler"
    assert (bajada["icon"], bajada["tone"]) == ("trending_down", "amber")
    assert bajada["href"].startswith("/commercial-results?tab=registros&year=")
    assert bajada["href"].endswith("&kind=bajada")
    assert by_kind["closing"][0]["title"].startswith("Cierre · ")


def test_actividad_reciente_con_el_interruptor_vuelve_lo_automatico(ctx, monkeypatch):
    now = datetime.utcnow()
    _create(ctx, "captacion", [ctx.ana.id], closed_on=now.date(), property_id=ctx.prop.id)
    ctx.prop.market_entry_date = now - timedelta(minutes=1)
    ctx.db.flush()

    monkeypatch.setattr(performance_report_service, "MANUAL_INDICATORS", {"cierres": "cierre"})
    events = [e for e in DashboardService(ctx.db, ctx.moyza.id).activity_feed(now=now + timedelta(seconds=5))
              if "PYTEST-MANUAL" in e["title"]]
    assert [e["kind"] for e in events] == ["capture"]


def _admin_request(ctx):
    """Petición del admin con la empresa activa MOYZA (lo que deja AuthMiddleware)."""
    from starlette.requests import Request
    from app.models.role import Role
    from app.models.user import User

    admin = (
        ctx.db.query(User).join(Role, Role.id == User.role_id)
        .filter(Role.name.ilike("admin"), User.is_active.isnot(False)).order_by(User.id).first()
    )
    if admin is None:
        pytest.skip("Sin admin en la base de datos")

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    return Request({
        "type": "http", "method": "POST", "scheme": "http", "server": ("testserver", 80),
        "path": "/commercial-results/closings", "root_path": "", "query_string": b"",
        "headers": [(b"host", b"testserver")],
        "state": {"user": admin, "company": ctx.moyza},
    }, receive)


def _flash(response) -> str:
    import base64
    import re
    cookie = response.headers.get("set-cookie", "")
    match = re.search(r'moyza_flash="?([^";]+)', cookie)
    return base64.b64decode(match.group(1)).decode("utf-8") if match else ""


@pytest.mark.parametrize("kind, created, deleted", [
    ("captacion", "Captación de PYTEST-MANUAL ANA y PYTEST-MANUAL BEA registrada (12/03/2025)",
     "Captación eliminada a los dos agentes"),
    ("bajada", "Bajada de PYTEST-MANUAL ANA y PYTEST-MANUAL BEA registrada (12/03/2025)",
     "Bajada eliminada a los dos agentes"),
    ("cierre", "Cierre de PYTEST-MANUAL ANA y PYTEST-MANUAL BEA registrado (12/03/2025)",
     "Cierre eliminado a los dos agentes"),
])
def test_ruta_alta_y_borrado_con_tipo(ctx, kind, created, deleted):
    import asyncio
    from app.web.routes import commercial_results as routes

    response = asyncio.run(routes.create_closing(
        _admin_request(ctx), agent_id=str(ctx.ana.id), agent_id_2=str(ctx.bea.id), closed_on="2025-03-12",
        business_type="Venta", property_id="", notes="", kind=kind, db=ctx.db,
    ))
    assert response.status_code == 302 and created in _flash(response)
    records = ctx.db.query(Closing).filter(Closing.agent_id.in_([ctx.ana.id, ctx.bea.id])).all()
    assert len(records) == 2 and {r.kind for r in records} == {kind}

    response = asyncio.run(routes.delete_closing(records[0].id, _admin_request(ctx), db=ctx.db))
    assert deleted in _flash(response)


def test_ruta_tipo_no_valido(ctx):
    import asyncio
    from app.web.routes import commercial_results as routes

    response = asyncio.run(routes.create_closing(
        _admin_request(ctx), agent_id=str(ctx.ana.id), agent_id_2="", closed_on="2025-03-12",
        business_type="Venta", property_id="", notes="", kind="otra", db=ctx.db,
    ))
    assert "Indica el tipo de registro" in _flash(response)
    assert ctx.db.query(Closing).filter(Closing.agent_id == ctx.ana.id).count() == 0


# ---------------------------------------------------------------------------
# Hora de registro (PLAN_CAPTACIONES_HORA_REGISTRO.md, fase 1)
# ---------------------------------------------------------------------------

def _record(ctx, closed_on, created_at, kind="captacion", agent=None, business_type="Venta"):
    """Registro manual con `created_at` fijo (sin pasar por el servicio ni por el reloj)."""
    record = Closing(company_id=ctx.moyza.id, agent_id=(agent or ctx.ana).id, kind=kind,
                     business_type=business_type, closed_on=closed_on, created_by=ctx.user.id,
                     created_at=created_at)
    ctx.db.add(record)
    ctx.db.flush()
    return record


def _fixed_utcnow(monkeypatch, moment):
    """`datetime.utcnow()` de `closing_service` fijo en `moment` (hora de registro del alta)."""
    class FixedDatetime(datetime):
        @classmethod
        def utcnow(cls):
            return moment
    monkeypatch.setattr(closing_service, "datetime", FixedDatetime)


def test_semana_comercial_por_hora_de_registro(ctx):
    """Viernes 14/03/2025 (CET): registrado esa mañana es de la semana que acaba ese
    día; esa tarde o el lunes siguiente, de la que empieza. KPI, lupa y total en vivo."""
    morning = _record(ctx, FRI_14, datetime(2025, 3, 14, 10, 37))       # 11:37 Madrid
    afternoon = _record(ctx, FRI_14, datetime(2025, 3, 14, 13, 30))     # 14:30 Madrid
    late = _record(ctx, FRI_14, datetime(2025, 3, 17, 9, 0))            # lunes: otro día
    thursday = _record(ctx, date(2025, 3, 13), datetime(2025, 3, 17, 9, 0))

    svc = PerformanceReportService(ctx.db, ctx.moyza.id)
    expected = {BUSINESS_WEEK: [morning, thursday], NEXT_BUSINESS_WEEK: [afternoon, late]}
    for bounds, records in expected.items():
        counts = svc.grouped_counts("captaciones_crm", *bounds, [ctx.ana.id])
        assert counts[(ctx.ana.id, None)]["venta"] == len(records) == 2
        rows = svc.indicator_rows("captaciones_crm", ctx.ana.id, *bounds)
        assert sorted(r["id"] for r in rows) == sorted(r.id for r in records)
        assert svc.indicator_live_total("captaciones_crm", ctx.ana.id, *bounds) == 2
        assert svc.calculate_metrics(ctx.ana.id, *bounds)["captaciones_crm"] == 2
    # El mes no cambia: los cuatro son de marzo
    assert svc.calculate_metrics(ctx.ana.id, *MARCH)["captaciones_crm"] == 4
    # Semana antigua (lunes a domingo, snapshot de antes): sigue por `closed_on`
    assert svc.calculate_metrics(ctx.ana.id, *WEEK)["captaciones_crm"] == 4


def test_mes_y_anio_siguen_por_la_fecha(ctx):
    # 31/03 a las 23:00 Madrid (21:00 UTC): mismo día, sigue en marzo
    end_of_march = _record(ctx, date(2025, 3, 31), datetime(2025, 3, 31, 21, 0))
    # 01/04 a las 00:30 Madrid es aún 31/03 en UTC: es de abril
    first_of_april = _record(ctx, date(2025, 4, 1), datetime(2025, 3, 31, 22, 30))

    svc = PerformanceReportService(ctx.db, ctx.moyza.id)
    assert [r["id"] for r in svc.indicator_rows("captaciones_crm", ctx.ana.id, *MARCH)] == [end_of_march.id]
    assert [r["id"] for r in svc.indicator_rows("captaciones_crm", ctx.ana.id, *APRIL)] == [first_of_april.id]
    year = (datetime(2025, 1, 1), datetime(2025, 12, 31, 23, 59, 59))
    assert svc.calculate_metrics(ctx.ana.id, *year)["captaciones_crm"] == 2
    # Los dos caen en la semana del viernes 28/03 (CET, 13:00 UTC)
    week = svc.week_bounds(datetime(2025, 3, 28, 13, 0))
    assert svc.calculate_metrics(ctx.ana.id, *week)["captaciones_crm"] == 2


# (closed_on, created_at UTC naive): mismo día y otro día, corte de las 14:00,
# medianoche de Madrid y los dos cambios de hora
MOMENT_CASES = [
    (date(2025, 3, 14), datetime(2025, 3, 14, 10, 37)),
    (date(2025, 3, 14), datetime(2025, 3, 14, 12, 59, 59)),
    (date(2025, 3, 14), datetime(2025, 3, 14, 13, 0)),
    (date(2025, 3, 14), datetime(2025, 3, 17, 9, 0)),
    (date(2025, 3, 13), datetime(2025, 3, 13, 22, 59)),        # jueves 23:59 Madrid
    (date(2025, 3, 13), datetime(2025, 3, 13, 23, 30)),        # ya viernes en Madrid: otro día
    (date(2025, 3, 15), datetime(2025, 3, 14, 23, 30)),        # sábado 00:30 Madrid: mismo día
    (date(2025, 3, 30), datetime(2025, 3, 30, 0, 30)),         # domingo del cambio (CET → CEST)
    (date(2025, 3, 30), datetime(2025, 4, 2, 8, 0)),
    (date(2025, 3, 28), datetime(2025, 4, 2, 8, 0)),
    (date(2025, 4, 4), datetime(2025, 4, 4, 11, 59)),          # viernes CEST 13:59 Madrid
    (date(2025, 10, 26), datetime(2025, 10, 26, 0, 30)),       # domingo del cambio (CEST → CET)
    (date(2025, 10, 26), datetime(2025, 10, 26, 23, 30)),      # lunes 00:30 Madrid: otro día
    (date(2025, 10, 24), datetime(2025, 11, 3, 10, 0)),
    (date(2025, 10, 31), datetime(2025, 10, 31, 12, 30)),      # viernes CET 13:30 Madrid
    (date(2025, 12, 31), datetime(2025, 12, 31, 23, 30)),      # 1 de enero en Madrid: otro día
]


@pytest.mark.parametrize("start_hour", [None, 10])
def test_momento_sql_igual_que_python(ctx, monkeypatch, start_hour):
    """`closing_moment_sql()` y `business_week.record_moment` dan el mismo instante
    (D4), también si cambia `settings.WEEK_START_HOUR` (las 14 h no son un literal)."""
    if start_hour is not None:
        monkeypatch.setattr(settings, "WEEK_START_HOUR", start_hour)
    records = [_record(ctx, closed_on, created_at) for closed_on, created_at in MOMENT_CASES]
    ids = [r.id for r in records]

    moments = dict(ctx.db.query(Closing.id, closing_moment_sql()).filter(Closing.id.in_(ids)).all())
    for record in records:
        expected = business_week.record_moment(record.closed_on, record.created_at)
        assert moments[record.id] == expected, (record.closed_on, record.created_at)
    if start_hour is not None:
        # Otro día: el fallback sigue a la configuración (10:00 Madrid = 09:00 UTC en marzo)
        assert moments[records[3].id] == datetime(2025, 3, 14, 9, 0)


def test_snapshot_de_la_semana_del_momento(ctx, monkeypatch):
    """D5: la captación del viernes 14 registrada esa mañana refresca el snapshot
    congelado de la semana que acaba ese viernes; el de la semana siguiente, no."""
    previous = _locked(ctx, ctx.ana, PeriodType.WEEKLY, BUSINESS_WEEK, captaciones_crm=0,
                       captaciones_venta=0, captaciones_alquiler=0)
    following = _locked(ctx, ctx.ana, PeriodType.WEEKLY, NEXT_BUSINESS_WEEK, captaciones_crm=5)

    _fixed_utcnow(monkeypatch, datetime(2025, 3, 14, 10, 37))           # 11:37 Madrid
    (record,) = _create(ctx, "captacion", [ctx.ana.id], closed_on=FRI_14)
    assert record.created_at == datetime(2025, 3, 14, 10, 37)
    assert (previous.captaciones_crm, previous.captaciones_venta) == (1, 1)
    assert following.captaciones_crm == 5

    # La tarjeta de la semana congelada lo muestra
    svc = PerformanceReportService(ctx.db, ctx.moyza.id)
    metrics, report = svc.metrics_for_period(ctx.ana.id, svc.period(PeriodType.WEEKLY, "2025-03-07"))
    assert report is previous and metrics["captaciones_crm"] == 1

    closing_service.delete_closing(ctx.db, ctx.moyza.id, record.id)
    assert (previous.captaciones_crm, previous.captaciones_venta) == (0, 0)
    assert following.captaciones_crm == 5


def test_snapshot_sin_hora_de_registro_usa_la_fecha(ctx):
    """Sin `created_at`, `refresh_manual_snapshot` sigue con la semana de `closed_on`."""
    previous = _locked(ctx, ctx.ana, PeriodType.WEEKLY, BUSINESS_WEEK, captaciones_crm=7)
    following = _locked(ctx, ctx.ana, PeriodType.WEEKLY, NEXT_BUSINESS_WEEK, captaciones_crm=7)
    _record(ctx, FRI_14, datetime(2025, 3, 14, 10, 37))

    svc = PerformanceReportService(ctx.db, ctx.moyza.id)
    assert svc.refresh_manual_snapshot("captaciones_crm", ctx.ana.id, FRI_14) == [following]
    # El registro es de la semana anterior: la del viernes 14 queda a 0
    assert (previous.captaciones_crm, following.captaciones_crm) == (7, 0)
    touched = svc.refresh_manual_snapshot("captaciones_crm", ctx.ana.id, FRI_14, datetime(2025, 3, 14, 10, 37))
    assert touched == [previous] and previous.captaciones_crm == 1
