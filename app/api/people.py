"""인사 정보 조회 (#140). Read-only: the registry is a copy of the HR master (demo seed until myHR), and
no API writes it. The applicant sees their own record with birth years only; HR sees the full record.
Values are never logged."""
from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import hr_registry
from app.api.demo_actor import DemoActor, allow
from app.db import get_session
from app.models import BenefitHistory, Employee, FamilyMember

router = APIRouter(tags=["people"])


def _not_found() -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, {"code": "EMPLOYEE_NOT_FOUND",
                                                     "message": "인사 정보에 등록된 직원이 아닙니다."})


class MyFamilyMember(BaseModel):
    id: int
    relation: str
    name: str
    # The year only: the applicant screen picks a person, it does not need the full date.
    birth_year: int | None


class Me(BaseModel):
    employee_no: str
    name: str
    grade: str
    status: str
    family: list[MyFamilyMember]


@router.get("/me", response_model=Me)
def get_me(session: Session = Depends(get_session), actor: DemoActor | None = Depends(allow("employee"))) -> Me:
    """The applicant's own registry record and family (신청 화면 대상 선택용)."""
    employee = hr_registry.employee_by_login(session, actor.user if actor is not None else None)
    if employee is None:
        raise _not_found()
    family = session.scalars(select(FamilyMember).where(FamilyMember.employee_id == employee.id)
                             .order_by(FamilyMember.id)).all()
    return Me(employee_no=employee.employee_no, name=employee.name, grade=employee.grade, status=employee.status,
              family=[MyFamilyMember(id=f.id, relation=f.relation, name=f.name,
                                     birth_year=f.birth_date.year if f.birth_date else None) for f in family])


class FamilyRecord(BaseModel):
    id: int
    relation: str
    name: str
    birth_date: date | None
    valid_from: date | None
    valid_to: date | None


class EmployeeRecord(BaseModel):
    employee_no: str
    login_id: str | None
    name: str
    birth_date: date | None
    grade: str
    status: str
    hired_on: date | None
    spouse_employee_no: str | None
    source: str
    synced_at: datetime
    family: list[FamilyRecord]


def _employee(session: Session, employee_no: str) -> Employee:
    employee = session.scalars(select(Employee).where(Employee.employee_no == employee_no)).first()
    if employee is None:
        raise _not_found()
    return employee


@router.get("/employees/{employee_no}", response_model=EmployeeRecord)
def get_employee(employee_no: str, session: Session = Depends(get_session),
                 actor: DemoActor | None = Depends(allow("hr"))) -> EmployeeRecord:
    employee = _employee(session, employee_no)
    spouse = session.get(Employee, employee.spouse_employee_id) if employee.spouse_employee_id else None
    family = session.scalars(select(FamilyMember).where(FamilyMember.employee_id == employee.id)
                             .order_by(FamilyMember.id)).all()
    return EmployeeRecord(
        employee_no=employee.employee_no, login_id=employee.login_id, name=employee.name,
        birth_date=employee.birth_date, grade=employee.grade, status=employee.status, hired_on=employee.hired_on,
        spouse_employee_no=spouse.employee_no if spouse else None, source=employee.source,
        synced_at=employee.synced_at,
        family=[FamilyRecord.model_validate(f, from_attributes=True) for f in family])


class BenefitRecord(BaseModel):
    id: int
    family_member_id: int | None
    program_code: str
    kind: str
    academic_year: int | None
    semester: str | None
    amount: int | None
    paid_on: date | None
    claim_id: int | None
    source: str
    created_at: datetime


class BenefitHistoryView(BaseModel):
    employee_no: str
    # Regular tuition terms paid per family member id (사규 제16조), legacy and service rows together.
    # Summer and winter sessions are not counted.
    tuition_terms: dict[int, int]
    # Regular tuition terms approved without a named child (the student did not match a registered child
    # and HR did not name one at the decision). Shown so the count above is not silently short.
    unassigned_tuition_terms: int
    items: list[BenefitRecord]


@router.get("/employees/{employee_no}/benefit-history", response_model=BenefitHistoryView)
def get_benefit_history(employee_no: str, session: Session = Depends(get_session),
                        actor: DemoActor | None = Depends(allow("hr"))) -> BenefitHistoryView:
    employee = _employee(session, employee_no)
    rows = session.scalars(select(BenefitHistory).where(BenefitHistory.employee_id == employee.id)
                           .order_by(BenefitHistory.id)).all()
    terms: dict[int, int] = {}
    unassigned = 0
    for r in rows:
        if r.kind != "tuition" or r.semester not in hr_registry.REGULAR_SEMESTERS:
            continue
        if r.family_member_id is None:
            unassigned += 1
        else:
            terms[r.family_member_id] = terms.get(r.family_member_id, 0) + 1
    return BenefitHistoryView(employee_no=employee.employee_no, tuition_terms=terms, unassigned_tuition_terms=unassigned,
                              items=[BenefitRecord.model_validate(r, from_attributes=True) for r in rows])
