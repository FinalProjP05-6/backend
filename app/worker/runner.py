import hashlib
import logging
import time
from collections.abc import Callable
from typing import Any, Protocol

from sqlalchemy.orm import Session

from app.config import settings
from app.db import SessionLocal
from app.jobs.base import ClaimedJob, JobQueue
from app.models import Document

log = logging.getLogger("worker")


class AiClient(Protocol):
    def extract(self, *, document_id: int, content: bytes) -> dict[str, Any]: ...


class PermanentError(Exception):
    """Retrying will not help (missing file, input changed)."""


def _load_input(job: ClaimedJob, session_factory: Callable[[], Session]) -> bytes:
    # Short read-only session; closed before the slow AI call.
    with session_factory() as session:
        doc = session.get(Document, job.document_id)
        if doc is None:
            raise PermanentError("document not found")
        rel = doc.storage_path
    path = settings.upload_dir / rel
    if not path.is_file():
        raise PermanentError("file not found")
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != job.input_sha256:
        raise PermanentError("input sha256 mismatch")
    return content


def run_once(queue: JobQueue, ai: AiClient, session_factory: Callable[[], Session] = SessionLocal) -> bool:
    """Claim and process one job. Returns False when there was nothing to do."""
    t0 = time.perf_counter()
    job = queue.claim(lease_seconds=settings.job_lease_seconds)
    claim_ms = (time.perf_counter() - t0) * 1000
    if job is None:
        return False

    t1 = time.perf_counter()
    try:
        content = _load_input(job, session_factory)
        result = ai.extract(document_id=job.document_id, content=content)
    except PermanentError as e:
        outcome = queue.fail(job.id, job.lease_token, error=str(e), retryable=False)
    except Exception as e:
        outcome = queue.fail(job.id, job.lease_token, error=f"{type(e).__name__}: {e}"[:1000])
    else:
        outcome = "succeeded" if queue.complete(job.id, job.lease_token, result) else None
    process_ms = (time.perf_counter() - t1) * 1000

    log.info(
        "job id=%s kind=%s attempt=%s/%s outcome=%s claim_ms=%.1f process_ms=%.0f",
        job.id, job.kind, job.attempt_count, job.max_attempts,
        outcome or "lease_lost", claim_ms, process_ms,
    )
    return True
