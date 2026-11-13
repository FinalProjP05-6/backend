"""Shared helpers for the queue load test: DB guard, seeding, monitoring, correctness check.

Everything here talks only to the throwaway `loadtest-db` container (port 25432) and TRUNCATES its
tables. Importing this module points the app at that DB (DATABASE_URL) before `app` is imported.
"""

from __future__ import annotations

import gzip
import hashlib
import math
import os
import re
import subprocess
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any

import psycopg
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "loadtest" / "results"
DB_CONTAINER = "loadtest-db"
LOADTEST_PORT = 25432
LOADTEST_DB_NAME = "loadtest"  # not "app": a mistaken URL must not hit a dev/demo database that shares the port by accident
DB_URL = os.environ.get(
    "LOADTEST_DATABASE_URL", f"postgresql+psycopg://app:loadtest@127.0.0.1:{LOADTEST_PORT}/{LOADTEST_DB_NAME}"
)


def _guard(url: str) -> None:
    u = make_url(url)
    if u.query:
        # e.g. ?dbname=... or ?host=... are passed on to libpq and can override the checked host/port/database
        raise SystemExit(
            f"refusing to run: LOADTEST_DATABASE_URL must not have a query string (found: {', '.join(sorted(u.query))})."
        )
    if u.host not in ("127.0.0.1", "localhost") or u.port != LOADTEST_PORT or u.database != LOADTEST_DB_NAME:
        raise SystemExit(
            f"refusing to run: LOADTEST_DATABASE_URL must point to 127.0.0.1:{LOADTEST_PORT}/{LOADTEST_DB_NAME} "
            f"(the {DB_CONTAINER} container). This tool truncates tables."
        )


_guard(DB_URL)
# app.config reads DATABASE_URL (the environment wins over any .env). Must be set before `import app`.
os.environ["DATABASE_URL"] = DB_URL

from app.jobs.postgres import PostgresJobQueue  # noqa: E402  (after DATABASE_URL is set)

# One CSV line per queue event, written by each worker as it happens (line-buffered, so a
# SIGKILLed worker keeps everything up to its last event).
EVENT_COLS = ["event", "worker", "job_id", "attempt", "epoch", "claim_ms", "since_enqueue_s", "queue_wait_s",
              "retries", "process_s", "complete_ms", "result"]

JOB_COLS = ["job_id", "worker", "attempt", "enqueue_epoch_db", "claim_epoch", "since_enqueue_s", "queue_wait_s",
            "claim_ms", "retries", "process_s", "complete_ms", "complete_result"]

# The driver's own connections are tagged so that the samples count only the workers' connections.
_driver = {"application_name": "loadtest-driver"}
_admin = create_engine(DB_URL, isolation_level="AUTOCOMMIT", pool_size=2, connect_args=_driver)  # TRUNCATE, VACUUM, stats
_seed = create_engine(DB_URL, pool_size=1, connect_args=_driver)  # seeding in ordinary transactions


def pct(xs: list[float], q: float) -> float | None:
    """q-th percentile with linear interpolation (numpy's default method)."""
    if not xs:
        return None
    s = sorted(xs)
    k = (len(s) - 1) * q / 100
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def sha(i: int) -> str:
    return hashlib.sha256(str(i).encode()).hexdigest()


# ---------------------------------------------------------------- DB setup

def reset() -> None:
    with _admin.connect() as c:
        c.execute(text("TRUNCATE jobs, extraction_results, documents, claims RESTART IDENTITY CASCADE"))


def settle() -> None:
    """Fresh statistics and a quiet disk before measuring (what autovacuum/checkpoints would do)."""
    with _admin.connect() as c:
        c.execute(text("VACUUM (ANALYZE) jobs, documents, claims"))
        c.execute(text("CHECKPOINT"))


