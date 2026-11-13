"""Driver for the DB job-queue load test (issue #18). See loadtest/README.md.

    uv run --with psutil python -m loadtest.run e1          # one experiment
    uv run --with psutil python -m loadtest.run all         # E1 -> E2 -> E3 -> E5 -> E4

Workers are separate OS processes (loadtest.worker). Results go to loadtest/results/.
"""

from __future__ import annotations

from loadtest import common as C  # noqa: I001  (must come first: points the app at loadtest-db)

import argparse
import json
import os
import platform
import random
import re
import signal
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import text

RAW = C.RESULTS / "raw"

FIELDS = [
    "exp", "label", "rep", "run_id", "raw_dir", "workers", "jobs", "variant", "history_jobs", "ok", "problems",
    "throughput_per_s", "makespan_s", "run_s",
    "claim_p50_ms", "claim_p95_ms", "claim_p99_ms", "claim_max_ms",
    "complete_p50_ms", "complete_p95_ms", "complete_p99_ms",
    "lock_waiters_max", "lock_waiters_mean", "active_max", "active_mean", "connections_max",
    "host_cpu_mean_pct", "host_cpu_max_pct", "db_cpu_mean_pct", "db_cpu_max_pct",
    "deadlocks", "log_deadlocks", "xact_rollback", "worker_errors", "idle_claims", "retries_total",
    "starts_total", "jobs_started_more_than_once", "complete_true_total", "complete_false",
    "succeeded", "not_succeeded", "review_total", "review_distinct_docs",
    "wait_p50_s", "wait_p95_s", "wait_max_s", "proc_sum_s", "ideal_s",
    "kill_at_s", "queued_at_kill", "orphan_jobs", "orphan_reclaim_after_kill_s", "orphan_reclaim_after_expiry_s",
    "orphan_attempts", "term_job_completed", "term_job_starts", "term_exit_after_s", "term_exit_code",
    "lease_s", "seed",
]


@dataclass
class Kill:
    sigkill: int = 2
    sigterm: int = 1
    at_s: float | None = None       # fire this many seconds after the burst ...
    queued_le: int | None = None    # ... or when this few extract jobs are still queued


@dataclass
class Spec:
    exp: str
    label: str
    workers: int
    jobs: int
    rep: int
    variant: str = "skip_locked"
    proc: str = "zero"              # zero | mix
    pdf_ratio: float = 0.5
    pdf_sec: float = 1.0
    png_min: float = 8.0
    png_max: float = 12.0
    lease: int = 300
    history: int = 0
    burst: bool = False             # False: queue is filled first. True: workers idle, then all jobs arrive at once
    strict_start: bool = True       # a job started twice counts as a failure
    kill: Kill | None = None
    running_index: bool = False     # E4 what-if only (loadtest-db only, not in migrations)
    explain: bool = False
    timeout: float = 900.0


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def log(msg: str) -> None:
    print(f"{datetime.now():%H:%M:%S} {msg}", flush=True)


# ------------------------------------------------------------------ processes

def spawn(spec: Spec, out: Path) -> tuple[list[subprocess.Popen], list[Path], list[Path]]:
    procs, events, errs = [], [], []
    env = {**os.environ, "DATABASE_URL": C.DB_URL}
    try:
        return _spawn(spec, out, procs, events, errs, env)
    except BaseException:
        stop(procs)  # some workers may already be running (and polling the DB); never leave them behind
        raise


def _spawn(spec: Spec, out: Path, procs: list[subprocess.Popen], events: list[Path], errs: list[Path],
           env: dict[str, str]) -> tuple[list[subprocess.Popen], list[Path], list[Path]]:
    for i in range(spec.workers):
        ev, er = out / f"events-{i}.csv", out / f"worker-{i}.err"
        cmd = [sys.executable, "-m", "loadtest.worker", "--id", str(i), "--events", str(ev),
               "--variant", spec.variant, "--lease", str(spec.lease), "--proc", spec.proc,
               "--pdf-sec", str(spec.pdf_sec), "--png-min", str(spec.png_min), "--png-max", str(spec.png_max),
               "--seed", str(spec.rep)]
        procs.append(subprocess.Popen(cmd, cwd=C.ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=open(er, "w"), text=True))
        events.append(ev)
        errs.append(er)
    for i, p in enumerate(procs):
        if p.stdout.readline().strip() != "ready":
            raise RuntimeError(f"worker {i} failed to start:\n{errs[i].read_text()[-2000:]}")
    return procs, events, errs


