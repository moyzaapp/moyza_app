"""
Tests del servicio del Inicio (PLAN_DASHBOARD_INICIO.md).

- Unitarios (sin base de datos): período semana / mes / año, normalización
  al inicio del período, navegación y `show_next`; ranking y semáforo.
- Con base de datos (se omiten si no hay conexión), en una transacción que
  se deshace al terminar: KPIs con delta y objetivo, % global y puesto,
  hojas de visita por participación, tendencia y agenda.

Ejecución dentro del contenedor:
    docker exec moyza_backend python -m pytest tests/test_dashboard_service.py -q
"""
from datetime import datetime, timedelta

import pytest

from app.services.dashboard_service import DashboardService


NOW = datetime(2026, 10, 8, 10, 30)   # jueves


# ---------------------------------------------------------------------------
# Período (fase 1)
# ---------------------------------------------------------------------------

class TestPeriod:

    def test_por_defecto_es_la_semana_en_curso(self):
        p = DashboardService.period(now=NOW)
        assert p.period_type == "WEEKLY"
        # Semana comercial: viernes 2 oct 14:00 Madrid (12:00 UTC) -> viernes 9 oct 13:59:59
        assert p.start == datetime(2026, 10, 2, 12, 0)
        assert p.end == datetime(2026, 10, 9, 11, 59, 59)
        assert p.is_current and not p.show_next

    def test_semana_se_normaliza_al_viernes(self):
        # Jueves 1 oct -> semana que empezó el viernes 25 sep a las 14:00
        p = DashboardService.period("WEEKLY", "2026-10-01", now=NOW)
        assert p.start == datetime(2026, 9, 25, 12, 0)
        assert not p.is_current
        assert p.show_next
        assert p.next_start == datetime(2026, 10, 2, 12, 0)

    def test_mes_se_normaliza_al_dia_1(self):
        p = DashboardService.period("MONTHLY", "2026-02-17", now=NOW)
        assert p.start == datetime(2026, 2, 1)
        assert p.end == datetime(2026, 2, 28, 23, 59, 59)
        assert p.label == "Febrero 2026"
        assert p.show_next

    def test_mes_en_curso_no_navega_al_futuro(self):
        p = DashboardService.period("MONTHLY", "", now=NOW)
        assert p.start == datetime(2026, 10, 1)
        assert p.is_current and not p.show_next

    def test_anio(self):
        p = DashboardService.period("YEARLY", "2025-07-01", now=NOW)
        assert p.start == datetime(2025, 1, 1)
        assert p.show_next and not p.is_current

    @pytest.mark.parametrize("period_type, start", [("DAILY", ""), ("", "x"), ("WEEKLY", "2026-99-01")])
    def test_valores_invalidos_vuelven_a_la_semana_en_curso(self, period_type, start):
        p = DashboardService.period(period_type, start, now=NOW)
        if period_type in ("DAILY", ""):
            assert p.period_type == "WEEKLY"
        assert p.start == datetime(2026, 10, 2, 12, 0)

    def test_fecha_futura_se_normaliza_y_no_ofrece_siguiente(self):
        p = DashboardService.period("WEEKLY", "2026-10-30", now=NOW)
        # Una semana futura se muestra, pero no ofrece seguir avanzando
        # (viernes 30 oct 14:00 Madrid, ya en horario de invierno: 13:00 UTC)
        assert p.start == datetime(2026, 10, 30, 13, 0)
        assert not p.show_next

    def test_periodo_anterior(self):
        p = DashboardService.period("MONTHLY", "2026-01-10", now=NOW)
        prev = DashboardService.previous_period(p, now=NOW)
        assert prev.start == datetime(2025, 12, 1)
        assert prev.end == datetime(2025, 12, 31, 23, 59, 59)
        assert not prev.is_current


# ---------------------------------------------------------------------------
# Unitarios: ranking y semáforo
# ---------------------------------------------------------------------------

def test_ranking_sin_nombres_y_empates():
    completions = {1: 80, 2: 50, 3: 80, 4: None}
    assert DashboardService.ranking(1, completions) == {"position": 1, "total": 3}
    assert DashboardService.ranking(2, completions) == {"position": 3, "total": 3}
    # Sin % propio o único con objetivos: no hay puesto
    assert DashboardService.ranking(4, completions) is None
    assert DashboardService.ranking(1, {1: 80, 2: None}) is None


