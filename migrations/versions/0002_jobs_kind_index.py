"""partial index per job kind; rename document.extract -> extract

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("UPDATE jobs SET kind = 'extract' WHERE kind = 'document.extract'")
    op.drop_index("ix_jobs_queued", table_name="jobs")
    op.create_index(
        "ix_jobs_queued_kind",
        "jobs",
        ["kind", "next_retry_at", "id"],
        postgresql_where=sa.text("status = 'queued'"),
    )


def downgrade() -> None:
    op.drop_index("ix_jobs_queued_kind", table_name="jobs")
    op.create_index(
        "ix_jobs_queued",
        "jobs",
        ["next_retry_at", "id"],
        postgresql_where=sa.text("status = 'queued'"),
    )
    op.execute("UPDATE jobs SET kind = 'document.extract' WHERE kind = 'extract'")