def go(procs: list[subprocess.Popen]) -> float:
    t = time.time()
    for p in procs:
        p.stdin.write("go\n")
        p.stdin.flush()
        p.stdin.close()
    return t


def stop(procs: list[subprocess.Popen]) -> None:
    for p in procs:
        if p.poll() is None:
            p.send_signal(signal.SIGTERM)
    deadline = time.time() + 30
    for p in procs:
        try:
            p.wait(timeout=max(0.1, deadline - time.time()))
        except subprocess.TimeoutExpired:
            p.kill()


def fire(kill: Kill, procs: list[subprocess.Popen], events: list[Path], rng: random.Random) -> list[dict] | None:
    """SIGKILL / SIGTERM workers that are in the middle of a job. None if too few are processing yet."""
    busy = []
    for i, p in enumerate(procs):
        ev = C.last_event(events[i])
        if p.poll() is None and ev and ev["event"] == "claim":
            busy.append((i, int(ev["job_id"])))
    if len(busy) < kill.sigkill + kill.sigterm:
        return None
    rng.shuffle(busy)
    victims = []
    for n, (i, job) in enumerate(busy[: kill.sigkill + kill.sigterm]):
        sig = signal.SIGKILL if n < kill.sigkill else signal.SIGTERM
        procs[i].send_signal(sig)
        victims.append({"worker": i, "signal": sig.name, "job": job, "epoch": time.time()})
    return victims


# ------------------------------------------------------------------ one run

def run_once(spec: Spec) -> dict[str, Any]:
    # One directory per run (run_id in the name and in the CSV row), so --append never overwrites an earlier run's raw files.
    run_id = datetime.now().strftime("%Y%m%dT%H%M%S")
    out = RAW / spec.exp / spec.label / f"rep{spec.rep}-{run_id}"
    out.mkdir(parents=True, exist_ok=True)
    t_run = time.time()

    C.reset()
    if spec.history:
        C.seed_history(spec.history)
    types = None
    if spec.proc == "mix":
        n_pdf = round(spec.jobs * spec.pdf_ratio)
        types = ["application/pdf"] * n_pdf + ["image/png"] * (spec.jobs - n_pdf)
        random.Random(spec.rep).shuffle(types)
    docs = C.create_uploads(spec.jobs, types)
    job_ids: list[int] = []
    if not spec.burst:
        job_ids = C.enqueue_jobs(docs)
    if spec.running_index:
        with C._admin.connect() as c:
            # 가정 실험(--running-index-history)에서만 쓴다. 앱 마이그레이션 0005(#22)가 같은 이름의 인덱스를
            # 만들므로 다른 실행 앞에서는 지우지 않는다.
            c.execute(text("DROP INDEX IF EXISTS ix_jobs_running_lease"))
            c.execute(text("CREATE INDEX ix_jobs_running_lease ON jobs (kind, lease_expires_at) WHERE status = 'running'"))
    C.settle()
    if spec.explain:
        explain(RAW / spec.exp / f"explain-{spec.label}-{run_id}.txt", spec)

    procs, events, errs = spawn(spec, out)  # stops the workers it already started if it fails
    mon: C.Monitor | None = None
    try:
        mon = C.Monitor()
        before = C.db_counters()
        mon.start()
        victims: list[dict] | None = None
        queued_at_kill = None
        rng = random.Random(spec.rep)
        t_go = go(procs)
        t0 = t_go
        if spec.burst:
            time.sleep(1.5)  # workers are idle and polling, as in production, when the burst arrives
            job_ids = C.enqueue_jobs(docs)
            t0 = time.time()
        lo, hi = min(job_ids), max(job_ids)

        timed_out = False
        term_exit: float | None = None
        while True:
            queued, running, done = C.progress(lo, hi)
            if spec.kill and victims is None:
                k = spec.kill
                due = (k.at_s is not None and time.time() - t0 >= k.at_s) or (k.queued_le is not None and queued <= k.queued_le)
                if due:
                    victims = fire(k, procs, events, rng)
                    if victims:
                        queued_at_kill = queued
            if victims and term_exit is None:
                for v in victims:
                    if v["signal"] == "SIGTERM" and procs[v["worker"]].poll() is not None:
                        term_exit = time.time()
            if queued == 0 and running == 0:
                break
            if time.time() - t0 > spec.timeout:
                timed_out = True
                break
            if all(p.poll() is not None for p in procs):
                break
            time.sleep(0.2 if spec.kill else 1.0)
        stop(procs)
        t_end = time.time()
        mon.stop()
        time.sleep(1.5)  # let pg_stat_database settle
        after = C.db_counters()

    finally:
        # No-ops after a normal run. If anything above raised, every worker and the monitor still end here.
        stop(procs)
        if mon is not None:
            mon.stop()

    ev = C.read_events(events)
    row = summarize(spec, ev, job_ids, docs, before, after, mon, t0, t_go, t_end)
    row["run_id"] = run_id
    row["raw_dir"] = str(out.relative_to(C.RESULTS))
    if timed_out:
        row["ok"] = False
        row["problems"] += "; timed out"
    err_types: dict[str, int] = {}
    for er in errs:
        for line in er.read_text().splitlines():
            if " ERROR " in line:
                m = re.search(r"type=(\w+)", line)
                err_types[m.group(1) if m else "?"] = err_types.get(m.group(1) if m else "?", 0) + 1
        er.unlink()
    row["worker_errors"] = ";".join(f"{k}:{v}" for k, v in sorted(err_types.items())) or 0

    if spec.kill:
        row.update(summarize_kill(spec, ev, victims, t0, term_exit, queued_at_kill, procs))
        if not victims:
            row["ok"] = False
            row["problems"] += "; kill never fired"
    C.write_gz_csv(out / "jobs.csv.gz", C.JOB_COLS, C.merge_job_rows(ev, C.enqueue_epochs(lo, hi)))
    mon.write(out / "samples.csv.gz")
    for p in events:
        p.unlink(missing_ok=True)
    row["run_s"] = round(time.time() - t_run, 1)
    return row