@pytest.mark.parametrize("pct, tone", [(None, "gray"), (0, "red"), (59, "red"), (60, "amber"), (99, "amber"), (100, "green"), (180, "green")])
def test_semaforo(pct, tone):
    from app.services.dashboard_service import semaphore
    assert semaphore(pct) == tone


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
    """MOYZA y MOES, un usuario para `created_by` y dos agentes de MOYZA (uno también en MOES)."""
    from types import SimpleNamespace
    from app.models.agent import Agent
    from app.models.company import Company
    from app.models.user import User

    moyza = db.query(Company).filter_by(code="MOYZA").one()
    moes = db.query(Company).filter_by(code="MOES").one()
    user = db.query(User).order_by(User.id).first()
    if user is None:
        pytest.skip("Sin usuarios en la base de datos")

    laura = Agent(name="PYTEST-DASH LAURA", email="pytest.dash.laura@example.com")
    carlos = Agent(name="PYTEST-DASH CARLOS", email="pytest.dash.carlos@example.com")
    laura.companies.extend([moyza, moes])
    carlos.companies.append(moyza)
    db.add_all([laura, carlos])
    db.flush()
    return SimpleNamespace(db=db, moyza=moyza, moes=moes, user=user, laura=laura, carlos=carlos)


def _prop(ctx, company, agent, business_type="Venta", entry=None, title="PYTEST-DASH PROP"):
    from app.models.property import Property
    prop = Property(title=title, company_id=company.id, agent_id=agent.id,
                    business_type=business_type, market_entry_date=entry or datetime(2020, 1, 1),
                    status="Activa")
    ctx.db.add(prop)
    ctx.db.flush()
    return prop


def _captacion(ctx, company, agent, business_type="Venta", entry=None):
    """Captación registrada a mano (PLAN_CAPTACIONES_BAJADAS_MANUALES.md): la
    métrica cuenta el registro de `closings`, no la fecha de entrada al mercado."""
    from app.models.closing import Closing
    prop = _prop(ctx, company, agent, business_type, entry=entry)
    ctx.db.add(Closing(company_id=company.id, agent_id=agent.id, kind="captacion", business_type=business_type,
                       closed_on=entry.date(), property_id=prop.id))
    ctx.db.flush()
    return prop


def _visit(ctx, prop, agent, created_at, companion=None):
    from app.models.property_visit import PropertyVisit
    visit = PropertyVisit(property_id=prop.id, visitor_name="PYTEST", agent_id=agent.id,
                          companion_agent_id=companion.id if companion else None, created_at=created_at)
    ctx.db.add(visit)
    ctx.db.flush()
    return visit


def _target(ctx, agent, company, period, **values):
    from app.models.agent_performance_target import AgentPerformanceTarget
    ctx.db.add(AgentPerformanceTarget(agent_id=agent.id, company_id=company.id, period_type=period.period_type,
                                      period_start=period.start, created_by=ctx.user.id, **values))
    ctx.db.flush()


def test_kpis_delta_objetivo_y_ranking(ctx):
    svc = DashboardService(ctx.db, ctx.moyza.id)
    week = svc.period("WEEKLY", "", now=NOW)
    prev = svc.previous_period(week, now=NOW)

    # Esta semana: 2 captaciones de Laura (venta + alquiler), 1 la semana anterior
    _captacion(ctx, ctx.moyza, ctx.laura, "Venta", entry=week.start + timedelta(days=1))
    _captacion(ctx, ctx.moyza, ctx.laura, "Alquiler", entry=week.start + timedelta(days=2))
    _captacion(ctx, ctx.moyza, ctx.laura, "Venta", entry=prev.start + timedelta(days=1))
    # En MOES no cuenta en MOYZA
    _captacion(ctx, ctx.moes, ctx.laura, "Venta", entry=week.start + timedelta(days=1))
    # Carlos: 1 captación
    _captacion(ctx, ctx.moyza, ctx.carlos, "Venta", entry=week.start + timedelta(days=1))

    _target(ctx, ctx.laura, ctx.moyza, week, target_captaciones_crm=4, target_bajadas=2)
    _target(ctx, ctx.carlos, ctx.moyza, week, target_captaciones_crm=1, target_bajadas=1)

    home = svc.agent_home(ctx.laura, now=NOW, week=week)
    block = home["week"]
    kpis = {k.key: k for k in block["objective_kpis"] + block["activity_kpis"]}

    capt = kpis["captaciones_crm"]
    assert capt.value == 2 and capt.previous == 1 and capt.delta == 1
    assert capt.is_objective and capt.target == 4 and capt.pct == 50 and capt.tone == "red"
    assert capt.breakdown == {"venta": 1, "alquiler": 1, "otros": 0}
    # Cierres no es objetivo en semana: no aparece en el bloque semanal
    assert "cierres" not in kpis
    # ...pero sí en el mensual (sin objetivo definido: tono neutro)
    month_kpis = {k.key: k for k in home["month"]["objective_kpis"]}
    assert month_kpis["cierres"].is_objective and month_kpis["cierres"].target is None
    # % global = media(50, 0) = 25; Carlos = media(100, 0) = 50 -> Laura segunda de 2
    assert block["completion"] == 25
    assert block["ranking"] == {"position": 2, "total": 2}
    # Los dos bloques llevan su período
    assert block["period"].period_type == "WEEKLY" and home["month"]["period"].period_type == "MONTHLY"


