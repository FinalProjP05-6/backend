"""POST /claims/{id}/decisions: HR decisions, append-only, with the basis fixed at decision time.
Synthetic documents only (mock extractor, test policy)."""
import threading

import pytest

from app.api.claims import _claim_view, _policy_amount
from app.db import SessionLocal
from app.jobs.postgres import PostgresJobQueue
from app.models import Claim
from app.worker import extract
from app.worker.decision import MockDecisionClient
from app.worker.review import run_once
from tests.conftest import make_pdf
from tests.test_review_worker import TableExtractor, policy_path, setup  # noqa: F401 (fixtures)

APPLICATION = {"program_code": "TUITION", "beneficiary": "child", "student_name": "김하늘",
               "academic_year": 2026, "semester": "2", "requested_amount": 3_000_000}


@pytest.fixture
def reviewed(client, upload, setup):  # noqa: F811
    """A claim whose one document was read and policy-checked: calculated, 3,000,000."""
    up = upload(application=APPLICATION)
    assert extract.run_once(PostgresJobQueue(), TableExtractor())
    assert run_once(PostgresJobQueue(), setup, MockDecisionClient())
    pc = client.get(f"/claims/{up['claim_id']}").json()["documents"][0]["policy_check"]
    assert (pc["calculation_status"], pc["amount"]) == ("calculated", 3_000_000)
    return up["claim_id"]


def _decide(client, claim_id, **body):
    return client.post(f"/claims/{claim_id}/decisions", json=body)


def test_approval_matching_the_policy_check_closes_the_claim(client, reviewed):
    r = _decide(client, reviewed, decision="approved", approved_amount=3_000_000, decided_by="HR 담당자")
    assert r.status_code == 201
    saved = r.json()
    assert (saved["decision"], saved["approved_amount"], saved["reason"]) == ("approved", 3_000_000, None)
    [doc] = saved["basis"]["documents"]
    assert doc["calculation_status"] == "calculated" and doc["amount"] == 3_000_000
    assert doc["review_result_id"] and doc["policy"]["policy_version"] == "TUITION-INTEGRATION-v1-draft"

    body = client.get(f"/claims/{reviewed}").json()
    assert body["screen_status"] == "approved"
    assert body["hr_decision"]["id"] == saved["id"] and [d["id"] for d in body["decisions"]] == [saved["id"]]
    # Closed: nothing after a final decision.
    again = _decide(client, reviewed, decision="rejected", reason="중복")
    assert again.status_code == 409 and again.json()["detail"]["code"] == "CLAIM_CLOSED"


def test_approval_different_from_the_policy_check_needs_a_reason(client, reviewed):
    r = _decide(client, reviewed, decision="approved", approved_amount=2_500_000)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "DECISION_REASON_REQUIRED"
    ok = _decide(client, reviewed, decision="approved", approved_amount=2_500_000, reason="학생회비 제외 확인")
    assert ok.status_code == 201 and ok.json()["reason"] == "학생회비 제외 확인"


def test_approval_cannot_exceed_the_requested_amount(client, reviewed):
    r = _decide(client, reviewed, decision="approved", approved_amount=3_000_001, reason="x")
    assert r.status_code == 422 and r.json()["detail"]["code"] == "APPROVED_AMOUNT_EXCEEDS_REQUEST"


def _claim_policy_amount(claim_id):
    with SessionLocal() as s:
        return _policy_amount(_claim_view(s, s.get(Claim, claim_id)))


def test_one_calculated_document_is_the_claim_amount(reviewed):
    assert _claim_policy_amount(reviewed) == 3_000_000


