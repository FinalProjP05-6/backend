"""extraction_results table, jobs.last_error_code

Revision ID: 0004
Revises: 0003
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("last_error_code", sa.String(64)))
    op.create_table(
        "extraction_results",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("document_id", sa.BigInteger, sa.ForeignKey("documents.id"), nullable=False),
        sa.Column("job_id", sa.BigInteger, sa.ForeignKey("jobs.id"), nullable=False),
        sa.Column("extraction_run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("input_sha256", sa.String(64), nullable=False),
        sa.Column("extraction_schema_version", sa.String(64), nullable=False),
        sa.Column("review_schema_version", sa.String(64), nullable=False),
        sa.Column("document_ai_version", sa.String(64), nullable=False),
        sa.Column("reused_from_id", sa.BigInteger, sa.ForeignKey("extraction_results.id")),
        sa.Column("extraction", postgresql.JSONB, nullable=False),
        sa.Column("review", postgresql.JSONB, nullable=False),
        sa.Column("timing", postgresql.JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("job_id", name="uq_extraction_results_job_id"),
    )
    op.create_index("ix_extraction_results_document_id", "extraction_results", ["document_id"])
    op.create_index(
        "ix_extraction_results_reuse", "extraction_results", ["input_sha256", "document_ai_version", "id"]
    )


def downgrade() -> None:
    op.drop_table("extraction_results")
    op.drop_column("jobs", "last_error_code")
