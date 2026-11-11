import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy.orm import Session


@dataclass(frozen=True)
class ClaimedJob:
    id: int
    kind: str
    document_id: int
    input_sha256: str
    # Concurrency control only: proves this worker still owns the job.
    lease_token: uuid.UUID
    # Identity of this attempt (logs, extraction_run_id). New on every claim, kept after it ends.
    run_id: uuid.UUID
    attempt_count: int
    max_attempts: int


@dataclass(frozen=True)
class NewJob:
    kind: str
    document_id: int
    input_sha256: str


class JobQueue(Protocol):
    def enqueue(self, session: Session, *, kind: str, document_id: int, input_sha256: str) -> int:
        """Register a job inside the caller's transaction (outbox). Returns job id."""
        ...

    def claim(self, *, kind: str, lease_seconds: int) -> ClaimedJob | None:
        """Take one runnable job of this kind (queued and due, or running with an expired lease)."""
        ...

    def complete(
        self,
        job_id: int,
        lease_token: uuid.UUID,
        result: dict[str, Any],
        *,
        then: Sequence[NewJob] = (),
        records: Sequence[object] = (),
    ) -> bool:
        """Mark the job succeeded, register follow-up jobs and save `records` (new ORM rows, e.g.
        ExtractionResult) in one transaction, only if the lease is still ours.
        False means the lease was lost and nothing was written."""
        ...

    def fail(
        self, job_id: int, lease_token: uuid.UUID, *, error: str, code: str, retryable: bool = True
    ) -> str | None:
        """Requeue with backoff, or mark failed/dead. `code` is an app.error_codes code, `error` the
        message. Returns the new status, None if the lease was lost."""
        ...
