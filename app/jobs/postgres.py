import uuid
from collections.abc import Callable, Sequence
from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from app import error_codes
from app.config import settings
from app.db import SessionLocal
from app.jobs.base import ClaimedJob, NewJob
from app.models import Job

_RETURNING = """
RETURNING j.id, j.kind, j.document_id, j.input_sha256, j.lease_token, j.run_id, j.attempt_count, j.max_attempts,
    extract(epoch FROM now() - next.ready_at)::float8 AS queue_wait_seconds,
    extract(epoch FROM now() - j.created_at)::float8 AS since_enqueue_seconds
"""

_TAKE = """
UPDATE jobs AS j
SET status = 'running',
    lease_token = :token,
    run_id = :run_id,
    lease_expires_at = now() + :lease_seconds * interval '1 second',
    attempt_count = j.attempt_count + 1,
    updated_at = now()
FROM next
WHERE j.id = next.id
""" + _RETURNING

# Served by the partial index ix_jobs_queued_kind (kind, next_retry_at, id) WHERE status = 'queued'.
_CLAIM_QUEUED = text("""
WITH next AS (
    SELECT id, next_retry_at AS ready_at FROM jobs
    WHERE status = 'queued' AND kind = :kind AND next_retry_at <= now()
    ORDER BY next_retry_at, id
    FOR UPDATE SKIP LOCKED
    LIMIT 1
)""" + _TAKE)

# A worker died or stalled past its lease; someone else may pick the job up. Tried before _CLAIM_QUEUED.
_CLAIM_EXPIRED = text("""
WITH next AS (
    SELECT id, lease_expires_at AS ready_at FROM jobs
    WHERE status = 'running' AND kind = :kind AND lease_expires_at < now() AND attempt_count < max_attempts
    ORDER BY lease_expires_at, id
    FOR UPDATE SKIP LOCKED
    LIMIT 1
)""" + _TAKE)

_REAP_EXHAUSTED = text("""
UPDATE jobs
SET status = 'dead', lease_token = NULL, lease_expires_at = NULL,
    last_error = 'lease expired after max attempts', last_error_code = :code, updated_at = now()
WHERE id IN (
    SELECT id FROM jobs
    WHERE status = 'running' AND kind = :kind AND lease_expires_at < now() AND attempt_count >= max_attempts
    FOR UPDATE SKIP LOCKED
)
""")

_COMPLETE = text("""
UPDATE jobs
SET status = 'succeeded', result = :result, lease_expires_at = NULL,
    last_error = NULL, last_error_code = NULL, updated_at = now()
WHERE id = :id AND lease_token = :token AND status = 'running'
""").bindparams(bindparam("result", type_=JSONB))

_FAIL = text("""
UPDATE jobs
SET status = CASE
        WHEN NOT :retryable THEN 'failed'
        WHEN attempt_count < max_attempts THEN 'queued'
        ELSE 'dead'
    END,
    next_retry_at = CASE
        WHEN :retryable AND attempt_count < max_attempts
        THEN now() + LEAST(:base * power(2, attempt_count - 1), :cap) * interval '1 second'
        ELSE next_retry_at
    END,
    lease_token = NULL, lease_expires_at = NULL, last_error = :error, last_error_code = :code, updated_at = now()
WHERE id = :id AND lease_token = :token AND status = 'running'
RETURNING status
""")


_REQUEUE = text("""
UPDATE jobs
SET status = 'queued', attempt_count = 0, next_retry_at = now(),
    lease_token = NULL, lease_expires_at = NULL, updated_at = now()
WHERE id = :id AND status IN ('failed', 'dead')
""")


class PostgresJobQueue:
    def __init__(self, session_factory: Callable[[], Session] = SessionLocal) -> None:
        self._sessions = session_factory

    def enqueue(self, session: Session, *, kind: str, document_id: int, input_sha256: str) -> int:
        job = Job(kind=kind, document_id=document_id, input_sha256=input_sha256)
        session.add(job)
        session.flush()
        return job.id

    def claim(self, *, kind: str, lease_seconds: int) -> ClaimedJob | None:
        params = {"kind": kind, "token": uuid.uuid4(), "run_id": uuid.uuid4(), "lease_seconds": lease_seconds}
        with self._sessions() as session, session.begin():
            session.execute(_REAP_EXHAUSTED, {"kind": kind, "code": error_codes.LEASE_EXPIRED})
            # A job whose lease expired was enqueued before anything still waiting, so it goes first.
            row = session.execute(_CLAIM_EXPIRED, params).first()
            if row is None:
                row = session.execute(_CLAIM_QUEUED, params).first()
        return ClaimedJob(**row._mapping) if row else None

    def complete(
        self,
        job_id: int,
        lease_token: uuid.UUID,
        result: dict[str, Any],
        *,
        then: Sequence[NewJob] = (),
        records: Sequence[object] = (),
    ) -> bool:
        with self._sessions() as session, session.begin():
            res = session.execute(_COMPLETE, {"id": job_id, "token": lease_token, "result": result})
            if res.rowcount != 1:
                return False
            session.add_all(records)
            for job in then:
                self.enqueue(session, kind=job.kind, document_id=job.document_id, input_sha256=job.input_sha256)
        return True

    def fail(
        self, job_id: int, lease_token: uuid.UUID, *, error: str, code: str, retryable: bool = True
    ) -> str | None:
        with self._sessions() as session, session.begin():
            return session.execute(
                _FAIL,
                {
                    "id": job_id,
                    "token": lease_token,
                    "error": error,
                    "code": code,
                    "retryable": retryable,
                    "base": settings.job_retry_base_seconds,
                    "cap": settings.job_retry_cap_seconds,
                },
            ).scalar_one_or_none()

    def requeue(self, session: Session, job_id: int) -> bool:
        return session.execute(_REQUEUE, {"id": job_id}).rowcount == 1
