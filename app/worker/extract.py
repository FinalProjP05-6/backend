"""extract-worker: takes kind=extract jobs, calls document-ai (mocked), queues kind=review."""

import hashlib
import json
import logging
import time
from collections.abc import Callable
from pathlib import Path

from sqlalchemy.orm import Session

from app.config import settings
from app.db import SessionLocal
from app.deps import get_job_queue
from app.jobs import kinds
from app.jobs.base import ClaimedJob, JobQueue, NewJob
from app.models import Document
from app.worker.extract_mock import MockExtractor
from app.worker.extractor import SCHEMA_VERSION, ExtractionError, Extractor
from app.worker.loop import run_forever

log = logging.getLogger("extract-worker")


class PermanentError(Exception):
    """Retrying will not help (missing file, input changed, unexpected result shape)."""


def _input_path(job: ClaimedJob, session_factory: Callable[[], Session]) -> Path:
    # Short read-only session; closed before the slow extraction call.
    with session_factory() as session:
        doc = session.get(Document, job.document_id)
        if doc is None:
            raise PermanentError("document not found")
        rel = doc.storage_path
    path = settings.upload_dir / rel
    if not path.is_file():
        raise PermanentError("file not found")
    if hashlib.sha256(path.read_bytes()).hexdigest() != job.input_sha256:
        raise PermanentError("input sha256 mismatch")
    return path


def _result_sha256(result: dict) -> str:
    canonical = json.dumps(result, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def run_once(queue: JobQueue, extractor: Extractor, session_factory: Callable[[], Session] = SessionLocal) -> bool:
    """Claim and process one extract job. Returns False when there was nothing to do."""
    t0 = time.perf_counter()
    job = queue.claim(kind=kinds.EXTRACT, lease_seconds=settings.extract_lease_seconds)
    claim_ms = (time.perf_counter() - t0) * 1000
    if job is None:
        return False

    t1 = time.perf_counter()
    try:
        path = _input_path(job, session_factory)
        result = extractor.extract(
            path, document_id=str(job.document_id), extraction_run_id=str(job.run_id)
        )
        if result.get("schema_version") != SCHEMA_VERSION or result.get("extraction_status") != "completed":
            raise PermanentError(
                f"unexpected result: schema_version={result.get('schema_version')} "
                f"extraction_status={result.get('extraction_status')}"
            )
    except ExtractionError as e:
        outcome = queue.fail(job.id, job.lease_token, error=f"{e.code}: {e}", retryable=e.retryable)
    except PermanentError as e:
        outcome = queue.fail(job.id, job.lease_token, error=str(e), retryable=False)
    except Exception as e:
        outcome = queue.fail(job.id, job.lease_token, error=f"{type(e).__name__}: {e}"[:1000])
    else:
        # not_found / needs_review fields are a normal result, not a failure.
        review = NewJob(kind=kinds.REVIEW, document_id=job.document_id, input_sha256=_result_sha256(result))
        outcome = "succeeded" if queue.complete(job.id, job.lease_token, result, then=[review]) else None
    process_ms = (time.perf_counter() - t1) * 1000

    log.info(
        "job id=%s kind=%s run_id=%s attempt=%s/%s outcome=%s claim_ms=%.1f process_ms=%.0f",
        job.id, job.kind, job.run_id, job.attempt_count, job.max_attempts,
        outcome or "lease_lost", claim_ms, process_ms,
    )
    return True


def main() -> None:
    queue, extractor = get_job_queue(), MockExtractor()
    run_forever("extract-worker", lambda: run_once(queue, extractor))


if __name__ == "__main__":
    main()
