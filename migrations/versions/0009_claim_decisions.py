"""claim_decisions: HR decisions, append-only

Revision ID: 0009
Revises: 0008
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "claim_decisions",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("claim_id", sa.BigInteger, sa.ForeignKey("claims.id"), nullable=False),
        sa.Column("decision", sa.String(32), nullable=False),
        sa.Column("approved_amount", sa.BigInteger, nullable=True),
        sa.Column("reason", sa.Text, nullable=True),
        sa.Column("decided_by", sa.String(64), nullable=True),
        sa.Column("basis", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "decision IN ('approved', 'rejected', 'supplement_requested', 'policy_inquiry')",
            name="ck_claim_decisions_decision"),
        sa.CheckConstraint(
            "(decision = 'approved' AND approved_amount IS NOT NULL AND approved_amount >= 0)"
            " OR (decision <> 'approved' AND approved_amount IS NULL)",
            name="ck_claim_decisions_amount"),
    )
    op.create_index("ix_claim_decisions_claim_id", "claim_decisions", ["claim_id", "id"])


def downgrade() -> None:
    op.drop_index("ix_claim_decisions_claim_id", table_name="claim_decisions")
    op.drop_table("claim_decisions")
