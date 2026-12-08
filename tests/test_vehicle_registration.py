"""자동차등록증 (VEHICLE): upload -> vehicle_registration scenario -> save -> HR detail and list.

The fixtures are document-ai 77be138 output for two synthetic certificates (tests/fixtures/vehicle,
made from a generated PDF with made-up values): a sole owner (ready_for_policy_check) and 공동명의
"홍길동 외 1명" (owner_name needs_review, JOINT_OWNERSHIP). The fake extractor only binds them to the
job (document id, run id, input hash) the way document-ai would; every field is kept as produced.
"""
import copy
import json
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.jobs import kinds
from app.jobs.postgres import PostgresJobQueue
from app.models import ExtractionResult, Job, ReviewResult
from app.rule_engine.policy_review import main as policy_review
from app.worker import review
from app.worker.decision import MockDecisionClient
from app.worker.extract import run_once
from app.worker.extract_mock import MockExtractor
from app.worker.extractor import ExtractionError
from tests.conftest import make_pdf

FIXTURES = Path(__file__).parent / "fixtures" / "vehicle"
ROOT = Path(__file__).resolve().parents[1]
VEHICLE_POLICY = "VH-DESIGN-20261207-v1-draft"
VEHICLE = {"program_code": "VEHICLE"}
TUITION = {"program_code": "TUITION", "beneficiary": "self", "student_name": "가상직원",
           "academic_year": 2026, "semester": "2", "requested_amount": 1_000_000}


def fixture(name):
    return json.loads((FIXTURES / f"{name}.json").read_text())


class VehicleExtractor:
    """document-ai's vehicle output for scenario_id=vehicle_registration; refuses anything else, like
    document-ai would not read a tuition document as a vehicle one."""
    version = "77be138+accurate"

    def __init__(self, name="vehicle_ok", change=None):
        self.name, self.calls, self.change = name, [], change

    def extract(self, path, *, document_id, extraction_run_id, scenario_id="tuition"):
        self.calls.append(scenario_id)
        if scenario_id != "vehicle_registration":
            raise ExtractionError("INVALID_SCENARIO", "test extractor reads vehicle only")
        import hashlib
        sha = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        result = copy.deepcopy(fixture(self.name))
        for part in ("extraction", "review"):
            result[part].update(document_id=document_id, extraction_run_id=extraction_run_id, source_sha256=sha)
        for e in result["extraction"]["evidence"]:
            e["document_id"] = document_id
        if self.change:
            self.change(result)
        return result


@pytest.fixture(scope="session")
def vehicle_setup(tmp_path_factory):
    """The vehicle design policy (#122), compiled like the review-worker image does."""
    out = tmp_path_factory.mktemp("vehicle-policy") / "vehicle_design.json"
    assert policy_review([str(ROOT / "policies/examples/vehicle_design_authoring.yaml"),
                          "--bindings", str(ROOT / "policies/examples/vehicle_design_bindings.yaml"),
                          "--runtime-output", str(out), "--require-executable"]) == 0
    return review.load_setup(out, None)


class StructuredOwnership:
    """decision_ai.decide on the packaged vehicle profile, as DecisionAiClient calls it for VEHICLE
    (provider None), with a model client that must not be called: C3 settles sole/joint from the
    owner structure alone (decision-ai #90)."""
    version = "structured-only"

    def decide(self, request, *, policy=None, plan=None):
        import decision_ai

        class NoModel:
            def __getattr__(self, name):
                raise AssertionError(f"model call {name}")
        model = decision_ai.CommonDecisionRequest.model_validate(request)
        return decision_ai.decide(model, provider=None, client=NoModel()).model_dump(mode="json")

    def is_retryable(self, result):
        return False


def _read_and_review(up, setup, name="vehicle_ok", client=None):
    assert run_once(PostgresJobQueue(), VehicleExtractor(name)) is True
    assert review.run_once(PostgresJobQueue(), {"VEHICLE": setup}, client or MockDecisionClient()) is True
    with SessionLocal() as s:
        return s.scalars(select(ReviewResult).where(ReviewResult.document_id == up["document_id"])).one()


