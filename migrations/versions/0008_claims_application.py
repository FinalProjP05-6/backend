"""claims.program_code, claims.application: what the applicant entered

Nullable: claims created before this revision (and POST /claims without a body) have no application.

Revision ID: 0008
Revises: 0007
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("claims", sa.Column("program_code", sa.String(32), nullable=True))
    op.add_column("claims", sa.Column("application", JSONB, nullable=True))


def downgrade() -> None:
    op.drop_column("claims", "application")
    op.drop_column("claims", "program_code")
