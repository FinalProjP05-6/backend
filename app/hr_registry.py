"""The claim against the HR registry (#140), stage ① at POST /claims.

Looks up the applicant (by the demo login, X-Demo-User) and, for tuition, the student among the
employee's registered children. Nothing is refused here: a mismatch is recorded as needs_review and HR
decides (최종 판단은 HR). The record keeps check codes and statuses only, never a name or birth date, plus
the hash of the registry rows it looked at, so a later HR change does not hide what this check saw.
Stage ② (the names on the document against the registered person) comes after the reading, later.
"""
import re
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import schedule
from app.models import BenefitHistory, Claim, ClaimVerification, Employee, FamilyMember
from app.worker.bundle import canonical_sha256
from app.worker.scenarios import DEFAULT_PROGRAM

# 지급일 재직 중인 임원·정사원 (tuition policy support values 재직 임원 / 재직 정사원).
TUITION_GRADES = frozenset({"executive", "regular"})
PASSED, NEEDS_REVIEW = "passed", "needs_review"


def same_name(a: str, b: str) -> bool:
    """Spacing aside, the same characters. Any other difference (한자 병기, 다른 표기) is for HR (사규 제5조④)."""
    return re.sub(r"\s+", "", a) == re.sub(r"\s+", "", b)


def employee_by_login(session: Session, login_id: str | None) -> Employee | None:
    if login_id is None:
        return None
    return session.scalars(select(Employee).where(Employee.login_id == login_id)).first()


def _check(code: str, status: str, reason: str) -> dict[str, str]:
    return {"check": code, "status": status, "reason": reason}


def _valid_on(member: FamilyMember, today: date) -> bool:
    return (member.valid_from is None or member.valid_from <= today) and (member.valid_to is None or today <= member.valid_to)


