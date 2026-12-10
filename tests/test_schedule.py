"""일정 (#171): dates HR sets (신청 마감일 per program, 급여 마감일, 지급일) and the late-claim check at
stage ① verification. Synthetic values only."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.api.demo_actor import ROLE_HEADER, USER_HEADER
from app.config import settings

EMP = {ROLE_HEADER: "employee", USER_HEADER: "1001"}
HR = {ROLE_HEADER: "hr", USER_HEADER: "9001"}
TODAY = datetime.now(ZoneInfo("Asia/Seoul")).date()


@pytest.fixture(autouse=True)
def roles_on(monkeypatch):
    monkeypatch.setattr(settings, "demo_role_check", True)


def _set(client, kind, due_date, program_code=None, headers=HR):
    body = {"due_date": due_date.isoformat() if due_date else None}
    if program_code is not None:
        body["program_code"] = program_code
    return client.put(f"/schedule/{kind}", json=body, headers=headers)


def test_empty_until_hr_sets_a_date(client):
    assert client.get("/schedule", headers=EMP).json() == {"items": []}


def test_hr_sets_dates_and_everyone_reads_the_current_one(client):
    assert _set(client, "apply_deadline", TODAY, "TUITION").status_code == 200
    moved = _set(client, "apply_deadline", TODAY + timedelta(days=7), "TUITION").json()
    assert moved["set_by"] == "9001" and moved["program_code"] == "TUITION"
    _set(client, "apply_deadline", TODAY, "MEDICAL")
    _set(client, "payroll_cutoff", TODAY + timedelta(days=3))
    _set(client, "payment_date", TODAY + timedelta(days=10))
    for headers in (EMP, HR):
        items = client.get("/schedule", headers=headers).json()["items"]
        assert [(i["kind"], i["program_code"], i["due_date"]) for i in items] == [
            ("apply_deadline", "MEDICAL", TODAY.isoformat()),
            ("apply_deadline", "TUITION", (TODAY + timedelta(days=7)).isoformat()),
            ("payment_date", None, (TODAY + timedelta(days=10)).isoformat()),
            ("payroll_cutoff", None, (TODAY + timedelta(days=3)).isoformat()),
        ]
        assert all("set_by" not in i for i in items)


def test_clearing_keeps_the_history(client):
    _set(client, "payroll_cutoff", TODAY)
    assert _set(client, "payroll_cutoff", None).status_code == 200
    assert client.get("/schedule", headers=HR).json()["items"] == []
    history = client.get("/schedule/history", headers=HR, params={"kind": "payroll_cutoff"}).json()["items"]
    assert [h["due_date"] for h in history] == [None, TODAY.isoformat()]


def test_only_hr_changes_and_reads_history(client):
    assert _set(client, "payroll_cutoff", TODAY, headers=EMP).status_code == 403
    assert client.get("/schedule/history", headers=EMP).status_code == 403
    assert client.get("/schedule").status_code == 401


@pytest.mark.parametrize(("kind", "body"), [
    ("apply_deadline", {"due_date": "2026-12-11"}),  # per program
    ("closing", {"due_date": "2026-12-11"}),
    ("payroll_cutoff", {"due_date": "12/11"}),
    ("payroll_cutoff", {"due_date": "2026-12-11", "program_code": "LOAN"}),
    ("payroll_cutoff", {"due_date": "2026-12-11", "note": "x"}),
])
def test_bad_input_is_422(client, kind, body):
    assert client.put(f"/schedule/{kind}", json=body, headers=HR).status_code == 422


def _checks(client, application):
    claim_id = client.post("/claims", json=application, headers=EMP).json()["id"]
    v = client.get(f"/claims/{claim_id}/verification", headers=HR).json()
    return v["status"], {c["check"]: c for c in v["verifications"][0]["checks"]}


MEDICAL = {"program_code": "MEDICAL", "requested_amount": 10_000}


def test_late_claim_is_taken_and_marked_for_hr(client):
    _set(client, "apply_deadline", TODAY - timedelta(days=1), "MEDICAL")
    status, checks = _checks(client, MEDICAL)
    assert status == "needs_review"
    assert checks["applied_by_deadline"]["status"] == "needs_review"
    assert (TODAY - timedelta(days=1)).isoformat() in checks["applied_by_deadline"]["reason"]


def test_claim_on_the_deadline_day_passes(client):
    _set(client, "apply_deadline", TODAY, "MEDICAL")
    status, checks = _checks(client, MEDICAL)
    assert status == "passed" and checks["applied_by_deadline"]["status"] == "passed"


def test_no_check_without_the_programs_deadline(client):
    _set(client, "apply_deadline", TODAY - timedelta(days=1), "TUITION")  # another program
    _set(client, "payroll_cutoff", TODAY - timedelta(days=1))  # not an apply deadline
    status, checks = _checks(client, MEDICAL)
    assert "applied_by_deadline" not in checks and status == "passed"
