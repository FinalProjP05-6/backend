"""extract-worker: takes kind=extract jobs, calls document-ai, saves extraction_results, queues kind=review."""

import hashlib
import json
import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import error_codes
from app.config import settings
from app.db import SessionLocal
from app.deps import get_job_queue
from app.jobs import kinds
from app.jobs.base import ClaimedJob, JobQueue, NewJob
from app.models import Document, ExtractionResult
from app.worker.extractor import (
    EXTRACTION_SCHEMA_VERSION,
    FOLLOWUP_ACTIONS,
    REVIEW_SCHEMA_VERSION,
    ExtractionError,
    Extractor,
)
from app.worker.loop import run_forever

log = logging.getLogger("extract-worker")


class PermanentError(Exception):
    """Retrying will not help (missing file, input changed, unexpected result shape)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _load(job: ClaimedJob, version: str, session_factory: Callable[[], Session]) -> tuple[str, ExtractionResult | None]:
    """Short read-only session, closed before the slow extraction call.
    Returns the file's storage path and an earlier result to reuse, if any."""
    with session_factory() as session:
        doc = session.get(Document, job.document_id)
        if doc is None:
            raise PermanentError(error_codes.DOCUMENT_NOT_FOUND, "document not found")
        prior = session.scalars(
            select(ExtractionResult)
            .where(ExtractionResult.input_sha256 == job.input_sha256,
                   ExtractionResult.document_ai_version == version)
            .order_by(ExtractionResult.id.desc())
            .limit(1)
        ).first()
        return doc.storage_path, prior


def _input_path(job: ClaimedJob, rel: str) -> Path:
    path = settings.upload_dir / rel
    if not path.is_file():
        raise PermanentError(error_codes.INPUT_FILE_MISSING, "file not found")
    if hashlib.sha256(path.read_bytes()).hexdigest() != job.input_sha256:
        raise PermanentError(error_codes.INPUT_SHA256_MISMATCH, "input sha256 mismatch")
    return path


def _check(result: Any) -> None:
    try:
        extraction, review = result["extraction"], result["review"]
        ok = (
            extraction["schema_version"] == EXTRACTION_SCHEMA_VERSION
            and extraction["extraction_status"] == "completed"
            and review["schema_version"] == REVIEW_SCHEMA_VERSION
            and review["followup"]["action"] in FOLLOWUP_ACTIONS
            and isinstance(result["timing"], dict)
        )
    except (KeyError, TypeError):
        ok = False
    if not ok:
        raise PermanentError(error_codes.UNEXPECTED_RESULT, "result does not match the agreed contract versions")


def _sha256(obj: Any) -> str:
    canonical = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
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
        rel, prior = _load(job, extractor.version, session_factory)
        if prior is not None:
            data = {"extraction": prior.extraction, "review": prior.review, "timing": prior.timing}
        else:
            data = extractor.extract(
                _input_path(job, rel), document_id=str(job.document_id), extraction_run_id=str(job.run_id)
            )
            _check(data)
    except (ExtractionError, PermanentError) as e:
        retryable = isinstance(e, ExtractionError) and e.retryable
        outcome = queue.fail(job.id, job.lease_token, error=str(e)[:1000], code=e.code, retryable=retryable)
    except Exception as e:
        outcome = queue.fail(job.id, job.lease_token, error=f"{type(e).__name__}: {e}"[:1000],
                             code=error_codes.WORKER_ERROR)
    else:
        # Every followup action (also reject_and_request_reupload) is a normal result: saved, never
        # auto-rejected. HR sees reject_and_request_reupload as a re-upload candidate.
        record = ExtractionResult(
            document_id=job.document_id,
            job_id=job.id,
            extraction_run_id=job.run_id,
            input_sha256=job.input_sha256,
            extraction_schema_version=data["extraction"]["schema_version"],
            review_schema_version=data["review"]["schema_version"],
            document_ai_version=extractor.version,
            # Point at the row that actually ran document-ai, not at another copy.
            reused_from_id=(prior.reused_from_id or prior.id) if prior is not None else None,
            extraction=data["extraction"],
            review=data["review"],
            timing=data["timing"],
        )
        summary = {
            "followup_action": data["review"]["followup"]["action"],
            "reused_from_id": record.reused_from_id,
        }
        review_job = NewJob(kind=kinds.REVIEW, document_id=job.document_id,
                            input_sha256=_sha256({"extraction": data["extraction"], "review": data["review"]}))
        saved = queue.complete(job.id, job.lease_token, summary, then=[review_job], records=[record])
        outcome = "succeeded" if saved else None
    process_ms = (time.perf_counter() - t1) * 1000

    log.info(
        "job id=%s kind=%s run_id=%s attempt=%s/%s outcome=%s claim_ms=%.1f process_ms=%.0f",
        job.id, job.kind, job.run_id, job.attempt_count, job.max_attempts,
        outcome or "lease_lost", claim_ms, process_ms,
    )
    return True


def make_extractor() -> Extractor:
    if settings.extractor == "document_ai":
        from app.worker.extract_document_ai import DocumentAiExtractor  # extract group only

        return DocumentAiExtractor.from_settings()
    from app.worker.extract_mock import MockExtractor

    return MockExtractor()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    queue, extractor = get_job_queue(), make_extractor()
    # Fails fast on a deployment problem (missing models or OCR dependency): the worker exits
    # before claiming jobs, so queued documents wait instead of all ending as system failures.
    warm_up_seconds = extractor.warm_up()
    log.info("extractor ready version=%s warm_up_seconds=%.2f", extractor.version, warm_up_seconds)
    run_forever("extract-worker", lambda: run_once(queue, extractor))


if __name__ == "__main__":
    main()
