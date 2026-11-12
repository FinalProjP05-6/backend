"""One queue worker process. Started by loadtest.run, not by hand.

Same loop as the real extract-worker (app/worker/loop.run_forever): claim -> process outside any
transaction -> complete(..., then=[review job]); sleeps worker_poll_seconds when there is nothing
to do. Processing time is faked with sleep. Each process has its own engine and session
(app.db), as one pod would.

Protocol with the driver: prints "ready" once its connection is open, then waits for a line on stdin.
Every claim/complete/idle poll is appended to the events file, one CSV line each (no file names or values).
"""

from __future__ import annotations

from loadtest import common  # noqa: F401  (must come first: points the app at loadtest-db)

import argparse
import random
import sys
import time

from sqlalchemy import text

from app.db import SessionLocal
from app.jobs import kinds
from app.jobs.base import NewJob
from app.worker.loop import run_forever
from loadtest import variants


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--id", type=int, required=True)
    ap.add_argument("--events", required=True)
    ap.add_argument("--variant", default="skip_locked")
    ap.add_argument("--lease", type=int, default=300)
    ap.add_argument("--proc", choices=["zero", "mix"], default="zero")
    ap.add_argument("--pdf-sec", type=float, default=1.0)
    ap.add_argument("--png-min", type=float, default=8.0)
    ap.add_argument("--png-max", type=float, default=12.0)
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()

    queue = variants.make(a.variant)
    out = open(a.events, "a", buffering=1)
    wid = str(a.id)

    def emit(*cols: object) -> None:
        out.write(",".join("" if c is None else str(c) for c in cols) + "\n")

    def process_seconds(document_id: int) -> float:
        if a.proc == "zero":
            return 0.0
        with SessionLocal() as s:  # short read, closed before the sleep
            ctype = s.execute(text("SELECT content_type FROM documents WHERE id = :i"), {"i": document_id}).scalar_one()
        if ctype == "application/pdf":
            return a.pdf_sec
        return random.Random(f"{a.seed}:{document_id}").uniform(a.png_min, a.png_max)

    def step() -> bool:
        t0 = time.perf_counter()
        job = queue.claim(kind=kinds.EXTRACT, lease_seconds=a.lease)
        claim_ms = (time.perf_counter() - t0) * 1000
        retries = queue.last_retries
        if job is None:
            emit("idle", wid, "", "", f"{time.time():.3f}", f"{claim_ms:.3f}", "", "", retries, "", "", "")
            return False
        emit("claim", wid, job.id, job.attempt_count, f"{time.time():.3f}", f"{claim_ms:.3f}",
             f"{job.since_enqueue_seconds:.6f}", f"{job.queue_wait_seconds:.6f}", retries, "", "", "")
        t1 = time.perf_counter()
        d = process_seconds(job.document_id)
        if d > 0:
            time.sleep(d)
        process_s = time.perf_counter() - t1
        t2 = time.perf_counter()
        ok = queue.complete(
            job.id, job.lease_token, {"loadtest": True},
            then=[NewJob(kind=kinds.REVIEW, document_id=job.document_id, input_sha256=job.input_sha256)],
        )
        complete_ms = (time.perf_counter() - t2) * 1000
        emit("complete", wid, job.id, job.attempt_count, f"{time.time():.3f}", "", "", "", "", f"{process_s:.3f}",
             f"{complete_ms:.3f}", ok)
        return True

    with SessionLocal() as s:  # open the first connection before the start signal
        s.execute(text("SELECT 1"))
    print("ready", flush=True)
    sys.stdin.readline()
    run_forever(f"loadtest-worker-{wid}", step)


if __name__ == "__main__":
    main()
