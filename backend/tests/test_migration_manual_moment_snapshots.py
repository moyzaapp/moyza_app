"""
Migración `d6e7f8a9b0c1`: recalcula los snapshots semanales congelados de
captaciones y bajadas con la hora de registro (PLAN_CAPTACIONES_HORA_REGISTRO.md,
D1 y D5).

- Solo toca snapshots WEEKLY congelados de semana comercial (empiezan en
  viernes) que terminan desde el 1 de diciembre de 2026; los antiguos del
  lunes, los mensuales y los no congelados se quedan como están.
- El resultado coincide con `PerformanceReportService.grouped_counts`, que es
  la regla en vivo, en los tres indicadores manuales (captaciones, bajadas y
  cierres); contactos, hojas de visita y calidad de cartera no se tocan.
- El downgrade vuelve a la regla de la fecha sola (el viernes entero abre semana).

Con base de datos (se omiten si no hay conexión), dentro de una transacción
externa que se deshace al terminar: no dejan datos. Las sentencias de la
migración se ejecutan directamente, sin Alembic.

Ejecución dentro del contenedor:
    docker exec moyza_backend python -m pytest tests/test_migration_manual_moment_snapshots.py -q
"""
import importlib.util
import os
from datetime import date, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.core import business_week
from app.core.constants import PeriodType
from app.models.agent import Agent
from app.models.agent_performance_report import AgentPerformanceReport
from app.models.closing import Closing
from app.services.performance_report_service import PerformanceReportService

MIGRATION = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "alembic", "versions", "d6e7f8a9b0c1_manual_results_moment_snapshots.py",
)

# Semanas comerciales de diciembre de 2026 (viernes 14:00 Madrid = 13:00 UTC)
WEEK_4 = business_week.week_bounds(business_week.week_start_for_date(date(2026, 12, 4)))
WEEK_11 = business_week.week_bounds(business_week.week_start_for_date(date(2026, 12, 11)))
WEEK_18 = business_week.week_bounds(business_week.week_start_for_date(date(2026, 12, 18)))
# Semana antigua (lunes 00:00 UTC) y mes, que la migración no toca
LEGACY = (datetime(2026, 12, 7), datetime(2026, 12, 13, 23, 59, 59))
DECEMBER = (datetime(2026, 12, 1), datetime(2026, 12, 31, 23, 59, 59))
FRI_18 = date(2026, 12, 18)