def test_hojas_de_visita_por_participacion_y_tendencia(ctx):
    svc = DashboardService(ctx.db, ctx.moyza.id)
    week = svc.period("WEEKLY", "", now=NOW)
    prop = _prop(ctx, ctx.moyza, ctx.carlos)
    _visit(ctx, prop, ctx.laura, week.start + timedelta(hours=10), companion=ctx.carlos)
    _visit(ctx, prop, ctx.laura, week.start - timedelta(days=3))   # semana anterior

    metrics = svc.team_metrics([ctx.laura.id, ctx.carlos.id], week)
    assert metrics[ctx.laura.id]["hojas_visita"] == 1
    assert metrics[ctx.carlos.id]["hojas_visita"] == 1

    trend = svc.trend_dataset([ctx.laura], week, now=NOW)
    visits = trend["series"]["hojas_visita"][ctx.laura.id]
    assert len(visits) == 12
    assert visits[-1] == 1 and visits[-2] == 1


def test_tendencia_agrupa_por_semana_comercial(ctx):
    """PLAN_SEIS_CAMBIOS_DICIEMBRE.md §A: la tendencia cuenta de viernes 14:00 a
    viernes 14:00 Madrid. Una visita a las 13:59:59 del viernes es de la semana
    anterior; a las 14:00, de la nueva. Etiqueta = viernes de inicio."""
    svc = DashboardService(ctx.db, ctx.moyza.id)
    week = svc.period("WEEKLY", "", now=NOW)
    prop = _prop(ctx, ctx.moyza, ctx.carlos)
    _visit(ctx, prop, ctx.laura, week.start - timedelta(seconds=1))
    _visit(ctx, prop, ctx.laura, week.start)
    _visit(ctx, prop, ctx.laura, week.start + timedelta(days=6, hours=23))

    weeks = svc.trend_weeks(week, 12, now=NOW)
    assert weeks[-1] == week.start and weeks[-2] == week.prev_start
    trend = svc.trend_dataset([ctx.laura], week, now=NOW)
    assert trend["weeks"][-2:] == ["25 sep", "2 oct"]
    assert trend["series"]["hojas_visita"][ctx.laura.id][-2:] == [1, 2]


def test_cierre_del_viernes_cuenta_en_la_semana_que_empieza_ese_viernes(ctx):
    """`closed_on` es una fecha sin hora: el viernes cuenta en la semana que empieza
    ese viernes a las 14:00 y el jueves, en la anterior (sin solapes)."""
    svc = DashboardService(ctx.db, ctx.moyza.id)
    week = svc.period("WEEKLY", "", now=NOW)   # viernes 2 oct 14:00
    prev = svc.previous_period(week, now=NOW)
    _captacion(ctx, ctx.moyza, ctx.laura, "Venta", entry=datetime(2026, 10, 2))   # viernes
    _captacion(ctx, ctx.moyza, ctx.laura, "Venta", entry=datetime(2026, 10, 1))   # jueves
    _captacion(ctx, ctx.moyza, ctx.laura, "Venta", entry=datetime(2026, 10, 8))   # jueves siguiente

    now_metrics = svc.team_metrics([ctx.laura.id], week)[ctx.laura.id]
    prev_metrics = svc.team_metrics([ctx.laura.id], prev)[ctx.laura.id]
    assert now_metrics["captaciones_crm"] == 2
    assert prev_metrics["captaciones_crm"] == 1


def test_hojas_de_visita_por_agente_de_cualquier_empresa_y_equipo_por_empresa(ctx):
    """PLAN_HOJAS_VISITA_POR_AGENTE.md, D3: la visita registrada en MOES con
    Carlos (solo MOYZA) de acompañante le cuenta en el Inicio de MOYZA (tabla,
    tendencia y última actividad); el KPI de equipo de MOYZA no la cuenta, el
    de MOES sí, una vez."""
    moyza = DashboardService(ctx.db, ctx.moyza.id)
    moes = DashboardService(ctx.db, ctx.moes.id)
    week = moyza.period("WEEKLY", "", now=NOW)
    when = week.start + timedelta(hours=10)
    moyza_team = moyza._company_visit_count(week.start, week.end)
    moes_team = moes._company_visit_count(week.start, week.end)

    prop = _prop(ctx, ctx.moes, ctx.laura, title="PYTEST-DASH MOES PROP")
    _visit(ctx, prop, ctx.laura, when, companion=ctx.carlos)

    assert moyza.team_metrics([ctx.carlos.id], week)[ctx.carlos.id]["hojas_visita"] == 1
    assert moyza.trend_dataset([ctx.carlos], week, now=NOW)["series"]["hojas_visita"][ctx.carlos.id][-1] == 1
    assert moyza.last_activity_by_agent([ctx.carlos.id])[ctx.carlos.id] == when
    assert moyza._company_visit_count(week.start, week.end) == moyza_team
    assert moes._company_visit_count(week.start, week.end) == moes_team + 1
    # Laura, en las dos empresas: la vista unificada la cuenta una vez
    unified = DashboardService(ctx.db, [ctx.moyza.id, ctx.moes.id])
    assert unified.team_metrics([ctx.laura.id], week)[ctx.laura.id]["hojas_visita"] == 1


