"""Propiedades off-market: origen, referencia interna, datos extra y archivos

PLAN_PROPIEDADES_OFF_MARKET.md §3.1 y §3.2 (fase 1):

- `properties.source` (String(12) NOT NULL, por defecto 'crm': todo lo que ya
  existe viene del CRM) e índice `(company_id, source)`.
- `properties.off_market_ref` (String(12) nullable) con índice único
  `(company_id, off_market_ref)`; NULL en las del CRM (PostgreSQL admite
  varios NULL en un índice único).
- `companies.ref_prefix` (SmallInteger nullable): 1 MOYZA y 2 MOES (por
  `code`); el dígito delante de la referencia off-market (10001, 20001…).
- `property_off_market_details` (1:1 con `properties`, ON DELETE CASCADE).
- `property_files` (fotos y documentos) con índice `(property_id, kind,
  position)` e índice parcial único de portada `(property_id) WHERE is_cover`.

Solo SQL (sin bucles en Python), así que vale la ruta `--sql`. El downgrade
borra antes las propiedades off-market (sin `source` pasarían por propiedades
del CRM sin referencia) y luego quita tablas, índices y columnas.

Revision ID: b4c5d6e7f8a9
Revises: a3b4c5d6e7f8
Create Date: 2026-12-18
"""
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'b4c5d6e7f8a9'
down_revision = 'a3b4c5d6e7f8'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # --- properties ---
    op.add_column(
        'properties',
        sa.Column('source', sa.String(12), nullable=False, server_default='crm'),
    )
    op.add_column('properties', sa.Column('off_market_ref', sa.String(12), nullable=True))
    op.create_index('ix_properties_company_source', 'properties', ['company_id', 'source'])
    op.create_index(
        'uq_properties_company_off_market_ref',
        'properties',
        ['company_id', 'off_market_ref'],
        unique=True,
    )

    # --- companies ---
    op.add_column('companies', sa.Column('ref_prefix', sa.SmallInteger(), nullable=True))
    op.execute("UPDATE companies SET ref_prefix = 1 WHERE code = 'MOYZA'")
    op.execute("UPDATE companies SET ref_prefix = 2 WHERE code = 'MOES'")

    # --- datos extra y encargo (1:1) ---
    op.create_table(
        'property_off_market_details',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column(
            'property_id',
            sa.Integer(),
            sa.ForeignKey('properties.id', ondelete='CASCADE'),
            nullable=False,
            unique=True,
        ),
        sa.Column('year_built', sa.SmallInteger(), nullable=True),
        sa.Column('orientation', sa.String(2), nullable=True),
        sa.Column('heating', sa.String(100), nullable=True),
        sa.Column('has_air_conditioning', sa.Boolean(), nullable=True),
        sa.Column('furnished', sa.String(10), nullable=True),
        sa.Column('exterior', sa.String(10), nullable=True),
        sa.Column('has_pool', sa.Boolean(), nullable=True),
        sa.Column('has_garden', sa.Boolean(), nullable=True),
        sa.Column('has_storage', sa.Boolean(), nullable=True),
        sa.Column('community_fee', sa.Numeric(10, 2), nullable=True),
        sa.Column('ibi', sa.Numeric(10, 2), nullable=True),
        sa.Column('fees', sa.String(20), nullable=True),
        sa.Column('exclusive', sa.Boolean(), nullable=True),
        sa.Column('exclusive_months', sa.SmallInteger(), nullable=True),
        sa.Column('internal_notes', sa.Text(), nullable=True),
        sa.Column(
            'created_by',
            sa.Integer(),
            sa.ForeignKey('users.id', ondelete='SET NULL'),
            nullable=True,
        ),
        sa.Column('created_at', sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column('updated_at', sa.DateTime(), nullable=True),
    )
    op.create_index(
        'ix_property_off_market_details_id', 'property_off_market_details', ['id']
    )

    # --- fotos y documentos ---
    op.create_table(
        'property_files',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column(
            'property_id',
            sa.Integer(),
            sa.ForeignKey('properties.id', ondelete='CASCADE'),
            nullable=False,
        ),
        sa.Column('kind', sa.String(10), nullable=False),
        sa.Column('original_name', sa.String(255), nullable=False),
        sa.Column('stored_path', sa.String(500), nullable=False),
        sa.Column('thumb_path', sa.String(500), nullable=True),
        sa.Column('content_type', sa.String(100), nullable=False),
        sa.Column('size_bytes', sa.Integer(), nullable=False),
        sa.Column('position', sa.SmallInteger(), nullable=False, server_default='0'),
        sa.Column('is_cover', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            'uploaded_by',
            sa.Integer(),
            sa.ForeignKey('users.id', ondelete='SET NULL'),
            nullable=True,
        ),
        sa.Column('created_at', sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.create_index('ix_property_files_id', 'property_files', ['id'])
    op.create_index(
        'ix_property_files_property_kind_position',
        'property_files',
        ['property_id', 'kind', 'position'],
    )
    op.create_index(
        'uq_property_files_cover',
        'property_files',
        ['property_id'],
        unique=True,
        postgresql_where=sa.text('is_cover'),
    )


def downgrade() -> None:
    op.drop_index('uq_property_files_cover', table_name='property_files')
    op.drop_index('ix_property_files_property_kind_position', table_name='property_files')
    op.drop_index('ix_property_files_id', table_name='property_files')
    op.drop_table('property_files')

    op.drop_index('ix_property_off_market_details_id', table_name='property_off_market_details')
    op.drop_table('property_off_market_details')

    # Sin `source`, una off-market pasaría por una propiedad del CRM sin
    # referencia: se borra (sus filas hijas con ON DELETE CASCADE, como la
    # revisión o el log de cambios, caen solas; las que no lo tienen, como
    # visitas o alertas, impedirán el downgrade si existen, y es lo prudente:
    # hay que decidir a mano qué hacer con ellas)
    op.execute("DELETE FROM properties WHERE source = 'off_market'")

    op.drop_column('companies', 'ref_prefix')

    op.drop_index('uq_properties_company_off_market_ref', table_name='properties')
    op.drop_index('ix_properties_company_source', table_name='properties')
    op.drop_column('properties', 'off_market_ref')
    op.drop_column('properties', 'source')