def summarize(spec: Spec, ev: list[dict[str, str]], job_ids: list[int], docs: list[int], before: dict, after: dict,
              mon: C.Monitor, t0: float, t_go: float, t_end: float) -> dict[str, Any]:
    lo, hi = min(job_ids), max(job_ids)
    claims = [e for e in ev if e["event"] == "claim"]
    completes = [e for e in ev if e["event"] == "complete"]
    ok_completes = [e for e in completes if e["result"] == "True"]
    claim_ms = [float(e["claim_ms"]) for e in claims]
    cms = [float(e["complete_ms"]) for e in ok_completes]
    waits = [float(e["since_enqueue_s"]) for e in claims if e["attempt"] == "1"]
    first_start = min((float(e["epoch"]) - float(e["claim_ms"]) / 1000 for e in claims), default=t0)
    last_done = max((float(e["epoch"]) for e in ok_completes), default=t_end)
    start = t0 if spec.burst else first_start
    row: dict[str, Any] = {
        "exp": spec.exp, "label": spec.label, "rep": spec.rep, "workers": spec.workers, "jobs": spec.jobs,
        "variant": spec.variant, "history_jobs": spec.history, "lease_s": spec.lease, "seed": spec.rep,
        "makespan_s": round(last_done - start, 3),
        "throughput_per_s": round(len(ok_completes) / (last_done - start), 1) if last_done > start else None,
        "claim_p50_ms": r3(C.pct(claim_ms, 50)), "claim_p95_ms": r3(C.pct(claim_ms, 95)),
        "claim_p99_ms": r3(C.pct(claim_ms, 99)), "claim_max_ms": r3(max(claim_ms, default=None)),
        "complete_p50_ms": r3(C.pct(cms, 50)), "complete_p95_ms": r3(C.pct(cms, 95)), "complete_p99_ms": r3(C.pct(cms, 99)),
        "deadlocks": after["deadlocks"] - before["deadlocks"],
        "log_deadlocks": after["log_deadlocks"] - before["log_deadlocks"],
        "xact_rollback": after["xact_rollback"] - before["xact_rollback"],
        "idle_claims": sum(1 for e in ev if e["event"] == "idle"),
        "retries_total": sum(int(e["retries"] or 0) for e in claims),
        "wait_p50_s": r3(C.pct(waits, 50)), "wait_p95_s": r3(C.pct(waits, 95)), "wait_max_s": r3(max(waits, default=None)),
        "proc_sum_s": round(sum(float(e["process_s"]) for e in ok_completes), 1) if spec.proc == "mix" else None,
    }
    if spec.proc == "mix":
        row["ideal_s"] = round(row["proc_sum_s"] / spec.workers, 1)
    row.update(mon.summary(t_go, t_end))
    a = C.analyze_events(ev, job_ids, strict_start=spec.strict_start)
    d = C.check_db(lo, hi, spec.jobs, docs)
    problems = list(a.pop("problems"))
    if d["succeeded"] != spec.jobs or d["not_succeeded"]:
        problems.append(f"{d['succeeded']}/{spec.jobs} extract jobs succeeded, {d['not_succeeded']} not")
    if not (d["review_total"] == d["review_distinct_docs"] == d["review_matching_docs"] == spec.jobs):
        problems.append(f"review jobs {d['review_total']} (distinct docs {d['review_distinct_docs']}), expected {spec.jobs}")
    row.update({k: v for k, v in a.items() if k in FIELDS})
    row.update({k: v for k, v in d.items() if k in FIELDS})
    row["ok"] = not problems
    row["problems"] = "; ".join(problems)
    return row


