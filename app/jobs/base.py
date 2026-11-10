from typing import Protocol

from sqlalchemy.orm import Session


class JobQueue(Protocol):
    def enqueue(self, session: Session, *, kind: str, document_id: int, input_sha256: str) -> int:
        """Register a job inside the caller's transaction (outbox). Returns job id."""
        ...
