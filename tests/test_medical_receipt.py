"""진료비 계산서·영수증 (MEDICAL): upload -> medical scenario -> save -> HR detail and decision.

The fixtures are document-ai main 2d423b7 output (pinned when generated, #133; parser v8) for two synthetic receipts
(tests/fixtures/medical, generated PDFs with made-up values, read in auto: native text, no OCR):
- medical_ok: one receipt, every field extracted, followup "none".
- medical_two: two receipts on one page. Every field keeps both receipts as candidates with a null
  value and needs_review (DOCUMENT_SCOPE_SELECTION_REQUIRED); followup hr_review.
The fake extractor only binds them to the job (document id, run id, input hash) the way document-ai
would; every field is kept as produced.
"""
import copy
import hashlib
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
from app.worker.scenarios import SCENARIOS, result_version
from tests.conftest import make_pdf

FIXTURES = Path(__file__).parent / "fixtures" / "medical"
MEDICAL = {"program_code": "MEDICAL", "requested_amount": 70_000}


def fixture(name):
    return json.loads((FIXTURES / f"{name}.json").read_text())


class MedicalExtractor:
    """document-ai's medical output for scenario_id=medical; refuses anything else. The worker is set
    to accurate like the deployed one: the medical reading itself runs in auto (extract_document_ai)."""
    version = "f4c6655+accurate"

    def __init__(self, name="medical_ok", change=None):
        self.name, self.change, self.calls = name, change, []

    def extract(self, path, *, document_id, extraction_run_id, scenario_id="tuition"):
        self.calls.append(scenario_id)
        if scenario_id != "medical":
            raise ExtractionError("INVALID_SCENARIO", "test extractor reads medical only")
        sha = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        result = copy.deepcopy(fixture(self.name))
        for part in ("extraction", "review"):
            result[part].update(document_id=document_id, extraction_run_id=extraction_run_id, source_sha256=sha)
        if self.change:
            self.change(result)
        return result


def _detail(client, claim_id):
    return client.get(f"/claims/{claim_id}").json()


def test_medical_application_takes_only_the_requested_amount(client):
    created = client.post("/claims", json=MEDICAL)
    assert created.status_code == 201
    assert _detail(client, created.json()["id"])["application"] == {"requested_amount": 70_000}
    for bad in ({"program_code": "MEDICAL"}, {**MEDICAL, "requested_amount": "70000"},
                {**MEDICAL, "requested_amount": -1}, {**MEDICAL, "patient_name": "가상환자"},
                {**MEDICAL, "semester": "2"}):
        assert client.post("/claims", json=bad).status_code == 422, bad


def test_medical_reading_is_saved_and_shown_to_hr_as_produced(client, upload):
    up = upload(make_pdf(marker="medical"), application=MEDICAL)
    ex = MedicalExtractor()
    assert run_once(PostgresJobQueue(), ex) is True
    assert ex.calls == ["medical"]
    with SessionLocal() as s:
        saved = s.scalars(select(ExtractionResult).where(ExtractionResult.document_id == up["document_id"])).one()
        # No medical policy yet: nothing is queued for review-worker (tuition policy, J5, amounts).
        assert s.scalars(select(Job).where(Job.document_id == up["document_id"], Job.kind == kinds.REVIEW)).all() == []
    # Read in auto (no accurate mode for medical): the reuse key does not claim accurate.
    assert saved.document_ai_version == "f4c6655+scenario=medical"
    assert (saved.extraction_schema_version, saved.review_schema_version) == (
        "document-medical-receipt-v1-draft", "document-medical-review-v1-draft")

    claim = _detail(client, up["claim_id"])
    [doc] = claim["documents"]
    # followup "none" (every field read) still goes to HR: HR makes every decision.
    assert doc["screen_status"] == "hr_review" and claim["screen_status"] == "hr_review"
    assert doc["policy_check"] == {"status": "not_available"} and claim["policy_amount"] is None
    reading = doc["reading"]
    assert reading["document_type"] == "medical_receipt" and reading["followup"]["action"] == "none"
    assert reading["fields"] == saved.review["fields"]
    assert {k: f["normalized_value"] for k, f in reading["fields"].items()} == {
        "provider_name": "가상안심병원", "patient_name": "가상환자", "service_start_date": "2026-12-01",
        "gross_medical_amount": 200000, "insurer_burden_amount": 120000, "patient_burden_amount": 80000,
        "noncovered_amount": 20000, "paid_amount": 70000}
    ids = {e["id"] for e in reading["evidence"]}
    for f in reading["fields"].values():
        assert f["status"] == "extracted" and set(f["value_evidence_refs"]) <= ids


