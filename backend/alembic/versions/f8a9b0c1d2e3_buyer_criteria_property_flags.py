"""filtros de garaje opcional y venta por cuotas en el perfil de búsqueda del comprador

PLAN_PERFIL_GARAJE_OPCIONAL_CUOTAS.md (D2). Columnas `garage_optional` e
`installment_sale` en `buyer_search_criteria` (Boolean, nullable). NULL =
indiferente (lo que queda en los perfiles que ya existen), true = solo
propiedades con la marca. El cruce usa las columnas del mismo nombre de
`properties` (migración e7f8a9b0c1d2; aquí no cambian).

Solo esquema. Vale la ruta `--sql`.

Revision ID: f8a9b0c1d2e3
Revises: e7f8a9b0c1d2
Create Date: 2026-12-26
"""
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'f8a9b0c1d2e3'
down_revision = 'e7f8a9b0c1d2'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('buyer_search_criteria', sa.Column('garage_optional', sa.Boolean(), nullable=True))
    op.add_column('buyer_search_criteria', sa.Column('installment_sale', sa.Boolean(), nullable=True))


def downgrade() -> None:
    op.drop_column('buyer_search_criteria', 'installment_sale')
    op.drop_column('buyer_search_criteria', 'garage_optional')
