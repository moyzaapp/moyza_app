"""filtro de terraza en el perfil de búsqueda del comprador

PLAN_PERFIL_DORMITORIOS_TERRAZA.md (decisión 5). Columna `terrace` en
`buyer_search_criteria` (Boolean, nullable). NULL = indiferente (lo que queda
en los perfiles que ya existen), true = con terraza. El cruce con las
propiedades usa su `num_terrazas` (>= 1; sin cambios en `properties`).

Revision ID: y1z2a3b4c5d6
Revises: x0y1z2a3b4c5
Create Date: 2026-12-16
"""
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'y1z2a3b4c5d6'
down_revision = 'x0y1z2a3b4c5'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('buyer_search_criteria', sa.Column('terrace', sa.Boolean(), nullable=True))


def downgrade() -> None:
    op.drop_column('buyer_search_criteria', 'terrace')
