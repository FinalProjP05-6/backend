"""Synthetic HR registry for the demo (#140): the people the FE demo login offers (1001, 1002, 9001).

All names and dates are made up. They match the FE demo users (frontend src/common/session.js) and the
synthetic vehicle HR profiles (app/worker/review_fixtures/hr_profiles_demo.json), so the same person is
the same everywhere. source=demo_seed marks every row; a myHR link replaces them with a migration that
removes these rows.

The data is fixed in this file on purpose: an applied migration must not change meaning later. The
tests load seed() from here (tests/conftest.py) after each table reset, so they use the same rows.
seed() adds only what is missing (by employee number, family member, and legacy payment).

Revision ID: 0017
Revises: 0016
"""
from datetime import date

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

SOURCE = "demo_seed"
EMPLOYEES = [
    {"employee_no": "1001", "login_id": "1001", "name": "김사원", "birth_date": date(1990, 1, 1),
     "grade": "regular", "status": "active", "hired_on": date(2018, 3, 2),
     "family": [("spouse", "이배우", date(1991, 2, 2)),
                ("child", "김하늘", date(2006, 5, 10)),
                ("child", "김바다", date(2007, 9, 1))],
     # 김하늘: two terms paid before the service, and the admission fee (사규 제16조·제18조).
     "history": [("김하늘", "tuition", 2025, "1", 3_000_000, date(2025, 3, 25)),
                 ("김하늘", "tuition", 2025, "2", 3_000_000, date(2025, 8, 25)),
                 ("김하늘", "admission_fee", 2025, "1", 500_000, date(2025, 3, 25))]},
    {"employee_no": "1002", "login_id": "1002", "name": "박직원", "birth_date": date(1988, 3, 3),
     "grade": "regular", "status": "active", "hired_on": date(2015, 1, 5),
     "family": [("child", "박지우", date(2006, 11, 20))],
     "history": [("박지우", "tuition", 2025, "2", 2_800_000, date(2025, 8, 25))]},
    {"employee_no": "9001", "login_id": "9001", "name": "이인사", "birth_date": date(1985, 7, 7),
     "grade": "regular", "status": "active", "hired_on": date(2012, 7, 2), "family": [], "history": []},
]


def seed(conn: Connection) -> None:
    for e in EMPLOYEES:
        employee_id = conn.execute(sa.text("SELECT id FROM employees WHERE employee_no = :no"),
                                   {"no": e["employee_no"]}).scalar()
        if employee_id is None:
            employee_id = conn.execute(sa.text(
                "INSERT INTO employees (employee_no, login_id, name, birth_date, grade, status, hired_on, source) "
                "VALUES (:employee_no, :login_id, :name, :birth_date, :grade, :status, :hired_on, :source) "
                "RETURNING id"),
                {k: e[k] for k in ("employee_no", "login_id", "name", "birth_date", "grade", "status", "hired_on")}
                | {"source": SOURCE}).scalar_one()
        members = {}
        for relation, name, birth in e["family"]:
            member_id = conn.execute(sa.text(
                "SELECT id FROM family_members WHERE employee_id = :e AND relation = :r AND name = :n"),
                {"e": employee_id, "r": relation, "n": name}).scalar()
            if member_id is None:
                member_id = conn.execute(sa.text(
                    "INSERT INTO family_members (employee_id, relation, name, birth_date, source) "
                    "VALUES (:e, :r, :n, :b, :s) RETURNING id"),
                    {"e": employee_id, "r": relation, "n": name, "b": birth, "s": SOURCE}).scalar_one()
            members[name] = member_id
        for name, kind, year, semester, amount, paid_on in e["history"]:
            row = {"e": employee_id, "f": members[name], "k": kind, "y": year, "s": semester, "a": amount, "p": paid_on}
            if conn.execute(sa.text(
                    "SELECT 1 FROM benefit_history WHERE source = 'legacy' AND employee_id = :e AND family_member_id = :f "
                    "AND kind = :k AND academic_year = :y AND semester = :s"), row).first():
                continue
            conn.execute(sa.text(
                "INSERT INTO benefit_history (employee_id, family_member_id, program_code, kind, academic_year, "
                "semester, amount, paid_on, source) VALUES (:e, :f, 'TUITION', :k, :y, :s, :a, :p, 'legacy')"), row)


def upgrade():
    seed(op.get_bind())


def downgrade():
    """Remove the seed: its legacy payments, and the people nothing else refers to. People a service claim
    or payment refers to stay (their rows are history, not seed)."""
    conn = op.get_bind()
    seeded = "(SELECT id FROM employees WHERE source = :s)"
    conn.execute(sa.text(f"DELETE FROM benefit_history WHERE source = 'legacy' AND employee_id IN {seeded}"),
                 {"s": SOURCE})
    conn.execute(sa.text(
        "DELETE FROM family_members f WHERE f.source = :s "
        "AND NOT EXISTS (SELECT 1 FROM benefit_history b WHERE b.family_member_id = f.id) "
        "AND NOT EXISTS (SELECT 1 FROM claims c WHERE c.beneficiary_id = f.id)"), {"s": SOURCE})
    conn.execute(sa.text(
        "DELETE FROM employees e WHERE e.source = :s "
        "AND NOT EXISTS (SELECT 1 FROM family_members f WHERE f.employee_id = e.id) "
        "AND NOT EXISTS (SELECT 1 FROM benefit_history b WHERE b.employee_id = e.id) "
        "AND NOT EXISTS (SELECT 1 FROM claims c WHERE c.employee_id = e.id)"), {"s": SOURCE})
