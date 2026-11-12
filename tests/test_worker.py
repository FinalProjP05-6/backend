import uuid

import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.jobs import kinds
from app.jobs.postgres import PostgresJobQueue
from app.models import Document, ExtractionResult, Job
from app.worker.extract import run_once
from app.worker.extract_mock import MockExtractor
from app.worker.extractor import ExtractionError
from tests.conftest import make_pdf

mock = MockExtractor(sleep=lambda _: None)


def _results() -> list[ExtractionResult]:
    with SessionLocal() as s:
        return list(s.scalars(select(ExtractionResult).order_by(ExtractionResult.id)))


def _job(job_id: int) -> Job:
    with SessionLocal() as s:
        return s.get(Job, job_id)


def _jobs(kind: str) -> list[Job]:
    with SessionLocal() as s:
        return list(s.scalars(select(Job).where(Job.kind == kind).order_by(Job.id)))


def test_worker_saves_result_row_not_in_jobs_result(upload):
    up = upload()
    assert run_once(PostgresJobQueue(), mock) is True
    assert run_once(PostgresJobQueue(), mock) is False

    job = _job(up["job_id"])
    [r] = _results()
    assert job.status == "succeeded"
    assert job.result == {"followup_action": "ready_for_policy_check", "reused_from_id": None}
    assert (r.document_id, r.job_id, r.extraction_run_id) == (up["document_id"], job.id, job.run_id)
    assert r.input_sha256 == up["sha256"]
    assert r.extraction_schema_version == r.extraction["schema_version"] == "document-result-v1-draft"
    assert r.review_schema_version == r.review["schema_version"] == "document-review-v2-draft"
    assert r.document_ai_version == "mock"
    assert r.extraction["document_id"] == str(up["document_id"])
    assert r.extraction["extraction_run_id"] == str(job.run_id) != str(job.lease_token)
    assert set(r.timing) >= {"extraction_seconds", "review_seconds", "total_seconds"}


def test_successful_extract_queues_review_job_in_same_transaction(upload):
    up = upload()
    run_once(PostgresJobQueue(), mock)
    [review] = _jobs(kinds.REVIEW)
    assert (review.document_id, review.status, review.attempt_count) == (up["document_id"], "queued", 0)


def test_reupload_candidate_is_saved_not_failed(upload):
    up = upload(make_pdf(marker="MOCK-UNREADABLE"))
    run_once(PostgresJobQueue(), mock)
    [r] = _results()
    assert _job(up["job_id"]).status == "succeeded"
    assert r.review["followup"]["action"] == "reject_and_request_reupload"
    assert r.review["hr_decision"] is None
    assert len(_jobs(kinds.REVIEW)) == 1


def test_same_file_and_version_is_reused_without_running_extractor(upload):
    content = make_pdf()
    upload(content)
    run_once(PostgresJobQueue(), mock)
    second = upload(content)

    class MustNotRun:
        version = "mock"

        def extract(self, *a, **k):
            raise AssertionError("extractor called despite a reusable result")

    run_once(PostgresJobQueue(), MustNotRun())
    first, reused = _results()
    assert reused.document_id == second["document_id"] and reused.reused_from_id == first.id
    assert reused.extraction == first.extraction and reused.review == first.review
    assert _job(second["job_id"]).result["reused_from_id"] == first.id
    assert len(_jobs(kinds.REVIEW)) == 2


def test_reuse_does_not_hide_missing_current_upload(upload, tmp_upload_dir):
    content = make_pdf()
    upload(content)
    run_once(PostgresJobQueue(), mock)
    second = upload(content)
    with SessionLocal() as s:
        path = tmp_upload_dir / s.get(Document, second["document_id"]).storage_path
    path.unlink()

    run_once(PostgresJobQueue(), mock)
    assert _job(second["job_id"]).last_error_code == "INPUT_FILE_MISSING"
    assert len(_results()) == 1
    assert len(_jobs(kinds.REVIEW)) == 1


@pytest.mark.parametrize("part,key,value", [
    ("extraction", "source_sha256", "0" * 64),
    ("review", "document_id", "other-document"),
    ("review", "extraction_run_id", "other-run"),
])
def test_wrong_result_provenance_is_not_saved(upload, part, key, value):
    up = upload()

    class WrongProvenance(MockExtractor):
        version = "wrong-provenance"

        def extract(self, *args, **kwargs):
            result = super().extract(*args, **kwargs)
            result[part][key] = value
            return result

    run_once(PostgresJobQueue(), WrongProvenance(sleep=lambda _: None))
    job = _job(up["job_id"])
    assert (job.status, job.last_error_code) == ("failed", "UNEXPECTED_RESULT")
    assert _results() == [] and _jobs(kinds.REVIEW) == []


@pytest.mark.parametrize("part,key,value", [
    # Keys GET /claims/{id} reads: a result without them must not be saved (and later reused).
    ("extraction", "document_type", None),
    ("extraction", "quality_status", None),
    ("extraction", "issues", None),
    ("extraction", "evidence", None),
    ("extraction", "pages", None),
    ("review", "fields", None),
    ("review", "authenticity_status", None),
    ("extraction", "evidence", {"not": "a list"}),
    ("review", "fields", ["not a dict"]),
    ("review", "derived_fields", "not a dict"),
])
def test_result_missing_keys_the_api_reads_is_not_saved(client, upload, part, key, value):
    up = upload()

    class MissingKey(MockExtractor):
        version = "missing-key"

        def extract(self, *args, **kwargs):
            result = super().extract(*args, **kwargs)
            if value is None:
                del result[part][key]
            else:
                result[part][key] = value
            return result

    run_once(PostgresJobQueue(), MissingKey(sleep=lambda _: None))
    job = _job(up["job_id"])
    assert (job.status, job.last_error_code) == ("failed", "UNEXPECTED_RESULT")
    assert _results() == [] and _jobs(kinds.REVIEW) == []
    assert client.get(f"/claims/{up['claim_id']}").status_code == 200