# ---------------------------------------------------------------------------
# Gráfico de tendencia del Inicio (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §F)
# ---------------------------------------------------------------------------

def _closing(ctx, company, agent, kind, closed_on, business_type="Venta", created_at=None):
    from app.models.closing import Closing
    record = Closing(company_id=company.id, agent_id=agent.id, kind=kind, business_type=business_type,
                     closed_on=closed_on)
    if created_at is not None:
        record.created_at = created_at
    ctx.db.add(record)
    ctx.db.flush()


def _contact(ctx, company, agent, created_at, business_type="Venta"):
    from app.models.property_alert import PropertyAlert
    ctx.db.add(PropertyAlert(company_id=company.id, agent_id=agent.id, lead_name="PYTEST-DASH TREND",
                             created_by=ctx.user.id, status="PENDING", business_type=business_type,
                             created_at=created_at))
    ctx.db.flush()


def test_trend_dataset_doce_semanas_cinco_metricas_y_todos_es_la_suma(ctx):
    from datetime import date
    from app.services.dashboard_service import KPI_LABELS, TREND_METRICS

    svc = DashboardService(ctx.db, ctx.moyza.id)
    week = svc.period("WEEKLY", "", now=NOW)   # viernes 2 oct 14:00 Madrid
    prop = _prop(ctx, ctx.moyza, ctx.carlos)
    # Visita con acompañante: una hoja para cada uno (como el KPI por agente)
    _visit(ctx, prop, ctx.laura, week.start + timedelta(hours=2), companion=ctx.carlos)
    _visit(ctx, prop, ctx.carlos, week.start - timedelta(days=10))
    _contact(ctx, ctx.moyza, ctx.laura, week.start + timedelta(hours=3))
    _contact(ctx, ctx.moes, ctx.laura, week.start + timedelta(hours=4))          # cualquier empresa
    _contact(ctx, ctx.moyza, ctx.carlos, week.start + timedelta(hours=5), "Otro")  # no es venta ni alquiler
    _closing(ctx, ctx.moyza, ctx.laura, "cierre", date(2026, 10, 5))
    _closing(ctx, ctx.moyza, ctx.carlos, "captacion", date(2026, 10, 6), "Alquiler")
    _closing(ctx, ctx.moyza, ctx.carlos, "bajada", date(2026, 9, 28))
    _closing(ctx, ctx.moes, ctx.laura, "captacion", date(2026, 10, 6))          # otra empresa: no en MOYZA

    agents = [ctx.laura, ctx.carlos]
    trend = svc.trend_dataset(agents, week, now=NOW)

    assert len(trend["weeks"]) == 12 and len(trend["week_ranges"]) == 12
    assert trend["weeks"][-1] == "2 oct"
    assert [m["key"] for m in trend["metrics"]] == list(TREND_METRICS)
    assert [m["label"] for m in trend["metrics"]] == [KPI_LABELS[k] for k in TREND_METRICS]
    assert len({m["color"] for m in trend["metrics"]}) == 5
    assert trend["agents"] == [{"id": ctx.laura.id, "name": ctx.laura.name}, {"id": ctx.carlos.id, "name": ctx.carlos.name}]
    for metric in TREND_METRICS:
        assert set(trend["series"][metric]) == {ctx.laura.id, ctx.carlos.id}
        for values in trend["series"][metric].values():
            assert len(values) == 12
        # «Todos» = suma de los comerciales, semana a semana
        assert trend["totals"][metric] == [
            sum(values[i] for values in trend["series"][metric].values()) for i in range(12)
        ]

    laura, carlos = ctx.laura.id, ctx.carlos.id
    series = trend["series"]
    assert series["hojas_visita"][laura][-1] == 1 and series["hojas_visita"][carlos][-1] == 1
    assert series["hojas_visita"][carlos][-3] == 1
    assert series["contactos"][laura][-1] == 2 and sum(series["contactos"][carlos]) == 0
    assert series["cierres"][laura][-1] == 1
    assert series["captaciones_crm"][carlos][-1] == 1 and sum(series["captaciones_crm"][laura]) == 0
    assert series["bajadas"][carlos][-2] == 1
    assert trend["is_empty"] is False

    # Coincide con los KPI de la semana en curso (misma regla)
    metrics = svc.team_metrics([laura, carlos], week)
    for metric in TREND_METRICS:
        assert trend["totals"][metric][-1] == svc._sum(metrics, metric), metric

    # La vista unificada de Laura suma la captación de MOES; la de MOYZA no
    unified = DashboardService(ctx.db, [ctx.moyza.id, ctx.moes.id]).trend_dataset([ctx.laura], week, now=NOW)
    assert unified["series"]["captaciones_crm"][laura][-1] == 1
    assert unified["series"]["contactos"][laura][-1] == 2


