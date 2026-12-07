"""Policy versions HR edits in the service (#120).

A row is one published policy: the authoring YAML the HR wrote, the developer-reviewed bindings it was
compiled with, and the compiled runtime policy the review-worker loads, and the image policy it was edited from. Rows are
never updated except the `active` flag; one active row per program (partial unique index).

Revision ID: 0014
Revises: 0013
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "policy_versions",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("program_code", sa.String(32), nullable=False),
        sa.Column("policy_version", sa.String(128), nullable=False),
        sa.Column("policy_sha256", sa.String(64), nullable=False),
        sa.Column("authoring_sha256", sa.String(64), nullable=False),
        sa.Column("authoring_yaml", sa.Text, nullable=False),
        sa.Column("bindings", postgresql.JSONB, nullable=False),
        sa.Column("runtime_policy", sa.Text, nullable=False),
        # policy_sha256 of the image policy this version was edited from (the review-worker's
        # REVIEW_POLICY_PATH). A worker running another image policy does not use the version.
        sa.Column("image_policy_sha256", sa.String(64), nullable=False),
        sa.Column("active", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("based_on", sa.String(128)),
        sa.Column("note", sa.Text),
        sa.Column("created_by", sa.String(64)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("program_code", "policy_version", name="uq_policy_versions_program_version"),
    )
    op.create_index("uq_policy_versions_active", "policy_versions", ["program_code"], unique=True,
                    postgresql_where=sa.text("active"))


def downgrade():
    op.drop_index("uq_policy_versions_active", table_name="policy_versions")
    op.drop_table("policy_versions")
