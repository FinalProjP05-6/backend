"""extract-worker: takes kind=extract jobs, calls document-ai, saves extraction_results, queues kind=review."""

import hashlib
import logging
import re
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app import error_codes
from app.config import settings
from app.db import SessionLocal
from app.deps import get_job_queue
from app.jobs import kinds
from app.jobs.base import ClaimedJob, JobQueue, NewJob
from app.logging_config import configure_logging
from app.models import Claim, Document, ExtractionResult
from app.storage import Storage, StorageError, StorageObjectMissing, StorageUnavailable, get_storage
from app.worker import job_log
from app.worker.bundle import bundle_sha256
from app.worker.extractor import FOLLOWUP_ACTIONS, ExtractionError, Extractor
from app.worker.loop import JobCrashed, run_forever
from app.worker.scenarios import SCENARIOS, TUITION, Scenario, UnsupportedProgram, for_program, result_version
from app.worker.source_items import ITEM_PROFILE_SUFFIX, validate_item_result

log = logging.getLogger("extract-worker")
_SAFE_CODE = re.compile(r"[A-Z][A-Z0-9_]{0,63}\Z")


class PermanentError(Exception):
    """Retrying will not help (missing file, input changed, unexpected result shape)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class RetryableError(Exception):
    """A BE-side failure worth retrying (upload storage temporarily unavailable)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _load(job: ClaimedJob, extractor_version: str, session_factory: Callable[[], Session]
          ) -> tuple[str, Scenario, str, ExtractionResult | None]:
    """Short read-only session, closed before the slow extraction call.
    Returns the file's storage path, the scenario its claim is read as, the result version (reuse key)
    and an earlier result to reuse, if any."""
    with session_factory() as session:
        doc = session.get(Document, job.document_id)
        if doc is None:
            raise PermanentError(error_codes.DOCUMENT_NOT_FOUND, "document not found")
        try:
            scenario = for_program(session.scalar(select(Claim.program_code).where(Claim.id == doc.claim_id)))
        except UnsupportedProgram:
            raise PermanentError(error_codes.UNSUPPORTED_PROGRAM, "program has no document scenario") from None
        version = result_version(extractor_version, scenario)
        reuse = select(ExtractionResult)
        # Source items are a tuition projection (document-ai refuses them for other scenarios).
        if scenario.scenario_id == TUITION and extractor_version.endswith(ITEM_PROFILE_SUFFIX):
            reuse = reuse.where(ExtractionResult.item_result.is_not(None))
        prior = session.scalars(
            reuse
            .where(ExtractionResult.input_sha256 == job.input_sha256,
                   ExtractionResult.document_ai_version == version)
            .order_by(ExtractionResult.id.desc())
            .limit(1)
        ).first()
        return doc.storage_path, scenario, version, prior


@contextmanager
def _input_file(job: ClaimedJob, store: Storage, key: str) -> Iterator[Path]:
    """The upload as a local file (a temporary copy for S3, removed afterwards), checked against the
    hash recorded at upload. Missing or changed input is permanent; a storage outage is retried."""
    try:
        with store.local_copy(key) as path:
            if hashlib.sha256(path.read_bytes()).hexdigest() != job.input_sha256:
                raise PermanentError(error_codes.INPUT_SHA256_MISMATCH, "input sha256 mismatch")
            yield path
    except StorageObjectMissing:
        raise PermanentError(error_codes.INPUT_FILE_MISSING, "file not found") from None
    except StorageUnavailable as e:
        raise RetryableError(e.code) from None
    except StorageError as e:
        raise PermanentError(e.code, "storage error") from None