def _detail(client, claim_id):
    return client.get(f"/claims/{claim_id}").json()


def _row(client, claim_id):
    return next(c for c in client.get("/claims").json()["items"] if c["id"] == claim_id)


def test_vehicle_application_takes_only_the_program(client):
    created = client.post("/claims", json=VEHICLE)
    assert created.status_code == 201
    assert client.get(f"/claims/{created.json()['id']}").json()["application"] == {}
    # Tuition fields are not accepted on a vehicle claim, and tuition still needs its own.
    assert client.post("/claims", json={**VEHICLE, "requested_amount": 1}).status_code == 422
    assert client.post("/claims", json={"program_code": "TUITION"}).status_code == 422
    assert client.post("/claims", json={"program_code": "MEDICAL"}).status_code == 422


@pytest.mark.parametrize(("name", "owner_status"), [("vehicle_ok", "extracted"), ("vehicle_joint", "needs_review")])
def test_vehicle_reading_is_saved_and_shown_to_hr_as_produced(client, upload, vehicle_setup, name, owner_status):
    up = upload(make_pdf(marker=name), application=VEHICLE)
    ex = VehicleExtractor(name)
    assert run_once(PostgresJobQueue(), ex) is True
    assert ex.calls == ["vehicle_registration"]

    with SessionLocal() as s:
        saved = s.scalars(select(ExtractionResult).where(ExtractionResult.document_id == up["document_id"])).one()
        # #122: queued for review-worker with the vehicle policy (never the tuition one).
        assert len(s.scalars(select(Job).where(Job.document_id == up["document_id"], Job.kind == kinds.REVIEW)).all()) == 1
    assert review.run_once(PostgresJobQueue(), {"VEHICLE": vehicle_setup}, MockDecisionClient()) is True
    assert saved.document_ai_version == "77be138+accurate+scenario=vehicle_registration"
    assert (saved.extraction_schema_version, saved.review_schema_version) == (
        "document-vehicle-registration-v3-draft", "document-vehicle-review-v2-draft")

    claim = _detail(client, up["claim_id"])
    [doc] = claim["documents"]
    assert doc["screen_status"] == "hr_review" and claim["screen_status"] == "hr_review"
    check = doc["policy_check"]
    assert check["status"] == "completed" and check["policy"]["policy_version"] == VEHICLE_POLICY
    # Mock Decision AI does not judge C3, so the check stays undetermined; no amount either way.
    assert (check["calculation_status"], check["amount"], check["eligible_amount"]) == ("undetermined", None, None)
    # No amount because nothing is paid, not because one is missing (qodo #128).
    assert check["payout"] == "none"
    assert claim["policy_amount"] is None
    reading = doc["reading"]
    assert reading["document_type"] == "vehicle_registration_certificate"
    # Every field comes back exactly as stored: values, statuses, reasons, owners and evidence links.
    assert reading["fields"] == saved.review["fields"]
    owner = reading["fields"]["owner_name"]
    assert owner["status"] == owner_status and owner["mapping_confidence"] is None
    assert reading["fields"]["registration_date"]["normalized_value"] is None  # not found stays null
    ids = {e["id"] for e in reading["evidence"]}
    assert set(owner["evidence_refs"]) <= ids
    assert all(len(e["bbox"]) == 4 for e in reading["evidence"])

    row = _row(client, up["claim_id"])
    assert row["screen_status"] == "hr_review" and row["documents"][0]["policy_check"]["status"] == "completed"
    assert row["documents"][0]["policy_check"]["payout"] == "none"
    # #109 list summary: the vehicle's own document type and unsettled fields.
    summary = row["documents"][0]
    assert summary["document_type"] == "vehicle_registration_certificate"
    assert ({"field": "owner_name", "status": owner_status} in summary["attention_fields"]) == (owner_status != "extracted")


