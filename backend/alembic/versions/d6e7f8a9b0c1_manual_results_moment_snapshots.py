"""hora de registro de los resultados manuales: recalcula los snapshots semanales congelados

PLAN_CAPTACIONES_HORA_REGISTRO.md, D1 y D5: la semana comercial de una
captación o bajada manual la decide su *momento*: `created_at` si se registró
el mismo día de Madrid que `closed_on` y, si no, `closed_on` a las 14:00 de
Madrid (la regla anterior: un viernes abre semana). Los snapshots semanales
ya congelados con la regla de la fecha sola se recalculan con la nueva para
que el cambio tenga efecto con el `alembic upgrade head` habitual.

Alcance (petición del usuario, 2026-12-22: «todo lo de este mes»): snapshots
`WEEKLY` congelados de **semanas comerciales** (las que empiezan en viernes;
las antiguas del lunes no usan la regla) que terminan a partir del 1 de
diciembre de 2026, de todas las empresas. Se recalculan los tres indicadores
manuales, a los que se aplica la regla (`MANUAL_INDICATORS`): captaciones,
bajadas y cierres, con su total y su desglose venta/alquiler. Contactos,
hojas de visita, calidad de cartera, notas y `locked_at` se conservan: su
regla no cambia. Mes y año tampoco cambian de regla.

El momento se escribe en SQL igual que `app.models.closing.closing_moment_sql`
(las 14 h son `settings.WEEK_START_HOUR` en el momento de escribir esto).

Downgrade: la regla anterior (fecha sola: del viernes de inicio al jueves,
días de Madrid), como `business_week.day_bounds`.

Solo datos: no cambia el esquema. Vale la ruta `--sql`.

Revision ID: d6e7f8a9b0c1
Revises: c5d6e7f8a9b0
Create Date: 2026-12-22
"""
from alembic import op

# revision identifiers, used by Alembic.
revision = 'd6e7f8a9b0c1'
down_revision = 'c5d6e7f8a9b0'
branch_labels = None
depends_on = None

MADRID = "Europe/Madrid"
FALLBACK_HOURS = 14  # settings.WEEK_START_HOUR
SINCE = "2026-12-01"

# (tipo del registro, columna total, columna venta, columna alquiler)
INDICATORS = (
    ("captacion", "captaciones_crm", "captaciones_venta", "captaciones_alquiler"),
    ("bajada", "bajadas", "bajadas_venta", "bajadas_alquiler"),
    ("cierre", "cierres", "cierres_venta", "cierres_alquiler"),
)

# Momento del registro (timestamp UTC sin zona), gemelo de `closing_moment_sql`
MOMENT = f"""
    CASE WHEN (timezone('{MADRID}', timezone('UTC', c.created_at)))::date = c.closed_on
         THEN c.created_at
         ELSE timezone('UTC', timezone('{MADRID}', c.closed_on::timestamp + interval '{FALLBACK_HOURS} hours'))
    END
"""

# Regla nueva: el momento dentro del tramo del snapshot
MOMENT_RULE = f"({MOMENT}) >= r.period_start AND ({MOMENT}) <= r.period_end"

# Regla anterior: la fecha entre el viernes de inicio (día de Madrid) y el jueves siguiente
DAY_RULE = f"""
    c.closed_on >= (timezone('{MADRID}', timezone('UTC', r.period_start)))::date
    AND c.closed_on <= (timezone('{MADRID}', timezone('UTC', r.period_start)))::date + 6
"""

# Snapshots afectados: semanales, congelados, de semana comercial (empiezan en
# viernes; los antiguos empiezan en lunes 00:00 UTC) y que terminan desde SINCE
TARGET = f"""
    r.is_locked
    AND r.period_type = 'WEEKLY'
    AND EXTRACT(DOW FROM r.period_start) = 5
    AND r.period_end >= '{SINCE}'
"""


def recount_sql(kind: str, total: str, sale: str, rent: str, rule: str) -> str:
    match = f"c.kind = '{kind}' AND c.agent_id = r.agent_id AND c.company_id = r.company_id AND ({rule})"
    return f"""
        UPDATE agent_performance_reports r
        SET {total} = (SELECT count(*) FROM closings c WHERE {match}),
            {sale} = (SELECT count(*) FROM closings c WHERE {match} AND lower(c.business_type) = 'venta'),
            {rent} = (SELECT count(*) FROM closings c WHERE {match} AND lower(c.business_type) = 'alquiler'),
            updated_at = (now() AT TIME ZONE 'UTC')
        WHERE {TARGET}
    """


def statements(rule: str) -> list:
    return [recount_sql(kind, total, sale, rent, rule) for kind, total, sale, rent in INDICATORS]


def upgrade() -> None:
    for sql in statements(MOMENT_RULE):
        op.execute(sql)


def downgrade() -> None:
    for sql in statements(DAY_RULE):
        op.execute(sql)
