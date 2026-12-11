"""In-process JobQueue for tests. Same contract as PostgresJobQueue, no SQL.

enqueue() still honours the caller's transaction: the job becomes visible only after
that session commits and is dropped on rollback, like an outbox row would be."""

import threading
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from itertools import count
from typing import Any

from sqlalchemy import event
from sqlalchemy.orm import Session

from app import error_codes
from app.config import settings
from app.jobs.base import ClaimedJob, NewJob


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class MemoryJob:
    id: int
    kind: str
    document_id: int
    input_sha256: str
    status: str = "queued"
    attempt_count: int = 0
    max_attempts: int = 3
    next_retry_at: datetime = field(default_factory=_utcnow)
    created_at: datetime = field(default_factory=_utcnow)
    lease_token: uuid.UUID | None = None
    run_id: uuid.UUID | None = None
    lease_expires_at: datetime | None = None
    last_error: str | None = None
    last_error_code: str | None = None
    result: dict[str, Any] | None = None


class MemoryJobQueue:
    def __init__(self, clock: Callable[[], datetime] = _utcnow) -> None:
        self.jobs: dict[int, MemoryJob] = {}
        # Rows passed to complete(records=...); a real queue writes them to the DB.
        self.records: list[object] = []
        self._ids = count(1)
        self._lock = threading.Lock()
        self._clock = clock

    def enqueue(self, session: Session | None, *, kind: str, document_id: int, input_sha256: str) -> int:
        job = MemoryJob(next(self._ids), kind, document_id, input_sha256, next_retry_at=self._clock(), created_at=self._clock())
        if session is None:
            self._publish(job)
        else:
            pending: list[MemoryJob] = session.info.setdefault(("memory_queue", id(self)), [])
            if not pending:
                event.listen(session, "after_commit", self._on_commit, once=True)
                event.listen(session, "after_rollback", self._on_rollback, once=True)
            pending.append(job)
        return job.id

    def _publish(self, job: MemoryJob) -> None:
        with self._lock:
            self.jobs[job.id] = job

    def _on_commit(self, session: Session) -> None:
        for job in session.info.pop(("memory_queue", id(self)), []):
            self._publish(job)

    def _on_rollback(self, session: Session) -> None:
        session.info.pop(("memory_queue", id(self)), None)

    def claim(self, *, kind: str, lease_seconds: int) -> ClaimedJob | None:
        now = self._clock()
        with self._lock:
            mine = [j for j in self.jobs.values() if j.kind == kind]
            for j in mine:
                if j.status == "running" and j.lease_expires_at < now and j.attempt_count >= j.max_attempts:
                    j.status, j.lease_token, j.lease_expires_at = "dead", None, None
                    j.last_error = "lease expired after max attempts"
                    j.last_error_code = error_codes.LEASE_EXPIRED
            queued = sorted(
                (j for j in mine if j.status == "queued" and j.next_retry_at <= now),
                key=lambda j: (j.next_retry_at, j.id),
            )
            expired = sorted(
                (j for j in mine if j.status == "running" and j.lease_expires_at < now
                 and j.attempt_count < j.max_attempts),
                key=lambda j: (j.lease_expires_at, j.id),
            )
            job = (expired or queued or [None])[0]
            if job is None:
                return None
            ready_at = job.next_retry_at if job.status == "queued" else job.lease_expires_at
            job.status = "running"
            job.lease_token = uuid.uuid4()
            job.run_id = uuid.uuid4()
            job.lease_expires_at = now + timedelta(seconds=lease_seconds)
            job.attempt_count += 1
            return ClaimedJob(job.id, job.kind, job.document_id, job.input_sha256,
                              job.lease_token, job.run_id, job.attempt_count, job.max_attempts,
                              queue_wait_seconds=(now - ready_at).total_seconds(),
                              since_enqueue_seconds=(now - job.created_at).total_seconds())

    def _owned(self, job_id: int, lease_token: uuid.UUID) -> MemoryJob | None:
        job = self.jobs.get(job_id)
        if job is None or job.status != "running" or job.lease_token != lease_token:
            return None
        return job

    def complete(
        self,
        job_id: int,
        lease_token: uuid.UUID,
        result: dict[str, Any],
        *,
        then: Sequence[NewJob] = (),
        records: Sequence[object] = (),
    ) -> bool:
        with self._lock:
            job = self._owned(job_id, lease_token)
            if job is None:
                return False
            job.status, job.result, job.lease_expires_at = "succeeded", result, None
            job.last_error = job.last_error_code = None
            self.records.extend(records)
        for nj in then:
            self.enqueue(None, kind=nj.kind, document_id=nj.document_id, input_sha256=nj.input_sha256)
        return True

    def fail(
        self, job_id: int, lease_token: uuid.UUID, *, error: str, code: str, retryable: bool = True
    ) -> str | None:
        with self._lock:
            job = self._owned(job_id, lease_token)
            if job is None:
                return None
            if not retryable:
                job.status = "failed"
            elif job.attempt_count < job.max_attempts:
                job.status = "queued"
                delay = min(settings.job_retry_base_seconds * 2 ** (job.attempt_count - 1),
                            settings.job_retry_cap_seconds)
                job.next_retry_at = self._clock() + timedelta(seconds=delay)
            else:
                job.status = "dead"
            job.lease_token, job.lease_expires_at, job.last_error, job.last_error_code = None, None, error, code
            return job.status

    def requeue(self, session: Session | None, job_id: int) -> bool:
        with self._lock:
            job = self.jobs.get(job_id)
            if job is None or job.status not in ("failed", "dead"):
                return False
            job.status, job.attempt_count, job.next_retry_at = "queued", 0, self._clock()
            job.lease_token = job.lease_expires_at = None
            return True