# The shape GET /claims/{id} needs from a saved result. Without it the result would be saved,
# reused, and then break every GET of that claim (500), so it is a contract error instead.
# - Top-level keys and types: what app/api/claims.py _reading/_document read and what its response
#   model validates (issues/evidence/pages are list[dict], fields/followup/derived_fields dict).
# - Keys inside list items and field values: what docs/api-examples/README.md promises FE
#   (evidence bbox/page/id for highlighting, pages width/height for bbox scaling, field status,
#   issue code). Other keys pass through unchecked, as document-ai's contract may add more.
_API_KEYS: dict[str, dict[str, type]] = {
    "extraction": {"document_type": str, "quality_status": str, "issues": list, "evidence": list, "pages": list},
    "review": {"fields": dict, "followup": dict, "authenticity_status": str},
}


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _evidence_ok(e: Any) -> bool:
    bbox = e.get("bbox") if isinstance(e, dict) else None
    return (isinstance(e, dict) and isinstance(e.get("id"), str) and isinstance(e.get("page"), int)
            and isinstance(bbox, list) and len(bbox) == 4 and all(_num(v) for v in bbox))


def _page_ok(p: Any) -> bool:
    return isinstance(p, dict) and isinstance(p.get("page"), int) and _num(p.get("width")) and _num(p.get("height"))


def _issue_ok(i: Any) -> bool:
    return isinstance(i, dict) and isinstance(i.get("code"), str)


def _field_ok(f: Any) -> bool:
    return isinstance(f, dict) and isinstance(f.get("status"), str)


def _api_shape_ok(result: dict[str, Any]) -> bool:
    extraction, review = result["extraction"], result["review"]
    return (
        all(isinstance(result[part].get(key), kind) for part, keys in _API_KEYS.items() for key, kind in keys.items())
        and isinstance(review.get("derived_fields", {}), dict)
        and all(_issue_ok(i) for i in extraction["issues"])
        and all(_evidence_ok(e) for e in extraction["evidence"])
        and all(_page_ok(p) for p in extraction["pages"])
        and all(isinstance(k, str) and _field_ok(f) for k, f in review["fields"].items())
    )


def _valid(result: Any, *, source_sha256: str, document_id: str | None = None,
           extraction_run_id: str | None = None, scenario: Scenario = SCENARIOS["TUITION"]) -> bool:
    try:
        extraction, review = result["extraction"], result["review"]
        return bool(
            extraction["schema_version"] in scenario.extraction_schema_versions
            and extraction["extraction_status"] == "completed"
            and review["schema_version"] in scenario.review_schema_versions
            and review["followup"]["action"] in FOLLOWUP_ACTIONS
            and isinstance(result["timing"], dict)
            and _api_shape_ok(result)
            and (result.get("item_result") is None or validate_item_result(extraction, result["item_result"]))
            and extraction["document_id"] == review["document_id"]
            and extraction["extraction_run_id"] == review["extraction_run_id"]
            and extraction["source_sha256"] == review["source_sha256"] == source_sha256
            and (document_id is None or extraction["document_id"] == document_id)
            and (extraction_run_id is None or extraction["extraction_run_id"] == extraction_run_id)
        )
    except (KeyError, TypeError, AttributeError):
        return False


def _check(result: Any, **expected: Any) -> None:
    if not _valid(result, **expected):
        raise PermanentError(error_codes.UNEXPECTED_RESULT, "result does not match the agreed contract versions")


def run_once(queue: JobQueue, extractor: Extractor, session_factory: Callable[[], Session] = SessionLocal,
             store: Storage | None = None) -> bool:
    """Claim and process one extract job. Returns False when there was nothing to do.
    `store` defaults to the configured upload storage (STORAGE_BACKEND)."""
    store = store if store is not None else get_storage()
    t0 = time.perf_counter()
    job = queue.claim(kind=kinds.EXTRACT, lease_seconds=settings.extract_lease_seconds)
    claim_ms = (time.perf_counter() - t0) * 1000
    if job is None:
        return False
    try:
        _process(queue, extractor, session_factory, job, claim_ms, store)
    except Exception as e:
        # Left to the loop, which logs only the type and job id. The job stays running and is
        # re-claimed when its lease expires.
        raise JobCrashed(job.id) from e
    return True


def _sqlstate(e: SQLAlchemyError) -> str | None:
    return getattr(getattr(e, "orig", None), "sqlstate", None)