def test_trend_dataset_cierres_por_closed_on_en_su_semana_comercial(ctx):
    """El viernes cuenta en la semana que empieza ese viernes a las 14:00 (§A);
    el jueves, en la anterior; fuera de las 12 semanas no cuenta."""
    from datetime import date

    svc = DashboardService(ctx.db, ctx.moyza.id)
    week = svc.period("WEEKLY", "", now=NOW)   # viernes 2 oct
    _closing(ctx, ctx.moyza, ctx.laura, "cierre", date(2026, 10, 2))    # viernes -> esta semana
    _closing(ctx, ctx.moyza, ctx.laura, "cierre", date(2026, 10, 1))    # jueves -> la anterior
    _closing(ctx, ctx.moyza, ctx.laura, "cierre", date(2026, 9, 25))    # viernes anterior -> la anterior
    _closing(ctx, ctx.moyza, ctx.laura, "cierre", date(2026, 7, 16))    # jueves antes de la primera semana
    _closing(ctx, ctx.moyza, ctx.laura, "cierre", date(2026, 7, 17))    # viernes de la primera semana

    trend = svc.trend_dataset([ctx.laura], week, now=NOW)
    cierres = trend["series"]["cierres"][ctx.laura.id]
    assert trend["weeks"][0] == "17 jul"
    assert cierres[-1] == 1 and cierres[-2] == 2 and cierres[0] == 1
    assert sum(cierres) == 4


def test_trend_dataset_hora_de_registro_decide_la_semana(ctx):
    """PLAN_CAPTACIONES_HORA_REGISTRO.md, D1 y D4: un registro hecho el mismo
    día de su fecha cuenta por la hora de registro (corte: viernes 14:00
    Madrid); el gráfico usa la misma regla que el KPI de la semana."""
    from datetime import date

    svc = DashboardService(ctx.db, ctx.moyza.id)
    week = svc.period("WEEKLY", "", now=NOW)   # viernes 2 oct 14:00 Madrid (12:00 UTC)
    friday = date(2026, 10, 2)
    # Viernes D registrado D 12:37 Madrid (10:37 UTC): semana D-7
    _closing(ctx, ctx.moyza, ctx.laura, "captacion", friday, created_at=datetime(2026, 10, 2, 10, 37))
    # Viernes D registrado D 15:30 Madrid (13:30 UTC): semana D
    _closing(ctx, ctx.moyza, ctx.laura, "captacion", friday, created_at=datetime(2026, 10, 2, 13, 30))
    # Viernes siguiente al último jueves del rango (8 oct), registrado esa mañana: última barra
    _closing(ctx, ctx.moyza, ctx.laura, "captacion", date(2026, 10, 9), created_at=datetime(2026, 10, 9, 10, 0))
    # ...el mismo registrado por la tarde: semana siguiente, en ninguna barra
    _closing(ctx, ctx.moyza, ctx.laura, "captacion", date(2026, 10, 9), created_at=datetime(2026, 10, 9, 15, 0))
    # Viernes de la primera semana (17 jul): por la mañana es de la semana anterior (fuera);
    # por la tarde, de la primera barra
    _closing(ctx, ctx.moyza, ctx.laura, "captacion", date(2026, 7, 17), created_at=datetime(2026, 7, 17, 10, 0))
    _closing(ctx, ctx.moyza, ctx.laura, "captacion", date(2026, 7, 17), created_at=datetime(2026, 7, 17, 13, 0))

    trend = svc.trend_dataset([ctx.laura], week, now=NOW)
    captaciones = trend["series"]["captaciones_crm"][ctx.laura.id]
    assert trend["weeks"][0] == "17 jul" and trend["weeks"][-1] == "2 oct"
    assert captaciones[-2] == 1
    assert captaciones[-1] == 2
    assert captaciones[0] == 1
    assert sum(captaciones) == 4

    # Misma regla que el KPI de la semana en curso y de la anterior
    assert svc.team_metrics([ctx.laura.id], week)[ctx.laura.id]["captaciones_crm"] == 2
    prev = svc.previous_period(week, now=NOW)
    assert svc.team_metrics([ctx.laura.id], prev)[ctx.laura.id]["captaciones_crm"] == 1


def test_trend_dataset_borradores_de_visita_no_cuentan(ctx):
    svc = DashboardService(ctx.db, ctx.moyza.id)
    week = svc.period("WEEKLY", "", now=NOW)
    prop = _prop(ctx, ctx.moyza, ctx.carlos)
    for status in ("draft", "preview", "signed"):
        visit = _visit(ctx, prop, ctx.laura, week.start + timedelta(hours=1), companion=ctx.carlos)
        visit.visit_status = status
    ctx.db.flush()

    trend = svc.trend_dataset([ctx.laura, ctx.carlos], week, now=NOW)
    assert trend["series"]["hojas_visita"][ctx.laura.id][-1] == 1
    assert trend["series"]["hojas_visita"][ctx.carlos.id][-1] == 1
    assert trend["totals"]["hojas_visita"][-1] == 2


