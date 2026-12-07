"""Allow an approval without an amount, for programs that pay nothing (VEHICLE, #110).

0009 required every approval to carry approved_amount. Which programs pay out is the application's
rule (app/worker/scenarios.pays_out, enforced in create_decision); the table keeps only what holds for
every program: a non-approval never has an amount, and an amount is never negative.

Revision ID: 0013
Revises: 0012
"""
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

_NAME = "ck_claim_decisions_amount"


def upgrade():
    op.drop_constraint(_NAME, "claim_decisions", type_="check")
    op.create_check_constraint(
        _NAME, "claim_decisions",
        "approved_amount IS NULL OR (decision = 'approved' AND approved_amount >= 0)")


def downgrade():
    # Fails while an approval without an amount exists: decide what to do with those rows first.
    op.drop_constraint(_NAME, "claim_decisions", type_="check")
    op.create_check_constraint(
        _NAME, "claim_decisions",
        "(decision = 'approved' AND approved_amount IS NOT NULL AND approved_amount >= 0)"
        " OR (decision <> 'approved' AND approved_amount IS NULL)")
