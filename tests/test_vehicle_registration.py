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
from app.models import ExtractionResult, Job
from app.worker.extract import run_once
from app.worker.extract_mock import MockExtractor
from app.worker.extractor import ExtractionError
from tests.conftest import make_pdf

FIXTURES = Path(__file__).parent / "fixtures" / "vehicle"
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
def test_vehicle_reading_is_saved_and_shown_to_hr_as_produced(client, upload, name, owner_status):
    up = upload(make_pdf(marker=name), application=VEHICLE)
    ex = VehicleExtractor(name)
    assert run_once(PostgresJobQueue(), ex) is True
    assert ex.calls == ["vehicle_registration"]

    with SessionLocal() as s:
        saved = s.scalars(select(ExtractionResult).where(ExtractionResult.document_id == up["document_id"])).one()
        # The vehicle policy reviews it (#127): one review job, run with the VEHICLE policy only
        # (tests/test_vehicle_review_e2e.py), never the tuition policy, J5 or amounts.
        assert len(s.scalars(select(Job).where(Job.document_id == up["document_id"], Job.kind == kinds.REVIEW)).all()) == 1
    assert saved.document_ai_version == "77be138+accurate+scenario=vehicle_registration"
    assert (saved.extraction_schema_version, saved.review_schema_version) == (
        "document-vehicle-registration-v3-draft", "document-vehicle-review-v2-draft")

    claim = _detail(client, up["claim_id"])
    [doc] = claim["documents"]
    # ready_for_policy_check waits for the policy check; a reading that already needs HR (공동명의
    # needs_review) is shown to HR right away while the check runs.
    screen = "processing" if owner_status == "extracted" else "hr_review"
    assert doc["screen_status"] == screen and claim["screen_status"] == screen
    assert doc["policy_check"]["status"] == "pending"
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
    assert row["screen_status"] == screen and row["documents"][0]["policy_check"]["status"] == "pending"
    # #109 list summary: the vehicle's own document type and unsettled fields, no policy review codes.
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


def test_vehicle_is_approved_without_an_amount(client, upload, tmp_path):
    from app.worker import review
    from app.worker.decision import MockDecisionClient
    from tests.vehicle_review_support import write_policy
    up = upload(make_pdf(marker="approve"), application=VEHICLE)
    run_once(PostgresJobQueue(), VehicleExtractor())
    # The policy check finishes first (#127); its result is a basis for HR, never the decision.
    setup = review.load_setup(write_policy(tmp_path), None)
    assert review.run_once(PostgresJobQueue(), {"VEHICLE": setup}, MockDecisionClient()) is True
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
