"""HR 달력 일정 (#189): to-dos and hand-offs on the dashboard calendar, HR only.
- GET    /calendar/events?from=&to=&program_code=   entries in a date range, oldest first
- POST   /calendar/events                           add one
- PATCH  /calendar/events/{id}                      change fields (e.g. status: done)
- DELETE /calendar/events/{id}                      remove (kept with deleted_at)
Without program_code the list has every program's entries: a program's dashboard still shows the whole
calendar. With it, that program's entries and the common ones (program_code null). The 신청 마감일·급여
마감일·지급일 are in GET /schedule (#171); the screen draws both."""
import json
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.api.demo_actor import DemoActor, allow
from app.application import ProgramCode
from app.db import get_session
from app.models import CalendarEvent

router = APIRouter(prefix="/calendar", tags=["calendar"])

EventKind = Literal["todo", "send"]
EventStatus = Literal["todo", "plan", "done"]
MAX_RANGE_DAYS = 400
MAX_DETAILS_BYTES = 8 * 1024


def _small(details: dict[str, Any]) -> dict[str, Any]:
    if len(json.dumps(details, ensure_ascii=False).encode("utf-8")) > MAX_DETAILS_BYTES:
        raise ValueError(f"details must be at most {MAX_DETAILS_BYTES} bytes as JSON")
    return details


class EventCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_date: date
    kind: EventKind
    status: EventStatus = "todo"
    title: str = Field(min_length=1, max_length=200)
    program_code: ProgramCode | None = None  # null: every program
    memo: str | None = Field(None, max_length=2000)
    # The screen's own fields (짧은 이름, 대상 기간 문구, 전달 대상, 직원 요청 정보 …). Stored as given.
    details: dict[str, Any] = Field(default_factory=dict)

    _details = field_validator("details")(_small)


class EventUpdate(BaseModel):
    """Only the fields sent change. program_code and memo can be set to null."""
    model_config = ConfigDict(extra="forbid")

    event_date: date | None = None
    kind: EventKind | None = None
    status: EventStatus | None = None
    title: str | None = Field(None, min_length=1, max_length=200)
    program_code: ProgramCode | None = None
    memo: str | None = Field(None, max_length=2000)
    details: dict[str, Any] | None = None

    @field_validator("details")
    @classmethod
    def _details(cls, v: dict[str, Any] | None) -> dict[str, Any] | None:
        return None if v is None else _small(v)


class EventView(BaseModel):
    id: int
    event_date: date
    kind: EventKind
    status: EventStatus
    title: str
    program_code: ProgramCode | None
    memo: str | None
    details: dict[str, Any]
    created_by: str | None
    updated_by: str | None
    created_at: datetime
    updated_at: datetime


class EventList(BaseModel):
    items: list[EventView]


def _view(e: CalendarEvent) -> EventView:
    return EventView.model_validate(e, from_attributes=True)


def _live(session: Session, event_id: int) -> CalendarEvent:
    event = session.get(CalendarEvent, event_id, with_for_update=True)
    if event is None or event.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, {"code": "CALENDAR_EVENT_NOT_FOUND",
                                                        "message": "달력 일정을 찾을 수 없습니다."})
    return event


@router.get("/events", response_model=EventList)
def list_events(date_from: date = Query(alias="from"), date_to: date = Query(alias="to"),
                program_code: ProgramCode | None = None, session: Session = Depends(get_session),
                _: DemoActor | None = Depends(allow("hr"))) -> EventList:
    if date_to < date_from or date_to - date_from > timedelta(days=MAX_RANGE_DAYS):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                            {"code": "CALENDAR_RANGE_INVALID",
                             "message": f"기간은 from ≤ to, 최대 {MAX_RANGE_DAYS}일입니다."})
    query = (select(CalendarEvent)
             .where(CalendarEvent.deleted_at.is_(None), CalendarEvent.event_date >= date_from,
                    CalendarEvent.event_date <= date_to)
             .order_by(CalendarEvent.event_date, CalendarEvent.id))
    if program_code is not None:
        query = query.where(or_(CalendarEvent.program_code == program_code, CalendarEvent.program_code.is_(None)))
    return EventList(items=[_view(e) for e in session.scalars(query)])


@router.post("/events", status_code=status.HTTP_201_CREATED, response_model=EventView)
def create_event(body: EventCreate, session: Session = Depends(get_session),
                 actor: DemoActor | None = Depends(allow("hr"))) -> EventView:
    who = actor.user if actor is not None else None
    event = CalendarEvent(**body.model_dump(), created_by=who, updated_by=who)
    session.add(event)
    session.commit()
    return _view(event)


@router.patch("/events/{event_id}", response_model=EventView)
def update_event(event_id: int, body: EventUpdate, session: Session = Depends(get_session),
                 actor: DemoActor | None = Depends(allow("hr"))) -> EventView:
    event = _live(session, event_id)
    changes = body.model_dump(exclude_unset=True)
    for field in ("event_date", "kind", "status", "title", "details"):
        if field in changes and changes[field] is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                                {"code": "CALENDAR_FIELD_REQUIRED", "message": f"{field}은(는) 비울 수 없습니다."})
    for field, value in changes.items():
        setattr(event, field, value)
    event.updated_by = actor.user if actor is not None else None
    event.updated_at = datetime.now(timezone.utc)
    session.commit()
    return _view(event)


@router.delete("/events/{event_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_event(event_id: int, session: Session = Depends(get_session),
                 actor: DemoActor | None = Depends(allow("hr"))) -> Response:
    event = _live(session, event_id)
    event.deleted_at = datetime.now(timezone.utc)
    event.updated_by = actor.user if actor is not None else None
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
