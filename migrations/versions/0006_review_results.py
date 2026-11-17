"""review_results table (review-worker output)

Revision ID: 0006
Revises: 0005
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "review_results",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("document_id", sa.BigInteger, sa.ForeignKey("documents.id"), nullable=False),
        sa.Column("job_id", sa.BigInteger, sa.ForeignKey("jobs.id"), nullable=False),
        sa.Column("extraction_result_id", sa.BigInteger, sa.ForeignKey("extraction_results.id"), nullable=False),
        sa.Column("extraction_run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("input_sha256", sa.String(64), nullable=False),
        sa.Column("reuse_key", sa.String(64), nullable=False),
        sa.Column("reused_from_id", sa.BigInteger, sa.ForeignKey("review_results.id")),
        sa.Column("policy_ref", postgresql.JSONB, nullable=False),
        sa.Column("decision_client_version", sa.String(64), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("inputs", postgresql.JSONB, nullable=False),
        sa.Column("check_request", postgresql.JSONB, nullable=False),
        sa.Column("check_result", postgresql.JSONB, nullable=False),
        sa.Column("decision_requests", postgresql.JSONB, nullable=False),
        sa.Column("decision_responses", postgresql.JSONB, nullable=False),
        sa.Column("calculation_request", postgresql.JSONB, nullable=False),
        sa.Column("calculation_result", postgresql.JSONB, nullable=False),
        sa.Column("error", postgresql.JSONB),
        sa.Column("rule_ms", sa.Integer, nullable=False),
        sa.Column("decision_ms", sa.Integer, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("job_id", name="uq_review_results_job_id"),
    )
    op.create_index("ix_review_results_document_id", "review_results", ["document_id"])
    op.create_index("ix_review_results_reuse", "review_results", ["reuse_key", "id"])


def downgrade() -> None:
    op.drop_table("review_results")