def test_trend_dataset_sin_comerciales_o_sin_datos(ctx):
    svc = DashboardService(ctx.db, ctx.moyza.id)
    week = svc.period("WEEKLY", "", now=NOW)
    empty = svc.trend_dataset([], week, now=NOW)
    assert len(empty["weeks"]) == 12 and empty["agents"] == []
    assert all(values == [0] * 12 for values in empty["totals"].values())
    assert all(series == {} for series in empty["series"].values())
    assert empty["is_empty"] is True
    # Un comercial sin nada en las 12 semanas
    assert svc.trend_dataset([ctx.carlos], week, now=NOW)["is_empty"] is True


def test_trend_dataset_sigue_al_interruptor_de_indicadores_manuales(ctx, monkeypatch):
    """Fuera de `MANUAL_INDICATORS` la captación vuelve a ser la entrada de la
    propiedad en el CRM, como el KPI; el registro manual deja de contar."""
    from datetime import date
    from app.services import performance_report_service

    svc = DashboardService(ctx.db, ctx.moyza.id)
    week = svc.period("WEEKLY", "", now=NOW)
    _prop(ctx, ctx.moyza, ctx.laura, entry=week.start + timedelta(hours=1))
    _closing(ctx, ctx.moyza, ctx.laura, "captacion", date(2026, 9, 26))

    manual = svc.trend_dataset([ctx.laura], week, now=NOW)["series"]["captaciones_crm"][ctx.laura.id]
    assert manual[-1] == 0 and manual[-2] == 1

    monkeypatch.setattr(performance_report_service, "MANUAL_INDICATORS", {"cierres": "cierre"})
    auto = svc.trend_dataset([ctx.laura], week, now=NOW)["series"]["captaciones_crm"][ctx.laura.id]
    assert auto[-1] == 1 and auto[-2] == 0
    assert auto[-1] == svc.team_metrics([ctx.laura.id], week)[ctx.laura.id]["captaciones_crm"]


def test_trend_chart_renderiza_selectores_y_json(ctx):
    """La macro pinta el selector de métrica (y el de comercial solo si se pide)
    y el JSON escapado en `data-trend`; sin datos, el estado vacío."""
    import html
    import json
    import re
    from app.web.template_env import templates

    svc = DashboardService(ctx.db, ctx.moyza.id)
    week = svc.period("WEEKLY", "", now=NOW)
    prop = _prop(ctx, ctx.moyza, ctx.carlos)
    _visit(ctx, prop, ctx.laura, week.start + timedelta(hours=1))
    trend = svc.trend_dataset([ctx.laura, ctx.carlos], week, now=NOW)

    macro = templates.env.get_template("dashboard/components/trend_chart.html").module.trend_chart
    team = str(macro("teamTrend", trend, "Tendencia del equipo", "desc", agent_select=True))
    assert 'id="teamTrendMetric"' in team and 'for="teamTrendMetric"' in team
    assert 'id="teamTrendAgent"' in team and 'for="teamTrendAgent"' in team
    assert '<option value="todo" >Todo</option>' in team
    assert f'<option value="{ctx.carlos.id}" >{ctx.carlos.name}</option>' in team
    raw = re.search(r'data-trend="([^"]*)"', team).group(1)
    assert "<" not in raw and "'" not in raw
    data = json.loads(html.unescape(raw))
    assert data["series"]["hojas_visita"][str(ctx.laura.id)][-1] == 1

    agent = str(macro("agentTrend", svc.trend_dataset([ctx.laura], week, now=NOW), "Mi tendencia", "desc"))
    assert 'id="agentTrendMetric"' in agent and "agentTrendAgent" not in agent

    empty = str(macro("agentTrend", svc.trend_dataset([ctx.carlos], week, now=NOW), "Mi tendencia", "desc"))
    assert "Sin datos en las últimas 12 semanas" in empty and "data-trend=" not in empty