def _prepare_save(job: ClaimedJob, version: str, data: dict[str, Any], prior: ExtractionResult | None,
                  scenario: Scenario) -> tuple[ExtractionResult, dict[str, Any], list[NewJob]]:
    """Build everything complete() saves. Pure computation on the result: may raise on odd content."""
    bundle = bundle_sha256(data["extraction"], data["review"])
    record = ExtractionResult(
        document_id=job.document_id,
        job_id=job.id,
        extraction_run_id=job.run_id,
        input_sha256=job.input_sha256,
        extraction_schema_version=data["extraction"]["schema_version"],
        review_schema_version=data["review"]["schema_version"],
        document_ai_version=version,
        # Point at the row that actually ran document-ai, not at another copy.
        reused_from_id=(prior.reused_from_id or prior.id) if prior is not None else None,
        extraction=data["extraction"],
        review=data["review"],
        timing=data["timing"],
        item_result=data.get("item_result"),
        bundle_sha256=bundle,
    )
    summary = {
        "followup_action": data["review"]["followup"]["action"],
        "reused_from_id": record.reused_from_id,
    }
    # The policy check runs only for a program that has a policy (scenarios.Scenario.policy_review).
    review_jobs = [NewJob(kind=kinds.REVIEW, document_id=job.document_id, input_sha256=bundle)
                   ] if scenario.policy_review else []
    return record, summary, review_jobs


def _process(queue: JobQueue, extractor: Extractor, session_factory: Callable[[], Session],
             job: ClaimedJob, claim_ms: float, store: Storage) -> None:
    t1 = time.perf_counter()
    # Until the claim is loaded the log shows the extractor's own version.
    version = extractor.version
    data: dict[str, Any] | None = None
    prior: ExtractionResult | None = None
    error_code: str | None = None
    try:
        rel, scenario, version, prior = _load(job, extractor.version, session_factory)
        # A reusable result does not prove the current upload still exists or matches its DB hash.
        with _input_file(job, store, rel) as path:
            if prior is not None:
                data = {"extraction": prior.extraction, "review": prior.review, "timing": prior.timing,
                        "item_result": prior.item_result}
                if not _valid(data, source_sha256=job.input_sha256, scenario=scenario):
                    # Saved before the current checks existed (or altered since): never reuse it.
                    # Run document-ai again; the new valid row becomes the one reused next time.
                    log.warning("stored result id=%s fails the contract check; extracting again", prior.id)
                    prior = data = None
            if prior is None:
                data = extractor.extract(
                    path, document_id=str(job.document_id), extraction_run_id=str(job.run_id),
                    scenario_id=scenario.scenario_id,
                )
                _check(data, source_sha256=job.input_sha256, document_id=str(job.document_id),
                       extraction_run_id=str(job.run_id), scenario=scenario)
    except (ExtractionError, PermanentError, RetryableError) as e:
        code = e.code if isinstance(e.code, str) and _SAFE_CODE.fullmatch(e.code) else error_codes.WORKER_ERROR
        retryable = isinstance(e, RetryableError) or (isinstance(e, ExtractionError) and error_codes.retryable(code))
        error_code = code
        # Provider messages can contain OCR text, paths or personal data. Persist only the code.
        outcome = queue.fail(job.id, job.lease_token, error=code, code=code, retryable=retryable)
    except Exception:
        error_code = error_codes.WORKER_ERROR
        outcome = queue.fail(job.id, job.lease_token, error=error_codes.WORKER_ERROR,
                             code=error_codes.WORKER_ERROR)
    else:
        # Every followup action (also reject_and_request_reupload) is a normal result: saved, never
        # auto-rejected. HR sees reject_and_request_reupload as a re-upload candidate.
        try:
            record, summary, review_jobs = _prepare_save(job, version, data, prior, scenario)
        except Exception as e:
            # Same input, same failure on every attempt (e.g. a lone surrogate in OCR text cannot be
            # encoded for the hash; a structure outside the contract raises KeyError). Not retried.
            # Only the exception type is logged: the message can quote the value. Nothing is altered.
            error_code = error_codes.RESULT_SAVE_FAILED
            log.warning("result save failed job_id=%s code=%s stage=prepare type=%s retry=False",
                        job.id, error_code, type(e).__name__)
            outcome = queue.fail(job.id, job.lease_token, error=error_code, code=error_code, retryable=False)
        else:
            try:
                saved = queue.complete(job.id, job.lease_token, summary, then=review_jobs, records=[record])
            except SQLAlchemyError as e:
                # complete() ran in one transaction, already rolled back: nothing of this job was saved.
                # Log the code and SQLSTATE only; the message can quote OCR text (e.g. JSONB CONTEXT).
                # The result is not altered to make it fit (e.g. NUL removed): document-ai's output is kept as is.
                sqlstate = _sqlstate(e)
                retryable = not (sqlstate or "").startswith("22")  # 22xxx: data exception, same every time
                error_code = error_codes.RESULT_SAVE_FAILED
                log.warning("result save failed job_id=%s code=%s sqlstate=%s retry=%s",
                            job.id, error_code, sqlstate, retryable)
                outcome = queue.fail(job.id, job.lease_token, error=error_code, code=error_code,
                                     retryable=retryable)
            else:
                outcome = "succeeded" if saved else None
    process_seconds = time.perf_counter() - t1
    # On failure `data` may be absent or not match the contract, so it is not logged.
    _emit(job, version, outcome, error_code, data if error_code is None else None,
          reused=prior is not None,
          claim_ms=claim_ms, process_seconds=process_seconds)


