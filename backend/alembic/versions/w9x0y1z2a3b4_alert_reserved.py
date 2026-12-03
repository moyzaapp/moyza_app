"""reserva de compradores: reserved_at y reserve_reminded_at en property_alerts

PLAN_RESERVA_COMPRADORES.md §4.1. El estado nuevo `RESERVED` no necesita
cambio de esquema (`status` es un String sin CHECK). Se añaden:

- `reserved_at`: cuándo entró (la última vez) en reserva.
- `reserve_reminded_at`: último aviso «¿Sigue buscando?».

Downgrade: las alertas en reserva vuelven a `IN_PROGRESS` (abiertas, para no
perderlas) y se quitan las columnas.

Revision ID: w9x0y1z2a3b4
Revises: v8w9x0y1z2a3
Create Date: 2026-12-02 00:00:00.000000

"""
import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision = 'w9x0y1z2a3b4'
down_revision = 'v8w9x0y1z2a3'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('property_alerts', sa.Column('reserved_at', sa.DateTime(), nullable=True))
    op.add_column('property_alerts', sa.Column('reserve_reminded_at', sa.DateTime(), nullable=True))


def downgrade() -> None:
    # Valor de `constants.AlertStatus.RESERVED`
    op.execute("UPDATE property_alerts SET status = 'IN_PROGRESS' WHERE status = 'RESERVED'")
    op.drop_column('property_alerts', 'reserve_reminded_at')
    op.drop_column('property_alerts', 'reserved_at')
