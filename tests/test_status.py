import pytest
from sqlalchemy import text

from app.claim_status import (
    claim_policy_check_status,
    claim_screen_status,
    document_screen_status,
    policy_check_status,
    processing_status,
)
from app.db import engine
from app.jobs.postgres import PostgresJobQueue
from app.worker.extract import run_once
from app.worker.extract_mock import MockExtractor
from app.worker.extractor import ExtractionError
from tests.conftest import make_pdf

mock = MockExtractor(sleep=lambda _: None)
STAGES = {"id", "created_at", "applicant_id", "program_code", "application", "screen_status", "documents", "policy_check",
          "policy_amount", "hr_decision", "decisions"}


def _claim(client, claim_id):
    return client.get(f"/claims/{claim_id}").json()


def test_queued_document_shows_pending_stages(client, upload):
    up = upload()
    body = _claim(client, up["claim_id"])
    assert set(body) == STAGES
    assert body["screen_status"] == "processing"
    [doc] = body["documents"]
    assert doc["id"] == up["document_id"]
    assert doc["processing"]["job_id"] == up["job_id"]
    assert doc["processing"]["status"] == "queued" and doc["processing"]["error"] is None
    assert doc["reading"] == {"status": "pending"}
    assert doc["authenticity"] == {"status": "pending"}
    assert body["policy_check"] == {"status": "pending"}
    assert body["hr_decision"] == {"status": "pending"}


def test_claim_without_documents(client):
    claim_id = client.post("/claims").json()["id"]
    body = _claim(client, claim_id)
    assert body["screen_status"] == "no_documents" and body["documents"] == []


def test_missing_claim_is_404(client):
    assert client.get("/claims/999999").status_code == 404


def test_completed_reading_uses_document_ai_names(client, upload):
    up = upload()
    run_once(PostgresJobQueue(), mock)
    body = _claim(client, up["claim_id"])
    [doc] = body["documents"]
    reading = doc["reading"]
    assert doc["processing"]["status"] == "succeeded"
    assert reading["status"] == "completed"
    assert (reading["extraction_schema_version"], reading["review_schema_version"]) == (
        "document-result-v1-draft", "document-review-v2-draft")
    assert reading["document_ai_version"] == "mock" and reading["reused"] is False
    assert reading["followup"]["action"] == "ready_for_policy_check"
    contract = {"extracted", "not_found", "needs_review", "conflict", "unreadable", "not_present", "not_in_template"}
    assert {f["status"] for f in reading["fields"].values()} <= contract
    assert doc["authenticity"] == {"status": "not_checked"}
    # ready_for_policy_check waits for review-worker (tests/test_review_worker.py covers the rest).
    assert doc["screen_status"] == body["screen_status"] == "processing"
    assert doc["policy_check"]["status"] == body["policy_check"]["status"] == "pending"


def test_reupload_candidate(client, upload):
    up = upload(make_pdf(marker="MOCK-UNREADABLE"))
    run_once(PostgresJobQueue(), mock)
    body = _claim(client, up["claim_id"])
    [doc] = body["documents"]
    assert body["screen_status"] == doc["screen_status"] == "reupload_candidate"
    assert doc["reading"]["followup"]["action"] == "reject_and_request_reupload"
    assert doc["reading"]["fields"]["school_name"]["status"] == "not_found"
    assert body["hr_decision"] == {"status": "pending"}


class Failing:
    version = "mock"

    def __init__(self, code):
        self.code = code

    def extract(self, *a, **k):
        raise ExtractionError(self.code, "boom")


@pytest.mark.parametrize(("code", "category"), [("PAGE_LIMIT_EXCEEDED", "input"), ("MODEL_FILES_MISSING", "system")])
def test_failed_processing_is_system_failure_not_rejection(client, upload, code, category):
    up = upload()
    run_once(PostgresJobQueue(), Failing(code))
    body = _claim(client, up["claim_id"])
    [doc] = body["documents"]
    assert body["screen_status"] == doc["screen_status"] == "system_failed"
    assert doc["processing"]["status"] == "failed"
    assert doc["processing"]["error"] == {"code": code, "category": category}
    assert doc["reading"] == {"status": "not_available"}
    assert body["policy_check"] == {"status": "not_available"}
    assert body["hr_decision"] == {"status": "pending"}
    assert "boom" not in str(body)  # error messages stay in the DB and logs


def test_retry_wait_is_still_processing(client, upload):
    up = upload()
    run_once(PostgresJobQueue(), Failing("OCR_EXECUTION_FAILED"))
    [doc] = _claim(client, up["claim_id"])["documents"]
    assert doc["screen_status"] == "processing"
    assert doc["processing"]["status"] == "retry_wait"
    assert doc["processing"]["error"] == {"code": "OCR_EXECUTION_FAILED", "category": "system"}


