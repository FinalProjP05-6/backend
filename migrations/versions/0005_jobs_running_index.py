"""partial index on running jobs, for the lease-expiry lookups in claim()

Revision ID: 0005
Revises: 0004
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Plain CREATE INDEX is fine while the table is small. On a large production table use
    # CREATE INDEX CONCURRENTLY (outside this transaction) to avoid blocking writes.
    op.create_index(
        "ix_jobs_running_lease",
        "jobs",
        ["kind", "lease_expires_at"],
        postgresql_where=sa.text("status = 'running'"),
    )


def downgrade() -> None:
    op.drop_index("ix_jobs_running_lease", table_name="jobs")
