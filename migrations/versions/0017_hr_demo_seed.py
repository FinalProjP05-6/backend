"""Synthetic HR registry for the demo (#140): see app/hr_seed.py. Adds only what is missing.

Revision ID: 0017
Revises: 0016
"""
import sqlalchemy as sa
from alembic import op

from app.hr_seed import SOURCE, seed

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade():
    seed(op.get_bind())


def downgrade():
    conn = op.get_bind()
    seeded = "(SELECT id FROM employees WHERE source = :s)"
    conn.execute(sa.text(f"UPDATE claims SET employee_id = NULL, beneficiary_id = NULL WHERE employee_id IN {seeded}"),
                 {"s": SOURCE})
    conn.execute(sa.text(f"DELETE FROM benefit_history WHERE employee_id IN {seeded}"), {"s": SOURCE})
    conn.execute(sa.text("DELETE FROM family_members WHERE source = :s"), {"s": SOURCE})
    conn.execute(sa.text("DELETE FROM employees WHERE source = :s"), {"s": SOURCE})