def create_uploads(n: int, content_types: list[str] | None = None) -> list[int]:
    """n claims with one document each, like n uploads leave behind. Returns document ids in order.
    Placeholder values only: no real file names or contents."""
    types = content_types or ["application/pdf"] * n
    with _seed.begin() as c:
        claim_ids = sorted(
            r[0] for r in c.execute(text("INSERT INTO claims (status) SELECT 'submitted' FROM generate_series(1, :n) RETURNING id"), {"n": n})
        )
        rows = c.execute(
            text("""
            INSERT INTO documents (claim_id, original_filename, content_type, size_bytes, sha256, storage_path)
            SELECT u.claim_id, 'doc', u.ctype, 1000, repeat('0', 64), 'loadtest'
            FROM unnest(CAST(:cids AS bigint[]), CAST(:types AS text[])) AS u(claim_id, ctype)
            RETURNING id, claim_id"""),
            {"cids": claim_ids, "types": types},
        )
        by_claim = {claim: doc for doc, claim in rows}
    return [by_claim[cid] for cid in claim_ids]


def enqueue_jobs(doc_ids: list[int]) -> list[int]:
    """Register one extract job per document with the app's own PostgresJobQueue.enqueue, in one
    transaction (so they all share created_at, like a burst of uploads)."""
    from sqlalchemy.orm import Session

    queue = PostgresJobQueue()
    with Session(_seed, expire_on_commit=False) as s, s.begin():
        return [queue.enqueue(s, kind="extract", document_id=d, input_sha256=sha(d)) for d in doc_ids]


def seed_history(n_jobs: int, chunk_docs: int = 100_000) -> None:
    """n_jobs past jobs in status 'succeeded' (an extract and a review job per document).
    Bulk SQL on purpose: this is setup, not the measured path."""
    stmt = text("""
    WITH c AS (
        INSERT INTO claims (status, created_at, updated_at)
        SELECT 'approved', now() - interval '30 days', now() - interval '30 days' FROM generate_series(1, :n) RETURNING id),
    d AS (
        INSERT INTO documents (claim_id, original_filename, content_type, size_bytes, sha256, storage_path, created_at)
        SELECT id, 'doc', 'application/pdf', 1000, repeat('0', 64), 'history', now() - interval '30 days' FROM c RETURNING id)
    INSERT INTO jobs (kind, document_id, status, attempt_count, max_attempts, next_retry_at, lease_token, run_id,
                      input_sha256, result, created_at, updated_at)
    SELECT k.kind, d.id, 'succeeded', 1, 3, now() - interval '30 days', gen_random_uuid(), gen_random_uuid(),
           repeat('0', 64), '{"followup_action":"hr_review"}'::jsonb, now() - interval '30 days', now() - interval '30 days'
    FROM d CROSS JOIN (VALUES ('extract'), ('review')) AS k(kind)""")
    docs = n_jobs // 2
    while docs > 0:
        n = min(chunk_docs, docs)
        with _seed.begin() as c:
            c.execute(stmt, {"n": n})
        docs -= n


# ---------------------------------------------------------------- DB observation

def progress(lo: int, hi: int) -> tuple[int, int, int]:
    """(queued, running, succeeded) among the measured extract jobs (primary-key range scan)."""
    with _admin.connect() as c:
        r = c.execute(
            text("""SELECT count(*) FILTER (WHERE status = 'queued'), count(*) FILTER (WHERE status = 'running'),
                           count(*) FILTER (WHERE status = 'succeeded')
                    FROM jobs WHERE id BETWEEN :lo AND :hi AND kind = 'extract'"""),
            {"lo": lo, "hi": hi},
        ).one()
    return r[0], r[1], r[2]


def db_counters() -> dict[str, int]:
    with _admin.connect() as c:
        c.execute(text("SELECT pg_stat_force_next_flush()"))
        r = c.execute(
            text("SELECT deadlocks, xact_commit, xact_rollback FROM pg_stat_database WHERE datname = current_database()")
        ).one()
    return {"deadlocks": r[0], "xact_commit": r[1], "xact_rollback": r[2], "log_deadlocks": _log_deadlocks()}


def _log_deadlocks() -> int:
    """'deadlock detected' lines in the container log: a cross-check of pg_stat_database.deadlocks."""
    out = subprocess.run(["docker", "logs", DB_CONTAINER], capture_output=True, text=True)
    return sum("deadlock detected" in line for line in (out.stdout + out.stderr).splitlines())