def test_same_file_is_not_shared_between_tuition_and_vehicle(client, upload):
    content = make_pdf(marker="shared")
    tuition = upload(content, application=TUITION)
    run_once(PostgresJobQueue(), MockExtractor(sleep=lambda _: None))
    vehicle = upload(content, application=VEHICLE)
    ex = VehicleExtractor()
    run_once(PostgresJobQueue(), ex)
    assert ex.calls == ["vehicle_registration"]  # read again, not reused from the tuition result
    with SessionLocal() as s:
        rows = {r.document_id: r for r in s.scalars(select(ExtractionResult).where(
            ExtractionResult.document_id.in_([tuition["document_id"], vehicle["document_id"]])))}
    assert rows[vehicle["document_id"]].reused_from_id is None
    assert rows[tuition["document_id"]].review["schema_version"] == "document-review-v2-draft"
    assert _detail(client, tuition["claim_id"])["documents"][0]["policy_check"]["status"] == "pending"


def test_hr_can_decide_a_vehicle_claim_without_a_policy_amount(client, upload):
    up = upload(make_pdf(marker="decide"), application=VEHICLE)
    run_once(PostgresJobQueue(), VehicleExtractor("vehicle_joint"))
    r = client.post(f"/claims/{up['claim_id']}/decisions",
                    json={"decision": "supplement_requested", "reason": "공동명의 지분 확인 서류 필요"})
    assert r.status_code == 201
    assert _detail(client, up["claim_id"])["screen_status"] == "supplement_requested"


def test_vehicle_is_approved_without_an_amount(client, upload, vehicle_setup):
    up = upload(make_pdf(marker="approve"), application=VEHICLE)
    _read_and_review(up, vehicle_setup)
    url = f"/claims/{up['claim_id']}/decisions"
    # Nothing is paid for a vehicle: an amount (even 0) is refused instead of stored.
    for amount in (0, 1):
        r = client.post(url, json={"decision": "approved", "approved_amount": amount, "reason": "확인"})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "APPROVED_AMOUNT_NOT_ALLOWED"
    # No policy or requested amount to differ from, so no reason is needed.
    r = client.post(url, json={"decision": "approved"})
    assert r.status_code == 201 and r.json()["approved_amount"] is None and r.json()["reason"] is None
    claim = _detail(client, up["claim_id"])
    assert claim["screen_status"] == "approved" and claim["decisions"][-1]["approved_amount"] is None


