"""시스템 관리자 API (#199, FE frontend#75 시스템 상태·감사 로그 화면).
- GET  /admin/jobs              처리 중·재시도 대기·실패 작업과 평균 처리 시간
- POST /admin/jobs/{id}/retry   실패(failed·dead) 작업을 다시 대기열에 넣는다. admin_actions에 기록
- GET  /admin/audit-logs?q=     HR 결정·판독값 수정·규정 게시·일정 변경·관리자 재처리 기록, 최신순

admin 시연 역할만 쓴다. 응답에는 HR 사유 글·판독 값·금액을 넣지 않는다(id·코드·칸 이름만). 신청자 이름은
시연용 인사 정보(employees)의 이름이다. 큐 상태 변경은 JobQueue.requeue로만 한다(업무 코드에 큐 SQL 없음).
"""
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.demo_actor import DemoActor, allow
from app.db import get_session
from app.deps import get_job_queue
from app.jobs.base import JobQueue
from app.models import (AdminAction, Claim, ClaimDecision, Document, Employee, Job, PolicyVersion,
                        ReadingCorrection, ScheduleDate)

router = APIRouter(prefix="/admin", tags=["admin"])
ADMIN = allow("admin")

JobState = Literal["queued", "running", "retry", "failed"]
OPEN = ("queued", "running")
FAILED = ("failed", "dead")
FAILED_LIMIT = 100
AVG_WINDOW = timedelta(days=7)
AUDIT_LIMIT_MAX = 500


class AdminJob(BaseModel):
    id: int
    kind: str
    # queued: 처음 대기, retry: 실패 뒤 재시도 대기, running: 처리 중, failed: 더 시도하지 않음(failed·dead)
    state: JobState
    status: str
    claim_id: int
    document_id: int
    program_code: str | None
    applicant_id: str | None
    applicant_name: str | None
    error_code: str | None
    attempts: int
    max_attempts: int
    updated_at: datetime


class AdminJobs(BaseModel):
    counts: dict[JobState, int]
    # 최근 7일 성공 작업의 등록→완료 평균(초). 없으면 null.
    avg_seconds: float | None
    jobs: list[AdminJob]


class AuditItem(BaseModel):
    at: datetime
    actor: str | None
    action: str
    target: str
    detail: str
    source: Literal["decision", "correction", "policy", "schedule", "admin"]


class AuditLog(BaseModel):
    items: list[AuditItem]


def _state(job: Job) -> JobState:
    if job.status in FAILED:
        return "failed"
    if job.status == "queued" and job.attempt_count > 0:
        return "retry"
    return job.status  # type: ignore[return-value]


def _job_rows(session: Session, where) -> list[tuple[Job, Claim, str | None]]:
    q = (select(Job, Claim, Employee.name)
         .join(Document, Document.id == Job.document_id)
         .join(Claim, Claim.id == Document.claim_id)
         .outerjoin(Employee, Employee.employee_no == Claim.applicant_id)
         .where(where))
    return [tuple(row) for row in session.execute(q)]


def _view(job: Job, claim: Claim, name: str | None) -> AdminJob:
    return AdminJob(
        id=job.id, kind=job.kind, state=_state(job), status=job.status, claim_id=claim.id, document_id=job.document_id,
        program_code=claim.program_code, applicant_id=claim.applicant_id, applicant_name=name,
        error_code=job.last_error_code, attempts=job.attempt_count, max_attempts=job.max_attempts,
        updated_at=job.updated_at)


@router.get("/jobs", response_model=AdminJobs)
def list_jobs(session: Session = Depends(get_session), _: DemoActor | None = Depends(ADMIN)) -> AdminJobs:
    open_rows = _job_rows(session, Job.status.in_(OPEN))
    failed_rows = sorted(_job_rows(session, Job.status.in_(FAILED)), key=lambda r: r[0].updated_at, reverse=True)
    jobs = [_view(*r) for r in sorted(open_rows, key=lambda r: r[0].id)] + [_view(*r) for r in failed_rows[:FAILED_LIMIT]]
    counts: dict[JobState, int] = {"queued": 0, "running": 0, "retry": 0, "failed": len(failed_rows)}
    for job, _claim, _name in open_rows:
        counts[_state(job)] += 1
    since = datetime.now(timezone.utc) - AVG_WINDOW
    avg = session.scalar(select(func.avg(func.extract("epoch", Job.updated_at - Job.created_at)))
                         .where(Job.status == "succeeded", Job.updated_at >= since))
    return AdminJobs(counts=counts, avg_seconds=round(float(avg), 1) if avg is not None else None, jobs=jobs)