def test_two_receipts_keep_both_candidates_and_no_value(client, upload):
    up = upload(make_pdf(marker="two"), application=MEDICAL)
    run_once(PostgresJobQueue(), MedicalExtractor("medical_two"))
    [doc] = _detail(client, up["claim_id"])["documents"]
    assert doc["screen_status"] == "hr_review" and doc["reading"]["followup"]["action"] == "hr_review"
    paid = doc["reading"]["fields"]["paid_amount"]
    # The same 70,000원 on both receipts is neither picked nor summed.
    assert paid["normalized_value"] is None and paid["status"] == "needs_review"
    assert [c["normalized_value"] for c in paid["candidates"]] == [70000, 70000]


@pytest.mark.parametrize(("action", "accepted"), [("none", True), ("hr_review", True),
                                                  ("ready_for_policy_check", False), ("reject_and_request_reupload", False)])
def test_medical_followup_is_checked_against_its_own_contract(client, upload, action, accepted):
    up = upload(make_pdf(marker=f"followup-{action}"), application=MEDICAL)
    run_once(PostgresJobQueue(), MedicalExtractor(change=lambda r: r["review"]["followup"].update(action=action)))
    [doc] = _detail(client, up["claim_id"])["documents"]
    if accepted:
        assert doc["processing"]["status"] == "succeeded"
    else:
        assert doc["screen_status"] == "system_failed"
        assert doc["processing"]["error"]["code"] == "UNEXPECTED_RESULT"


def test_tuition_contract_still_refuses_followup_none(client, upload):
    class NoneFollowup(MockExtractor):
        def extract(self, *a, **k):
            result = super().extract(*a, **k)
            result["review"]["followup"]["action"] = "none"
            return result

    up = upload(make_pdf(marker="tuition-none"))
    run_once(PostgresJobQueue(), NoneFollowup(sleep=lambda _: None))
    assert _detail(client, up["claim_id"])["documents"][0]["processing"]["error"]["code"] == "UNEXPECTED_RESULT"


def test_result_version_drops_only_the_accurate_mark_for_medical():
    medical, vehicle = SCENARIOS["MEDICAL"], SCENARIOS["VEHICLE"]
    assert result_version("abc+accurate", medical) == "abc+scenario=medical"
    assert result_version("abc+accurate+items-v1", medical) == "abc+scenario=medical"
    assert result_version("abc+paddle", medical) == "abc+paddle+scenario=medical"
    assert result_version("abc", medical) == "abc+scenario=medical"
    assert result_version("abc+accurate", vehicle) == "abc+accurate+scenario=vehicle_registration"


def test_hr_approval_without_a_policy_needs_a_reason_and_stays_within_the_request(client, upload):
    up = upload(make_pdf(marker="decide"), application=MEDICAL)
    run_once(PostgresJobQueue(), MedicalExtractor())
    url = f"/claims/{up['claim_id']}/decisions"
    assert client.post(url, json={"decision": "approved", "approved_amount": 80_000,
                                  "reason": "환자부담총액 기준"}).json()["detail"]["code"] == "APPROVED_AMOUNT_EXCEEDS_REQUEST"
    # No policy amount to agree with: approving any amount is an HR call and needs a reason.
    assert client.post(url, json={"decision": "approved", "approved_amount": 70_000}).json()["detail"]["code"] == \
        "DECISION_REASON_REQUIRED"
    r = client.post(url, json={"decision": "approved", "approved_amount": 70_000, "reason": "실제납부액 확인"})
    assert r.status_code == 201
    assert _detail(client, up["claim_id"])["screen_status"] == "approved"


def test_program_switches_live_in_one_scenario_table():
    """policy_review and pays_out are both Scenario fields (#111 review): a new program sets both in
    one place. 의료비: no policy yet but pays out; 차량: a policy (#127) but no payout; unknown/none: tuition defaults."""
    from app.worker.scenarios import pays_out, policy_review
    assert (policy_review("TUITION"), pays_out("TUITION")) == (True, True)
    assert (policy_review("VEHICLE"), pays_out("VEHICLE")) == (True, False)
    assert (policy_review("MEDICAL"), pays_out("MEDICAL")) == (False, True)
    assert (policy_review(None), pays_out(None)) == (True, True)
    assert (policy_review("UNKNOWN"), pays_out("UNKNOWN")) == (True, True)
