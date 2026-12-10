"""Schedule dates HR sets (#171). Kinds:
- apply_deadline   직원 신청 마감일. Per program (program_code required). A claim made after it is still
                   taken; stage ① verification records it for HR (hr_registry.verify_application).
- payroll_cutoff   HR 급여 마감일 (#16: separate from the apply deadline). Program optional.
- payment_date     지급일. Program optional.
Every kind is a date the screens show; only apply_deadline is checked by the service. Which date is
사규 and which is a team setting is HR's call: the service stores what HR enters."""
from datetime import date
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ScheduleDate

ScheduleKind = Literal["apply_deadline", "payroll_cutoff", "payment_date"]
PER_PROGRAM: frozenset[str] = frozenset({"apply_deadline"})


def current(session: Session) -> list[ScheduleDate]:
    """The newest row of every (kind, program_code), cleared dates left out. Few rows: read them all."""
    latest: dict[tuple[str, str | None], ScheduleDate] = {}
    for row in session.scalars(select(ScheduleDate).order_by(ScheduleDate.id)):
        latest[(row.kind, row.program_code)] = row
    return sorted((r for r in latest.values() if r.due_date is not None),
                  key=lambda r: (r.kind, r.program_code or ""))


def due_date(session: Session, kind: str, program_code: str | None) -> date | None:
    row = session.scalar(select(ScheduleDate).where(ScheduleDate.kind == kind,
                                                    ScheduleDate.program_code.is_(None) if program_code is None
                                                    else ScheduleDate.program_code == program_code)
                         .order_by(ScheduleDate.id.desc()).limit(1))
    return row.due_date if row is not None else None