@router.post("/jobs/{job_id}/retry", response_model=AdminJob)
def retry_job(job_id: int, session: Session = Depends(get_session), queue: JobQueue = Depends(get_job_queue),
              actor: DemoActor | None = Depends(ADMIN)) -> AdminJob:
    rows = _job_rows(session, Job.id == job_id)
    if not rows:
        raise HTTPException(status.HTTP_404_NOT_FOUND, {"code": "JOB_NOT_FOUND", "message": "작업이 없습니다."})
    job, claim, _name = rows[0]
    before = {"kind": job.kind, "claim_id": claim.id, "error_code": job.last_error_code, "attempts": job.attempt_count}
    if not queue.requeue(session, job_id):
        raise HTTPException(status.HTTP_409_CONFLICT, {
            "code": "JOB_NOT_FAILED", "message": "실패한 작업만 다시 처리할 수 있습니다."})
    session.add(AdminAction(action="job_retry", target_kind="job", target_id=str(job_id), detail=before,
                            actor=actor.user if actor else None))
    session.commit()
    session.expire_all()
    return _view(*_job_rows(session, Job.id == job_id)[0])


_DECISION = {"approved": "승인", "rejected": "반려", "supplement_requested": "보완 요청", "policy_inquiry": "규정 문의"}
_SCHEDULE = {"apply_deadline": "신청 마감일", "payroll_cutoff": "급여 마감일", "payment_date": "지급일"}
_JOB = {"extract": "판독", "review": "규정 검사"}


def _audit(session: Session, per_source: int) -> list[AuditItem]:
    def newest(model, column):
        return session.scalars(select(model).order_by(column.desc()).limit(per_source)).all()

    items: list[AuditItem] = []
    for d in newest(ClaimDecision, ClaimDecision.id):
        items.append(AuditItem(at=d.created_at, actor=d.decided_by, action=f"HR 결정: {_DECISION.get(d.decision, d.decision)}",
                               target=f"신청 {d.claim_id}", detail="", source="decision"))
    for c in newest(ReadingCorrection, ReadingCorrection.id):
        names = sorted({ch.get("field") for ch in (c.changes or []) if isinstance(ch, dict) and ch.get("field")})
        items.append(AuditItem(at=c.created_at, actor=c.created_by, action="판독값 수정",
                               target=f"신청 {c.claim_id} · 서류 {c.document_id}",
                               detail=f"칸: {', '.join(names)}" if names else "", source="correction"))
    for p in newest(PolicyVersion, PolicyVersion.id):
        items.append(AuditItem(at=p.created_at, actor=p.created_by, action="규정 게시",
                               target=f"{p.program_code} {p.policy_version}", detail="", source="policy"))
    for s in newest(ScheduleDate, ScheduleDate.id):
        what = _SCHEDULE.get(s.kind, s.kind)
        items.append(AuditItem(at=s.created_at, actor=s.set_by, action="일정 변경" if s.due_date else "일정 삭제",
                               target=f"{what} · {s.program_code or '전체'}",
                               detail=s.due_date.isoformat() if s.due_date else "", source="schedule"))
    for a in newest(AdminAction, AdminAction.id):
        d = a.detail or {}
        parts = [f"신청 {d['claim_id']}" if d.get("claim_id") else "", _JOB.get(d.get("kind"), d.get("kind") or ""),
                 f"오류 {d['error_code']}" if d.get("error_code") else ""]
        items.append(AuditItem(at=a.created_at, actor=a.actor, action="작업 다시 처리" if a.action == "job_retry" else a.action,
                               target=f"작업 {a.target_id}", detail=" · ".join(p for p in parts if p), source="admin"))
    return items


@router.get("/audit-logs", response_model=AuditLog)
def audit_logs(q: str | None = Query(None, max_length=100), limit: int = Query(200, ge=1, le=AUDIT_LIMIT_MAX),
               session: Session = Depends(get_session), _: DemoActor | None = Depends(ADMIN)) -> AuditLog:
    items = sorted(_audit(session, AUDIT_LIMIT_MAX), key=lambda i: i.at, reverse=True)
    if q and q.strip():
        needle = q.strip().lower()
        items = [i for i in items if needle in " ".join((i.action, i.target, i.detail, i.actor or "")).lower()]
    return AuditLog(items=items[:limit])