def summarize_kill(spec: Spec, ev: list[dict[str, str]], victims: list[dict] | None, t0: float,
                   term_exit: float | None, queued_at_kill: int | None, procs: list[subprocess.Popen]) -> dict[str, Any]:
    if not victims:
        return {}
    claims = [e for e in ev if e["event"] == "claim"]
    row: dict[str, Any] = {"kill_at_s": round(victims[0]["epoch"] - t0, 1), "queued_at_kill": queued_at_kill}
    after_kill, after_expiry, attempts, orphans = [], [], [], []
    for v in victims:
        mine = sorted((e for e in claims if int(e["job_id"]) == v["job"]), key=lambda e: float(e["epoch"]))
        if v["signal"] == "SIGKILL":
            orphans.append(v["job"])
            if len(mine) >= 2:
                first, again = float(mine[0]["epoch"]), float(mine[1]["epoch"])
                after_kill.append(round(again - v["epoch"], 1))
                after_expiry.append(round(again - (first + spec.lease), 1))
                attempts.append(int(mine[-1]["attempt"]))
            else:
                after_kill.append(None)
                after_expiry.append(None)
        else:
            done = [e for e in ev if e["event"] == "complete" and int(e["job_id"]) == v["job"] and e["result"] == "True"]
            row["term_job_completed"] = bool(done) and done[0]["worker"] == str(v["worker"])
            row["term_job_starts"] = len(mine)
            row["term_exit_after_s"] = round(term_exit - v["epoch"], 1) if term_exit else None
            row["term_exit_code"] = procs[v["worker"]].returncode
    row["orphan_jobs"] = "|".join(map(str, orphans))
    row["orphan_reclaim_after_kill_s"] = "|".join(map(str, after_kill))
    row["orphan_reclaim_after_expiry_s"] = "|".join(map(str, after_expiry))
    row["orphan_attempts"] = "|".join(map(str, attempts))
    return row


def r3(x: float | None) -> float | None:
    return None if x is None else round(x, 3)


# ------------------------------------------------------------------ E4 plans

def explain(path: Path, spec: Spec) -> None:
    """EXPLAIN (ANALYZE, BUFFERS) of the three statements claim() runs, with the queue filled. Rolled back."""
    from app.jobs import postgres as pg

    lit = {"kind": "'extract'", "token": f"'{uuid.uuid4()}'", "run_id": f"'{uuid.uuid4()}'", "lease_seconds": "300",
           "code": "'LEASE_EXPIRED'"}
    parts = []
    for name, stmt in [("_REAP_EXHAUSTED", pg._REAP_EXHAUSTED), ("_CLAIM_QUEUED", pg._CLAIM_QUEUED),
                       ("_CLAIM_EXPIRED", pg._CLAIM_EXPIRED)]:
        sql = re.sub(r"(?<!:):(\w+)", lambda m: lit.get(m.group(1), m.group(0)), stmt.text)
        with C._seed.connect() as c:
            plan = "\n".join(r[0] for r in c.exec_driver_sql("EXPLAIN (ANALYZE, BUFFERS) " + sql))
            c.rollback()
        parts.append(f"=== {name}  (history jobs: {spec.history}, queued extract jobs: {spec.jobs}) ===\n{plan}\n")
    path.write_text("\n".join(parts))


# ------------------------------------------------------------------ experiments

