import pytest
from sqlalchemy import text

from app.claim_status import claim_status
from app.db import engine
from app.jobs.postgres import PostgresJobQueue
from app.worker.extract import run_once
from app.worker.extract_mock import MockExtractor
from app.worker.extractor import ExtractionError

mock = MockExtractor(sleep=lambda _: None)


def test_claim_status_shows_status_and_detail(client, upload):
    up = upload()
    body = client.get(f"/claims/{up['claim_id']}").json()
    assert set(body) == {"id", "status", "created_at", "detail"}
    assert body["status"] == "analyzing"
    [doc] = body["detail"]["documents"]
    assert doc["id"] == up["document_id"]
    assert doc["jobs"]["extract"]["id"] == up["job_id"]
    assert doc["jobs"]["extract"]["status"] == "queued"


def test_claim_without_documents_is_submitted(client):
    claim_id = client.post("/claims").json()["id"]
    body = client.get(f"/claims/{claim_id}").json()
    assert body["status"] == "submitted"
    assert body["detail"]["documents"] == []


def test_missing_claim_is_404(client):
    assert client.get("/claims/999999").status_code == 404


def _status(client, claim_id):
    return client.get(f"/claims/{claim_id}").json()["status"]


def test_status_follows_jobs_through_pipeline(client, upload):
    up = upload()
    run_once(PostgresJobQueue(), mock)  # extract succeeded, review queued
    assert _status(client, up["claim_id"]) == "analyzing"
    with engine.begin() as conn:  # no review-worker yet: finish review by hand
        conn.execute(text("UPDATE jobs SET status = 'succeeded' WHERE kind = 'review'"))
    assert _status(client, up["claim_id"]) == "hr_review"


class InputError:
    version = "mock"

    def extract(self, path, *, document_id, extraction_run_id):
        raise ExtractionError("PAGE_LIMIT_EXCEEDED", "too many pages")


def test_failed_job_makes_claim_failed(client, upload):
    up = upload()
    run_once(PostgresJobQueue(), InputError())
    assert _status(client, up["claim_id"]) == "failed"


@pytest.mark.parametrize(
    ("docs", "expected"),
    [
        ([], "submitted"),
        ([{}], "analyzing"),
        ([{"extract": "queued"}], "analyzing"),  # also covers waiting for retry
        ([{"extract": "running"}], "analyzing"),
        ([{"extract": "succeeded", "review": "queued"}], "analyzing"),
        ([{"extract": "succeeded", "review": "succeeded"}], "hr_review"),
        ([{"extract": "succeeded", "review": "succeeded"}, {"extract": "running"}], "analyzing"),
        ([{"extract": "succeeded", "review": "succeeded"}, {"extract": "dead"}], "failed"),
        ([{"extract": "succeeded", "review": "failed"}], "failed"),
    ],
)
def test_claim_status_rules(docs, expected):
    assert claim_status(docs) == expected
