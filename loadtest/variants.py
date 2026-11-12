"""EXPERIMENTAL claim variants for E2 (why FOR UPDATE SKIP LOCKED). NOT used by the app.

Each variant subclasses the real PostgresJobQueue and replaces only how the queued job is picked
and locked. enqueue / complete / fail are inherited unchanged, and the reaping of exhausted
leases (_REAP_EXHAUSTED) still runs once per claim() call, so only the locking strategy differs.
The expired-lease fallback (_CLAIM_EXPIRED) is left out of (c) and (d): it only matters when the
queue is empty.

  skip_locked  (a) the app's PostgresJobQueue itself: FOR UPDATE SKIP LOCKED LIMIT 1
  for_update   (b) FOR UPDATE LIMIT 1: a worker waits for rows another worker has locked
  optimistic   (c) SELECT ... LIMIT 1 without a lock, then UPDATE ... WHERE id = :id AND status = 'queued';
               when that updates 0 rows another worker won the race and the attempt is repeated
  unguarded    (d) CONTROL ONLY: like (c) but the UPDATE has no status check. It is wrong on purpose,
               to show that the correctness check in loadtest.run does detect duplicate processing.
"""

from __future__ import annotations

import uuid

from sqlalchemy import text

from app import error_codes
from app.jobs import postgres as pg
from app.jobs.base import ClaimedJob
from app.jobs.postgres import PostgresJobQueue

_BLOCKING = pg._CLAIM_QUEUED.text.replace("FOR UPDATE SKIP LOCKED", "FOR UPDATE")
assert _BLOCKING != pg._CLAIM_QUEUED.text and "SKIP LOCKED" not in _BLOCKING, "app SQL changed; update variants.py"
_CLAIM_FOR_UPDATE = text(_BLOCKING)

_PEEK = text("""
SELECT id FROM jobs
WHERE status = 'queued' AND kind = :kind AND next_retry_at <= now()
ORDER BY next_retry_at, id
LIMIT 1""")

_GUARD = "WHERE j.id = next.id"
assert _GUARD in pg._TAKE, "app SQL changed; update variants.py"
_NEXT = "WITH next AS (SELECT id, next_retry_at AS ready_at FROM jobs WHERE id = :id)\n"
_TAKE_GUARDED = text(_NEXT + pg._TAKE.replace(_GUARD, _GUARD + " AND j.status = 'queued'"))
_TAKE_UNGUARDED = text(_NEXT + pg._TAKE)


class ForUpdateQueue(PostgresJobQueue):
    last_retries = 0

    def claim(self, *, kind: str, lease_seconds: int) -> ClaimedJob | None:
        params = {"kind": kind, "token": uuid.uuid4(), "run_id": uuid.uuid4(), "lease_seconds": lease_seconds}
        with self._sessions() as session, session.begin():
            session.execute(pg._REAP_EXHAUSTED, {"kind": kind, "code": error_codes.LEASE_EXPIRED})
            row = session.execute(_CLAIM_FOR_UPDATE, params).first()
            if row is None:
                row = session.execute(pg._CLAIM_EXPIRED, params).first()
        return ClaimedJob(**row._mapping) if row else None


class _PeekThenUpdate(PostgresJobQueue):
    take = _TAKE_GUARDED
    last_retries = 0

    def claim(self, *, kind: str, lease_seconds: int) -> ClaimedJob | None:
        misses = 0
        first = True
        while True:
            params = {"kind": kind, "token": uuid.uuid4(), "run_id": uuid.uuid4(), "lease_seconds": lease_seconds}
            with self._sessions() as session, session.begin():
                if first:
                    session.execute(pg._REAP_EXHAUSTED, {"kind": kind, "code": error_codes.LEASE_EXPIRED})
                    first = False
                job_id = session.execute(_PEEK, params).scalar_one_or_none()
                if job_id is None:
                    self.last_retries = misses
                    return None
                row = session.execute(self.take, {**params, "id": job_id}).first()
            if row is not None:
                self.last_retries = misses
                return ClaimedJob(**row._mapping)
            misses += 1  # someone else took it first: look again


class OptimisticQueue(_PeekThenUpdate):
    take = _TAKE_GUARDED


class UnguardedQueue(_PeekThenUpdate):
    take = _TAKE_UNGUARDED


class SkipLockedQueue(PostgresJobQueue):
    """(a) The app's queue, unchanged. Only adds the attribute the worker reads."""

    last_retries = 0


VARIANTS = {
    "skip_locked": SkipLockedQueue,
    "for_update": ForUpdateQueue,
    "optimistic": OptimisticQueue,
    "unguarded": UnguardedQueue,
}


def make(name: str) -> PostgresJobQueue:
    return VARIANTS[name]()
