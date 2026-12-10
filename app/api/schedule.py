"""일정 (#171): dates HR sets for the screens (신청 마감일 per program, 급여 마감일, 지급일).
- GET /schedule          current dates (employee, hr, policy_admin)
- PUT /schedule/{kind}   set or clear one date (hr). Appends a row: the change history stays.
- GET /schedule/history  every change, newest first (hr)
A claim made after its program's apply_deadline is still taken; stage ① verification records it."""
from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import schedule
from app.api.demo_actor import DemoActor, allow
from app.application import ProgramCode
from app.db import get_session
from app.models import ScheduleDate
from app.schedule import ScheduleKind

router = APIRouter(prefix="/schedule", tags=["schedule"])


class ScheduleItem(BaseModel):
    kind: ScheduleKind
    program_code: ProgramCode | None
    due_date: date
    updated_at: datetime


class ScheduleView(BaseModel):
    items: list[ScheduleItem]


class ScheduleSet(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Required for apply_deadline; null for a date that applies to every program.
    program_code: ProgramCode | None = None
    # null clears the date (GET /schedule leaves it out).
    due_date: date | None


class ScheduleChange(BaseModel):
    id: int
    kind: ScheduleKind
    program_code: ProgramCode | None
    due_date: date | None
    set_by: str | None
    created_at: datetime


class ScheduleHistory(BaseModel):
    items: list[ScheduleChange]


def _item(row: ScheduleDate) -> ScheduleItem:
    return ScheduleItem(kind=row.kind, program_code=row.program_code, due_date=row.due_date, updated_at=row.created_at)


@router.get("", response_model=ScheduleView)
def get_schedule(session: Session = Depends(get_session),
                 _: DemoActor | None = Depends(allow("employee", "hr", "policy_admin"))) -> ScheduleView:
    return ScheduleView(items=[_item(r) for r in schedule.current(session)])


@router.put("/{kind}", response_model=ScheduleChange)
def set_schedule(kind: ScheduleKind, body: ScheduleSet, session: Session = Depends(get_session),
                 actor: DemoActor | None = Depends(allow("hr"))) -> ScheduleChange:
    if kind in schedule.PER_PROGRAM and body.program_code is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                            {"code": "PROGRAM_CODE_REQUIRED", "message": "신청 마감일은 지원 종류별로 정합니다."})
    row = ScheduleDate(kind=kind, program_code=body.program_code, due_date=body.due_date,
                       set_by=actor.user if actor is not None else None)
    session.add(row)
    session.commit()
    return ScheduleChange.model_validate(row, from_attributes=True)


@router.get("/history", response_model=ScheduleHistory)
def get_schedule_history(kind: ScheduleKind | None = None, program_code: ProgramCode | None = None,
                         limit: int = Query(100, ge=1, le=500), session: Session = Depends(get_session),
                         _: DemoActor | None = Depends(allow("hr"))) -> ScheduleHistory:
    query = select(ScheduleDate).order_by(ScheduleDate.id.desc()).limit(limit)
    if kind is not None:
        query = query.where(ScheduleDate.kind == kind)
    if program_code is not None:
        query = query.where(ScheduleDate.program_code == program_code)
    return ScheduleHistory(items=[ScheduleChange.model_validate(r, from_attributes=True)
                                  for r in session.scalars(query)])
