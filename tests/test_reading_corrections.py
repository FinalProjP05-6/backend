"""HR 판독 수정 후 재검사 (#138): POST /claims/{id}/documents/{doc}/corrections saves HR's values without
editing the reading and queues the policy check again; the review-worker lays the values over the reading.
Synthetic documents only (mock extractor, test policy, mock Decision AI)."""
import pytest
from sqlalchemy import select

from app.api.demo_actor import ROLE_HEADER, USER_HEADER
from app.config import settings
from app.db import SessionLocal
from app.jobs.postgres import PostgresJobQueue
from app.models import ExtractionResult, ReadingCorrection, ReviewResult
from app.worker import extract
from app.worker.decision import MockDecisionClient
from app.worker.review import run_once
from tests.test_hr_decisions import APPLICATION, reviewed  # noqa: F401 (fixture)
from tests.test_review_worker import TableExtractor, policy_path, setup  # noqa: F401 (fixtures)


class UnsureAmount(TableExtractor):
    """The paid amount was read but not confirmed (needs_review): the check cannot calculate it."""

    def extract(self, path, **ids):
        result = super().extract(path, **ids)
        result["review"]["fields"]["paid_amount"].update(status="needs_review", reason="금액 확인 필요")
        return result


class HrReviewReading(TableExtractor):
    """A reading document-ai sends to HR (followup hr_review): the screen is hr_review, not processing,
    while the check runs, so only the correction guard stops an approval."""

    def extract(self, path, **ids):
        result = super().extract(path, **ids)
        result["review"]["followup"]["action"] = "hr_review"
        return result


class ReuploadReading(TableExtractor):
    def extract(self, path, **ids):
        result = super().extract(path, **ids)
        result["review"]["followup"]["action"] = "reject_and_request_reupload"
        return result


def _read(client, upload, setup, extractor):  # noqa: F811
    up = upload(application=APPLICATION)
    assert extract.run_once(PostgresJobQueue(), extractor)
    _review(setup)
    return up["claim_id"], up["document_id"]


def _doc(client, claim_id):
    return client.get(f"/claims/{claim_id}").json()["documents"][0]


def _correct(client, claim_id, document_id, **fields):
    return client.post(f"/claims/{claim_id}/documents/{document_id}/corrections", json={"fields": fields})


def _review(setup):  # noqa: F811
    assert run_once(PostgresJobQueue(), setup, MockDecisionClient())


@pytest.fixture
def unsure(client, upload, setup):  # noqa: F811
    up = upload(application=APPLICATION)
    assert extract.run_once(PostgresJobQueue(), UnsureAmount())
    _review(setup)
    pc = _doc(client, up["claim_id"])["policy_check"]
    assert (pc["calculation_status"], pc["amount"]) == ("undetermined", None)
    return up["claim_id"], up["document_id"]


def test_confirming_an_unsure_value_recalculates_with_it(client, unsure, setup):  # noqa: F811
    claim_id, doc_id = unsure
    r = _correct(client, claim_id, doc_id, paid_amount=3_000_000)
    assert r.status_code == 201
    saved = r.json()
    assert saved["fields"] == {"paid_amount": 3_000_000}
    assert saved["changes"] == [{"field": "paid_amount", "before": 3_000_000, "after": 3_000_000,
                                 "action": "confirmed"}]

    # Queued: the old result is not shown as the check for the corrected values, and approval waits.
    doc = _doc(client, claim_id)
    assert doc["correction"]["id"] == saved["id"] and doc["policy_check"]["status"] == "pending"
    blocked = client.post(f"/claims/{claim_id}/decisions",
                          json={"decision": "approved", "approved_amount": 3_000_000, "reason": "확인"})
    assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "REVIEW_IN_PROGRESS"

    _review(setup)
    doc = _doc(client, claim_id)
    pc = doc["policy_check"]
    assert (pc["status"], pc["calculation_status"], pc["amount"]) == ("completed", "calculated", 3_000_000)
    assert pc["job_id"] == saved["review_job_id"]
    paid = pc["inputs"]["money"]["paid_amount"]["value"]
    assert (paid["state"], paid["value"], paid["method"]) == ("available", 3_000_000, "hr_correction")
    # The reading itself is what was extracted.
    assert doc["reading"]["fields"]["paid_amount"]["status"] == "needs_review"
    with SessionLocal() as s:
        stored = s.scalars(select(ExtractionResult)).one()
        assert stored.review["fields"]["paid_amount"]["status"] == "needs_review"
        assert s.scalars(select(ReviewResult).order_by(ReviewResult.id.desc())).first().correction_id == saved["id"]

    approved = client.post(f"/claims/{claim_id}/decisions", json={"decision": "approved", "approved_amount": 3_000_000})
    assert approved.status_code == 201
    [basis] = approved.json()["basis"]["documents"]
    assert basis["correction_id"] == saved["id"] and basis["amount"] == 3_000_000