def test_different_version_is_not_reused(upload):
    content = make_pdf()
    upload(content)
    run_once(PostgresJobQueue(), mock)
    upload(content)

    class OtherVersion(MockExtractor):
        version = "abc1234"

    run_once(PostgresJobQueue(), OtherVersion(sleep=lambda _: None))
    first, second = _results()
    assert second.reused_from_id is None and second.document_ai_version == "abc1234"


def test_lost_lease_saves_nothing(upload):
    up = upload()
    queue = PostgresJobQueue()

    class StealLease(MockExtractor):
        def extract(self, *a, **k):
            with SessionLocal() as s, s.begin():  # another worker re-claimed the job meanwhile
                s.get(Job, up["job_id"]).lease_token = uuid.uuid4()
            return super().extract(*a, **k)

    run_once(queue, StealLease(sleep=lambda _: None))
    assert _results() == []
    assert _jobs(kinds.REVIEW) == []


class FailingExtractor:
    version = "mock"

    def __init__(self, code):
        self.code = code

    def extract(self, path, *, document_id, extraction_run_id):
        raise ExtractionError(self.code, "boom")


@pytest.mark.parametrize(
    ("code", "status"),
    [
        # transient: retried
        ("EXTRACTION_FAILED", "queued"),
        ("INPUT_UNAVAILABLE", "queued"),
        ("OCR_EXECUTION_FAILED", "queued"),
        ("SOME_FUTURE_CODE", "queued"),
        # input problem: same answer on retry
        ("UNSUPPORTED_FILE", "failed"),
        ("PAGE_LIMIT_EXCEEDED", "failed"),
        ("IMAGE_TOO_LARGE", "failed"),
        # deployment problem: same answer on retry, system failure right away
        ("MODEL_NOT_CONFIGURED", "failed"),
        ("MODEL_FILES_MISSING", "failed"),
        ("OCR_DEPENDENCY_MISSING", "failed"),
        ("PREPROCESS_DEPENDENCY_MISSING", "failed"),
    ],
)
def test_extraction_error_retry_classification(upload, code, status):
    up = upload()
    run_once(PostgresJobQueue(), FailingExtractor(code))
    job = _job(up["job_id"])
    assert (job.status, job.last_error_code, job.last_error) == (status, code, code)
    assert _results() == [] and _jobs(kinds.REVIEW) == []


@pytest.mark.parametrize("code", ["MODEL_FILES_MISSING", "INPUT_SHA256_MISMATCH"])
def test_mock_failure_marker_raises_that_code(upload, code):
    # Codes can contain digits; the whole code must survive the marker.
    up = upload(make_pdf(marker=f"MOCK-FAIL-{code}"))
    run_once(PostgresJobQueue(), mock)
    job = _job(up["job_id"])
    assert (job.status, job.last_error_code) == ("failed", code)


class WrongSchema:
    version = "mock"

    def extract(self, path, *, document_id, extraction_run_id):
        return {"extraction": {"schema_version": "document-result-v0-draft", "extraction_status": "completed"},
                "review": {}, "timing": {}}


def test_unexpected_schema_version_is_permanent_failure(upload):
    up = upload()
    run_once(PostgresJobQueue(), WrongSchema())
    job = _job(up["job_id"])
    assert (job.status, job.last_error_code) == ("failed", "UNEXPECTED_RESULT")


def test_missing_file_is_permanent_failure(upload, tmp_upload_dir):
    up = upload()
    for f in tmp_upload_dir.rglob("*"):
        if f.is_file():
            f.unlink()
    run_once(PostgresJobQueue(), mock)
    job = _job(up["job_id"])
    assert (job.status, job.last_error_code) == ("failed", "INPUT_FILE_MISSING")


def test_unclassified_exception_is_retried(upload):
    up = upload()

    class Crash:
        version = "mock"

        def extract(self, *a, **k):
            raise RuntimeError("bug")

    run_once(PostgresJobQueue(), Crash())
    job = _job(up["job_id"])
    assert (job.status, job.last_error_code) == ("queued", "WORKER_ERROR")
    assert job.last_error == "WORKER_ERROR"


def test_provider_error_message_and_invalid_code_are_not_saved(upload):
    up = upload()
    private_text = "private-document-text"

    class UnsafeError:
        version = "mock"

        def extract(self, *args, **kwargs):
            raise ExtractionError(private_text, private_text)

    run_once(PostgresJobQueue(), UnsafeError())
    job = _job(up["job_id"])
    assert (job.last_error_code, job.last_error) == ("WORKER_ERROR", "WORKER_ERROR")
    assert private_text not in str(job.result)


def test_extract_worker_ignores_review_jobs(upload):
    upload()
    queue = PostgresJobQueue()
    assert run_once(queue, mock) is True       # extract job -> review queued
    assert run_once(queue, mock) is False      # review job is not ours
