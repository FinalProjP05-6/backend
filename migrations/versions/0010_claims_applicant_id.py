"""claims.applicant_id: 시연용 가상 사용자 ID (X-Demo-User, #60)

Nullable: claims created before this revision, or with DEMO_ROLE_CHECK=false, have none and do not
show up for an applicant. Index (applicant_id, id) serves the applicant list (newest first).

Revision ID: 0010
Revises: 0009
"""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("claims", sa.Column("applicant_id", sa.String(64), nullable=True))
    op.create_index("ix_claims_applicant_id", "claims", ["applicant_id", "id"])


def downgrade() -> None:
    op.drop_index("ix_claims_applicant_id", table_name="claims")
    op.drop_column("claims", "applicant_id")