def test_corrections_accumulate_and_null_takes_one_back(client, reviewed, setup):  # noqa: F811
    doc_id = _doc(client, reviewed)["id"]
    first = _correct(client, reviewed, doc_id, paid_amount=2_500_000).json()
    _review(setup)
    pc = _doc(client, reviewed)["policy_check"]
    assert pc["calculation_status"] == "undetermined"  # rows no longer add up to the corrected amount

    second = _correct(client, reviewed, doc_id, student_name=" 박가상 ").json()
    assert second["fields"] == {"paid_amount": 2_500_000, "student_name": "박가상"}
    assert [c["field"] for c in second["changes"]] == ["student_name"]

    back = _correct(client, reviewed, doc_id, paid_amount=None).json()
    assert back["fields"] == {"student_name": "박가상"}
    assert back["changes"] == [{"field": "paid_amount", "before": 2_500_000, "after": 3_000_000, "action": "reverted"}]
    _review(setup)  # second
    _review(setup)  # back
    assert _doc(client, reviewed)["policy_check"]["job_id"] == back["review_job_id"]
    assert _doc(client, reviewed)["policy_check"]["calculation_status"] == "calculated"
    assert first["review_job_id"] < second["review_job_id"] < back["review_job_id"]


def test_taking_every_correction_back_reuses_the_reading_result(client, reviewed, setup):  # noqa: F811
    doc_id = _doc(client, reviewed)["id"]
    original = _doc(client, reviewed)["policy_check"]["result_id"]
    _correct(client, reviewed, doc_id, paid_amount=2_500_000)
    _review(setup)
    back = _correct(client, reviewed, doc_id, paid_amount=None).json()
    _review(setup)
    doc = _doc(client, reviewed)
    assert doc["correction"] is None  # nothing corrected any more
    pc = doc["policy_check"]
    assert pc["job_id"] == back["review_job_id"] and pc["reused"] and pc["amount"] == 3_000_000
    with SessionLocal() as s:
        assert s.get(ReviewResult, pc["result_id"]).reused_from_id == original


def test_approval_waits_for_the_check_after_every_correction_is_taken_back(client, reviewed, setup):  # noqa: F811
    doc_id = _doc(client, reviewed)["id"]
    _correct(client, reviewed, doc_id, paid_amount=2_500_000)
    _review(setup)
    _correct(client, reviewed, doc_id, paid_amount=None)  # queued, not run
    doc = _doc(client, reviewed)
    assert doc["correction"] is None and doc["policy_check"]["status"] == "pending"
    blocked = client.post(f"/claims/{reviewed}/decisions", json={"decision": "approved", "approved_amount": 3_000_000})
    assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "REVIEW_IN_PROGRESS"


