"""큐 → 실제 Decision AI/고정 SDK → calculate → DB → API 인계 회귀."""
import copy
import hashlib

import pytest

pytest.importorskip("decision_ai")

from app.db import SessionLocal
from app.jobs.postgres import PostgresJobQueue
from app.models import ExtractionResult
from app.rule_engine.policy_loader import PolicyResolver
from app.worker.review import ReviewSetup, run_once
from app.worker.review_inputs import build_inputs, policy_input_keys
from tests.decision_flow.conftest import policy, data
from tests.decision_flow.test_real_pipeline import SDK, client as decision_client, contexts_for
from tests.test_review_worker import _extract, _rows


def test_generic_decisions_are_saved_and_returned(client, upload, policy, data, tmp_path):
    class Synthetic:
        version = "synthetic-condition-handoff"
        def extract(self, path, *, document_id, extraction_run_id, scenario_id="tuition"):
            bundle = copy.deepcopy(data[0])
            ids = dict(document_id=document_id, extraction_run_id=extraction_run_id,
                       source_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
            bundle["extraction"].update(ids); bundle["review"].update(ids)
            for evidence in bundle["extraction"]["evidence"]: evidence["document_id"] = document_id
            return bundle
    up = _extract(upload, Synthetic())
    with SessionLocal() as session:
        extraction = session.query(ExtractionResult).one()
        bundle = {"extraction":extraction.extraction, "review":extraction.review, "timing":extraction.timing}
    keys = policy_input_keys(policy.definition)
    inputs = build_inputs(bundle["extraction"], bundle["review"], input_keys=keys, fixture=data[4])
    contexts = contexts_for(policy, (bundle, inputs), tmp_path, submission_id=f"document-{up['document_id']}")
    from app.worker.school_review import SchoolReview
    setup = ReviewSetup(policy, PolicyResolver([policy]), keys, data[4],
                        school_registry=SchoolReview(), contexts=contexts)
    sdk = SDK()
    assert run_once(PostgresJobQueue(), setup, decision_client(sdk))
    [stored] = _rows()
    assert {d["condition_id"] for d in stored.calculation_request["decisions"]} == {
        "term_regular","payment_status","scholarship_class"}
    assert stored.calculation_result["amount"] == 3_000_000
    assert len(stored.decision_requests) == len(stored.decision_responses) == 4
    body = client.get(f"/claims/{up['claim_id']}").json()
    result = body["documents"][0]["policy_check"]
    assert result["amount"] == 3_000_000 and result["pending_condition_ids"] == []
    assert result["decision_errors"] == []
    assert result["inputs"]["decision_context_source"]["version"] == contexts.version


def _corrected_check(client, upload, policy, data, tmp_path, fields):
    """가상 영수증을 검토한 뒤 HR이 `fields`를 고치고 재검사한 (전, 후) policy_check."""
    class Synthetic:
        version = "synthetic-condition-handoff"
        def extract(self, path, *, document_id, extraction_run_id, scenario_id="tuition"):
            bundle = copy.deepcopy(data[0])
            ids = dict(document_id=document_id, extraction_run_id=extraction_run_id,
                       source_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
            bundle["extraction"].update(ids); bundle["review"].update(ids)
            for evidence in bundle["extraction"]["evidence"]: evidence["document_id"] = document_id
            return bundle
    up = _extract(upload, Synthetic())
    with SessionLocal() as session:
        extraction = session.query(ExtractionResult).one()
        bundle = {"extraction":extraction.extraction, "review":extraction.review, "timing":extraction.timing}
    keys = policy_input_keys(policy.definition)
    inputs = build_inputs(bundle["extraction"], bundle["review"], input_keys=keys, fixture=data[4])
    contexts = contexts_for(policy, (bundle, inputs), tmp_path, submission_id=f"document-{up['document_id']}")
    from app.worker.school_review import SchoolReview
    setup = ReviewSetup(policy, PolicyResolver([policy]), keys, data[4],
                        school_registry=SchoolReview(), contexts=contexts)
    sdk = SDK()
    assert run_once(PostgresJobQueue(), setup, decision_client(sdk))
    before = client.get(f"/claims/{up['claim_id']}").json()["documents"][0]["policy_check"]
    assert before["calculation_status"] == "calculated" and before["pending_condition_ids"] == []

    r = client.post(f"/claims/{up['claim_id']}/documents/{up['document_id']}/corrections", json={"fields": fields})
    assert r.status_code == 201
    assert run_once(PostgresJobQueue(), setup, decision_client(sdk))
    document = client.get(f"/claims/{up['claim_id']}").json()["documents"][0]
    assert document["correction"]["fields"] == fields
    return before, document["policy_check"]


def _status(check, condition_id):
    return next(r["status"] for r in check["condition_results"] if r["condition_id"] == condition_id)


def test_jev_conditions_are_judged_again_on_the_corrected_reading(client, upload, policy, data, tmp_path):
    """#101: 정정은 검토 값만 바꾸고 원문 근거는 그대로라, 정정 전 판독에 준 외부 전송 승인·문맥으로 Jev 조건을
    다시 판단한다. 정정 묶음의 해시로 찾으면 승인이 없어 문서 종류·학기·납입 등이 모두 보류됐다."""
    before, after = _corrected_check(client, upload, policy, data, tmp_path, {"payment_date": "2026-08-24"})
    assert before["calculation_status"] == "calculated" and before["pending_condition_ids"] == []
    assert after["pending_condition_ids"] == []
    assert _status(after, "term_regular") == _status(after, "payment_status") == "pass"
    assert after["calculation_status"] == "calculated" and after["amount"] == before["amount"]


def test_corrected_amount_that_breaks_the_item_sum_stays_with_hr(client, upload, policy, data, tmp_path):
    """실납입액만 고치면 Jev 조건은 다시 판단되지만, 원문 항목 합계(3,000,000)와 맞지 않아 금액 대조가
    확인 필요로 남는다. 항목 행 정정은 #138 범위 밖이다."""
    _, after = _corrected_check(client, upload, policy, data, tmp_path, {"paid_amount": 2_900_000})
    assert after["inputs"]["money"]["paid_amount"]["value"]["method"] == "hr_correction"
    assert after["pending_condition_ids"] == []
    assert _status(after, "term_regular") == _status(after, "payment_status") == "pass"
    assert _status(after, "amount_match") == "review"
    assert after["calculation_status"] == "undetermined" and after["amount"] is None
