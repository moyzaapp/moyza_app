"""captaciones y bajadas registradas a mano: tipo de registro en closings

PLAN_CAPTACIONES_BAJADAS_MANUALES.md §3.1: la tabla `closings` guarda,
además de los cierres, las captaciones y bajadas de precio que registra el
admin. Columna `kind` (`cierre` | `captacion` | `bajada`, NOT NULL, por
defecto `cierre`: los registros que ya existen son cierres) y el índice
`(company_id, kind, agent_id, closed_on)` sustituye a
`(company_id, agent_id, closed_on)`.

Sin datos que migrar. Downgrade: borra los registros que no son cierres (la
tabla anterior solo sabía de cierres), recupera el índice anterior y quita
la columna.

Revision ID: v8w9x0y1z2a3
Revises: u7v8w9x0y1z2
Create Date: 2026-12-02 00:00:00.000000

"""
import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision = 'v8w9x0y1z2a3'
down_revision = 'u7v8w9x0y1z2'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "closings",
        sa.Column("kind", sa.String(), nullable=False, server_default="cierre"),
    )
    op.create_index(
        "ix_closings_company_kind_agent_closed_on",
        "closings",
        ["company_id", "kind", "agent_id", "closed_on"],
    )
    op.drop_index("ix_closings_company_agent_closed_on", table_name="closings")


def downgrade() -> None:
    # Sin la columna, una captación o una bajada pasaría por cierre
    op.execute("DELETE FROM closings WHERE kind <> 'cierre'")
    op.create_index(
        "ix_closings_company_agent_closed_on",
        "closings",
        ["company_id", "agent_id", "closed_on"],
    )
    op.drop_index("ix_closings_company_kind_agent_closed_on", table_name="closings")
    op.drop_column("closings", "kind")
