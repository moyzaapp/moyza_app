"""Off-market: certificado energético

PLAN_PROPIEDADES_OFF_MARKET.md, fase 4b (decisión 10 del boceto): columna
`property_off_market_details.energy_rating` (String(12) nullable) con la
calificación «A»…«G», «pending» (en trámite) o «exempt» (exento)
(`app.core.constants.EnergyRating`). NULL = sin aportar; la ficha PDF dice
entonces «Pendiente de aportar».

Solo SQL, así que vale la ruta `--sql`.

Revision ID: c5d6e7f8a9b0
Revises: b4c5d6e7f8a9
Create Date: 2026-12-18
"""
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'c5d6e7f8a9b0'
down_revision = 'b4c5d6e7f8a9'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        'property_off_market_details',
        sa.Column('energy_rating', sa.String(12), nullable=True),
    )


def downgrade() -> None:
    op.drop_column('property_off_market_details', 'energy_rating')