def _iso(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


def _snapshot(employee: Employee | None, family: list[FamilyMember]) -> dict[str, Any]:
    if employee is None:
        return {"employee": None}
    return {"employee": {"id": employee.id, "employee_no": employee.employee_no, "name": employee.name,
                         "birth_date": _iso(employee.birth_date), "grade": employee.grade, "status": employee.status},
            "family": [{"id": f.id, "relation": f.relation, "name": f.name, "birth_date": _iso(f.birth_date),
                        "valid_from": _iso(f.valid_from), "valid_to": _iso(f.valid_to)} for f in family]}


def verify_application(session: Session, claim: Claim, *, today: date) -> ClaimVerification | None:
    """Stage ①. Sets claim.employee_id / beneficiary_id when found. None without an applicant login."""
    if claim.applicant_id is None:
        return None
    employee = employee_by_login(session, claim.applicant_id)
    family: list[FamilyMember] = []
    checks = []
    if employee is None:
        checks.append(_check("employee_registered", NEEDS_REVIEW, "인사 정보에 등록되지 않은 신청자입니다."))
    else:
        claim.employee_id = employee.id
        family = list(session.scalars(select(FamilyMember).where(FamilyMember.employee_id == employee.id)
                                      .order_by(FamilyMember.id)))
        checks.append(_check("employee_registered", PASSED, "인사 정보에 등록된 직원입니다."))
        tuition = claim.program_code == "TUITION"
        eligible = employee.status == "active" and (not tuition or employee.grade in TUITION_GRADES)
        checks.append(_check("employee_eligible", PASSED if eligible else NEEDS_REVIEW,
                             "재직 중인 임원·정사원입니다." if eligible and tuition else
                             "재직 중인 직원입니다." if eligible else
                             "재직 중인 임원·정사원이 아니어서 확인이 필요합니다." if tuition else
                             "재직 중인 직원이 아니어서 확인이 필요합니다."))
        if tuition and claim.application:
            checks.append(_beneficiary(claim, employee, family, today))
    # 신청 마감일 (#171): a late claim is taken and recorded for HR, never refused.
    deadline = schedule.due_date(session, "apply_deadline", claim.program_code or DEFAULT_PROGRAM)
    if deadline is not None:
        checks.append(_check("applied_by_deadline", PASSED, "신청 마감일 안에 신청했습니다.") if today <= deadline else
                      _check("applied_by_deadline", NEEDS_REVIEW, f"신청 마감일({deadline.isoformat()})이 지난 뒤 신청했습니다."))
    status = PASSED if all(c["status"] == PASSED for c in checks) else NEEDS_REVIEW
    seen = _snapshot(employee, family) | {"today": today.isoformat()}
    if deadline is not None:
        seen["apply_deadline"] = deadline.isoformat()
    return ClaimVerification(claim_id=claim.id, stage="application", status=status, checks=checks,
                             registry_sha256=canonical_sha256(seen))


def _beneficiary(claim: Claim, employee: Employee, family: list[FamilyMember], today: date) -> dict[str, str]:
    student = claim.application.get("student_name") or ""
    if claim.application.get("beneficiary") == "self":
        if same_name(student, employee.name):
            return _check("beneficiary_registered", PASSED, "신청 대상이 직원 본인입니다.")
        return _check("beneficiary_registered", NEEDS_REVIEW, "본인 신청인데 학생 이름이 직원 이름과 다릅니다.")
    matches = [f for f in family if f.relation == "child" and same_name(student, f.name)]
    if not matches:
        return _check("beneficiary_registered", NEEDS_REVIEW, "등록된 자녀 중 같은 이름이 없습니다.")
    if len(matches) > 1:
        return _check("beneficiary_registered", NEEDS_REVIEW, "같은 이름의 등록 자녀가 여럿입니다.")
    if not _valid_on(matches[0], today):
        return _check("beneficiary_registered", NEEDS_REVIEW, "등록된 자녀이지만 가족 등록 기간이 아닙니다.")
    claim.beneficiary_id = matches[0].id
    return _check("beneficiary_registered", PASSED, "인사 정보에 등록된 자녀입니다.")


class RegistryError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def assign_beneficiary(session: Session, claim: Claim, family_member_id: int) -> None:
    """HR names the registered child a tuition claim is for (at the decision). Only a child of the
    claim's registered employee."""
    member = session.get(FamilyMember, family_member_id)
    if claim.program_code != "TUITION" or claim.employee_id is None:
        raise RegistryError("BENEFICIARY_NOT_APPLICABLE", "인사 정보에 연결된 학자금 신청에만 대상 자녀를 지정할 수 있습니다.")
    if member is None or member.employee_id != claim.employee_id or member.relation != "child":
        raise RegistryError("BENEFICIARY_INVALID", "신청자의 등록 자녀가 아닙니다.")
    claim.beneficiary_id = member.id


# Regular terms only: summer and winter sessions are not counted (사규 제16조).
REGULAR_SEMESTERS = frozenset({"1", "2"})


def tuition_terms(session: Session, employee_id: int) -> tuple[dict[int, int], int]:
    """Regular tuition terms paid per family member id (사규 제16조), legacy and service rows together,
    and the count of those paid without a named child. Summer and winter sessions are not counted."""
    terms: dict[int, int] = {}
    unassigned = 0
    for r in session.scalars(select(BenefitHistory).where(BenefitHistory.employee_id == employee_id)):
        if r.kind != "tuition" or r.semester not in REGULAR_SEMESTERS:
            continue
        if r.family_member_id is None:
            unassigned += 1
        else:
            terms[r.family_member_id] = terms.get(r.family_member_id, 0) + 1
    return terms, unassigned


def record_tuition_payment(session: Session, claim: Claim, approved_amount: int | None) -> None:
    """One benefit_history row for an approved tuition claim of a registered employee (사규 제16조 학기 수의
    출처), in the decision's transaction. Nothing for other programs or an unregistered applicant."""
    if claim.program_code != "TUITION" or claim.employee_id is None:
        return
    application = claim.application or {}
    academic_year, semester = application.get("academic_year"), application.get("semester")
    if claim.beneficiary_id is not None and academic_year is not None and semester is not None:
        # Distinct claims for the same child share this lock. After waiting, the history query sees
        # any approval committed by the previous holder. NO KEY UPDATE permits FK key-share locks.
        session.execute(select(FamilyMember.id).where(FamilyMember.id == claim.beneficiary_id)
                        .with_for_update(key_share=True))
        existing = select(BenefitHistory.id).where(
            BenefitHistory.employee_id == claim.employee_id,
            BenefitHistory.family_member_id == claim.beneficiary_id,
            BenefitHistory.program_code == "TUITION", BenefitHistory.kind == "tuition",
            BenefitHistory.academic_year == academic_year, BenefitHistory.semester == semester,
        ).limit(1)
        if session.scalar(existing) is not None:
            raise RegistryError("DUPLICATE_TUITION_APPROVAL", "같은 자녀의 해당 학기에 이미 승인 또는 지급된 학자금이 있습니다.")
    session.add(BenefitHistory(
        employee_id=claim.employee_id, family_member_id=claim.beneficiary_id, program_code="TUITION",
        kind="tuition", academic_year=academic_year, semester=semester,
        amount=approved_amount, claim_id=claim.id, source="service"))
