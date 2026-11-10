import uuid
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy.orm import Session


@dataclass(frozen=True)
class ClaimedJob:
    id: int
    kind: str
    document_id: int
    input_sha256: str
    lease_token: uuid.UUID
    attempt_count: int
    max_attempts: int


class JobQueue(Protocol):
    def enqueue(self, session: Session, *, kind: str, document_id: int, input_sha256: str) -> int:
        """Register a job inside the caller's transaction (outbox). Returns job id."""
        ...

    def claim(self, *, lease_seconds: int) -> ClaimedJob | None:
        """Take one runnable job (queued and due, or running with an expired lease)."""
        ...

    def complete(self, job_id: int, lease_token: uuid.UUID, result: dict[str, Any]) -> bool:
        """Store the result only if the lease is still ours. False means the lease was lost."""
        ...

    def fail(self, job_id: int, lease_token: uuid.UUID, *, error: str, retryable: bool = True) -> str | None:
        """Requeue with backoff, or mark failed/dead. Returns the new status, None if the lease was lost."""
        ...