def test_requeued_document_hides_older_result(client, upload):
    up = upload()
    run_once(PostgresJobQueue(), mock)
    with engine.begin() as conn:  # e.g. an operator re-runs extraction
        conn.execute(text("INSERT INTO jobs (kind, document_id, status, attempt_count, max_attempts, input_sha256)"
                          " VALUES ('extract', :d, 'queued', 0, 3, :s)"), {"d": up["document_id"], "s": up["sha256"]})
    [doc] = _claim(client, up["claim_id"])["documents"]
    assert doc["reading"] == {"status": "pending"} and doc["screen_status"] == "processing"


@pytest.mark.parametrize(
    ("job_status", "attempts", "expected"),
    [("queued", 0, "queued"), ("queued", 1, "retry_wait"), ("running", 1, "running"),
     ("succeeded", 1, "succeeded"), ("failed", 1, "failed"), ("dead", 3, "failed")],
)
def test_processing_status(job_status, attempts, expected):
    assert processing_status(job_status, attempts) == expected


@pytest.mark.parametrize(
    ("processing", "action", "policy", "expected"),
    [
        ("queued", None, "pending", "processing"),
        ("retry_wait", None, "pending", "processing"),
        ("running", None, "pending", "processing"),
        ("failed", None, "not_available", "system_failed"),
        ("succeeded", "ready_for_policy_check", "pending", "processing"),
        ("succeeded", "ready_for_policy_check", "running", "processing"),
        ("succeeded", "ready_for_policy_check", "completed", "hr_review"),
        ("succeeded", "ready_for_policy_check", "failed", "system_failed"),
        # HR sees these right away; the policy check result is added when it is done.
        ("succeeded", "hr_review", "pending", "hr_review"),
        ("succeeded", "hr_review", "failed", "hr_review"),
        ("succeeded", "reject_and_request_reupload", "pending", "reupload_candidate"),
        ("succeeded", "reject_and_request_reupload", "completed", "reupload_candidate"),
    ],
)
def test_document_screen_status(processing, action, policy, expected):
    assert document_screen_status(processing, action, policy) == expected


@pytest.mark.parametrize(
    ("processing", "review_job", "has_result", "expected"),
    [
        ("failed", None, False, "not_available"),
        ("queued", None, False, "pending"),
        # Read before its program had a policy: no review job will come (#122).
        ("succeeded", None, False, "not_available"),
        ("succeeded", "queued", False, "pending"),
        ("succeeded", "running", False, "running"),
        ("succeeded", "failed", False, "failed"),
        ("succeeded", "dead", False, "failed"),
        ("succeeded", "succeeded", True, "completed"),
        ("succeeded", "succeeded", False, "not_available"),
    ],
)
def test_policy_check_status(processing, review_job, has_result, expected):
    assert policy_check_status(processing, review_job, has_result) == expected


@pytest.mark.parametrize(
    ("docs", "expected"),
    [
        ([], "pending"),
        (["not_available"], "not_available"),
        (["completed", "not_available"], "completed"),
        (["completed", "pending"], "pending"),
        (["pending", "running"], "running"),
        (["running", "failed", "completed"], "failed"),
    ],
)
def test_claim_policy_check_status(docs, expected):
    assert claim_policy_check_status(docs) == expected


@pytest.mark.parametrize(
    ("docs", "expected"),
    [
        ([], "no_documents"),
        (["hr_review"], "hr_review"),
        (["hr_review", "reupload_candidate"], "reupload_candidate"),
        (["reupload_candidate", "processing"], "processing"),
        (["processing", "system_failed", "hr_review"], "system_failed"),
    ],
)
def test_claim_screen_status(docs, expected):
    assert claim_screen_status(docs) == expected


def test_legacy_succeeded_job_without_result_row_is_not_available(client, upload):
    # A spike-era job: succeeded with a v0 mock result in jobs.result and no extraction_results row
    # (not migrated). GET must not fail and must not pretend reading is still coming.
    up = upload()
    with engine.begin() as conn:
        conn.execute(text(
            "UPDATE jobs SET status = 'succeeded', attempt_count = 1, "
            "result = CAST(:r AS jsonb) WHERE id = :id"
        ), {"id": up["job_id"], "r": '{"schema_version": "document-result-v0-draft", "fields": {}}'})
    r = client.get(f"/claims/{up['claim_id']}")
    assert r.status_code == 200
    [doc] = r.json()["documents"]
    assert doc["processing"]["status"] == "succeeded"
    assert doc["reading"] == {"status": "not_available"}
    assert doc["authenticity"] == {"status": "not_available"}
