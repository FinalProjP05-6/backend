"""시연용 역할 헤더 (#60): the role table of docs/api-examples/README.md, pinned cell by cell.

Not a user check: anyone can set the headers. Synthetic data only."""
import logging

import pytest
from sqlalchemy import select

from app.api.demo_actor import ROLE_HEADER, USER_HEADER
from app.config import settings
from app.db import SessionLocal
from app.models import Claim, ClaimDecision
from tests.conftest import make_pdf

APPLICATION = {"program_code": "TUITION", "beneficiary": "child", "student_name": "김하늘",
               "academic_year": 2026, "semester": "2", "requested_amount": 2_630_750}

A = {ROLE_HEADER: "employee", USER_HEADER: "emp-001"}
B = {ROLE_HEADER: "employee", USER_HEADER: "emp-002"}
HR = {ROLE_HEADER: "hr", USER_HEADER: "hr-001"}


@pytest.fixture
def roles_on(monkeypatch):
    monkeypatch.setattr(settings, "demo_role_check", True)


def _claim_with_document(client, headers) -> tuple[int, int]:
    claim_id = client.post("/claims", json=APPLICATION, headers=headers).json()["id"]
    r = client.post(f"/claims/{claim_id}/documents", headers=headers,
                    files={"file": ("a.pdf", make_pdf(), "application/pdf")})
    assert r.status_code == 202
    return claim_id, r.json()["document_id"]


@pytest.fixture
def claims(client, roles_on):
    """emp-001's claim ("own") and emp-002's claim ("other"), one document each."""
    own = _claim_with_document(client, A)
    other = _claim_with_document(client, B)
    return {"own": own, "other": other}


def _call(client, endpoint: str, target: tuple[int, int] | None, headers: dict):
    claim_id, doc_id = target or (0, 0)
    if endpoint == "create":
        return client.post("/claims", json=APPLICATION, headers=headers)
    if endpoint == "upload":
        return client.post(f"/claims/{claim_id}/documents", headers=headers,
                           files={"file": ("a.pdf", make_pdf(), "application/pdf")})
    if endpoint == "get":
        return client.get(f"/claims/{claim_id}", headers=headers)
    if endpoint == "list":
        return client.get("/claims", headers=headers)
    if endpoint == "file":
        return client.get(f"/claims/{claim_id}/documents/{doc_id}/file", headers=headers)
    if endpoint == "decide":
        return client.post(f"/claims/{claim_id}/decisions", headers=headers,
                           json={"decision": "rejected", "reason": "시연"})
    raise AssertionError(endpoint)


ENDPOINTS = ["create", "upload", "get", "list", "file", "decide"]

# (endpoint, who, whose claim, expected status). None: the endpoint takes no claim.
TABLE = [
    ("create", "employee", None, 201),
    ("create", "hr", None, 403),
    ("upload", "employee", "own", 202),
    ("upload", "employee", "other", 404),
    ("upload", "hr", "own", 403),
    ("get", "employee", "own", 200),
    ("get", "employee", "other", 404),
    ("get", "hr", "own", 200),
    ("get", "hr", "other", 200),
    ("list", "employee", None, 200),
    ("list", "hr", None, 200),
    ("file", "employee", "own", 200),
    ("file", "employee", "other", 404),
    ("file", "hr", "own", 200),
    ("file", "hr", "other", 200),
    ("decide", "employee", "own", 403),
    ("decide", "hr", "own", 201),
    ("decide", "hr", "other", 201),
]


@pytest.mark.parametrize("endpoint, who, whose, expected", TABLE,
                         ids=[f"{e}-{w}-{o or 'none'}" for e, w, o, _ in TABLE])
def test_role_table(client, claims, endpoint, who, whose, expected):
    r = _call(client, endpoint, claims[whose] if whose else None, A if who == "employee" else HR)
    assert r.status_code == expected, r.text
    if expected == 403:
        assert r.json()["detail"]["code"] == "DEMO_ROLE_FORBIDDEN"
    if expected == 404:
        # Same answer as a claim that does not exist: the other claim's existence is not revealed.
        missing = _call(client, endpoint, (999_999, 999_999), A)
        assert (missing.status_code, missing.json()) == (404, r.json())


BAD_HEADERS = {
    "none": {},
    "role-only-user": {USER_HEADER: "emp-001"},
    "unknown-role": {ROLE_HEADER: "superuser", USER_HEADER: "emp-001"},
    "role-case": {ROLE_HEADER: "HR", USER_HEADER: "hr-001"},
    "applicant-no-user": {ROLE_HEADER: "employee"},
    "empty-user": {ROLE_HEADER: "employee", USER_HEADER: ""},
    "long-user": {ROLE_HEADER: "employee", USER_HEADER: "e" * 65},
    "space-in-user": {ROLE_HEADER: "employee", USER_HEADER: "emp 001"},
    "hr-long-user": {ROLE_HEADER: "hr", USER_HEADER: "h" * 65},
}


@pytest.mark.parametrize("bad", BAD_HEADERS.values(), ids=BAD_HEADERS.keys())
@pytest.mark.parametrize("endpoint", ENDPOINTS)
def test_missing_or_malformed_headers_are_401(client, claims, endpoint, bad):
    r = _call(client, endpoint, claims["own"], bad)
    assert r.status_code == 401 and r.json()["detail"]["code"] == "DEMO_ROLE_REQUIRED"