def test_review_history_keeps_every_run(client, reviewed, setup):  # noqa: F811
    doc_id = _doc(client, reviewed)["id"]
    c1 = _correct(client, reviewed, doc_id, paid_amount=2_500_000).json()
    _review(setup)
    c2 = _correct(client, reviewed, doc_id, paid_amount=3_000_000).json()  # not run yet
    history = client.get(f"/claims/{reviewed}/documents/{doc_id}/review-history").json()
    runs = history["runs"]
    assert [r["correction"] and r["correction"]["id"] for r in runs] == [None, c1["id"], c2["id"]]
    assert [r["status"] for r in runs] == ["completed", "completed", "pending"]
    assert [r["calculation_status"] for r in runs] == ["calculated", "undetermined", None]
    assert runs[1]["conditions"] and all(set(c) == {"condition_id", "status"} for c in runs[1]["conditions"])


@pytest.mark.parametrize("fields,code", [
    ({"paid_amount": "3,000,000"}, "CORRECTION_VALUE_INVALID"),
    ({"paid_amount": -1}, "CORRECTION_VALUE_INVALID"),
    ({"paid_amount": True}, "CORRECTION_VALUE_INVALID"),
    ({"payment_date": "2026/08/25"}, "CORRECTION_VALUE_INVALID"),
    ({"student_name": "   "}, "CORRECTION_VALUE_INVALID"),
    ({"no_such_field": 1}, "CORRECTION_FIELD_UNKNOWN"),
    ({}, "CORRECTION_EMPTY"),
])
def test_invalid_corrections_are_refused(client, reviewed, fields, code):
    r = _correct(client, reviewed, _doc(client, reviewed)["id"], **fields)
    assert r.status_code == 422 and r.json()["detail"]["code"] == code
    with SessionLocal() as s:
        assert s.scalars(select(ReadingCorrection)).first() is None


def test_same_value_again_is_no_change(client, reviewed):
    doc_id = _doc(client, reviewed)["id"]
    assert _correct(client, reviewed, doc_id, payment_date="2026-08-24").status_code == 201
    again = _correct(client, reviewed, doc_id, payment_date="2026-08-24")
    assert again.status_code == 409 and again.json()["detail"]["code"] == "CORRECTION_NO_CHANGE"
    nothing = _correct(client, reviewed, doc_id, school_name=None)  # never corrected
    assert nothing.status_code == 409 and nothing.json()["detail"]["code"] == "CORRECTION_NO_CHANGE"


def test_no_correction_before_the_reading_or_after_a_final_decision(client, upload, reviewed):
    up = upload(application=APPLICATION)  # not read yet
    r = _correct(client, up["claim_id"], up["document_id"], paid_amount=1)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "READING_NOT_READY"

    doc_id = _doc(client, reviewed)["id"]
    assert client.post(f"/claims/{reviewed}/decisions",
                       json={"decision": "rejected", "reason": "중복 신청"}).status_code == 201
    closed = _correct(client, reviewed, doc_id, paid_amount=1)
    assert closed.status_code == 409 and closed.json()["detail"]["code"] == "CLAIM_CLOSED"
    other = _correct(client, up["claim_id"], doc_id, paid_amount=1)
    assert other.status_code == 404 and other.json()["detail"]["code"] == "DOCUMENT_NOT_FOUND"


def test_only_hr_corrects(client, reviewed, monkeypatch):
    monkeypatch.setattr(settings, "demo_role_check", True)
    doc_id = client.get(f"/claims/{reviewed}", headers={ROLE_HEADER: "hr", USER_HEADER: "hr-001"}).json()["documents"][0]["id"]
    employee = {ROLE_HEADER: "employee", USER_HEADER: "emp-001"}
    r = client.post(f"/claims/{reviewed}/documents/{doc_id}/corrections", headers=employee,
                    json={"fields": {"paid_amount": 1}})
    assert r.status_code in (403, 404)
    hr = {ROLE_HEADER: "hr", USER_HEADER: "hr-001"}
    ok = client.post(f"/claims/{reviewed}/documents/{doc_id}/corrections", headers=hr,
                     json={"fields": {"paid_amount": 2_000_000}})
    assert ok.status_code == 201 and ok.json()["created_by"] == "hr-001"
    hist = client.get(f"/claims/{reviewed}/documents/{doc_id}/review-history", headers=employee)
    assert hist.status_code in (403, 404)


