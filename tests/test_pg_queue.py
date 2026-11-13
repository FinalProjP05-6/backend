import uuid

from sqlalchemy import text

from app.db import SessionLocal, engine
from app.jobs import kinds
from app.jobs.base import NewJob
from app.jobs.postgres import PostgresJobQueue
from app.models import Job

queue = PostgresJobQueue()


def _job(job_id: int) -> Job:
    with SessionLocal() as s:
        return s.get(Job, job_id)


def test_claim_takes_queued_job_and_sets_lease(upload):
    up = upload()
    claimed = queue.claim(kind=kinds.EXTRACT, lease_seconds=60)
    assert claimed.id == up["job_id"]
    job = _job(claimed.id)
    assert job.status == "running"
    assert job.attempt_count == 1
    assert job.lease_token == claimed.lease_token
    assert job.lease_expires_at is not None
    assert queue.claim(kind=kinds.EXTRACT, lease_seconds=60) is None


def test_skip_locked_skips_row_locked_by_another_transaction(upload):
    first, second = upload()["job_id"], upload()["job_id"]
    with engine.connect() as other:
        other.begin()
        other.execute(text("SELECT id FROM jobs WHERE id = :id FOR UPDATE"), {"id": first})
        # Without SKIP LOCKED this would block until `other` commits.
        claimed = queue.claim(kind=kinds.EXTRACT, lease_seconds=60)
        other.rollback()
    assert claimed.id == second


def test_complete_requires_matching_lease(upload):
    upload()
    claimed = queue.claim(kind=kinds.EXTRACT, lease_seconds=60)
    assert queue.complete(claimed.id, uuid.uuid4(), {"x": 1}) is False
    assert _job(claimed.id).status == "running"
    assert queue.complete(claimed.id, claimed.lease_token, {"x": 1}) is True
    job = _job(claimed.id)
    assert job.status == "succeeded" and job.result == {"x": 1}
    # A second completion (duplicate run) is not applied.
    assert queue.complete(claimed.id, claimed.lease_token, {"x": 2}) is False
    assert _job(claimed.id).result == {"x": 1}


def _expire_lease(job_id: int) -> None:
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET lease_expires_at = now() - interval '1 second' WHERE id = :id"), {"id": job_id})


def test_expired_lease_is_reclaimed_and_old_worker_loses(upload):
    upload()
    old = queue.claim(kind=kinds.EXTRACT, lease_seconds=60)
    _expire_lease(old.id)
    new = queue.claim(kind=kinds.EXTRACT, lease_seconds=60)
    assert new.id == old.id
    assert new.lease_token != old.lease_token
    assert new.attempt_count == 2
    assert queue.complete(old.id, old.lease_token, {"from": "old"}) is False
    assert queue.complete(new.id, new.lease_token, {"from": "new"}) is True
    assert _job(new.id).result == {"from": "new"}


def test_fail_requeues_with_backoff_then_dead(upload):
    upload()
    claimed = queue.claim(kind=kinds.EXTRACT, lease_seconds=60)
    assert queue.fail(claimed.id, claimed.lease_token, error="boom", code="EXTRACTION_FAILED") == "queued"
    job = _job(claimed.id)
    assert job.last_error == "boom" and job.lease_token is None
    # Not due yet because of backoff.
    assert queue.claim(kind=kinds.EXTRACT, lease_seconds=60) is None

    for expected in ("queued", "dead"):
        with engine.begin() as conn:
            conn.execute(text("UPDATE jobs SET next_retry_at = now() WHERE id = :id"), {"id": claimed.id})
        again = queue.claim(kind=kinds.EXTRACT, lease_seconds=60)
        assert queue.fail(again.id, again.lease_token, error="boom", code="EXTRACTION_FAILED") == expected
    assert _job(claimed.id).attempt_count == 3


def test_non_retryable_failure_is_failed(upload):
    upload()
    claimed = queue.claim(kind=kinds.EXTRACT, lease_seconds=60)
    assert queue.fail(claimed.id, claimed.lease_token, error="bad input", code="EXTRACTION_FAILED", retryable=False) == "failed"


def test_expired_lease_after_max_attempts_goes_dead(upload):
    up = upload()
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET max_attempts = 1 WHERE id = :id"), {"id": up["job_id"]})
    claimed = queue.claim(kind=kinds.EXTRACT, lease_seconds=60)
    _expire_lease(claimed.id)
    assert queue.claim(kind=kinds.EXTRACT, lease_seconds=60) is None
    job = _job(claimed.id)
    assert job.status == "dead"


def test_claim_only_takes_requested_kind(upload):
    upload()
    assert queue.claim(kind=kinds.REVIEW, lease_seconds=60) is None
    assert queue.claim(kind=kinds.EXTRACT, lease_seconds=60) is not None


def test_complete_registers_follow_up_only_when_lease_matches(upload):
    up = upload()
    claimed = queue.claim(kind=kinds.EXTRACT, lease_seconds=60)
    review = NewJob(kind=kinds.REVIEW, document_id=up["document_id"], input_sha256="r" * 64)

    assert queue.complete(claimed.id, uuid.uuid4(), {"x": 1}, then=[review]) is False
    assert queue.claim(kind=kinds.REVIEW, lease_seconds=60) is None

    assert queue.complete(claimed.id, claimed.lease_token, {"x": 1}, then=[review]) is True
    follow = queue.claim(kind=kinds.REVIEW, lease_seconds=60)
    assert follow.document_id == up["document_id"] and follow.input_sha256 == "r" * 64


def test_running_lease_partial_index_exists():
    # claim() looks up running jobs by (kind, lease_expires_at); without this index it scans the whole table.
    with engine.connect() as conn:
        indexdef = conn.scalar(text("SELECT indexdef FROM pg_indexes WHERE tablename = 'jobs' AND indexname = 'ix_jobs_running_lease'"))
    assert indexdef is not None
    assert "(kind, lease_expires_at)" in indexdef
    assert "status" in indexdef.split("WHERE", 1)[1] and "running" in indexdef.split("WHERE", 1)[1]
