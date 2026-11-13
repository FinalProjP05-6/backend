"""Turns loadtest/results/*.csv into tables and graphs.

    uv run --with matplotlib python -m loadtest.report

Writes loadtest/results/tables.md (markdown tables, medians of the repetitions) and
loadtest/results/charts/*.png (4 graphs, Korean titles). Reads results only; touches no database.
"""

from __future__ import annotations

import csv
import statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "loadtest" / "results"
DOCS = RES / "charts"  # generated, not committed (loadtest/results/ is git-ignored)

NUM = {"throughput_per_s", "makespan_s", "claim_p50_ms", "claim_p95_ms", "claim_p99_ms", "claim_max_ms",
       "complete_p50_ms", "complete_p95_ms", "lock_waiters_max", "lock_waiters_mean", "active_max", "connections_max",
       "host_cpu_mean_pct", "host_cpu_max_pct", "db_cpu_mean_pct", "db_cpu_max_pct", "deadlocks", "log_deadlocks",
       "idle_claims", "retries_total", "starts_total", "jobs_started_more_than_once", "complete_true_total",
       "complete_false", "wait_p50_s", "wait_p95_s", "wait_max_s", "proc_sum_s", "ideal_s", "run_s"}


def load(exp: str) -> list[dict]:
    path = RES / f"{exp}.csv"
    if not path.exists():
        return []
    rows = list(csv.DictReader(path.open()))
    for r in rows:
        for k in NUM:
            r[k] = float(r[k]) if r.get(k) not in (None, "") else None
    return rows