def test_agenda_proxima_accion_vencida_y_sin_leer(ctx):
    from app.models.alert_follow_up import AlertFollowUp
    from app.models.property_alert import PropertyAlert

    svc = DashboardService(ctx.db, ctx.moyza.id)
    prop = _prop(ctx, ctx.moyza, ctx.laura)

    def alert(status="IN_PROGRESS", read=True):
        a = PropertyAlert(property_id=prop.id, agent_id=ctx.laura.id, lead_name="PYTEST", created_by=ctx.user.id,
                          status=status, read_at=NOW if read else None, created_at=NOW - timedelta(days=10))
        ctx.db.add(a)
        ctx.db.flush()
        return a

    due = alert()
    # Un seguimiento antiguo con fecha vencida que ya no es el último no cuenta
    ctx.db.add(AlertFollowUp(alert_id=due.id, action_type="CONTACTADO", created_by=ctx.user.id,
                             created_at=NOW - timedelta(days=5), next_action_date=NOW - timedelta(days=4)))
    ctx.db.flush()
    ctx.db.add(AlertFollowUp(alert_id=due.id, action_type="CALIFICADO", created_by=ctx.user.id,
                             created_at=NOW - timedelta(days=2), next_action_date=NOW - timedelta(days=1)))
    future = alert()
    ctx.db.add(AlertFollowUp(alert_id=future.id, action_type="CONTACTADO", created_by=ctx.user.id,
                             created_at=NOW - timedelta(days=1), next_action_date=NOW + timedelta(days=3)))
    silent = alert()
    ctx.db.add(AlertFollowUp(alert_id=silent.id, action_type="SIN_RESPUESTA", created_by=ctx.user.id,
                             created_at=NOW - timedelta(days=4)))
    alert(status="PENDING", read=False)
    ctx.db.flush()

    agenda = svc.agenda(ctx.laura, now=NOW)
    assert agenda["due_total"] == 1
    assert agenda["due"][0]["alert_id"] == due.id
    assert agenda["due"][0]["overdue"] is True
    assert agenda["unread"] == 1
    # Fuera la línea «Sin respuesta desde hace más de N días»: duplicaba R3
    # (PLAN_SIN_ACTIVIDAD_AGENTES.md D5); el «Sin respuesta» antiguo no cuenta
    assert "no_response" not in agenda and "no_response_days" not in agenda
    assert agenda["is_empty"] is False


# ---------------------------------------------------------------------------
# Inicio del admin (fase 3)
# ---------------------------------------------------------------------------

def test_feed_marca_la_visita_cruzada_y_no_cruza_de_empresa(ctx):
    svc = DashboardService(ctx.db, ctx.moyza.id)
    now = datetime.utcnow()
    prop_carlos = _prop(ctx, ctx.moyza, ctx.carlos, title="PYTEST-DASH CARLOS PROP")
    prop_moes = _prop(ctx, ctx.moes, ctx.laura, title="PYTEST-DASH MOES PROP")
    _visit(ctx, prop_carlos, ctx.laura, now - timedelta(minutes=5))                       # cruzada
    _visit(ctx, prop_carlos, ctx.laura, now - timedelta(minutes=4), companion=ctx.carlos)  # captador presente
    _visit(ctx, prop_moes, ctx.laura, now - timedelta(minutes=3))                          # otra empresa

    feed = [e for e in svc.activity_feed(now=now) if e["kind"] == "visit" and "PYTEST-DASH" in e["text"]]
    assert len(feed) == 2
    newest, oldest = feed
    assert newest["cross"] is False
    assert oldest["cross"] is True
    assert oldest["title"] == "PYTEST-DASH LAURA visitó el inmueble de PYTEST-DASH CARLOS"
    assert all("MOES" not in e["text"] for e in feed)


def test_admin_home_kpis_equipo_cumplimiento_y_atencion(ctx):
    svc = DashboardService(ctx.db, ctx.moyza.id)
    now = datetime.utcnow()
    week = svc.period("WEEKLY", "")
    prop = _captacion(ctx, ctx.moyza, ctx.carlos, entry=week.start + timedelta(minutes=1))
    # Visita con acompañante: 1 para el equipo, 1 hoja para cada agente
    _visit(ctx, prop, ctx.laura, max(week.start, now - timedelta(minutes=1)), companion=ctx.carlos)
    _target(ctx, ctx.carlos, ctx.moyza, week, target_captaciones_crm=1, target_bajadas=2)

    home = svc.admin_home(now=now, week=week)
    month = home["month"]["period"]
    # Visitas y contactos (sin objetivo) son del mes
    activity = {k.key: k for k in home["activity_kpis"]}
    assert activity["hojas_visita"].value == svc._company_visit_count(month.start, month.end)
    # KPIs con objetivo del equipo: la captación de Carlos sobre la suma de objetivos (1)
    week_kpis = {k.key: k for k in home["week"]["kpis"]}
    assert week_kpis["captaciones_crm"].value >= 1 and week_kpis["captaciones_crm"].target == 1
    assert "cierres" not in week_kpis and "cierres" in {k.key for k in home["month"]["kpis"]}

    rows = {r["agent"].id: r for r in home["week"]["team"]}
    carlos = rows[ctx.carlos.id]
    capt = next(c for c in carlos["cells"] if c["key"] == "captaciones_crm")
    assert capt["is_objective"] and capt["pct"] == 100 and capt["tone"] == "green" and capt["sort_value"] == 100
    # Misma tabla de siempre: las 5 métricas; en semana solo captaciones y bajadas llevan objetivo
    assert [c["key"] for c in carlos["cells"]] == ["hojas_visita", "contactos", "captaciones_crm", "bajadas", "cierres"]
    visits_cell = carlos["cells"][0]
    assert not visits_cell["is_objective"] and visits_cell["value"] == 1 and visits_cell["sort_value"] == 1
    assert not next(c for c in carlos["cells"] if c["key"] == "cierres")["is_objective"]
    assert carlos["completion"] == 50 and carlos["completion_sort"] == 50   # media(100, 0)
    assert rows[ctx.laura.id]["completion"] is None and rows[ctx.laura.id]["completion_sort"] == ""
    # Carlos (con objetivos) va antes que Laura (sin objetivos); el mes trae sus propias filas
    order = [r["agent"].id for r in home["week"]["team"]]
    assert order.index(ctx.carlos.id) < order.index(ctx.laura.id)
    assert {r["agent"].id for r in home["month"]["team"]} >= {ctx.carlos.id, ctx.laura.id}
    # Laura no tiene objetivos ni en la semana ni en el mes en curso: un aviso por período
    missing = [i for i in home["attention"] if i["icon"] == "flag"]
    assert len(missing) == 2
    assert ctx.laura.id not in svc.team_targets([ctx.laura.id, ctx.carlos.id], week)


