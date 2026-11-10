from app.jobs.postgres import PostgresJobQueue
from app.worker.ai_mock import MockAiClient
from app.worker.runner import run_once

no_sleep = MockAiClient(sleep=lambda _: None)


def test_worker_stores_mock_result_visible_in_status_api(client, upload):
    up = upload()
    assert run_once(PostgresJobQueue(), no_sleep) is True
    assert run_once(PostgresJobQueue(), no_sleep) is False

    job = client.get(f"/claims/{up['claim_id']}").json()["documents"][0]["job"]
    assert job["status"] == "succeeded"
    result = job["result"]
    assert result["document_type"] == "TUITION_PAYMENT_CERT"
    by_name = {f["name"]: f for f in result["fields"]}
    # 0원 is a read value, not BLANK/MISSING.
    assert (by_name["scholarship_amount"]["value"], by_name["scholarship_amount"]["read_status"]) == (0, "READ")
    assert {f["read_status"] for f in result["fields"]} == {"READ", "BLANK", "UNREADABLE", "MISSING"}


class FlakyAi:
    def extract(self, *, document_id, content):
        raise TimeoutError("ai timeout")


def test_ai_error_requeues(client, upload):
    up = upload()
    run_once(PostgresJobQueue(), FlakyAi())
    job = client.get(f"/claims/{up['claim_id']}").json()["documents"][0]["job"]
    assert job["status"] == "queued"
    assert job["attempt_count"] == 1
    assert job["last_error"] == "TimeoutError: ai timeout"


def test_missing_file_is_permanent_failure(client, upload, tmp_upload_dir):
    up = upload()
    for f in tmp_upload_dir.rglob("*"):
        if f.is_file():
            f.unlink()
    run_once(PostgresJobQueue(), no_sleep)
    job = client.get(f"/claims/{up['claim_id']}").json()["documents"][0]["job"]
    assert job["status"] == "failed"
    assert job["last_error"] == "file not found"
