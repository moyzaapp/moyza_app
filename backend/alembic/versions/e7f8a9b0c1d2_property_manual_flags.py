"""marcas manuales del admin en propiedades: garaje opcional y venta por cuotas

PLAN_PROPIEDADES_MARCAS_GARAJE_CUOTAS.md, D1: el CRM no tiene estos datos y el
admin los marca a mano desde el detalle de la propiedad. Dos columnas Boolean
NOT NULL con `server_default=false` en `properties`: `garage_optional` y
`installment_sale`. El ETL 004 no las escribe (no están en su lista de
columnas del UPDATE), así que no las pisa.

Solo esquema. Vale la ruta `--sql`.

Revision ID: e7f8a9b0c1d2
Revises: d6e7f8a9b0c1
Create Date: 2026-12-22
"""
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = 'e7f8a9b0c1d2'
down_revision = 'd6e7f8a9b0c1'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        'properties',
        sa.Column('garage_optional', sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        'properties',
        sa.Column('installment_sale', sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column('properties', 'installment_sale')
    op.drop_column('properties', 'garage_optional')