def check_csv_header(path: Path) -> None:
    """--append only works on a CSV written with the current FIELDS; otherwise the columns would shift."""
    if not path.exists():
        return
    with open(path) as f:
        have = f.readline().rstrip("\n").split(",")
    if have != FIELDS:
        missing, extra = [k for k in FIELDS if k not in have], [k for k in have if k not in FIELDS]
        raise SystemExit(
            f"refusing to append to {path}: its header differs from the current FIELDS "
            f"(columns only in the file: {extra or '-'}; only in FIELDS: {missing or '-'}"
            f"{'; same columns in a different order' if not missing and not extra else ''}). "
            "Appending would shift the columns. Run without --append (this replaces the CSV), "
            "or move the old file away and run again."
        )


def append(exp: str, row: dict[str, Any], *, fresh: bool = False) -> None:
    path = C.RESULTS / f"{exp}.csv"
    if not fresh:
        check_csv_header(path)
    new = fresh or not path.exists()
    with open(path, "w" if fresh else "a") as f:
        if new:
            f.write(",".join(FIELDS) + "\n")
        f.write(",".join(csv_cell(row.get(k)) for k in FIELDS) + "\n")


def csv_cell(v: Any) -> str:
    s = "" if v is None else str(v)
    return '"' + s.replace('"', '""') + '"' if any(ch in s for ch in ',"\n') else s


def execute(exp: str, specs: list[Spec], append_mode: bool) -> None:
    t_start = time.time()
    started = now_iso()
    first = not append_mode
    if append_mode:
        check_csv_header(C.RESULTS / f"{exp}.csv")  # before the first run, not after a long one
    for spec in specs:
        log(f"{exp} {spec.label} rep{spec.rep}: start")
        row = run_once(spec)
        append(exp, row, fresh=first)
        first = False
        log(f"{exp} {spec.label} rep{spec.rep}: {'OK' if row['ok'] else 'FAIL ' + str(row['problems'])} "
            f"thr={row['throughput_per_s']}/s makespan={row['makespan_s']}s claim_p95={row['claim_p95_ms']}ms "
            f"lock_max={row['lock_waiters_max']} deadlocks={row['deadlocks']} ({row['run_s']}s)")
    dur = time.time() - t_start
    with open(C.RESULTS / "timing.log", "a") as f:
        f.write(f"{exp},{started},{now_iso()},{dur:.0f}\n")
    log(f"{exp}: done in {dur:.0f}s")


def ints(s: str) -> list[int]:
    return [int(x) for x in s.split(",") if x.strip()]


def e1(a) -> list[Spec]:
    return [Spec("e1", f"w{w}", w, a.jobs, rep) for w in ints(a.workers) for rep in range(1, a.reps + 1)]


def e2(a) -> list[Spec]:
    return [Spec("e2", v, a.workers, a.jobs, rep, variant=v) for v in a.variants.split(",") for rep in range(1, a.reps + 1)]


def e3(a) -> list[Spec]:
    specs = []
    for w in ints(a.workers):
        for rep in range(1, a.reps + 1):
            specs.append(Spec("e3", f"w{w}", w, 120, rep, proc="mix", burst=True, timeout=3000))
    for w in ints(a.png_only_workers):  # worst case: every document is an image
        for rep in range(1, a.png_only_reps + 1):
            specs.append(Spec("e3", f"png_w{w}", w, 120, rep, proc="mix", pdf_ratio=0.0, burst=True, timeout=4000))
    return specs


def e4(a) -> list[Spec]:
    specs = []
    for h in ints(a.history):
        for rep in range(1, a.reps + 1):
            specs.append(Spec("e4", f"h{h}", 8, a.jobs, rep, history=h, explain=(rep == 1)))
    for h in ints(a.running_index_history):
        for rep in range(1, a.reps + 1):
            specs.append(Spec("e4", f"h{h}_idx", 8, a.jobs, rep, history=h, running_index=True, explain=(rep == 1)))
    return specs


def e5(a) -> list[Spec]:
    specs = []
    for rep in range(1, a.reps + 1):
        specs.append(Spec("e5", "backlog", 4, 120, rep, proc="mix", lease=15, burst=True, strict_start=False,
                          kill=Kill(at_s=20), timeout=2400))
    for rep in range(1, a.reps + 1):
        specs.append(Spec("e5", "tail", 4, 120, rep, proc="mix", lease=15, burst=True, strict_start=False,
                          kill=Kill(queued_le=3), timeout=1200))
    return specs