def test_401_does_not_echo_header_values(client, roles_on):
    r = client.get("/claims", headers={ROLE_HEADER: "zz-role-x", USER_HEADER: "zz-user-x"})
    assert r.status_code == 401 and "zz-" not in r.text


def test_health_needs_no_headers(client, roles_on):
    assert client.get("/health").status_code == 200


def test_user_length_bounds(client, roles_on):
    assert client.post("/claims", headers={ROLE_HEADER: "employee", USER_HEADER: "e"}).status_code == 201
    assert client.post("/claims", headers={ROLE_HEADER: "employee", USER_HEADER: "e" * 64}).status_code == 201


def test_create_stores_the_applicant_and_responses_show_it(client, claims):
    """#70: HR shows whose claim it is. The demo user ID, never a name."""
    own_id = claims["own"][0]
    with SessionLocal() as s:
        assert s.scalar(select(Claim.applicant_id).where(Claim.id == own_id)) == "emp-001"
    for headers in (A, HR):
        assert client.get(f"/claims/{own_id}", headers=headers).json()["applicant_id"] == "emp-001"
        listed = {c["id"]: c["applicant_id"] for c in client.get("/claims", headers=headers).json()["items"]}
        assert listed[own_id] == "emp-001"
    # HR also sees the other employee's claim with its own ID; the employee never does (scope unchanged).
    other_id = claims["other"][0]
    assert {c["id"]: c["applicant_id"] for c in client.get("/claims", headers=HR).json()["items"]}[other_id] == "emp-002"
    assert other_id not in [c["id"] for c in client.get("/claims", headers=A).json()["items"]]


def test_applicant_lists_only_own_claims_hr_lists_all(client, claims, monkeypatch):
    monkeypatch.setattr(settings, "demo_role_check", False)
    legacy = client.post("/claims").json()["id"]  # no applicant_id, like claims before #60
    monkeypatch.setattr(settings, "demo_role_check", True)
    own, other = claims["own"][0], claims["other"][0]

    assert [c["id"] for c in client.get("/claims", headers=A).json()["items"]] == [own]
    assert [c["id"] for c in client.get("/claims", headers=B).json()["items"]] == [other]
    assert [c["id"] for c in client.get("/claims", headers=HR).json()["items"]] == [legacy, other, own]
    # A claim without applicant_id is nobody's.
    assert client.get(f"/claims/{legacy}", headers=A).status_code == 404
    assert client.get(f"/claims/{legacy}", headers=HR).status_code == 200


def test_applicant_paging_does_not_hint_at_other_claims(client, claims):
    # emp-001 has one claim, emp-002 two. A full page of emp-001's must not point at a next page
    # that only emp-002's claims would fill.
    client.post("/claims", json=APPLICATION, headers=B)
    page = client.get("/claims", params={"limit": 1}, headers=A).json()
    assert [c["id"] for c in page["items"]] == [claims["own"][0]] and page["next_before_id"] is None
    hr_page = client.get("/claims", params={"limit": 1}, headers=HR).json()
    assert hr_page["next_before_id"] is not None


def _decided_by(decision_id: int) -> str | None:
    with SessionLocal() as s:
        return s.scalar(select(ClaimDecision.decided_by).where(ClaimDecision.id == decision_id))


@pytest.mark.parametrize("headers, body_name, expected", [
    (HR, None, "hr-001"),                         # header used when the body leaves it out
    (HR, "HR 담당자", "HR 담당자"),                  # the body wins (Korean names only fit in the body)
    ({ROLE_HEADER: "hr"}, None, None),            # hr without a user
])
def test_decided_by_falls_back_to_the_demo_user(client, claims, headers, body_name, expected):
    body = {"decision": "supplement_requested", "reason": "시연"} | ({"decided_by": body_name} if body_name else {})
    r = client.post(f"/claims/{claims['own'][0]}/decisions", json=body, headers=headers)
    assert r.status_code == 201 and r.json()["decided_by"] == expected == _decided_by(r.json()["id"])


def test_check_off_opens_everything_without_headers(client):
    claim_id = client.post("/claims").json()["id"]  # demo_roles_off (conftest) is the default
    assert client.get(f"/claims/{claim_id}").status_code == 200
    assert client.post(f"/claims/{claim_id}/decisions", json={"decision": "rejected", "reason": "x"}).status_code == 201
    with SessionLocal() as s:
        assert s.scalar(select(Claim.applicant_id).where(Claim.id == claim_id)) is None


def test_header_values_are_not_logged(client, roles_on, caplog):
    user = "zz-logcheck-001"
    headers = {ROLE_HEADER: "employee", USER_HEADER: user}
    with caplog.at_level(logging.DEBUG):
        claim_id = client.post("/claims", json=APPLICATION, headers=headers).json()["id"]
        client.post(f"/claims/{claim_id}/documents", headers=headers,
                    files={"file": ("a.pdf", make_pdf(), "application/pdf")})
        client.get(f"/claims/{claim_id}", headers=headers)
        client.get("/claims", headers={ROLE_HEADER: "employee", USER_HEADER: "bad user"})
    assert user not in caplog.text and "bad user" not in caplog.text
