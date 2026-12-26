"""superficie de la parcela en las propiedades

PLAN_M2_PARCELA_ETL.md (D2.1). Columna `m2_parcela` en `properties`
(Numeric(10,2), nullable), como `m2_utiles` y `m2_construidos`. La trae el
listado del CRM («Parcela») y la copia el ETL 004 desde core; NULL hasta su
primera pasada, 0 cuando el CRM no la informa. El cruce del perfil la usa como
tercera opción de superficie (construidos, útiles, parcela; 0 = sin dato).

Desplegar antes que el ETL 004: sin esta columna el 004 falla.

Solo esquema. Vale la ruta `--sql`.

Revision ID: a9b0c1d2e3f4
Revises: f8a9b0c1d2e3
Create Date: 2026-12-26
"""
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'a9b0c1d2e3f4'
down_revision = 'f8a9b0c1d2e3'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('properties', sa.Column('m2_parcela', sa.Numeric(10, 2), nullable=True))


def downgrade() -> None:
    op.drop_column('properties', 'm2_parcela')
