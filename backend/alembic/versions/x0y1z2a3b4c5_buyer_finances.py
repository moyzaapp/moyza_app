"""perfil económico del comprador: tabla buyer_finances

PLAN_SEIS_CAMBIOS_DICIEMBRE.md §B. Tabla 1:1 con `buyers` (situación
económica del comprador), todos los campos opcionales. No entra en el cruce
de propiedades. Al borrar el comprador se borra su fila (ON DELETE CASCADE).

Revision ID: x0y1z2a3b4c5
Revises: w9x0y1z2a3b4
Create Date: 2026-12-09 00:00:00.000000

"""
import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision = 'x0y1z2a3b4c5'
down_revision = 'w9x0y1z2a3b4'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'buyer_finances',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('buyer_id', sa.Integer(), nullable=False),
        sa.Column('co_buyer_name', sa.String(), nullable=True),
        sa.Column('co_buyer_phone', sa.String(), nullable=True),
        sa.Column('savings', sa.Numeric(), nullable=True),
        sa.Column('contract', sa.String(), nullable=True),
        sa.Column('co_buyer_contract', sa.String(), nullable=True),
        sa.Column('financing', sa.String(), nullable=True),
        sa.Column('has_loans', sa.Boolean(), nullable=True),
        sa.Column('loans_detail', sa.Text(), nullable=True),
        sa.Column('cash_amount', sa.Numeric(), nullable=True),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.Column('updated_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['buyer_id'], ['buyers.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('buyer_id', name='uq_buyer_finances_buyer_id'),
    )
    op.create_index('ix_buyer_finances_id', 'buyer_finances', ['id'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_buyer_finances_id', table_name='buyer_finances')
    op.drop_table('buyer_finances')
