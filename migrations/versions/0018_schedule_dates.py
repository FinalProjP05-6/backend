"""Schedule dates (#171): 신청 마감일 per program, 급여 마감일, 지급일, set by HR. Append-only; the newest
row of a (kind, program_code) is the current value. No seed: until HR sets a date, the screens keep
their own default.

Revision ID: 0018
Revises: 0017
"""
import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "schedule_dates",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("program_code", sa.String(16)),
        sa.Column("due_date", sa.Date),
        sa.Column("set_by", sa.String(64)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_schedule_dates_key", "schedule_dates", ["kind", "program_code", "id"])


def downgrade():
    op.drop_index("ix_schedule_dates_key", table_name="schedule_dates")
    op.drop_table("schedule_dates")
