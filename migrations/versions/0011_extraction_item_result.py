"""Optional document-items-v1-draft producer sidecar, separate from original extraction/review.

Revision ID: 0011
Revises: 0010
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("extraction_results", sa.Column("item_result", postgresql.JSONB(), nullable=True))


def downgrade():
    op.drop_column("extraction_results", "item_result")
