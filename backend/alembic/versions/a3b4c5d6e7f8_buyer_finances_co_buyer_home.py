"""«Otro comprador» Sí/No y «Vivienda» (primera / segunda) en la situación económica

PLAN_OTRO_COMPRADOR_SELECT_VIVIENDA.md. En `buyer_finances`:

- `has_co_buyer` (Boolean nullable): NULL sin indicar, false no, true sí. Las
  filas que ya tenían nombre o teléfono del otro comprador pasan a true
  (decisión 3); el resto queda sin indicar.
- `home_purpose` (String nullable, `HomePurpose`): "first" / "second" / NULL.

Solo SQL (sin bucles en Python), así que vale la ruta `--sql`. El downgrade
quita las dos columnas.

Revision ID: a3b4c5d6e7f8
Revises: z2a3b4c5d6e7
Create Date: 2026-12-17
"""
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'a3b4c5d6e7f8'
down_revision = 'z2a3b4c5d6e7'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('buyer_finances', sa.Column('has_co_buyer', sa.Boolean(), nullable=True))
    op.add_column('buyer_finances', sa.Column('home_purpose', sa.String(), nullable=True))
    op.execute(
        "UPDATE buyer_finances SET has_co_buyer = true "
        "WHERE co_buyer_name IS NOT NULL OR co_buyer_phone IS NOT NULL"
    )


def downgrade() -> None:
    op.drop_column('buyer_finances', 'home_purpose')
    op.drop_column('buyer_finances', 'has_co_buyer')
