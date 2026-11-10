import pytest

from app.jobs.postgres import PostgresJobQueue
from app.worker.extract_mock import MockExtractor
from app.worker.extractor import ExtractionError
from app.worker.extract import run_once

mock = MockExtractor(sleep=lambda _: None)


def _jobs(client, claim_id):
    return client.get(f"/claims/{claim_id}").json()["detail"]["documents"][0]["jobs"]


def _job(client, claim_id):
    return _jobs(client, claim_id)["extract"]


def test_worker_stores_contract_shaped_result(client, upload):
    up = upload()
    assert run_once(PostgresJobQueue(), mock) is True
    assert run_once(PostgresJobQueue(), mock) is False

    job = _job(client, up["claim_id"])
    assert job["status"] == "succeeded"
    result = job["result"]
    assert result["schema_version"] == "document-result-v0-draft"
    assert result["document_id"] == str(up["document_id"])
    assert isinstance(result["extraction_run_id"], str) and result["extraction_run_id"]
    assert result["document_type"] in {"education_tax_certificate", "unknown"}
    assert result["extraction_status"] == "completed"
    assert result["quality_status"] in {"extracted", "needs_review"}
    assert isinstance(result["issues"], list)
    keys = {"raw_value", "normalized_value", "value_type", "unit", "status", "method", "evidence_refs", "reason"}
    for field in result["fields"].values():
        assert set(field) == keys
        assert field["status"] in {"extracted", "not_found", "needs_review", "conflict"}


def test_not_found_fields_are_a_normal_result(client, upload):
    up = upload()
    run_once(PostgresJobQueue(), mock)
    job = _job(client, up["claim_id"])
    statuses = {f["status"] for f in job["result"]["fields"].values()}
    assert "not_found" in statuses
    assert job["status"] == "succeeded" and job["attempt_count"] == 1


class FailingExtractor:
    def __init__(self, code):
        self.code = code

    def extract(self, path, *, document_id, extraction_run_id):
        raise ExtractionError(self.code, "boom")


@pytest.mark.parametrize(
    ("code", "status"),
    [("EXTRACTION_FAILED", "queued"), ("INPUT_UNAVAILABLE", "queued"), ("PAGE_LIMIT_EXCEEDED", "failed")],
)
def test_extraction_error_retry_classification(client, upload, code, status):
    up = upload()
    run_once(PostgresJobQueue(), FailingExtractor(code))
    job = _job(client, up["claim_id"])
    assert job["status"] == status
    assert job["last_error"] == f"{code}: boom"


class WrongSchema:
    def extract(self, path, *, document_id, extraction_run_id):
        return {"schema_version": "v-other", "extraction_status": "completed"}


def test_unexpected_schema_version_is_permanent_failure(client, upload):
    up = upload()
    run_once(PostgresJobQueue(), WrongSchema())
    assert _job(client, up["claim_id"])["status"] == "failed"


def test_missing_file_is_permanent_failure(client, upload, tmp_upload_dir):
    up = upload()
    for f in tmp_upload_dir.rglob("*"):
        if f.is_file():
            f.unlink()
    run_once(PostgresJobQueue(), mock)
    job = _job(client, up["claim_id"])
    assert job["status"] == "failed"
    assert job["last_error"] == "file not found"


def test_successful_extract_queues_review_job(client, upload):
    up = upload()
    run_once(PostgresJobQueue(), mock)
    jobs = _jobs(client, up["claim_id"])
    assert jobs["extract"]["status"] == "succeeded"
    assert jobs["review"]["status"] == "queued"
    assert jobs["review"]["attempt_count"] == 0


def test_failed_extract_does_not_queue_review(client, upload):
    up = upload()
    run_once(PostgresJobQueue(), FailingExtractor("EXTRACTION_FAILED"))
    assert set(_jobs(client, up["claim_id"])) == {"extract"}


def test_extract_worker_ignores_review_jobs(client, upload):
    upload()
    queue = PostgresJobQueue()
    assert run_once(queue, mock) is True       # extract job -> review queued
    assert run_once(queue, mock) is False      # review job is not ours


def test_extraction_run_id_is_run_id_not_lease_token(upload):
    from app.db import SessionLocal
    from app.models import Job

    up = upload()
    run_once(PostgresJobQueue(), mock)
    with SessionLocal() as s:
        job = s.get(Job, up["job_id"])
    assert job.result["extraction_run_id"] == str(job.run_id)
    assert job.lease_token is None or job.result["extraction_run_id"] != str(job.lease_token)