def test_a_correction_changed_after_queuing_is_not_reviewed(client, reviewed, setup):  # noqa: F811
    doc_id = _doc(client, reviewed)["id"]
    saved = _correct(client, reviewed, doc_id, paid_amount=2_500_000).json()
    with SessionLocal() as s, s.begin():
        s.get(ReadingCorrection, saved["id"]).fields = {"paid_amount": 1}  # not what the job was queued with
    _review(setup)
    pc = _doc(client, reviewed)["policy_check"]
    assert pc["status"] == "failed" and pc["error"]["code"] == "EXTRACTION_RESULT_NOT_FOUND"



def test_approval_waits_for_the_recheck_of_an_hr_review_document(client, upload, setup):  # noqa: F811
    claim_id, doc_id = _read(client, upload, setup, HrReviewReading())
    assert _doc(client, claim_id)["screen_status"] == "hr_review"
    _correct(client, claim_id, doc_id, payment_date="2026-08-24")
    doc = _doc(client, claim_id)
    assert doc["screen_status"] == "hr_review" and doc["policy_check"]["status"] == "pending"
    blocked = client.post(f"/claims/{claim_id}/decisions", json={"decision": "approved", "approved_amount": 3_000_000,
                                                                 "reason": "확인"})
    assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "REVIEW_IN_PROGRESS"
    _review(setup)
    assert client.post(f"/claims/{claim_id}/decisions", json={"decision": "approved", "approved_amount": 3_000_000,
                                                               "reason": "확인"}).status_code == 201


def test_no_approval_on_a_failed_recheck(client, upload, setup):  # noqa: F811
    claim_id, doc_id = _read(client, upload, setup, HrReviewReading())
    saved = _correct(client, claim_id, doc_id, payment_date="2026-08-24").json()
    with SessionLocal() as s, s.begin():
        s.get(ReadingCorrection, saved["id"]).fields = {"paid_amount": 1}  # the job no longer matches
    _review(setup)
    assert _doc(client, claim_id)["policy_check"]["status"] == "failed"
    body = {"decision": "approved", "approved_amount": 3_000_000, "reason": "확인"}
    blocked = client.post(f"/claims/{claim_id}/decisions", json=body)
    assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "CORRECTION_REVIEW_FAILED"
    # Taking the correction back queues the reading's own check again (its result is reused).
    assert _correct(client, claim_id, doc_id, paid_amount=None).status_code == 201
    _review(setup)
    assert client.post(f"/claims/{claim_id}/decisions", json=body).status_code == 201


def test_a_document_to_upload_again_is_not_corrected(client, upload, setup):  # noqa: F811
    claim_id, doc_id = _read(client, upload, setup, ReuploadReading())
    assert _doc(client, claim_id)["screen_status"] == "reupload_candidate"
    r = _correct(client, claim_id, doc_id, paid_amount=3_000_000)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "DOCUMENT_REUPLOAD_REQUIRED"


def _list_attention(client, claim_id):
    row = next(c for c in client.get("/claims").json()["items"] if c["id"] == claim_id)
    return row["documents"][0]["attention_fields"]


def test_the_list_drops_a_field_hr_corrected_and_shows_it_again_when_taken_back(client, unsure, setup):  # noqa: F811
    """목록 attention_fields는 상세처럼 HR이 고친 칸을 문제 칸에서 뺀다. 되돌리면 다시 나온다."""
    claim_id, doc_id = unsure
    assert {"field": "paid_amount", "status": "needs_review"} in _list_attention(client, claim_id)

    _correct(client, claim_id, doc_id, paid_amount=3_000_000)
    assert all(f["field"] != "paid_amount" for f in _list_attention(client, claim_id))

    _review(setup)
    _correct(client, claim_id, doc_id, paid_amount=None)
    assert {"field": "paid_amount", "status": "needs_review"} in _list_attention(client, claim_id)
