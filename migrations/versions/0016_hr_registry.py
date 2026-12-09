"""HR registry (#140): employees, family members, benefit history, claim verifications.

employees / family_members are a copy of the HR master (myHR). Until that link exists they hold the
synthetic demo seed (source=demo_seed, migration 0017); nothing in the API writes them. No resident
registration number is kept: name + birth date is the identity key. benefit_history is where the term
count (사규 제16조) and the one-time admission fee (제18조) come from: legacy rows for payments made before
the service, and one row per tuition approval in the service. claim_verifications keeps every check of a
claim against the registry, append-only, with a hash of the registry rows it looked at.

Revision ID: 0016
Revises: 0015
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "employees",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("employee_no", sa.String(32), nullable=False, unique=True),
        # The demo user (X-Demo-User) until there is a login; then the authenticated subject.
        sa.Column("login_id", sa.String(64), unique=True),
        sa.Column("name", sa.Text, nullable=False),
        # 사내부부 지급 순서(사규 제6조)와 차량 소유자 대조에 쓴다.
        sa.Column("birth_date", sa.Date),
        # executive / regular / contract (임원·정사원·계약직)
        sa.Column("grade", sa.String(16), nullable=False),
        # active / leave / retired
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("spouse_employee_id", sa.BigInteger, sa.ForeignKey("employees.id")),
        sa.Column("hired_on", sa.Date),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("synced_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_table(
        "family_members",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("employee_id", sa.BigInteger, sa.ForeignKey("employees.id"), nullable=False, index=True),
        # spouse / child / parent
        sa.Column("relation", sa.String(16), nullable=False),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("birth_date", sa.Date),
        # Registered as a dependent from / until (null: open). A child past valid_to is no longer eligible.
        sa.Column("valid_from", sa.Date),
        sa.Column("valid_to", sa.Date),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_table(
        "benefit_history",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("employee_id", sa.BigInteger, sa.ForeignKey("employees.id"), nullable=False),
        sa.Column("family_member_id", sa.BigInteger, sa.ForeignKey("family_members.id")),
        sa.Column("program_code", sa.String(32), nullable=False),
        # tuition / admission_fee
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("academic_year", sa.Integer),
        sa.Column("semester", sa.String(8)),
        sa.Column("amount", sa.BigInteger),
        sa.Column("paid_on", sa.Date),
        # The service claim it was approved from; null for legacy rows.
        sa.Column("claim_id", sa.BigInteger, sa.ForeignKey("claims.id"), unique=True),
        # legacy (paid before the service) / service
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_benefit_history_employee", "benefit_history", ["employee_id", "id"])
    op.add_column("claims", sa.Column("employee_id", sa.BigInteger, sa.ForeignKey("employees.id")))
    op.add_column("claims", sa.Column("beneficiary_id", sa.BigInteger, sa.ForeignKey("family_members.id")))
    op.create_table(
        "claim_verifications",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("claim_id", sa.BigInteger, sa.ForeignKey("claims.id"), nullable=False),
        # application (POST /claims) / document (after reading, later)
        sa.Column("stage", sa.String(16), nullable=False),
        # passed / needs_review
        sa.Column("status", sa.String(16), nullable=False),
        # [{check, status, reason}]: no names or birth dates.
        sa.Column("checks", postgresql.JSONB, nullable=False),
        # Hash of the registry rows looked at, so a later HR change does not hide what this check saw.
        sa.Column("registry_sha256", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_claim_verifications_claim", "claim_verifications", ["claim_id", "id"])


def downgrade():
    op.drop_index("ix_claim_verifications_claim", table_name="claim_verifications")
    op.drop_table("claim_verifications")
    op.drop_column("claims", "beneficiary_id")
    op.drop_column("claims", "employee_id")
    op.drop_index("ix_benefit_history_employee", table_name="benefit_history")
    op.drop_table("benefit_history")
    op.drop_table("family_members")
    op.drop_table("employees")
