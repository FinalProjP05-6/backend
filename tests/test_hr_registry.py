"""인사 정보 (#140): the synthetic registry (migration 0017), stage ① at POST /claims,
the tuition payment history on approval, and the read APIs. Synthetic people only."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import select

from app import hr_registry
from app.api.demo_actor import ROLE_HEADER, USER_HEADER
from app.config import settings
from app.db import SessionLocal, engine
from tests.hr_seed import seed
from app.models import BenefitHistory, Claim, ClaimVerification, Employee, FamilyMember
from app.jobs.postgres import PostgresJobQueue
from app.worker import extract
from app.worker.decision import MockDecisionClient
from app.worker.review import run_once
from tests.conftest import make_pdf
from tests.test_review_worker import TableExtractor, policy_path, setup  # noqa: F401 (fixtures)

EMP = {ROLE_HEADER: "employee", USER_HEADER: "1001"}
OTHER = {ROLE_HEADER: "employee", USER_HEADER: "1002"}
UNKNOWN = {ROLE_HEADER: "employee", USER_HEADER: "emp-999"}
HR = {ROLE_HEADER: "hr", USER_HEADER: "9001"}
TUITION = {"program_code": "TUITION", "beneficiary": "child", "student_name": "김하늘",
           "academic_year": 2026, "semester": "2", "requested_amount": 3_000_000}


@pytest.fixture(autouse=True)
def roles_on(monkeypatch):
    monkeypatch.setattr(settings, "demo_role_check", True)


def _claim(client, headers, application=TUITION):
    r = client.post("/claims", json=application, headers=headers)
    assert r.status_code == 201
    return r.json()["id"]


def _verification(client, claim_id, headers=HR):
    r = client.get(f"/claims/{claim_id}/verification", headers=headers)
    assert r.status_code == 200
    return r.json()


def _checks(body):
    return {c["check"]: c["status"] for c in body["verifications"][-1]["checks"]}


def test_seed_is_idempotent():
    with engine.begin() as conn:
        seed(conn)
        seed(conn)
    with SessionLocal() as s:
        assert sorted(e.employee_no for e in s.scalars(select(Employee))) == ["1001", "1002", "9001"]
        assert len(s.scalars(select(FamilyMember)).all()) == 4
        assert len(s.scalars(select(BenefitHistory)).all()) == 4


def test_registered_child_passes_and_is_linked(client):
    claim_id = _claim(client, EMP, TUITION | {"student_name": "김 하늘"})  # spacing aside
    body = _verification(client, claim_id)
    assert body["status"] == "passed" and body["employee_registered"] and body["beneficiary_registered"]
    assert _checks(body) == {"employee_registered": "passed", "employee_eligible": "passed",
                             "beneficiary_registered": "passed"}
    with SessionLocal() as s:
        claim = s.get(Claim, claim_id)
        assert s.get(Employee, claim.employee_id).employee_no == "1001"
        assert s.get(FamilyMember, claim.beneficiary_id).name == "김하늘"
    # Codes only: no name or birth date in the record.
    assert "김하늘" not in str(body) and "2006" not in str(body)


@pytest.mark.parametrize("headers,application,check", [
    (EMP, TUITION | {"student_name": "김가상"}, "beneficiary_registered"),       # not a registered child
    (OTHER, TUITION, "beneficiary_registered"),                                 # someone else's child
    (EMP, TUITION | {"beneficiary": "self", "student_name": "김하늘"}, "beneficiary_registered"),
    (UNKNOWN, TUITION, "employee_registered"),
])
def test_mismatches_are_recorded_for_hr_not_refused(client, headers, application, check):
    claim_id = _claim(client, headers, application)  # 201: never refused at this stage
    body = _verification(client, claim_id)
    assert body["status"] == "needs_review" and _checks(body)[check] == "needs_review"
    assert not body["beneficiary_registered"]


@pytest.fixture
def contract_1002():
    """1002 as a contract employee for one test; the registry is not reset between tests."""
    def grade(value):
        with SessionLocal() as s, s.begin():
            s.scalars(select(Employee).where(Employee.employee_no == "1002")).one().grade = value
    grade("contract")
    yield
    grade("regular")


def test_not_eligible_grade_needs_review_for_tuition_only(client, contract_1002):
    tuition = _verification(client, _claim(client, OTHER, TUITION | {"student_name": "박지우"}))
    assert _checks(tuition)["employee_eligible"] == "needs_review"
    vehicle = _verification(client, _claim(client, OTHER, {"program_code": "VEHICLE"}))
    assert vehicle["status"] == "passed" and "beneficiary_registered" not in _checks(vehicle)


def test_applicant_sees_own_verification_only(client):
    own = _claim(client, EMP)
    assert _verification(client, own, EMP)["status"] == "passed"
    assert client.get(f"/claims/{own}/verification", headers=OTHER).status_code == 404


def test_no_login_no_verification(client, monkeypatch):
    monkeypatch.setattr(settings, "demo_role_check", False)
    claim_id = client.post("/claims", json=TUITION).json()["id"]
    assert client.get(f"/claims/{claim_id}/verification").json()["status"] == "not_available"


def test_tuition_approval_adds_a_payment_row(client, setup):  # noqa: F811
    claim_id = _claim(client, EMP)
    _read_and_review(client, claim_id, EMP, setup)
    ok = client.post(f"/claims/{claim_id}/decisions", headers=HR, json={"decision": "approved", "approved_amount": 3_000_000})
    assert ok.status_code == 201
    history = client.get("/employees/1001/benefit-history", headers=HR).json()
    service = [i for i in history["items"] if i["source"] == "service"]
    assert [(i["claim_id"], i["academic_year"], i["semester"], i["amount"]) for i in service] == [(claim_id, 2026, "2", 3_000_000)]
    with SessionLocal() as s:
        child = s.scalars(select(FamilyMember).where(FamilyMember.name == "김하늘")).one().id
    assert history["tuition_terms"][str(child)] == 3  # two legacy terms + this one
    me = client.get("/me", headers=EMP).json()
    assert next(f["tuition_terms"] for f in me["family"] if f["id"] == child) == 3  # the applicant sees it too


def test_concurrent_approvals_for_same_child_and_term_only_record_one_payment(client, setup, monkeypatch):  # noqa: F811
    first = _claim(client, EMP)
    second = _claim(client, EMP, TUITION | {"student_name": "김하늘(金)"})
    for claim_id in (first, second):
        _read_and_review(client, claim_id, EMP, setup)
    child_id = _child_id("김하늘")
    barrier = Barrier(2, timeout=10)
    record_payment = hr_registry.record_tuition_payment

    def record_concurrently(session, claim, amount):
        barrier.wait()
        record_payment(session, claim, amount)

    monkeypatch.setattr(hr_registry, "record_tuition_payment", record_concurrently)

    def approve(claim_id):
        return client.post(f"/claims/{claim_id}/decisions", headers=HR, json={
            "decision": "approved", "approved_amount": 3_000_000, "reason": "대상 확인", "beneficiary_id": child_id,
        })

    with ThreadPoolExecutor(max_workers=2) as workers:
        responses = dict(zip((first, second), workers.map(approve, (first, second))))
    assert sorted(response.status_code for response in responses.values()) == [201, 409]
    winner = next(claim_id for claim_id, response in responses.items() if response.status_code == 201)
    loser = second if winner == first else first
    assert responses[loser].json()["detail"]["code"] == "DUPLICATE_TUITION_APPROVAL"
    assert client.get(f"/claims/{loser}", headers=HR).json()["decisions"] == []
    with SessionLocal() as session:
        service = session.scalars(select(BenefitHistory).where(BenefitHistory.source == "service"))
        assert [row.claim_id for row in service] == [winner]


@pytest.mark.parametrize(("application", "expected_status"), [
    ({"academic_year": 2025}, 409),  # legacy payment for this child in 2025 semester 2
    ({"academic_year": 2025, "semester": "summer"}, 201),
    ({"academic_year": 2025, "student_name": "김바다"}, 201),
    ({}, 201),  # 2026 semester 2 has no payment despite the rejected claim
])
def test_prior_payment_must_match_child_year_and_semester(client, setup, application, expected_status):  # noqa: F811
    application = TUITION | application
    rejected = _claim(client, EMP, application)
    assert client.post(f"/claims/{rejected}/decisions", headers=HR, json={
        "decision": "rejected", "reason": "서류 불일치",
    }).status_code == 201
    claim_id = _claim(client, EMP, application)
    _read_and_review(client, claim_id, EMP, setup)
    response = client.post(f"/claims/{claim_id}/decisions", headers=HR, json={
        "decision": "approved", "approved_amount": 3_000_000, "reason": "증빙 확인",
    })
    assert response.status_code == expected_status, response.text
    if expected_status == 409:
        assert response.json()["detail"]["code"] == "DUPLICATE_TUITION_APPROVAL"


def _read_and_review(client, claim_id, headers, setup):  # noqa: F811
    r = client.post(f"/claims/{claim_id}/documents", headers=headers, files={"file": ("a.pdf", make_pdf(), "application/pdf")})
    assert r.status_code == 202
    assert extract.run_once(PostgresJobQueue(), TableExtractor())
    assert run_once(PostgresJobQueue(), setup, MockDecisionClient())


def _child_id(name):
    with SessionLocal() as s:
        return s.scalars(select(FamilyMember).where(FamilyMember.name == name)).one().id


def test_hr_names_the_child_when_the_student_did_not_match(client, setup):  # noqa: F811
    claim_id = _claim(client, EMP, TUITION | {"student_name": "김하늘(金)"})  # 표기 차이: needs_review
    assert not _verification(client, claim_id)["beneficiary_registered"]
    _read_and_review(client, claim_id, EMP, setup)
    wrong = client.post(f"/claims/{claim_id}/decisions", headers=HR, json={
        "decision": "approved", "approved_amount": 3_000_000, "reason": "표기 차이 확인", "beneficiary_id": _child_id("박지우")})
    assert wrong.status_code == 422 and wrong.json()["detail"]["code"] == "BENEFICIARY_INVALID"
    ok = client.post(f"/claims/{claim_id}/decisions", headers=HR, json={
        "decision": "approved", "approved_amount": 3_000_000, "reason": "표기 차이 확인", "beneficiary_id": _child_id("김하늘")})
    assert ok.status_code == 201
    history = client.get("/employees/1001/benefit-history", headers=HR).json()
    assert history["tuition_terms"][str(_child_id("김하늘"))] == 3 and history["unassigned_tuition_terms"] == 0


def test_unnamed_and_seasonal_payments_are_not_counted_as_terms(client, setup):  # noqa: F811
    unnamed = _claim(client, EMP, TUITION | {"student_name": "김하늘(金)"})
    _read_and_review(client, unnamed, EMP, setup)
    assert client.post(f"/claims/{unnamed}/decisions", headers=HR, json={
        "decision": "approved", "approved_amount": 3_000_000, "reason": "확인"}).status_code == 201
    with SessionLocal() as s, s.begin():  # an exceptional summer-session approval
        s.add(BenefitHistory(employee_id=s.get(Claim, unnamed).employee_id, family_member_id=_child_id("김하늘"),
                             program_code="TUITION", kind="tuition", academic_year=2026, semester="summer",
                             amount=500_000, source="service"))
    history = client.get("/employees/1001/benefit-history", headers=HR).json()
    assert history["tuition_terms"][str(_child_id("김하늘"))] == 2  # the two legacy regular terms
    assert history["unassigned_tuition_terms"] == 1


def test_rejection_adds_no_payment_row(client):
    claim_id = _claim(client, EMP)
    assert client.post(f"/claims/{claim_id}/decisions", headers=HR, json={"decision": "rejected", "reason": "중복"}).status_code == 201
    with SessionLocal() as s:
        assert s.scalars(select(BenefitHistory).where(BenefitHistory.source == "service")).first() is None


def test_me_shows_birth_years_only(client):
    me = client.get("/me", headers=EMP).json()
    assert (me["employee_no"], me["name"]) == ("1001", "김사원")
    assert [(f["relation"], f["name"], f["birth_year"]) for f in me["family"]] == [
        ("spouse", "이배우", 1991), ("child", "김하늘", 2006), ("child", "김바다", 2007)]
    assert "birth_date" not in str(me)
    # The two legacy regular terms of 김하늘 (seed), the same count HR sees in benefit-history.
    assert [f["tuition_terms"] for f in me["family"]] == [0, 2, 0] and me["unassigned_tuition_terms"] == 0
    history = client.get("/employees/1001/benefit-history", headers=HR).json()
    assert history["tuition_terms"] == {str(me["family"][1]["id"]): 2}
    assert client.get("/me", headers=UNKNOWN).json()["detail"]["code"] == "EMPLOYEE_NOT_FOUND"
    assert client.get("/me", headers=HR).status_code == 403


def test_employee_record_is_hr_only(client):
    record = client.get("/employees/1001", headers=HR).json()
    assert record["birth_date"] == "1990-01-01" and len(record["family"]) == 3 and record["source"] == "demo_seed"
    assert client.get("/employees/1001", headers=EMP).status_code == 403
    assert client.get("/employees/1001/benefit-history", headers=EMP).status_code == 403
    assert client.get("/employees/0000", headers=HR).status_code == 404
