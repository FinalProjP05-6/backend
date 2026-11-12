"""When the DB is down, saving the result AND recording the failure can both fail. Nothing can be
written then, so the job stays `running`; these tests pin how it recovers once the lease expires."""

import logging

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.db import engine
from app.jobs import kinds
from app.jobs.postgres import PostgresJobQueue
from app.worker.extract import run_once
from app.worker.loop import JobCrashed, run_step
from tests.test_worker import Mutating, _job

SECRET = "PRIVATE-OCR-TEXT-HONG"


def _db_down(*_args, **_kwargs):
    raise OperationalError("UPDATE jobs ...", {"v": SECRET}, Exception(f"connection refused {SECRET}"))


@pytest.fixture
def db_down_on_save_and_fail(monkeypatch):
    monkeypatch.setattr(PostgresJobQueue, "complete", _db_down)
    monkeypatch.setattr(PostgresJobQueue, "fail", _db_down)


def _expire_lease(job_id: int) -> None:
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET lease_expires_at = now() - interval '1 second' WHERE id = :id"),
                     {"id": job_id})


def test_fail_error_does_not_stop_the_worker_loop(upload, db_down_on_save_and_fail, caplog):
    up = upload()
    with caplog.at_level(logging.DEBUG):
        # The loop turns it into a log line and reports "no work"; the process keeps running.
        assert run_step("extract-worker", lambda: run_once(PostgresJobQueue(), Mutating(lambda r: None))) is False
    assert "job error" in caplog.text and f"job_id={up['job_id']}" in caplog.text and "type=OperationalError" in caplog.text
    assert SECRET not in caplog.text and "Traceback" not in caplog.text
    job = _job(up["job_id"])
    assert (job.status, job.attempt_count) == ("running", 1)  # nothing could be written


def test_run_once_raises_job_crashed_with_the_job_id(upload, db_down_on_save_and_fail):
    up = upload()
    with pytest.raises(JobCrashed) as e:
        run_once(PostgresJobQueue(), Mutating(lambda r: None))
    assert e.value.job_id == up["job_id"] and isinstance(e.value.__cause__, OperationalError)


def test_job_is_reclaimed_after_lease_expiry_and_succeeds_once_the_db_is_back(upload, monkeypatch):
    up = upload()
    with monkeypatch.context() as m:
        m.setattr(PostgresJobQueue, "complete", _db_down)
        m.setattr(PostgresJobQueue, "fail", _db_down)
        with pytest.raises(JobCrashed):
            run_once(PostgresJobQueue(), Mutating(lambda r: None))
    # Lease still valid: another worker cannot take it yet.
    assert run_once(PostgresJobQueue(), Mutating(lambda r: None)) is False
    assert _job(up["job_id"]).status == "running"

    _expire_lease(up["job_id"])  # i.e. extract_lease_seconds passed
    assert run_once(PostgresJobQueue(), Mutating(lambda r: None)) is True
    job = _job(up["job_id"])
    assert (job.status, job.attempt_count) == ("succeeded", 2)
    assert len(_review_jobs()) == 1


def _review_jobs():
    from tests.test_worker import _jobs

    return _jobs(kinds.REVIEW)


def test_job_ends_dead_with_lease_expired_when_attempts_run_out(client, upload, db_down_on_save_and_fail):
    up = upload()
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET max_attempts = 2 WHERE id = :id"), {"id": up["job_id"]})
    for attempt in (1, 2):  # DB stays down for every attempt
        with pytest.raises(JobCrashed):
            run_once(PostgresJobQueue(), Mutating(lambda r: None))
        assert _job(up["job_id"]).attempt_count == attempt
        _expire_lease(up["job_id"])

    # attempts used up: the next claim reaps it instead of handing it out again
    assert run_once(PostgresJobQueue(), Mutating(lambda r: None)) is False
    job = _job(up["job_id"])
    assert (job.status, job.attempt_count) == ("dead", 2)
    assert (job.last_error_code, job.lease_token) == ("LEASE_EXPIRED", None)
    # The applicant/HR screen shows it as a system failure, like any other final failure.
    doc = client.get(f"/claims/{up['claim_id']}").json()["documents"][0]
    assert doc["screen_status"] == "system_failed"
    assert doc["processing"]["status"] == "failed"
    assert doc["processing"]["error"] == {"code": "LEASE_EXPIRED", "category": "system"}