def enqueue_epochs(lo: int, hi: int) -> dict[int, float]:
    with _admin.connect() as c:
        rows = c.execute(
            text("SELECT id, extract(epoch FROM created_at)::float8 FROM jobs WHERE id BETWEEN :lo AND :hi AND kind = 'extract'"),
            {"lo": lo, "hi": hi},
        )
        return {r[0]: r[1] for r in rows}


def check_db(lo: int, hi: int, n: int, expected_docs: list[int]) -> dict[str, Any]:
    with _admin.connect() as c:
        by_status = {
            r[0]: (r[1], r[2], r[3])
            for r in c.execute(
                text("""SELECT status, count(*), min(attempt_count), max(attempt_count) FROM jobs
                        WHERE id BETWEEN :lo AND :hi AND kind = 'extract' GROUP BY status"""),
                {"lo": lo, "hi": hi},
            )
        }
        rev = c.execute(
            text("""SELECT count(*), count(DISTINCT document_id),
                           count(*) FILTER (WHERE document_id = ANY(CAST(:docs AS bigint[])))
                    FROM jobs WHERE kind = 'review' AND id > :hi"""),
            {"hi": hi, "docs": expected_docs},
        ).one()
    return {
        "succeeded": by_status.get("succeeded", (0,))[0],
        "not_succeeded": sum(v[0] for k, v in by_status.items() if k != "succeeded"),
        "max_attempt_count": max((v[2] for v in by_status.values()), default=0),
        "review_total": rev[0],
        "review_distinct_docs": rev[1],
        "review_matching_docs": rev[2],
    }


# ---------------------------------------------------------------- monitoring

class Monitor:
    """Samples every 200 ms: sessions waiting on a lock, active and total connections (pg_stat_activity),
    host CPU (psutil, if installed). A second thread reads the DB container's CPU from `docker stats`."""

    SQL = """SELECT count(*) FILTER (WHERE wait_event_type = 'Lock'),
                    count(*) FILTER (WHERE state = 'active'),
                    count(*)
             FROM pg_stat_activity
             WHERE datname = current_database() AND backend_type = 'client backend'
               AND application_name <> 'loadtest-driver'"""

    def __init__(self, interval: float = 0.2, docker_cpu: bool = True) -> None:
        self.interval = interval
        self.samples: list[tuple[float, int, int, int, float | None]] = []
        self.db_cpu: list[tuple[float, float]] = []
        self._stop = threading.Event()
        self._threads = [threading.Thread(target=self._pg, daemon=True)]
        if docker_cpu:
            self._threads.append(threading.Thread(target=self._docker, daemon=True))

    def start(self) -> None:
        for t in self._threads:
            t.start()

    def stop(self) -> None:
        self._stop.set()
        for t in self._threads:
            if t.is_alive():  # safe to call twice, and if start() was never reached
                t.join(timeout=10)

    def _pg(self) -> None:
        try:
            import psutil
            psutil.cpu_percent(None)
        except ImportError:
            psutil = None
        dsn = make_url(DB_URL).set(drivername="postgresql").render_as_string(hide_password=False)
        with psycopg.connect(dsn, autocommit=True, application_name="loadtest-driver") as conn:
            nxt = time.time()
            while not self._stop.is_set():
                row = conn.execute(self.SQL).fetchone()
                cpu = psutil.cpu_percent(None) if psutil else None
                self.samples.append((time.time(), row[0], row[1], row[2], cpu))
                nxt += self.interval
                self._stop.wait(max(0.0, nxt - time.time()))

    def _docker(self) -> None:
        while not self._stop.is_set():
            out = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.CPUPerc}}", DB_CONTAINER],
                                 capture_output=True, text=True).stdout.strip()
            m = re.match(r"([\d.]+)%", out)
            if m:
                self.db_cpu.append((time.time(), float(m.group(1))))

    def summary(self, t0: float, t1: float) -> dict[str, Any]:
        s = [x for x in self.samples if t0 <= x[0] <= t1]
        cpu = [x[4] for x in s if x[4] is not None]
        dcpu = [v for t, v in self.db_cpu if t0 <= t <= t1]
        return {
            "samples": len(s),
            "lock_waiters_max": max((x[1] for x in s), default=0),
            "lock_waiters_mean": round(sum(x[1] for x in s) / len(s), 3) if s else 0,
            "active_max": max((x[2] for x in s), default=0),
            "active_mean": round(sum(x[2] for x in s) / len(s), 2) if s else 0,
            "connections_max": max((x[3] for x in s), default=0),
            "host_cpu_mean_pct": round(sum(cpu) / len(cpu), 1) if cpu else None,
            "host_cpu_max_pct": max(cpu) if cpu else None,
            "db_cpu_mean_pct": round(sum(dcpu) / len(dcpu), 1) if dcpu else None,
            "db_cpu_max_pct": max(dcpu) if dcpu else None,
        }

    def write(self, path: Path) -> None:
        with gzip.open(path, "wt") as f:
            f.write("epoch,lock_waiters,active,connections,host_cpu_pct\n")
            for t, a, b, c, cpu in self.samples:
                f.write(f"{t:.3f},{a},{b},{c},{'' if cpu is None else cpu}\n")