def groups(rows: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for r in rows:
        out.setdefault(r["label"], []).append(r)
    return out


def med(rows: list[dict], k: str) -> float | None:
    v = [r[k] for r in rows if r[k] is not None]
    return statistics.median(v) if v else None


def f(x: float | None, nd: int = 1) -> str:
    return "-" if x is None else (f"{x:,.{nd}f}" if nd else f"{x:,.0f}")


def passed(rows: list[dict]) -> str:
    return f"{sum(r['ok'] == 'True' for r in rows)}/{len(rows)}"


def cell(v: object) -> str:
    return str(v).replace("|", "\\|")  # a literal | would split the Markdown table cell


def table(head: list[str], body: list[list[str]]) -> str:
    return "\n".join(["| " + " | ".join(cell(h) for h in head) + " |", "|" + "---|" * len(head)] +
                     ["| " + " | ".join(cell(c) for c in r) + " |" for r in body]) + "\n"


def tables() -> str:
    out = []
    e1 = groups(load("e1"))
    if e1:
        body = [[g.replace("w", ""), f(med(r, "throughput_per_s"), 0), f(med(r, "claim_p50_ms"), 2), f(med(r, "claim_p95_ms"), 2),
                 f(med(r, "claim_p99_ms"), 2), f(med(r, "lock_waiters_max"), 0), str(int(sum(x["deadlocks"] for x in r))),
                 f(med(r, "host_cpu_mean_pct"), 0), f(med(r, "db_cpu_mean_pct"), 0), passed(r)] for g, r in e1.items()]
        out += ["## E1", table(["워커", "초당 처리량", "claim p50(ms)", "p95", "p99", "락 대기 최대", "데드락(3회 합)", "호스트 CPU%", "DB CPU%", "정확성"], body)]
    e2 = groups(load("e2"))
    if e2:
        body = [[g, f(med(r, "throughput_per_s"), 0), f(med(r, "claim_p95_ms"), 2), f(med(r, "lock_waiters_max"), 0),
                 str(int(sum(x["deadlocks"] for x in r))), f(med(r, "retries_total"), 0),
                 f(med(r, "jobs_started_more_than_once"), 0), passed(r)] for g, r in e2.items()]
        out += ["## E2", table(["방식", "초당 처리량", "claim p95(ms)", "락 대기 최대", "데드락(3회 합)", "헛탕(UPDATE 0행)", "두 번 이상 시작된 작업", "정확성"], body)]
    e3 = groups(load("e3"))
    if e3:
        body = [[g, f(med(r, "makespan_s"), 1), f(med(r, "ideal_s"), 1), f(med(r, "wait_p50_s"), 1), f(med(r, "wait_p95_s"), 1),
                 f(med(r, "wait_max_s"), 1), passed(r)] for g, r in e3.items()]
        out += ["## E3", table(["설정", "완료까지(초)", "작업 시간 합÷워커(초)", "대기 p50(초)", "p95", "최대", "정확성"], body)]
    e4 = groups(load("e4"))
    if e4:
        body = [[g, f(med(r, "throughput_per_s"), 0), f(med(r, "claim_p50_ms"), 2), f(med(r, "claim_p95_ms"), 2), f(med(r, "claim_p99_ms"), 2),
                 f(med(r, "db_cpu_mean_pct"), 0), str(int(sum(x["deadlocks"] for x in r))), passed(r)] for g, r in e4.items()]
        out += ["## E4", table(["설정", "초당 처리량", "claim p50(ms)", "p95", "p99", "DB CPU%", "데드락", "정확성"], body)]
    e5 = load("e5")
    if e5:
        body = [[r["label"], r["rep"], f(r["kill_at_s"] and float(r["kill_at_s"]), 1) if r.get("kill_at_s") else "-", r.get("queued_at_kill") or "-",
                 r["orphan_reclaim_after_kill_s"], r["orphan_reclaim_after_expiry_s"], r["orphan_attempts"],
                 f"{r['term_job_completed']} / 시작 {r['term_job_starts']} / 종료 {r['term_exit_after_s']}s / code {r['term_exit_code']}",
                 f"{int(r['starts_total'])} / {int(r['jobs_started_more_than_once'])} / {int(r['complete_true_total'])} / {int(r['complete_false'])}",
                 f(r["makespan_s"], 0), r["ok"]] for r in e5]
        out += ["## E5", table(["시나리오", "회", "kill 시점(초)", "kill 때 대기 작업", "죽은 워커 작업 재시작: kill 후(초)", "lease 만료 후(초)", "시도 횟수",
                                "SIGTERM 작업 완료 / 시작 / 종료", "시작 총수 / 2회 시작 작업 / True / False", "전체(초)", "정확성"], body)]
    return "\n".join(out)


# ------------------------------------------------------------------ graphs

INK, MUTED, GRID, SURFACE = "#0b0b0b", "#52514e", "#e4e3df", "#fcfcfb"
BLUE, ORANGE, GRAY = "#2a78d6", "#eb6834", "#a8a7a0"


def setup():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams.update({
        "font.family": "Apple SD Gothic Neo", "axes.unicode_minus": False, "font.size": 17,
        "axes.titlesize": 22, "axes.titleweight": "bold", "axes.labelsize": 18, "xtick.labelsize": 17, "ytick.labelsize": 16,
        "figure.facecolor": SURFACE, "axes.facecolor": SURFACE, "text.color": INK, "axes.labelcolor": MUTED,
        "xtick.color": MUTED, "ytick.color": MUTED, "axes.edgecolor": GRID, "axes.spines.top": False, "axes.spines.right": False,
        "axes.grid": True, "grid.color": GRID, "grid.linewidth": 1, "axes.axisbelow": True,
    })
    return plt


def graphs() -> None:
    plt = setup()
    DOCS.mkdir(parents=True, exist_ok=True)

    e1 = groups(load("e1"))
    if e1:
        ws = [int(g[1:]) for g in e1]
        for key, ylabel, title, name, fmt in [
            ("throughput_per_s", "초당 처리 건수", "워커 수별 큐 처리량 (작업 5,000개, 처리 시간 0)", "e1-throughput.png", "{:,.0f}"),
            ("claim_p95_ms", "claim() 소요 시간 p95 (ms)", "워커 수별 claim 지연 p95", "e1-claim-p95.png", "{:.1f}"),
        ]:
            fig, ax = plt.subplots(figsize=(11, 6.2))
            ys = [med(r, key) for r in e1.values()]
            lo = [min(x[key] for x in r) for r in e1.values()]
            hi = [max(x[key] for x in r) for r in e1.values()]
            xs = range(len(ws))
            ax.vlines(xs, lo, hi, color=BLUE, lw=3, alpha=.35)
            ax.plot(xs, ys, color=BLUE, lw=3, marker="o", ms=10, mfc=SURFACE, mew=3)
            for x, y in zip(xs, ys):
                ax.annotate(fmt.format(y), (x, y), textcoords="offset points", xytext=(0, 14), ha="center", fontsize=16, color=INK)
            ax.set_xticks(list(xs), [str(w) for w in ws])
            ax.set_xlabel("워커 프로세스 수")
            ax.set_ylabel(ylabel)
            ax.set_ylim(0, max(hi) * 1.15)
            ax.set_title(title, loc="left", pad=16)
            fig.text(0.01, 0.01, "중앙값(3회), 세로선은 최소~최대. 맥 한 대(Docker) 측정값", fontsize=13, color=MUTED)
            fig.tight_layout(rect=(0, 0.04, 1, 1))
            fig.savefig(DOCS / name, dpi=200)
            plt.close(fig)

    e2 = groups(load("e2"))
    if e2:
        names = {"skip_locked": "SKIP LOCKED\n(현재 방식)", "for_update": "FOR UPDATE\n(대기)", "optimistic": "잠금 없이\nSELECT 후 UPDATE", "unguarded": "대조군\n(상태 조건 없음)"}
        keys = [k for k in names if k in e2]
        fig, axes = plt.subplots(1, 2, figsize=(14, 6.4))
        for ax, key, ylabel, title, fmt in [(axes[0], "throughput_per_s", "초당 처리 건수", "처리량", "{:,.0f}"),
                                            (axes[1], "claim_p95_ms", "claim() p95 (ms)", "claim 지연 p95", "{:.1f}")]:
            ys = [med(e2[k], key) for k in keys]
            cols = [BLUE if k == "skip_locked" else (GRAY if k != "unguarded" else ORANGE) for k in keys]
            ax.bar(range(len(keys)), ys, color=cols, width=.6)
            for i, y in enumerate(ys):
                ax.annotate(fmt.format(y), (i, y), textcoords="offset points", xytext=(0, 6), ha="center", fontsize=16)
            ax.set_xticks(range(len(keys)), [names[k] for k in keys], fontsize=13)
            ax.set_ylabel(ylabel)
            ax.set_title(title, loc="left", pad=12, fontsize=20)
            ax.grid(axis="x", visible=False)
        fig.suptitle("잠금 방식 비교 (워커 8, 작업 2,000개, 처리 시간 0)", x=0.01, ha="left", fontsize=22, fontweight="bold")
        fig.text(0.01, 0.01, "중앙값(3회). 주황색 대조군은 일부러 틀리게 만든 방식(중복 처리 검출 확인용)", fontsize=13, color=MUTED)
        fig.tight_layout(rect=(0, 0.03, 1, 0.95))
        fig.savefig(DOCS / "e2-lock-compare.png", dpi=200)
        plt.close(fig)

    e3 = groups(load("e3"))
    main = {g: r for g, r in e3.items() if g.startswith("w")}
    if main:
        ws = [int(g[1:]) for g in main]
        ys = [med(r, "makespan_s") / 60 for r in main.values()]
        ideal = [med(r, "ideal_s") / 60 for r in main.values()]
        fig, ax = plt.subplots(figsize=(11, 6.2))
        xs = list(range(len(ws)))
        ax.bar([x - .2 for x in xs], ys, width=.38, color=BLUE, label="실제 완료 시간")
        ax.bar([x + .2 for x in xs], ideal, width=.38, color=GRAY, label="작업 시간 합 ÷ 워커 수")
        for x, y in zip(xs, ys):
            ax.annotate(f"{y:.1f}분", (x - .2, y), textcoords="offset points", xytext=(0, 6), ha="center", fontsize=16)
        ax.set_xticks(xs, [str(w) for w in ws])
        ax.set_xlabel("워커 프로세스 수")
        ax.set_ylabel("120건 처리 완료까지 (분)")
        ax.set_title("워커 수별 120건 처리 완료 시간 (PDF 50% · 이미지 50%)", loc="left", pad=16)
        ax.legend(frameon=False, fontsize=15)
        fig.text(0.01, 0.01, "중앙값(3회). 처리 시간은 sleep으로 흉내 냄(PDF 1초, 이미지 8~12초)", fontsize=13, color=MUTED)
        fig.tight_layout(rect=(0, 0.04, 1, 1))
        fig.savefig(DOCS / "e3-120-jobs.png", dpi=200)
        plt.close(fig)


if __name__ == "__main__":
    (RES / "tables.md").write_text(tables())
    print((RES / "tables.md").read_text())
    graphs()
    print(f"graphs in {DOCS}")
