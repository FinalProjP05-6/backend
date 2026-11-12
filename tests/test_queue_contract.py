"""The same JobQueue contract, run against both implementations."""

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from app.db import SessionLocal, engine
from app.jobs import kinds
from app.jobs.base import NewJob
from app.jobs.memory import MemoryJobQueue
from app.jobs.postgres import PostgresJobQueue


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 11, 10, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now


class PgHarness:
    def __init__(self) -> None:
        self.queue = PostgresJobQueue()

    def enqueue(self, document_id: int, kind: str = kinds.EXTRACT) -> int:
        with SessionLocal() as s:
            job_id = self.queue.enqueue(s, kind=kind, document_id=document_id, input_sha256="s" * 64)
            s.commit()
        return job_id

    def _exec(self, sql: str, job_id: int) -> None:
        with engine.begin() as conn:
            conn.execute(text(sql), {"id": job_id})

    def expire_lease(self, job_id: int) -> None:
        self._exec("UPDATE jobs SET lease_expires_at = now() - interval '1 second' WHERE id = :id", job_id)

    def make_due(self, job_id: int) -> None:
        self._exec("UPDATE jobs SET next_retry_at = now() WHERE id = :id", job_id)

    def backdate(self, job_id: int, *, created: int, ready: int) -> None:
        with engine.begin() as conn:
            conn.execute(text(
                "UPDATE jobs SET created_at = now() - :c * interval '1 second', "
                "next_retry_at = now() - :r * interval '1 second' WHERE id = :id"
            ), {"id": job_id, "c": created, "r": ready})


class MemoryHarness:
    def __init__(self) -> None:
        self.clock = FakeClock()
        self.queue = MemoryJobQueue(clock=self.clock)

    def enqueue(self, document_id: int, kind: str = kinds.EXTRACT) -> int:
        return self.queue.enqueue(None, kind=kind, document_id=document_id, input_sha256="s" * 64)

    def expire_lease(self, job_id: int) -> None:
        self.queue.jobs[job_id].lease_expires_at = self.clock.now - timedelta(seconds=1)

    def make_due(self, job_id: int) -> None:
        self.queue.jobs[job_id].next_retry_at = self.clock.now

    def backdate(self, job_id: int, *, created: int, ready: int) -> None:
        job = self.queue.jobs[job_id]
        job.created_at = self.clock.now - timedelta(seconds=created)
        job.next_retry_at = self.clock.now - timedelta(seconds=ready)


@pytest.fixture(params=["postgres", "memory"])
def h(request, upload):
    harness = PgHarness() if request.param == "postgres" else MemoryHarness()
    harness.document_id = upload()["document_id"]  # real row so the Postgres FK holds
    if request.param == "postgres":
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM jobs"))  # drop the job the upload created
    return harness


def test_claim_by_kind_and_lease(h):
    job_id = h.enqueue(h.document_id)
    assert h.queue.claim(kind=kinds.REVIEW, lease_seconds=60) is None
    c = h.queue.claim(kind=kinds.EXTRACT, lease_seconds=60)
    assert (c.id, c.attempt_count) == (job_id, 1)
    assert h.queue.claim(kind=kinds.EXTRACT, lease_seconds=60) is None


def test_complete_needs_matching_lease_and_registers_follow_up(h):
    h.enqueue(h.document_id)
    c = h.queue.claim(kind=kinds.EXTRACT, lease_seconds=60)
    review = NewJob(kinds.REVIEW, h.document_id, "r" * 64)
    assert h.queue.complete(c.id, uuid.uuid4(), {}, then=[review]) is False
    assert h.queue.claim(kind=kinds.REVIEW, lease_seconds=60) is None
    assert h.queue.complete(c.id, c.lease_token, {"ok": 1}, then=[review]) is True
    assert h.queue.complete(c.id, c.lease_token, {"ok": 2}) is False
    assert h.queue.claim(kind=kinds.REVIEW, lease_seconds=60).input_sha256 == "r" * 64


def test_expired_lease_is_reclaimed(h):
    h.enqueue(h.document_id)
    old = h.queue.claim(kind=kinds.EXTRACT, lease_seconds=60)
    h.expire_lease(old.id)
    new = h.queue.claim(kind=kinds.EXTRACT, lease_seconds=60)
    assert (new.id, new.attempt_count) == (old.id, 2)
    assert new.run_id != old.run_id and new.run_id != new.lease_token
    assert h.queue.complete(old.id, old.lease_token, {}) is False
    assert h.queue.complete(new.id, new.lease_token, {}) is True


def test_fail_backoff_then_dead_and_non_retryable(h):
    job_id = h.enqueue(h.document_id)
    c = h.queue.claim(kind=kinds.EXTRACT, lease_seconds=60)
    assert h.queue.fail(c.id, c.lease_token, error="boom", code="EXTRACTION_FAILED") == "queued"
    assert h.queue.claim(kind=kinds.EXTRACT, lease_seconds=60) is None  # backoff
    for expected in ("queued", "dead"):
        h.make_due(job_id)
        c = h.queue.claim(kind=kinds.EXTRACT, lease_seconds=60)
        assert h.queue.fail(c.id, c.lease_token, error="boom", code="EXTRACTION_FAILED") == expected

    h.enqueue(h.document_id)
    c = h.queue.claim(kind=kinds.EXTRACT, lease_seconds=60)
    assert h.queue.fail(c.id, c.lease_token, error="bad", code="EXTRACTION_FAILED", retryable=False) == "failed"
    assert h.queue.fail(c.id, c.lease_token, error="again", code="EXTRACTION_FAILED") is None


def test_claim_reports_queue_wait_and_time_since_enqueue(h):
    # Enqueued 10s ago, runnable (next_retry_at) since 4s ago, e.g. after a retry backoff.
    job_id = h.enqueue(h.document_id)
    h.backdate(job_id, created=10, ready=4)
    c = h.queue.claim(kind=kinds.EXTRACT, lease_seconds=60)
    assert c.queue_wait_seconds == pytest.approx(4, abs=1)
    assert c.since_enqueue_seconds == pytest.approx(10, abs=1)
