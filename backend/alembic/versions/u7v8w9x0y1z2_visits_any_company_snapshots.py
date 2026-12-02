"""hojas de visita por agente, de cualquier empresa: recalcula los snapshots congelados

PLAN_HOJAS_VISITA_POR_AGENTE.md, D4: las hojas de visita de un agente pasan a
ser todas las visitas en las que participó (principal o acompañante), las
registre la empresa que las registre (`PerformanceReportService._visits_query`
sin filtro de empresa). Los snapshots ya congelados (semana, mes y año) se
recalculan con esa regla para que el cambio tenga efecto con el `alembic
upgrade head` habitual. Solo se toca `hojas_visita`: notas, el resto de
métricas, `locked_at` y `updated_at` se conservan.

Mismo rango que `_visits_query`: `created_at >= period_start` y
`created_at <= period_end` (las dos columnas son `timestamp`; `period_end` es
el último segundo del período, 23:59:59).

Downgrade: la regla anterior (solo las visitas registradas en la empresa del
snapshot).

Solo datos: no cambia el esquema.

Revision ID: u7v8w9x0y1z2
Revises: t6u7v8w9x0y1
Create Date: 2026-12-02 00:00:00.000000

"""
from alembic import op


# revision identifiers, used by Alembic.
revision = 'u7v8w9x0y1z2'
down_revision = 't6u7v8w9x0y1'
branch_labels = None
depends_on = None


def _recount(company_filter: str) -> str:
    return f"""
        UPDATE agent_performance_reports r
        SET hojas_visita = (
            SELECT count(*) FROM property_visits v
            WHERE (v.agent_id = r.agent_id OR v.companion_agent_id = r.agent_id)
              AND v.created_at >= r.period_start AND v.created_at <= r.period_end
              {company_filter}
        )
        WHERE r.is_locked
    """


def upgrade() -> None:
    # Regla nueva: visitas del agente de cualquier empresa
    op.execute(_recount(""))


def downgrade() -> None:
    # Regla anterior: solo las visitas registradas en la empresa del snapshot
    op.execute(_recount("AND v.company_id = r.company_id"))