def write_env() -> None:
    def sh(*cmd: str) -> str:
        return subprocess.run(cmd, capture_output=True, text=True).stdout.strip()

    from app.db import engine
    import sqlalchemy
    import psycopg

    with C._admin.connect() as c:
        pgs = {k: c.execute(text(f"SHOW {k}")).scalar() for k in
               ["server_version", "max_connections", "shared_buffers", "synchronous_commit", "fsync", "max_wal_size",
                "autovacuum", "work_mem", "random_page_cost"]}
    info = {
        "date": now_iso(),
        "chip": sh("sysctl", "-n", "machdep.cpu.brand_string"),
        "cpus": int(sh("sysctl", "-n", "hw.ncpu")),
        "memory_gib": round(int(sh("sysctl", "-n", "hw.memsize")) / 2**30, 1),
        "macos": sh("sw_vers", "-productVersion"),
        "docker_desktop": sh("docker", "info", "--format", "server {{.ServerVersion}}, CPUs {{.NCPU}}, memory {{.MemTotal}} bytes"),
        "loadtest_db_image": sh("docker", "inspect", C.DB_CONTAINER, "--format", "{{.Config.Image}}"),
        "containers_running": sh("docker", "ps", "--format", "{{.Names}}").splitlines(),
        "postgres": pgs,
        "python": platform.python_version(),
        "sqlalchemy": sqlalchemy.__version__,
        "psycopg": psycopg.__version__,
        "worker_pool_size": engine.pool.size(),
        "worker_pool_max_overflow": engine.pool._max_overflow,  # private attribute, read for the record only
        "worker_pool_pre_ping": engine.pool._pre_ping,
    }
    (C.RESULTS / "env.json").write_text(json.dumps(info, indent=2, ensure_ascii=False) + "\n")
    log(f"env written: {C.RESULTS / 'env.json'}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ["e1", "e2", "e3", "e4", "e5", "all"]:
        p = sub.add_parser(name)
        p.add_argument("--reps", type=int, default=3)
        p.add_argument("--append", action="store_true", help="add to the existing results CSV instead of replacing it")
        if name in ("e1", "all"):
            p.add_argument("--e1-workers", default="1,2,4,8,16,32")
        if name == "e1":
            p.add_argument("--workers", default="1,2,4,8,16,32")
            p.add_argument("--jobs", type=int, default=5000)
        if name == "e2":
            p.add_argument("--workers", type=int, default=8)
            p.add_argument("--jobs", type=int, default=2000)
            p.add_argument("--variants", default="skip_locked,for_update,optimistic,unguarded")
        if name == "e3":
            p.add_argument("--workers", default="1,2,4,8")
            p.add_argument("--png-only-workers", default="4,8", help="extra worst case: all documents are images")
            p.add_argument("--png-only-reps", type=int, default=1)
        if name == "e4":
            p.add_argument("--history", default="0,100000,1000000")
            p.add_argument("--jobs", type=int, default=5000)
            p.add_argument("--running-index-history", default="", help="what-if: add a partial index on running jobs (loadtest-db only)")
    sub.add_parser("env")
    a = ap.parse_args()

    C.RESULTS.mkdir(parents=True, exist_ok=True)
    if a.cmd == "env":
        write_env()
        return
    write_env()
    t_all = time.time()
    if a.cmd == "all":
        order = [("e1", argparse.Namespace(workers=a.e1_workers, jobs=5000, reps=a.reps)),
                 ("e2", argparse.Namespace(workers=8, jobs=2000, reps=a.reps, variants="skip_locked,for_update,optimistic,unguarded")),
                 ("e3", argparse.Namespace(workers="1,2,4,8", png_only_workers="4,8", png_only_reps=1, reps=a.reps)),
                 ("e5", argparse.Namespace(reps=a.reps)),
                 ("e4", argparse.Namespace(history="0,100000,1000000", jobs=5000, reps=a.reps, running_index_history=""))]
    else:
        order = [(a.cmd, a)]
    builders = {"e1": e1, "e2": e2, "e3": e3, "e4": e4, "e5": e5}
    for name, ns in order:
        execute(name, builders[name](ns), a.append)
    log(f"all requested experiments done in {time.time() - t_all:.0f}s")


if __name__ == "__main__":
    main()