def test_several_documents_are_not_added_up(client, reviewed, setup):  # noqa: F811
    # A second document of the same payment (the receipt next to the certificate): each is calculated
    # at 3,000,000. Their sum would count the payment twice, so the claim amount is undetermined (not
    # 6,000,000) and approving the requested amount is an HR exception that needs a reason.
    r = client.post(f"/claims/{reviewed}/documents", files={"file": ("receipt.pdf", make_pdf(), "application/pdf")})
    assert r.status_code == 202
    assert extract.run_once(PostgresJobQueue(), TableExtractor())
    assert run_once(PostgresJobQueue(), setup, MockDecisionClient())
    docs = client.get(f"/claims/{reviewed}").json()["documents"]
    assert [(d["policy_check"]["calculation_status"], d["policy_check"]["amount"]) for d in docs] == \
        [("calculated", 3_000_000)] * 2
    assert _claim_policy_amount(reviewed) is None

    r = _decide(client, reviewed, decision="approved", approved_amount=3_000_000)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "DECISION_REASON_REQUIRED"
    ok = _decide(client, reviewed, decision="approved", approved_amount=3_000_000, reason="같은 납부 건의 증명서·영수증")
    assert ok.status_code == 201
    # The basis keeps each document's own amount.
    assert [d["amount"] for d in ok.json()["basis"]["documents"]] == [3_000_000, 3_000_000]

def test_supplement_request_then_approval_keeps_the_history(client, reviewed):
    first = _decide(client, reviewed, decision="supplement_requested", reason="세부 항목이 있는 납입영수증을 올려 주세요.")
    assert first.status_code == 201
    assert client.get(f"/claims/{reviewed}").json()["screen_status"] == "supplement_requested"
    listed = client.get("/claims", params={"screen_status": "supplement_requested"}).json()["items"]
    assert [c["id"] for c in listed] == [reviewed] and listed[0]["hr_decision"]["decision"] == "supplement_requested"

    second = _decide(client, reviewed, decision="approved", approved_amount=3_000_000)
    assert second.status_code == 201
    body = client.get(f"/claims/{reviewed}").json()
    assert [d["decision"] for d in body["decisions"]] == ["supplement_requested", "approved"]
    assert body["screen_status"] == "approved"


def test_policy_inquiry_keeps_the_claim_with_hr(client, reviewed):
    assert _decide(client, reviewed, decision="policy_inquiry", reason="반수 학생 회차 산입 기준 확인").status_code == 201
    body = client.get(f"/claims/{reviewed}").json()
    assert body["screen_status"] == "hr_review" and body["hr_decision"]["decision"] == "policy_inquiry"


@pytest.mark.parametrize("body, code", [
    ({"decision": "rejected"}, "DECISION_REASON_REQUIRED"),
    ({"decision": "rejected", "reason": "   "}, "DECISION_REASON_REQUIRED"),
    ({"decision": "supplement_requested", "reason": "x", "approved_amount": 1}, "APPROVED_AMOUNT_NOT_ALLOWED"),
    ({"decision": "approved"}, "APPROVED_AMOUNT_REQUIRED"),
])
def test_decision_rules(client, reviewed, body, code):
    r = _decide(client, reviewed, **body)
    assert r.status_code == 422 and r.json()["detail"]["code"] == code


@pytest.mark.parametrize("body", [
    {"decision": "paid"}, {"decision": "approved", "approved_amount": -1},
    {"decision": "approved", "approved_amount": "3000000"}, {"decision": "rejected", "reason": "x", "extra": 1},
])
def test_malformed_decision_is_refused(client, reviewed, body):
    assert _decide(client, reviewed, **body).status_code == 422


def test_cannot_approve_without_documents_or_while_processing(client, upload):
    empty = client.post("/claims", json=APPLICATION).json()["id"]
    r = _decide(client, empty, decision="approved", approved_amount=0, reason="x")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "NO_DOCUMENTS"
    up = upload(application=APPLICATION)  # queued, not read yet
    r = _decide(client, up["claim_id"], decision="approved", approved_amount=1, reason="x")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "REVIEW_IN_PROGRESS"
    # Rejecting or asking for more does not need a finished review.
    assert _decide(client, up["claim_id"], decision="rejected", reason="대상 학교 아님").status_code == 201


def test_unknown_claim_is_404(client):
    assert _decide(client, 999_999, decision="rejected", reason="x").status_code == 404


