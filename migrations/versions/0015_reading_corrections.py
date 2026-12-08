"""HR corrections of a reading (#138).

A row is one HR edit of one extraction result: the full set of corrected field values for that result
after this edit (`fields`), what this edit changed (`changes`), and the review job queued with it
(`review_job_id`, `input_sha256`). The extraction result itself is never updated; the review-worker lays `fields`
over it. Rows are never updated: a later edit is a new row. review_results.correction_id says which
edit a result was computed with (null: the reading as extracted).

Revision ID: 0015
Revises: 0014
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "reading_corrections",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("claim_id", sa.BigInteger, sa.ForeignKey("claims.id"), nullable=False),
        sa.Column("document_id", sa.BigInteger, sa.ForeignKey("documents.id"), nullable=False),
        sa.Column("extraction_result_id", sa.BigInteger, sa.ForeignKey("extraction_results.id"), nullable=False),
        sa.Column("fields", postgresql.JSONB, nullable=False),
        sa.Column("changes", postgresql.JSONB, nullable=False),
        sa.Column("input_sha256", sa.String(64), nullable=False),
        # The review job queued with this edit, in the same transaction (jobs = outbox).
        sa.Column("review_job_id", sa.BigInteger, sa.ForeignKey("jobs.id"), nullable=False),
        sa.Column("created_by", sa.String(64)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    # The review-worker finds the edit of its job; GET /claims/{id} finds the edits of the latest reading.
    op.create_index("uq_reading_corrections_review_job", "reading_corrections", ["review_job_id"], unique=True)
    op.create_index("ix_reading_corrections_extraction", "reading_corrections", ["extraction_result_id", "id"])
    op.add_column("review_results", sa.Column(
        "correction_id", sa.BigInteger, sa.ForeignKey("reading_corrections.id"), nullable=True))


def downgrade():
    op.drop_column("review_results", "correction_id")
    op.drop_index("ix_reading_corrections_extraction", table_name="reading_corrections")
    op.drop_index("uq_reading_corrections_review_job", table_name="reading_corrections")
    op.drop_table("reading_corrections")