def test_vehicle_approval_still_waits_for_the_reading(client, upload):
    up = upload(make_pdf(marker="early"), application=VEHICLE)
    r = client.post(f"/claims/{up['claim_id']}/decisions", json={"decision": "approved"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "REVIEW_IN_PROGRESS"


def test_vehicle_approval_waits_for_the_policy_check_even_when_hr_sees_the_reading(client, upload, vehicle_setup):
    """공동명의 is read as hr_review, so HR sees it before C3 runs. Without an amount nothing else stops
    an approval made before the check, so it waits (qodo #128). Other decisions do not wait."""
    up = upload(make_pdf(marker="joint-early"), application=VEHICLE)
    assert run_once(PostgresJobQueue(), VehicleExtractor("vehicle_joint")) is True
    url = f"/claims/{up['claim_id']}/decisions"
    [doc] = _detail(client, up["claim_id"])["documents"]
    assert (doc["screen_status"], doc["policy_check"]["status"]) == ("hr_review", "pending")
    r = client.post(url, json={"decision": "approved"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "REVIEW_IN_PROGRESS"

    assert review.run_once(PostgresJobQueue(), {"VEHICLE": vehicle_setup}, MockDecisionClient()) is True
    assert client.post(url, json={"decision": "approved"}).status_code == 201


def test_vehicle_read_before_its_policy_is_not_left_waiting(client, upload):
    """A vehicle document read before #122 has no review job and never gets one. Its check is
    not_available, so HR can decide it as before instead of it staying processing (qodo #128)."""
    up = upload(make_pdf(marker="before-policy"), application=VEHICLE)
    assert run_once(PostgresJobQueue(), VehicleExtractor("vehicle_ok")) is True  # ready_for_policy_check
    with SessionLocal() as s:
        for job in s.scalars(select(Job).where(Job.document_id == up["document_id"], Job.kind == kinds.REVIEW)):
            s.delete(job)
        s.commit()
    [doc] = _detail(client, up["claim_id"])["documents"]
    assert (doc["screen_status"], doc["policy_check"]["status"]) == ("hr_review", "not_available")
    # Approving without a policy check result needs a reason (#128 review).
    url = f"/claims/{up['claim_id']}/decisions"
    r = client.post(url, json={"decision": "approved"})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "DECISION_REASON_REQUIRED"
    assert client.post(url, json={"decision": "approved", "reason": "정책 도입 전 판독, 원본 확인"}).status_code == 201


def test_vehicle_approval_after_a_failed_check_needs_a_reason(client, upload, vehicle_setup):
    """The vehicle policy is not loaded (deploy without REVIEW_EXTRA_POLICY_PATHS): the review job fails
    with POLICY_PROGRAM_NOT_CONFIGURED. A bare approval would close the claim with nothing checked and
    no amount to compare, so HR has to say why (#128 review)."""
    up = upload(make_pdf(marker="check-failed"), application=VEHICLE)
    assert run_once(PostgresJobQueue(), VehicleExtractor("vehicle_ok")) is True
    assert review.run_once(PostgresJobQueue(), {"OTHER": vehicle_setup}, MockDecisionClient()) is True
    [doc] = _detail(client, up["claim_id"])["documents"]
    assert doc["policy_check"]["status"] == "failed"
    assert doc["policy_check"]["error"]["code"] == "POLICY_PROGRAM_NOT_CONFIGURED"
    url = f"/claims/{up['claim_id']}/decisions"
    r = client.post(url, json={"decision": "approved"})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "DECISION_REASON_REQUIRED"
    assert client.post(url, json={"decision": "approved", "reason": "규정 검사 실패, 원본 직접 확인"}).status_code == 201


@pytest.mark.parametrize("code", ["MIXED_DOCUMENT_PAGES", "MULTIPLE_VEHICLE_DOCUMENTS"])
def test_vehicle_kind_is_not_passed_when_document_ai_did_not_settle_the_classification(client, upload,
                                                                                       vehicle_setup, code):
    """A certificate with other pages mixed in (or several certificates) is still typed
    vehicle_registration_certificate, but document-ai leaves the classification needs_review. C1 follows
    the classification, not the type alone (#128 review)."""
    def mixed(result):
        result["extraction"]["classification"].update(status="needs_review", reason_code=code)
    up = upload(make_pdf(marker=f"mixed-{code}"), application=VEHICLE)
    assert run_once(PostgresJobQueue(), VehicleExtractor(change=mixed)) is True
    assert review.run_once(PostgresJobQueue(), {"VEHICLE": vehicle_setup}, MockDecisionClient()) is True
    with SessionLocal() as s:
        result = s.scalars(select(ReviewResult).where(ReviewResult.document_id == up["document_id"])).one()
    by_id = {c["condition_id"]: c for c in result.calculation_result["condition_results"]}
    assert by_id["document_kind"]["status"] == "review"
    fact = result.inputs["facts"]["extraction.classified_document_type"]["value"]
    assert fact["state"] == "needs_review" and code in fact["reason"]
    assert result.calculation_result["status"] == "undetermined"


def test_paid_programs_still_need_an_amount(client, upload):
    up = upload(make_pdf(marker="tuition-approve"), application=TUITION)
    run_once(PostgresJobQueue(), MockExtractor(sleep=lambda _: None))
    r = client.post(f"/claims/{up['claim_id']}/decisions", json={"decision": "approved", "reason": "확인"})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "APPROVED_AMOUNT_REQUIRED"


def _keys(value):
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in _keys(v)}
    if isinstance(value, list):
        return {k for v in value for k in _keys(v)}
    return set()


def _recovered_plate(result):
    """document-ai #192 shape for a plate OCR could not settle: the review field keeps the value null
    (needs_review) with re-read candidates; the re-read attempts stay in extraction.identifier_recovery."""
    field = result["review"]["fields"]["vehicle_registration_number"]
    field.update(status="needs_review", normalized_value=None, candidates=[
        {"normalized_value": "12가3456", "source": "identifier_recovery", "evidence_refs": field.get("evidence_refs", [])},
        {"normalized_value": "12거3456", "source": "identifier_recovery", "evidence_refs": field.get("evidence_refs", [])}])
    result["extraction"]["identifier_recovery"] = {"calls": 2, "fields": {"vehicle_registration_number": {
        "initial_value_refs": [], "attempts": [{"calls": 2}], "candidates": ["12가3456", "12거3456"]}}}


def test_reread_candidates_reach_hr_but_recovery_stays_in_the_database(client, upload):
    """#123: candidates are shown as produced and never become the value; identifier_recovery (the
    re-read attempts) is stored but not part of the HR detail (2026-12-07 decision)."""
    up = upload(make_pdf(marker="recovered"), application=VEHICLE)
    assert run_once(PostgresJobQueue(), VehicleExtractor(change=_recovered_plate)) is True

    with SessionLocal() as s:
        saved = s.scalars(select(ExtractionResult).where(ExtractionResult.document_id == up["document_id"])).one()
        assert saved.extraction["identifier_recovery"]["calls"] == 2
    detail = client.get(f"/claims/{up['claim_id']}").json()
    assert "identifier_recovery" not in _keys(detail) and "attempts" not in _keys(detail)
    plate = detail["documents"][0]["reading"]["fields"]["vehicle_registration_number"]
    assert plate["status"] == "needs_review" and plate["normalized_value"] is None
    assert [c["normalized_value"] for c in plate["candidates"]] == ["12가3456", "12거3456"]
    row = _row(client, up["claim_id"])
    assert {"field": "vehicle_registration_number", "status": "needs_review"} in row["documents"][0]["attention_fields"]


@pytest.mark.parametrize(("name", "ownership"), [
    ("vehicle_ok", "sole_individual"),     # 개인 단독 명의: C3 passes
    ("vehicle_joint", "joint"),            # 공동명의: HR checks the co-owner
])
def test_vehicle_review_runs_rules_and_ownership_without_an_amount(client, upload, vehicle_setup,
                                                                   name, ownership):
    """#122: C1 document kind and the required fields by rule, C3 ownership by Decision AI (structured,
    no model call). Whether the owner is the applying employee is not matched yet, so even a sole owner
    stays undetermined with owner_identity in review: never a pass on an unchecked owner. A vehicle
    pays nothing, so there is no amount, not 0. Needs the review dependency group (decision-ai), like
    the review-worker image; CI without it skips."""
    pytest.importorskip("decision_ai")
    up = upload(make_pdf(marker=f"review-{name}"), application=VEHICLE)
    result = _read_and_review(up, vehicle_setup, name, StructuredOwnership())
    assert result.policy_ref["policy_version"] == VEHICLE_POLICY
    [decision] = result.decision_responses
    assert (decision["condition_id"], decision["judgment"]["value"], decision["decision_method"]) == (
        "ownership_type", ownership, "structured_fields")
    calc = result.calculation_result
    assert (calc["status"], calc["amount"], calc["eligible_amount"], calc["payout"]) == (
        "undetermined", None, None, "none")
    by_id = {c["condition_id"]: c["status"] for c in calc["condition_results"]}
    assert by_id["document_kind"] == "pass"
    # C1 passes on the settled classification, with document-ai's classification evidence.
    kind = result.inputs["facts"]["extraction.classified_document_type"]["value"]
    assert kind["state"] == "available" and kind["evidence_refs"]
    assert by_id["owner_identity"] == "review"
    owner = result.inputs["facts"]["employee.vehicle_owner_identity"]
    assert (owner["source"], owner["value"]["state"]) == ("none", "unavailable")
    assert by_id["ownership_type"] == ("pass" if ownership == "sole_individual" else "review")
    assert by_id["required_fields"] == ("pass" if name == "vehicle_ok" else "review")
    claim = _detail(client, up["claim_id"])
    assert claim["policy_amount"] is None and claim["screen_status"] == "hr_review"