def test_concurrent_final_decisions_close_the_claim_once(client, reviewed):
    barrier, results = threading.Barrier(2), []

    def decide(kind):
        barrier.wait()
        body = {"decision": kind, "reason": "동시 결정"} | ({"approved_amount": 3_000_000} if kind == "approved" else {})
        results.append(client.post(f"/claims/{reviewed}/decisions", json=body).status_code)

    threads = [threading.Thread(target=decide, args=(k,)) for k in ("approved", "rejected")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == [201, 409]
    assert len(client.get(f"/claims/{reviewed}").json()["decisions"]) == 1


def test_new_claim_has_no_decision(client):
    claim_id = client.post("/claims").json()["id"]
    body = client.get(f"/claims/{claim_id}").json()
    assert body["hr_decision"] == {"status": "pending"} and body["decisions"] == []



def _reupload(client, claim_id, content=None):
    r = client.post(f"/claims/{claim_id}/documents",
                    files={"file": ("b.pdf", content or make_pdf(), "application/pdf")})
    assert r.status_code == 202
    return r.json()["document_id"]


def _review_all(setup):  # noqa: F811
    assert extract.run_once(PostgresJobQueue(), TableExtractor())
    assert run_once(PostgresJobQueue(), setup, MockDecisionClient())


def _listed(client, screen_status):
    return [c["id"] for c in client.get("/claims", params={"screen_status": screen_status}).json()["items"]]


def _superseded(body):
    return {d["id"]: d["superseded"] for d in body["documents"]}


def test_reupload_after_supplement_request_replaces_the_old_document(client, reviewed, setup):  # noqa: F811
    [old] = [d["id"] for d in client.get(f"/claims/{reviewed}").json()["documents"]]
    request = _decide(client, reviewed, decision="supplement_requested", reason="세부 항목이 있는 납입영수증을 올려 주세요.")
    assert request.status_code == 201
    assert _listed(client, "hr_review") == []

    new = _reupload(client, reviewed)
    body = client.get(f"/claims/{reviewed}").json()
    # Only the new document counts: processing, and the claim's policy check is the new one's (pending).
    assert body["screen_status"] == "processing" and body["policy_check"] == {"status": "pending"}
    assert _superseded(body) == {old: True, new: False}
    # The history and the latest decision stay as they were; only what the claim stands on moves.
    assert body["hr_decision"]["id"] == request.json()["id"]
    assert [d["decision"] for d in body["decisions"]] == ["supplement_requested"]
    assert _listed(client, "processing") == [reviewed] and _listed(client, "supplement_requested") == []
    [row] = client.get("/claims").json()["items"]
    assert {d["id"]: d["superseded"] for d in row["documents"]} == {old: True, new: False}

    _review_all(setup)
    body = client.get(f"/claims/{reviewed}").json()
    assert body["screen_status"] == "hr_review" and body["policy_check"] == {"status": "completed"}
    assert _listed(client, "hr_review") == [reviewed]

    # The requested amount is the new document's policy amount (not old + new): no reason needed.
    approved = _decide(client, reviewed, decision="approved", approved_amount=3_000_000)
    assert approved.status_code == 201, approved.text
    assert [d["document_id"] for d in approved.json()["basis"]["documents"]] == [new]
    body = client.get(f"/claims/{reviewed}").json()
    assert body["screen_status"] == "approved"
    assert [d["decision"] for d in body["decisions"]] == ["supplement_requested", "approved"]


def test_reupload_replaces_a_reupload_candidate(client, upload, setup):  # noqa: F811
    claim_id = upload(make_pdf(marker="MOCK-UNREADABLE"), application=APPLICATION)["claim_id"]
    _review_all(setup)
    assert client.get(f"/claims/{claim_id}").json()["screen_status"] == "reupload_candidate"
    assert _decide(client, claim_id, decision="supplement_requested", reason="다시 찍어 주세요.").status_code == 201

    _reupload(client, claim_id)
    _review_all(setup)
    # Without the replacement, the old reupload_candidate would outrank hr_review.
    assert client.get(f"/claims/{claim_id}").json()["screen_status"] == "hr_review"
    assert _decide(client, claim_id, decision="approved", approved_amount=3_000_000).status_code == 201


def test_documents_before_the_request_stay_effective_until_a_new_upload(client, reviewed, setup):  # noqa: F811
    _reupload(client, reviewed)  # uploaded before the request: not a replacement
    _review_all(setup)
    assert _decide(client, reviewed, decision="supplement_requested", reason="x").status_code == 201
    body = client.get(f"/claims/{reviewed}").json()
    assert body["screen_status"] == "supplement_requested"
    assert set(_superseded(body).values()) == {False}
    assert _listed(client, "supplement_requested") == [reviewed] and _listed(client, "hr_review") == []


def test_a_second_request_holds_and_keeps_the_first_replacement(client, reviewed, setup):  # noqa: F811
    [old] = [d["id"] for d in client.get(f"/claims/{reviewed}").json()["documents"]]
    assert _decide(client, reviewed, decision="supplement_requested", reason="1차").status_code == 201
    second = _reupload(client, reviewed)
    _review_all(setup)
    # HR can ask again (not final). The new request holds, and the first document stays replaced.
    assert _decide(client, reviewed, decision="supplement_requested", reason="2차").status_code == 201
    body = client.get(f"/claims/{reviewed}").json()
    assert body["screen_status"] == "supplement_requested" and _superseded(body) == {old: True, second: False}

    third = _reupload(client, reviewed)
    body = client.get(f"/claims/{reviewed}").json()
    assert body["screen_status"] == "processing"
    assert _superseded(body) == {old: True, second: True, third: False}


def test_policy_inquiry_after_a_reupload_keeps_the_replacement(client, reviewed, setup):  # noqa: F811
    [old] = [d["id"] for d in client.get(f"/claims/{reviewed}").json()["documents"]]
    assert _decide(client, reviewed, decision="supplement_requested", reason="x").status_code == 201
    new = _reupload(client, reviewed)
    _review_all(setup)
    assert _decide(client, reviewed, decision="policy_inquiry", reason="규정 확인").status_code == 201
    body = client.get(f"/claims/{reviewed}").json()
    assert body["screen_status"] == "hr_review" and _superseded(body) == {old: True, new: False}
    assert _decide(client, reviewed, decision="approved", approved_amount=3_000_000).status_code == 201


def test_no_document_is_superseded_without_a_supplement_request(client, reviewed):
    _reupload(client, reviewed)
    assert set(_superseded(client.get(f"/claims/{reviewed}").json()).values()) == {False}


@pytest.mark.parametrize("final", ["approved", "rejected"])
def test_final_decisions_ignore_later_uploads(client, reviewed, final):
    body = {"decision": final, "approved_amount": 3_000_000} if final == "approved" else {"decision": final, "reason": "x"}
    assert _decide(client, reviewed, **body).status_code == 201
    _reupload(client, reviewed)
    assert client.get(f"/claims/{reviewed}").json()["screen_status"] == final


def test_a_failed_check_on_the_replaced_document_no_longer_counts(client, upload, setup):  # noqa: F811
    class Negative(TableExtractor):  # the rule engine refuses it: policy check failed
        def extract(self, path, **ids):
            result = super().extract(path, **ids)
            result["review"]["fields"]["paid_amount"]["normalized_value"] = -3_000_000
            return result

    # Two pages: other bytes than the re-upload, so its extraction is not reused (input_sha256).
    claim_id = upload(make_pdf(pages=2), application=APPLICATION)["claim_id"]
    assert extract.run_once(PostgresJobQueue(), Negative())
    assert run_once(PostgresJobQueue(), setup, MockDecisionClient())
    body = client.get(f"/claims/{claim_id}").json()
    assert (body["screen_status"], body["policy_check"]) == ("system_failed", {"status": "failed"})
    assert _decide(client, claim_id, decision="supplement_requested", reason="다시 올려 주세요.").status_code == 201

    _reupload(client, claim_id)
    _review_all(setup)
    body = client.get(f"/claims/{claim_id}").json()
    assert (body["screen_status"], body["policy_check"]) == ("hr_review", {"status": "completed"})
    assert body["documents"][0]["policy_check"]["status"] == "failed"  # still shown, as it was
