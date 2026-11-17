"""Saving a result can fail in the DB. The job must not stay `running`, and no log line may carry
the failed values (OCR text, file names): only codes, SQLSTATE, exception types and job ids."""

import json
import logging

import pytest
from sqlalchemy.exc import OperationalError

from app.config import settings
from app.jobs import kinds
from app.jobs.postgres import PostgresJobQueue
from app.worker import job_log
from app.worker.extract import run_once
from app.worker.loop import JobCrashed, run_step
from tests.test_worker import FailingExtractor, Mutating, _job, _jobs, _results

SECRET = "PRIVATE-OCR-TEXT-HONG"  # ASCII: non-ASCII text shows up escaped in messages


@pytest.fixture
def events(monkeypatch):
    got = []
    monkeypatch.setattr(job_log, "emit", lambda event, *, warning=False: got.append(event))
    return got


def _with_nul(result):
    # Postgres JSONB rejects \u0000; its error CONTEXT quotes the JSON text just before it.
    result["extraction"]["evidence"][0]["text"] = SECRET + "\x00tail"


def test_nul_in_ocr_text_fails_the_job_at_once_without_logging_the_text(client, upload, caplog, events):
    up = upload()
    with caplog.at_level(logging.DEBUG):
        assert run_once(PostgresJobQueue(), Mutating(_with_nul)) is True  # handled, not raised

    job = _job(up["job_id"])
    assert (job.status, job.attempt_count) == ("failed", 1)  # not left running, not retried
    assert (job.last_error_code, job.last_error) == ("RESULT_SAVE_FAILED", "RESULT_SAVE_FAILED")
    assert _results() == [] and _jobs(kinds.REVIEW) == []  # rolled back, nothing saved
    assert "sqlstate=22" in caplog.text and "retry=False" in caplog.text
    assert SECRET not in caplog.text and "tail" not in caplog.text
    [e] = events
    assert (e["outcome"], e["error_code"]) == ("failed", "RESULT_SAVE_FAILED")
    assert SECRET not in json.dumps(e)

    doc = client.get(f"/claims/{up['claim_id']}").json()["documents"][0]
    assert doc["screen_status"] == "system_failed"
    assert doc["processing"]["error"] == {"code": "RESULT_SAVE_FAILED", "category": "system"}


def test_the_nul_result_is_not_altered_to_fit(upload, monkeypatch):
    # The save must fail with the NUL in it; BE does not strip it from document-ai's output.
    seen = []
    original = PostgresJobQueue.complete

    def spy(self, job_id, lease_token, result, *, then=(), records=()):
        seen.extend(r.extraction["evidence"][0]["text"] for r in records)
        return original(self, job_id, lease_token, result, then=then, records=records)

    monkeypatch.setattr(PostgresJobQueue, "complete", spy)
    upload()
    run_once(PostgresJobQueue(), Mutating(_with_nul))
    assert seen == [SECRET + "\x00tail"]


def test_other_db_errors_on_save_are_retried(upload, monkeypatch, caplog):
    def lost_connection(self, *args, **kwargs):
        raise OperationalError("INSERT INTO extraction_results ...", {"v": SECRET},
                               Exception(f"server closed the connection unexpectedly {SECRET}"))

    monkeypatch.setattr(PostgresJobQueue, "complete", lost_connection)
    up = upload()
    with caplog.at_level(logging.DEBUG):
        run_once(PostgresJobQueue(), Mutating(lambda r: None))
    job = _job(up["job_id"])
    assert (job.status, job.last_error_code) == ("queued", "RESULT_SAVE_FAILED")  # retry with backoff
    assert "retry=True" in caplog.text and SECRET not in caplog.text


def test_unexpected_error_after_claim_carries_the_job_id(upload, monkeypatch):
    def db_down(self, *args, **kwargs):
        raise RuntimeError(f"cannot record failure {SECRET}")

    monkeypatch.setattr(PostgresJobQueue, "fail", db_down)
    up = upload()
    with pytest.raises(JobCrashed) as e:
        run_once(PostgresJobQueue(), FailingExtractor("OCR_EXECUTION_FAILED"))
    assert e.value.job_id == up["job_id"] and isinstance(e.value.__cause__, RuntimeError)


def _crash(job_id=None):
    def step():
        try:
            raise ValueError(f"value from OCR {SECRET}")
        except ValueError as cause:
            if job_id is None:
                raise
            raise JobCrashed(job_id) from cause
    return step


@pytest.mark.parametrize("job_id,expected", [(7, "job_id=7 type=ValueError"), (None, "loop error type=ValueError")])
def test_loop_logs_type_and_job_id_only(caplog, monkeypatch, job_id, expected):
    monkeypatch.setattr(settings, "log_tracebacks", False)
    with caplog.at_level(logging.DEBUG):
        assert run_step("extract-worker", _crash(job_id)) is False
    assert expected in caplog.text
    assert SECRET not in caplog.text and "Traceback" not in caplog.text


def test_loop_logs_traceback_only_when_debug_setting_is_on(caplog, monkeypatch):
    monkeypatch.setattr(settings, "log_tracebacks", True)
    with caplog.at_level(logging.DEBUG):
        run_step("extract-worker", _crash(7))
    assert "Traceback" in caplog.text and SECRET in caplog.text


# --- Preparing the record before complete(): exceptions there must end as a failed job, not a crash ---

def _lone_surrogate(result):
    # json.dumps(ensure_ascii=False) keeps it; .encode() for the review job hash then raises.
    result["extraction"]["evidence"][0]["text"] = SECRET + "\ud800tail"


def test_unencodable_text_fails_the_job_at_once_before_saving(client, upload, caplog, events):
    up = upload()
    with caplog.at_level(logging.DEBUG):
        assert run_once(PostgresJobQueue(), Mutating(_lone_surrogate)) is True  # handled, not raised

    job = _job(up["job_id"])
    assert (job.status, job.attempt_count) == ("failed", 1)  # not left running, not retried
    assert (job.last_error_code, job.last_error) == ("RESULT_SAVE_FAILED", "RESULT_SAVE_FAILED")
    assert _results() == [] and _jobs(kinds.REVIEW) == []
    assert "UnicodeEncodeError" in caplog.text and "retry=False" in caplog.text
    assert SECRET not in caplog.text and "tail" not in caplog.text and "ud800" not in caplog.text.lower()
    [e] = events
    assert (e["outcome"], e["error_code"]) == ("failed", "RESULT_SAVE_FAILED")
    assert SECRET not in json.dumps(e)

    doc = client.get(f"/claims/{up['claim_id']}").json()["documents"][0]
    assert doc["screen_status"] == "system_failed"
    assert doc["processing"]["error"] == {"code": "RESULT_SAVE_FAILED", "category": "system"}


def test_record_building_error_also_fails_the_job_at_once(upload, monkeypatch, caplog):
    # Any exception while building the record/summary/hash is the same input every attempt.
    import app.worker.extract as extract

    def broken(extraction, review):
        raise KeyError(f"missing {SECRET}")

    monkeypatch.setattr(extract, "bundle_sha256", broken)
    up = upload()
    with caplog.at_level(logging.DEBUG):
        assert run_once(PostgresJobQueue(), Mutating(lambda r: None)) is True
    job = _job(up["job_id"])
    assert (job.status, job.last_error_code) == ("failed", "RESULT_SAVE_FAILED")
    assert "KeyError" in caplog.text and SECRET not in caplog.text
