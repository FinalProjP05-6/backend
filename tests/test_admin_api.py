"""시스템 관리자 API (#199): 작업 상태·재처리·감사 로그. 가상 값만 쓴다."""
from datetime import date

import pytest
from sqlalchemy import text

from app.api.demo_actor import ROLE_HEADER, USER_HEADER
from app.config import settings
from app.db import engine
from app.jobs.memory import MemoryJobQueue

ADMIN = {ROLE_HEADER: "admin", USER_HEADER: "0001"}
HR = {ROLE_HEADER: "hr", USER_HEADER: "9001"}


def _job_of(document_id):
    with engine.begin() as conn:
        return conn.execute(text("SELECT id FROM jobs WHERE document_id = :d AND kind = 'extract'"),
                            {"d": document_id}).scalar_one()


def _kill(job_id, code="OCR_TIMEOUT", status="dead"):
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET status = :s, attempt_count = 3, last_error_code = :c, last_error = :e "
                          "WHERE id = :id"), {"s": status, "c": code, "e": code, "id": job_id})


def test_only_admin_reads_and_admin_cannot_use_claim_apis(client, monkeypatch):
    monkeypatch.setattr(settings, "demo_role_check", True)
    assert client.get("/admin/jobs", headers=HR).status_code == 403
    assert client.get("/admin/audit-logs", headers=HR).status_code == 403
    assert client.post("/admin/jobs/1/retry", headers=HR).status_code == 403
    assert client.get("/admin/jobs").status_code == 401
    assert client.get("/admin/jobs", headers=ADMIN).status_code == 200
    assert client.get("/claims", headers=ADMIN).status_code == 403


def test_jobs_list_open_and_failed_with_counts(client, upload):
    queued = upload()
    failed = upload()
    job_id = _job_of(failed["document_id"])
    _kill(job_id)
    body = client.get("/admin/jobs").json()
    assert body["counts"] == {"queued": 1, "running": 0, "retry": 0, "failed": 1}
    by_id = {j["id"]: j for j in body["jobs"]}
    row = by_id[job_id]
    assert (row["state"], row["status"], row["error_code"], row["attempts"], row["claim_id"]) == (
        "failed", "dead", "OCR_TIMEOUT", 3, failed["claim_id"])
    assert by_id[_job_of(queued["document_id"])]["state"] == "queued"
    assert body["avg_seconds"] is None


def test_retry_requeues_once_and_is_recorded(client, upload, monkeypatch):
    up = upload()
    job_id = _job_of(up["document_id"])
    assert client.post(f"/admin/jobs/{job_id}/retry").status_code == 409  # still queued
    _kill(job_id, status="failed")
    monkeypatch.setattr(settings, "demo_role_check", True)
    r = client.post(f"/admin/jobs/{job_id}/retry", headers=ADMIN)
    assert r.status_code == 200
    assert (r.json()["state"], r.json()["attempts"]) == ("queued", 0)
    assert client.post(f"/admin/jobs/{job_id}/retry", headers=ADMIN).json()["detail"]["code"] == "JOB_NOT_FAILED"
    assert client.post("/admin/jobs/999999/retry", headers=ADMIN).status_code == 404
    items = client.get("/admin/audit-logs", headers=ADMIN, params={"q": "다시 처리"}).json()["items"]
    assert len(items) == 1
    assert (items[0]["actor"], items[0]["target"], items[0]["source"]) == ("0001", f"작업 {job_id}", "admin")
    assert "OCR_TIMEOUT" in items[0]["detail"] and f"신청 {up['claim_id']}" in items[0]["detail"]


def test_audit_log_merges_sources_newest_first_without_reason_text(client, upload):
    up = upload()
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO claim_decisions (claim_id, decision, reason, decided_by, basis, created_at) "
                          "VALUES (:c, 'rejected', '사적인 사유 문장', '9001', '{}', now() - interval '1 hour')"),
                     {"c": up["claim_id"]})
    assert client.put("/schedule/payroll_cutoff", json={"due_date": date(2026, 12, 24).isoformat()}).status_code == 200
    items = client.get("/admin/audit-logs").json()["items"]
    assert [i["source"] for i in items] == ["schedule", "decision"]
    assert items[1]["action"] == "HR 결정: 반려" and items[1]["actor"] == "9001"
    assert all("사적인" not in (i["detail"] + i["action"] + i["target"]) for i in items)
    assert client.get("/admin/audit-logs", params={"q": "급여"}).json()["items"][0]["source"] == "schedule"
    assert client.get("/admin/audit-logs", params={"q": "없는 말"}).json()["items"] == []


def test_memory_queue_requeue_matches_contract():
    q = MemoryJobQueue()
    job_id = q.enqueue(None, kind="extract", document_id=1, input_sha256="0" * 64)
    assert q.requeue(None, job_id) is False
    q.jobs[job_id].status, q.jobs[job_id].attempt_count = "dead", 3
    assert q.requeue(None, job_id) is True
    assert (q.jobs[job_id].status, q.jobs[job_id].attempt_count) == ("queued", 0)
    assert q.claim(kind="extract", lease_seconds=30).id == job_id
