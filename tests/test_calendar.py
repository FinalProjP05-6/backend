"""HR 달력 일정 (#189). Synthetic values only."""
import pytest

from app.api.demo_actor import ROLE_HEADER, USER_HEADER
from app.config import settings

HR = {ROLE_HEADER: "hr", USER_HEADER: "9001"}
EMP = {ROLE_HEADER: "employee", USER_HEADER: "1001"}
DEC = {"from": "2026-12-01", "to": "2026-12-31"}


@pytest.fixture(autouse=True)
def roles_on(monkeypatch):
    monkeypatch.setattr(settings, "demo_role_check", True)


def _add(client, **fields):
    body = {"event_date": "2026-12-08", "kind": "send", "title": "12월 급여 반영"} | fields
    r = client.post("/calendar/events", json=body, headers=HR)
    assert r.status_code == 201, r.text
    return r.json()


def _titles(client, **params):
    r = client.get("/calendar/events", params=DEC | params, headers=HR)
    assert r.status_code == 200
    return [e["title"] for e in r.json()["items"]]


def test_add_and_list_in_date_order(client):
    late = _add(client, event_date="2026-12-18", kind="todo", title="학자금 지급일 · 결과 안내")
    early = _add(client, status="plan", details={"to": "급여 담당 (인사팀)", "period": "12/1~12/7", "short": "급여 반영"})
    _add(client, event_date="2027-01-08", title="1월 급여 반영")  # outside the range
    assert early["created_by"] == "9001" and early["status"] == "plan" and early["details"]["short"] == "급여 반영"
    assert late["status"] == "todo" and late["program_code"] is None and late["details"] == {}
    assert _titles(client) == ["12월 급여 반영", "학자금 지급일 · 결과 안내"]


def test_every_program_unless_one_is_asked(client):
    _add(client, title="공통 급여 반영")
    _add(client, title="학자금 마감 안내", program_code="TUITION")
    _add(client, title="차량 서류 안내", program_code="VEHICLE")
    assert _titles(client) == ["공통 급여 반영", "학자금 마감 안내", "차량 서류 안내"]  # a program's dashboard too
    assert _titles(client, program_code="VEHICLE") == ["공통 급여 반영", "차량 서류 안내"]


def test_update_marks_done_and_clears_memo(client):
    e = _add(client, memo="12/7까지 승인 건")
    r = client.patch(f"/calendar/events/{e['id']}", json={"status": "done", "memo": None,
                                                           "details": {"last": "12/8 전달 완료"}}, headers=HR)
    assert r.status_code == 200
    body = r.json()
    assert (body["status"], body["memo"], body["details"], body["title"]) == ("done", None, {"last": "12/8 전달 완료"}, "12월 급여 반영")
    assert body["updated_at"] >= body["created_at"]


def test_delete_hides_it(client):
    e = _add(client)
    assert client.delete(f"/calendar/events/{e['id']}", headers=HR).status_code == 204
    assert _titles(client) == []
    assert client.patch(f"/calendar/events/{e['id']}", json={"status": "done"}, headers=HR).status_code == 404
    assert client.delete(f"/calendar/events/{e['id']}", headers=HR).status_code == 404


def test_hr_only(client):
    assert client.get("/calendar/events", params=DEC, headers=EMP).status_code == 403
    assert client.post("/calendar/events", json={"event_date": "2026-12-08", "kind": "todo", "title": "x"},
                       headers=EMP).status_code == 403


@pytest.mark.parametrize("body", [
    {"event_date": "2026-12-08", "kind": "meeting", "title": "x"},
    {"event_date": "2026-12-08", "kind": "todo", "title": ""},
    {"event_date": "2026-12-08", "kind": "todo", "title": "x", "status": "late"},
    {"event_date": "2026-12-08", "kind": "todo", "title": "x", "program_code": "LOAN"},
    {"event_date": "2026-12-08", "kind": "todo", "title": "x", "owner": "a"},
    {"event_date": "2026-12-08", "kind": "todo", "title": "x", "details": {"big": "가" * 3000}},
])
def test_bad_create_is_422(client, body):
    assert client.post("/calendar/events", json=body, headers=HR).status_code == 422


def test_bad_update_and_range_are_422(client):
    e = _add(client)
    assert client.patch(f"/calendar/events/{e['id']}", json={"title": None}, headers=HR).status_code == 422
    for params in ({"from": "2026-12-31", "to": "2026-12-01"}, {"from": "2026-01-01", "to": "2027-12-31"},
                   {"from": "2026-12-01"}):
        assert client.get("/calendar/events", params=params, headers=HR).status_code == 422