def _ms(seconds: Any) -> int | None:
    return round(seconds * 1000) if isinstance(seconds, (int, float)) else None


def _emit(job: ClaimedJob, version: str, outcome: str | None, error_code: str | None,
          data: dict[str, Any] | None, *, reused: bool, claim_ms: float, process_seconds: float) -> None:
    """One JSON line per job. ids, codes and timings only: no file name, field value or message."""
    # document-ai's own timing; absent when the result was reused (document-ai did not run).
    timing = data["timing"] if data is not None and not reused else {}
    slow = process_seconds > settings.extract_slow_seconds
    job_log.emit({
        "event": "extract_job",
        "job_id": job.id,
        "document_id": job.document_id,
        "run_id": str(job.run_id),
        "attempt": job.attempt_count,
        "max_attempts": job.max_attempts,
        "outcome": outcome or "lease_lost",
        "error_code": error_code,
        "document_ai_version": version,
        "reused": reused,
        "followup_action": data["review"]["followup"]["action"] if data is not None else None,
        "queue_wait_ms": round(job.queue_wait_seconds * 1000),
        "since_enqueue_ms": round(job.since_enqueue_seconds * 1000),
        "claim_ms": round(claim_ms, 1),
        # Worker side: load + document-ai (or reuse) + save.
        "process_ms": round(process_seconds * 1000),
        "extraction_ms": _ms(timing.get("extraction_seconds")),
        "review_ms": _ms(timing.get("review_seconds")),
        "document_ai_total_ms": _ms(timing.get("total_seconds")),
        "slow": slow,
        "slow_threshold_s": settings.extract_slow_seconds,
    }, warning=slow)


def make_extractor() -> Extractor:
    if settings.extractor == "document_ai":
        from app.worker.extract_document_ai import (
            DocumentAiExtractor,  # extract group only
        )

        return DocumentAiExtractor.from_settings()
    from app.worker.extract_mock import MockExtractor

    return MockExtractor()


def main() -> None:
    configure_logging()
    # Storage settings first (s3 without a bucket, local inside Kubernetes): exit before any claim.
    try:
        store = get_storage()
    except StorageError as e:
        log.error("extract-worker not started code=%s reason=%s", e.code, e)
        sys.exit(2)
    log.info("upload storage backend=%s", store.name)
    queue, extractor = get_job_queue(), make_extractor()
    # Fails fast on a deployment problem (missing models or OCR dependency): the worker exits
    # before claiming jobs, so queued documents wait instead of all ending as system failures.
    warm_up_seconds = extractor.warm_up()
    log.info("extractor ready version=%s warm_up_seconds=%.2f", extractor.version, warm_up_seconds)
    run_forever("extract-worker", lambda: run_once(queue, extractor, store=store))


if __name__ == "__main__":
    main()
