"""Swap the Postgres queue for MemoryJobQueue without touching business code:
the upload API gets it through dependency_overrides, the worker through run_once's argument.

Known gap: MemoryJobQueue keeps complete(records=...) in `queue.records` only, while the worker
looks up reusable results in the DB (extraction_results). So with this queue a same-hash document
is extracted again instead of reused. Production uses PostgresJobQueue (app/deps.py), and reuse is
tested against the DB in tests/test_worker.py (test_same_file_and_version_is_reused_..., test_bad_stored_result_...)."""

from sqlalchemy.orm import Session

from app.deps import get_job_queue
from app.jobs import kinds
from app.jobs.memory import MemoryJobQueue
from app.main import app
from app.worker.extract import run_once
from app.worker.extract_mock import MockExtractor
from app.worker.extractor import ExtractionError
from tests.conftest import make_pdf

mock = MockExtractor(sleep=lambda _: None)


def _upload(client, content=None):
    claim_id = client.post("/claims").json()["id"]
    r = client.post(f"/claims/{claim_id}/documents", files={"file": ("a.pdf", content or make_pdf(), "application/pdf")})
    return r


def test_upload_and_extract_with_memory_queue(client):
    queue = MemoryJobQueue()
    app.dependency_overrides[get_job_queue] = lambda: queue

    r = _upload(client)
    assert r.status_code == 202
    job = queue.jobs[r.json()["job_id"]]
    assert (job.kind, job.status) == (kinds.EXTRACT, "queued")

    assert run_once(queue, mock) is True
    assert job.status == "succeeded"
    assert job.result["followup_action"] == "ready_for_policy_check"
    [record] = queue.records  # saved by complete() in the real queue's transaction
    assert record.extraction["schema_version"] == "document-result-v1-draft"
    [review] = [j for j in queue.jobs.values() if j.kind == kinds.REVIEW]
    assert review.status == "queued"
    assert run_once(queue, mock) is False


def test_rejected_upload_leaves_no_memory_job(client):
    queue = MemoryJobQueue()
    app.dependency_overrides[get_job_queue] = lambda: queue
    assert _upload(client, make_pdf(4)).status_code == 422
    assert queue.jobs == {}


def test_failed_db_commit_drops_memory_job(client, monkeypatch):
    """The memory queue follows the API's transaction like an outbox row."""
    queue = MemoryJobQueue()
    app.dependency_overrides[get_job_queue] = lambda: queue
    claim_id = client.post("/claims").json()["id"]

    def broken_commit(self):
        self.rollback()
        raise RuntimeError("commit failed")

    monkeypatch.setattr(Session, "commit", broken_commit)
    client_raise = client.__class__(app, raise_server_exceptions=False)
    r = client_raise.post(f"/claims/{claim_id}/documents", files={"file": ("a.pdf", make_pdf(), "application/pdf")})
    assert r.status_code == 500
    assert queue.jobs == {}


class Flaky:
    version = "mock"

    def extract(self, path, *, document_id, extraction_run_id, scenario_id="tuition"):
        raise ExtractionError("EXTRACTION_FAILED", "boom")


def test_worker_failure_path_with_memory_queue(client):
    queue = MemoryJobQueue()
    app.dependency_overrides[get_job_queue] = lambda: queue
    job_id = _upload(client).json()["job_id"]
    run_once(queue, Flaky())
    job = queue.jobs[job_id]
    assert (job.status, job.attempt_count, job.last_error_code, job.last_error) == ("queued", 1, "EXTRACTION_FAILED", "EXTRACTION_FAILED")
    assert queue.records == []
    assert not any(j.kind == kinds.REVIEW for j in queue.jobs.values())
