"""jobs.run_id: per-attempt identity, separate from lease_token

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("run_id", postgresql.UUID(as_uuid=True)))


def downgrade() -> None:
    op.drop_column("jobs", "run_id")
