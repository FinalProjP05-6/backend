"""Widen extraction_results.document_ai_version for the document scenario mark (#95).

<commit>+<mode>+scenario=<id> can exceed 64 characters (40 + 9 + 30). Widening a varchar keeps
every stored value and the reuse index as they are.

Revision ID: 0012
Revises: 0011
"""
import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column("extraction_results", "document_ai_version",
                    type_=sa.String(128), existing_type=sa.String(64), existing_nullable=False)


def downgrade():
    op.alter_column("extraction_results", "document_ai_version",
                    type_=sa.String(64), existing_type=sa.String(128), existing_nullable=False)