def test_unmanaged_by_agent_solo_sin_gestionar_y_reasignadas(ctx):
    """Ventana de inicio del admin (PLAN_VENTANA_SIN_GESTION.md): solo R1 sin
    ninguna gestión desde la asignación; cuenta las que llegaron reasignadas."""
    from app.core.constants import AlertStatus
    from app.models.alert_follow_up import AlertFollowUp
    from app.models.property_alert import PropertyAlert

    now = datetime(2026, 10, 23, 10, 0)      # viernes
    assigned = datetime(2026, 10, 13, 8, 0)  # martes de la semana anterior

    def alert(agent, name, previous=None, company=None):
        a = PropertyAlert(company_id=(company or ctx.moyza).id, agent_id=agent.id, lead_name=f"PYTEST-DASH {name}",
                          status=AlertStatus.IN_PROGRESS, created_by=ctx.user.id, created_at=assigned,
                          assigned_at=assigned, origin="search", business_type="Venta",
                          previous_agent_id=previous.id if previous else None)
        ctx.db.add(a)
        ctx.db.flush()
        return a

    def follow_up(a, action, when):
        ctx.db.add(AlertFollowUp(alert_id=a.id, action_type=action, created_at=when, created_by=ctx.user.id))
        ctx.db.flush()

    alert(ctx.laura, "NUNCA")
    reassigned = alert(ctx.laura, "REASIGNADA", previous=ctx.carlos)
    follow_up(reassigned, "REASIGNADA", assigned)            # la nota del sistema no es gestión
    stopped = alert(ctx.laura, "PARADA")
    follow_up(stopped, "CONTACTADO", datetime(2026, 10, 13, 9, 0))
    callback = alert(ctx.laura, "VOLVER A LLAMAR")
    follow_up(callback, "SIN_RESPUESTA", datetime(2026, 10, 21, 9, 0))
    called = alert(ctx.carlos, "SOLO VOLVER A LLAMAR")
    follow_up(called, "SIN_RESPUESTA", datetime(2026, 10, 21, 9, 0))
    alert(ctx.laura, "EN MOES", company=ctx.moes)

    svc = DashboardService(ctx.db, ctx.moyza.id)
    agents = [ctx.laura, ctx.carlos]
    groups = {g["agent_id"]: g for g in svc.unmanaged_by_agent(agents, now=now)}
    # Carlos solo tiene un "volver a llamar": no sale en la ventana
    assert ctx.carlos.id not in groups
    laura = groups[ctx.laura.id]
    assert (laura["count"], laura["reassigned"]) == (2, 1)
    assert laura["agent_name"] == "PYTEST-DASH LAURA"
    from app.core import business_calendar as bc
    oldest = bc.business_hours_between(assigned, now)
    assert laura["oldest_hours"] == int(oldest)
    assert laura["oldest_label"] == bc.format_business_duration(oldest)

    # "Requiere atención" cuenta las de Laura en MOYZA salvo la parada, que ya
    # no llega a los Inicios (PLAN_SIN_ACTIVIDAD_AGENTES.md §3.1), y la de Carlos
    pending = {g["agent_id"]: g for g in svc.pending_buyers_by_agent(agents, now=now)}
    assert pending[ctx.laura.id]["count"] == 3 and pending[ctx.carlos.id]["count"] == 1

    # En MOES, solo la suya de MOES
    moes = {g["agent_id"]: g for g in DashboardService(ctx.db, ctx.moes.id).unmanaged_by_agent(agents, now=now)}
    assert moes[ctx.laura.id]["count"] == 1 and moes[ctx.laura.id]["reassigned"] == 0
