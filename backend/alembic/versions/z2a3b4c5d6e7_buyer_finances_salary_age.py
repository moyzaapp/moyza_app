"""nómina, pagas y edad de los dos compradores; «Al contado» pasa a Sí/No

PLAN_SITUACION_ECONOMICA_NOMINA_EDAD.md. En `buyer_finances`:

- Columnas nuevas `salary`, `payments`, `age` (comprador) y `co_buyer_salary`,
  `co_buyer_payments`, `co_buyer_age` (otro comprador), todas opcionales.
- `pays_cash` (Boolean nullable) sustituye al importe `cash_amount`
  (decisión 6): `cash_amount > 0` -> true y se añade al final de `notes` la
  línea «Al contado: 50.000 €» para no perder la cifra; `= 0` -> false;
  NULL se queda sin indicar. Después se borra `cash_amount`.

La conversión va en Python (`convert_cash`, formato de `cash_note`) para no
depender de `lc_numeric` de PostgreSQL; por eso `--sql` no sirve para esta
migración. El downgrade recrea `cash_amount` vacía.

Revision ID: z2a3b4c5d6e7
Revises: y1z2a3b4c5d6
Create Date: 2026-12-16
"""
from decimal import ROUND_HALF_UP, Decimal

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'z2a3b4c5d6e7'
down_revision = 'y1z2a3b4c5d6'
branch_labels = None
depends_on = None

NEW_COLUMNS = (
    ('salary', sa.Numeric),
    ('payments', sa.SmallInteger),
    ('age', sa.SmallInteger),
    ('co_buyer_salary', sa.Numeric),
    ('co_buyer_payments', sa.SmallInteger),
    ('co_buyer_age', sa.SmallInteger),
    ('pays_cash', sa.Boolean),
)


def cash_note(amount) -> str:
    """Importe al contado -> «Al contado: 50.000 €» (miles con punto, sin decimales)."""
    euros = int(Decimal(str(amount)).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    return f"Al contado: {euros:,} €".replace(",", ".")


def convert_cash(conn) -> int:
    """Pasa `cash_amount` a `pays_cash` (+ línea en `notes` si es > 0).

    Devuelve cuántas filas se tocaron. Las filas sin importe no cambian.
    """
    rows = conn.execute(sa.text(
        "SELECT id, cash_amount, notes FROM buyer_finances WHERE cash_amount IS NOT NULL"
    )).fetchall()
    for row_id, amount, notes in rows:
        pays = Decimal(str(amount)) > 0
        if pays:
            line = cash_note(amount)
            notes = f"{notes.rstrip()}\n{line}" if notes and notes.strip() else line
        conn.execute(
            sa.text("UPDATE buyer_finances SET pays_cash = :pays, notes = :notes WHERE id = :id"),
            {"pays": pays, "notes": notes, "id": row_id},
        )
    return len(rows)


def upgrade() -> None:
    for name, type_ in NEW_COLUMNS:
        op.add_column('buyer_finances', sa.Column(name, type_(), nullable=True))
    convert_cash(op.get_bind())
    op.drop_column('buyer_finances', 'cash_amount')


def downgrade() -> None:
    op.add_column('buyer_finances', sa.Column('cash_amount', sa.Numeric(), nullable=True))
    for name, _ in reversed(NEW_COLUMNS):
        op.drop_column('buyer_finances', name)