# ---------------------------------------------------------------- events

def read_events(paths: list[Path]) -> list[dict[str, str]]:
    rows = []
    for p in paths:
        if not p.exists():
            continue
        for line in p.read_text().splitlines():
            parts = line.split(",")
            if len(parts) == len(EVENT_COLS):  # a SIGKILL can cut the very last line
                rows.append(dict(zip(EVENT_COLS, parts)))
    return rows


def last_event(path: Path) -> dict[str, str] | None:
    ev = read_events([path])
    return ev[-1] if ev else None


def analyze_events(events: list[dict[str, str]], job_ids: list[int], *, strict_start: bool) -> dict[str, Any]:
    """Counts that decide correctness: starts (claims) and complete()=True per job."""
    claims = [e for e in events if e["event"] == "claim"]
    completes = [e for e in events if e["event"] == "complete"]
    starts = Counter(int(e["job_id"]) for e in claims)
    true_n = Counter(int(e["job_id"]) for e in completes if e["result"] == "True")
    false_n = sum(1 for e in completes if e["result"] != "True")
    problems = []
    not_once = [j for j in job_ids if true_n[j] != 1]
    if not_once:
        problems.append(f"complete()=True not exactly once for {len(not_once)} jobs")
    multi = [j for j in job_ids if starts[j] > 1]
    if strict_start and multi:
        problems.append(f"{len(multi)} jobs started more than once (duplicate processing)")
    unknown = [j for j in starts if j not in set(job_ids)]
    if unknown:
        problems.append(f"{len(unknown)} claims of jobs outside the measured set")
    return {
        "starts_total": sum(starts.values()),
        "jobs_started_more_than_once": len(multi),
        "complete_true_total": sum(true_n.values()),
        "jobs_complete_true_not_once": len(not_once),
        "complete_false": false_n,
        "problems": problems,
    }


def merge_job_rows(events: list[dict[str, str]], enq: dict[int, float]) -> list[dict[str, Any]]:
    """One row per (job, attempt): the claim joined with its complete event (if any)."""
    done = {(e["job_id"], e["attempt"], e["worker"]): e for e in events if e["event"] == "complete"}
    rows = []
    for e in events:
        if e["event"] != "claim":
            continue
        c = done.get((e["job_id"], e["attempt"], e["worker"]), {})
        rows.append({
            "job_id": int(e["job_id"]), "worker": e["worker"], "attempt": e["attempt"],
            "enqueue_epoch_db": round(enq.get(int(e["job_id"]), float("nan")), 3),
            "claim_epoch": e["epoch"], "since_enqueue_s": e["since_enqueue_s"], "queue_wait_s": e["queue_wait_s"],
            "claim_ms": e["claim_ms"], "retries": e["retries"], "process_s": c.get("process_s", ""),
            "complete_ms": c.get("complete_ms", ""), "complete_result": c.get("result", ""),
        })
    rows.sort(key=lambda r: float(r["claim_epoch"]))
    return rows


def write_gz_csv(path: Path, cols: list[str], rows: list[dict[str, Any]]) -> None:
    with gzip.open(path, "wt") as f:
        f.write(",".join(cols) + "\n")
        for r in rows:
            f.write(",".join(str(r.get(c, "")) for c in cols) + "\n")
