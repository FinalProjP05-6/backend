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


def test_jev_conditions_on_a_corrected_field_are_held(client, upload, policy, data, tmp_path):
    """#138 범위: 수정 후 재검사는 규칙만 HR 값으로 다시 계산한다. Decision AI는 검토값이 최초 추출값과 같을 때만
    그 필드를 판단 문맥에 쓰므로(decision_ai.context / document), 고친 필드에 기대는 Jev 조건은 보류로 남고
    결과는 HR 확인이 된다. Decision AI가 HR 정정값을 별도 출처로 받게 되면 이 테스트를 바꾼다."""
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

    r = client.post(f"/claims/{up['claim_id']}/documents/{up['document_id']}/corrections",
                    json={"fields": {"paid_amount": 2_900_000}})
    assert r.status_code == 201
    assert run_once(PostgresJobQueue(), setup, decision_client(sdk))
    after = client.get(f"/claims/{up['claim_id']}").json()["documents"][0]["policy_check"]
    assert after["inputs"]["money"]["paid_amount"]["value"]["method"] == "hr_correction"
    assert after["calculation_status"] == "undetermined" and after["amount"] is None
    assert {"term_regular", "payment_status"} <= set(after["pending_condition_ids"])