def _load_migration():
    spec = importlib.util.spec_from_file_location("migration_d6e7f8a9b0c1", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_sentencias_de_la_migracion():
    migration = _load_migration()
    assert migration.revision == "d6e7f8a9b0c1" and migration.down_revision == "c5d6e7f8a9b0"
    up = migration.statements(migration.MOMENT_RULE)
    assert len(up) == 3
    assert "captaciones_crm" in up[0] and "c.kind = 'captacion'" in up[0]
    assert "bajadas_alquiler" in up[1] and "c.kind = 'bajada'" in up[1]
    assert "cierres_venta" in up[2] and "c.kind = 'cierre'" in up[2]
    for sql in up:
        assert "r.is_locked" in sql and "'WEEKLY'" in sql and "EXTRACT(DOW FROM r.period_start) = 5" in sql
        assert "Europe/Madrid" in sql
        for untouched in ("contactos", "hojas_visita", "calidad_cartera", "admin_notes", "locked_at"):
            assert untouched not in sql
    assert "closed_on <=" in migration.statements(migration.DAY_RULE)[0]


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
    from app.models.company import Company

    moyza = db.query(Company).filter_by(code="MOYZA").one()
    ana = Agent(name="PYTEST-MIGR ANA", email="pytest.migr.ana@example.com")
    ana.companies.append(moyza)
    db.add(ana)
    db.flush()
    return SimpleNamespace(db=db, moyza=moyza, ana=ana)


def _closing(ctx, kind, closed_on, created_at, business_type="Venta"):
    record = Closing(company_id=ctx.moyza.id, agent_id=ctx.ana.id, kind=kind, business_type=business_type,
                     closed_on=closed_on, created_at=created_at)
    ctx.db.add(record)
    ctx.db.flush()
    return record


def _snapshot(ctx, period_type, bounds, locked=True, **metrics):
    report = AgentPerformanceReport(
        agent_id=ctx.ana.id, company_id=ctx.moyza.id, period_type=period_type,
        period_start=bounds[0], period_end=bounds[1], is_locked=locked,
        locked_at=datetime(2026, 12, 18, 13, 1) if locked else None, admin_notes="Nota", **metrics,
    )
    ctx.db.add(report)
    ctx.db.flush()
    return report


def _run(ctx, rule):
    migration = _load_migration()
    for sql in migration.statements(rule):
        ctx.db.execute(text(sql))
    ctx.db.flush()


def _counts(ctx, indicator, bounds):
    svc = PerformanceReportService(ctx.db, ctx.moyza.id)
    return svc.grouped_counts(indicator, *bounds, [ctx.ana.id]).get((ctx.ana.id, None), {"venta": 0, "alquiler": 0, "otros": 0})


def test_recalcula_las_semanas_comerciales_congeladas(ctx):
    # Viernes 18 registrado ese día a las 11:37 Madrid → semana del 11; a las 14:30 → semana del 18
    _closing(ctx, "captacion", FRI_18, datetime(2026, 12, 18, 10, 37))
    _closing(ctx, "captacion", FRI_18, datetime(2026, 12, 18, 13, 30), business_type="Alquiler")
    # Martes 15 registrado el miércoles → semana del 11 (fecha a las 14:00)
    _closing(ctx, "bajada", date(2026, 12, 15), datetime(2026, 12, 16, 9, 0))
    # Un cierre del viernes 18 registrado ese día a las 11:00 Madrid → semana del 11
    _closing(ctx, "cierre", FRI_18, datetime(2026, 12, 18, 10, 0), business_type="Alquiler")

    # Snapshots congelados con la regla antigua (el viernes 18 entero en la semana del 18)
    week_11 = _snapshot(ctx, PeriodType.WEEKLY, WEEK_11, captaciones_crm=0, captaciones_venta=0,
                        captaciones_alquiler=0, bajadas=1, bajadas_venta=1, bajadas_alquiler=0,
                        cierres=0, cierres_venta=0, cierres_alquiler=0,
                        contactos_venta=4, hojas_visita=6, calidad_cartera=0.5)
    week_18 = _snapshot(ctx, PeriodType.WEEKLY, WEEK_18, captaciones_crm=2, captaciones_venta=1,
                        captaciones_alquiler=1, bajadas=0, cierres=1, cierres_venta=0, cierres_alquiler=1)
    legacy = _snapshot(ctx, PeriodType.WEEKLY, LEGACY, captaciones_crm=9)
    month = _snapshot(ctx, PeriodType.MONTHLY, DECEMBER, captaciones_crm=9)
    # Sin congelar (otra semana: el índice único es agente, empresa, tipo e inicio)
    live = _snapshot(ctx, PeriodType.WEEKLY, WEEK_4, locked=False, captaciones_crm=9)
    before = week_11.updated_at

    _run(ctx, _load_migration().MOMENT_RULE)
    for report in (week_11, week_18, legacy, month, live):
        ctx.db.refresh(report)

    assert (week_11.captaciones_crm, week_11.captaciones_venta, week_11.captaciones_alquiler) == (1, 1, 0)
    assert (week_11.bajadas, week_11.bajadas_venta, week_11.bajadas_alquiler) == (1, 1, 0)
    assert (week_18.captaciones_crm, week_18.captaciones_venta, week_18.captaciones_alquiler) == (1, 0, 1)
    assert (week_18.bajadas, week_18.bajadas_venta, week_18.bajadas_alquiler) == (0, 0, 0)
    assert (week_11.cierres, week_11.cierres_venta, week_11.cierres_alquiler) == (1, 0, 1)
    assert (week_18.cierres, week_18.cierres_venta, week_18.cierres_alquiler) == (0, 0, 0)
    # Lo que no cambia de regla, notas y congelación intactos; `updated_at` avanza
    assert (week_11.contactos_venta, week_11.hojas_visita, week_11.calidad_cartera) == (4, 6, 0.5)
    assert week_11.admin_notes == "Nota" and week_11.is_locked and week_11.locked_at == datetime(2026, 12, 18, 13, 1)
    assert week_11.updated_at != before
    # Fuera del alcance: semana antigua, mes y snapshot sin congelar
    assert legacy.captaciones_crm == 9 and month.captaciones_crm == 9 and live.captaciones_crm == 9

    # Misma cuenta que la regla en vivo, en los tres indicadores
    for report, bounds in ((week_11, WEEK_11), (week_18, WEEK_18)):
        for indicator, total, sale, rent in (
            ("captaciones_crm", "captaciones_crm", "captaciones_venta", "captaciones_alquiler"),
            ("bajadas", "bajadas", "bajadas_venta", "bajadas_alquiler"),
            ("cierres", "cierres", "cierres_venta", "cierres_alquiler"),
        ):
            counts = _counts(ctx, indicator, bounds)
            assert getattr(report, total) == counts["venta"] + counts["alquiler"] + counts["otros"]
            assert (getattr(report, sale), getattr(report, rent)) == (counts["venta"], counts["alquiler"])


def test_downgrade_vuelve_a_la_regla_de_la_fecha(ctx):
    _closing(ctx, "captacion", FRI_18, datetime(2026, 12, 18, 10, 37))
    _closing(ctx, "captacion", FRI_18, datetime(2026, 12, 18, 13, 30))
    week_11 = _snapshot(ctx, PeriodType.WEEKLY, WEEK_11, captaciones_crm=1, captaciones_venta=1, captaciones_alquiler=0)
    week_18 = _snapshot(ctx, PeriodType.WEEKLY, WEEK_18, captaciones_crm=1, captaciones_venta=1, captaciones_alquiler=0)

    _run(ctx, _load_migration().DAY_RULE)
    ctx.db.refresh(week_11)
    ctx.db.refresh(week_18)

    assert (week_11.captaciones_crm, week_11.captaciones_venta) == (0, 0)
    assert (week_18.captaciones_crm, week_18.captaciones_venta) == (2, 2)


def test_no_toca_semanas_anteriores_a_diciembre(ctx):
    november = business_week.week_bounds(business_week.week_start_for_date(date(2026, 11, 13)))
    _closing(ctx, "captacion", date(2026, 11, 13), datetime(2026, 11, 13, 9, 0))
    report = _snapshot(ctx, PeriodType.WEEKLY, november, captaciones_crm=4)

    _run(ctx, _load_migration().MOMENT_RULE)
    ctx.db.refresh(report)

    assert report.captaciones_crm == 4
