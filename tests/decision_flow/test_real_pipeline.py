import json
from types import SimpleNamespace

import pytest

decision_ai = pytest.importorskip("decision_ai")

from app.worker.decision import DecisionAiClient
from app.worker.decision_context import DecisionContexts
from app.worker.bundle import bundle_sha256
from tests.decision_flow.test_dispatch import execute, finish


class SDK:
    def __init__(self, payment="paid"):
        self.calls = []
        self.payment = payment

    def system_one(self, **kwargs):
        self.calls.append(kwargs)
        condition, question = next(iter(kwargs["questions"].items()))
        selected = {"item_class":"수업료", "payment_status":self.payment, "term_regular":"regular"}[condition]
        answer = SimpleNamespace(choice=selected, confidence=1.0,
                                 probabilities={key:float(key == selected) for key in question.criteria})
        return SimpleNamespace(model="offline-fixed-sdk", choices={condition:answer})


def client(sdk):
    instance = DecisionAiClient.__new__(DecisionAiClient)
    instance._lib = decision_ai
    instance._client = decision_ai.JevClient(sdk)
    instance.version = "offline-source+runtime-condition-plans"
    return instance


def contexts_for(policy, data, tmp_path, submission_id="submission-test", payment_refs=("paid",)):
    bundle, inputs, *_ = data
    doc = inputs.document.model_dump()
    records = [{"condition_id":condition, "target":{"kind":"document", **doc}, "submission_id":submission_id,
        "policy":policy.ref.model_dump(), "bundle_sha256":bundle_sha256(bundle["extraction"],bundle["review"]),
        "context":{"evidence_refs":[{**doc, "evidence_id":evidence} for evidence in refs], "readability":"readable",
                   "text_origin":"synthetic", "external_text_reviewed":True}}
        for condition, refs in [("term_regular",("term",)),("payment_status",tuple(payment_refs))]]
    path = tmp_path / "reviewed-contexts.json"
    path.write_text(json.dumps({"schema_version":"be-decision-context-v1","records":records}, ensure_ascii=False))
    return DecisionContexts(path)


def test_check_real_decide_and_jev_client_reach_calculate(policy, data, tmp_path):
    contexts = contexts_for(policy, data, tmp_path)
    sdk = SDK()
    result = execute(policy, data, client(sdk), contexts=contexts)
    final = finish(policy, data, result)
    assert final.status == "calculated" and final.amount == 3_000_000
    assert final.pending_condition_ids == []
    assert len(result.conditions) == 3
    assert len(sdk.calls) == 3  # J5/J4/J7, J6는 원본 두 열로 판단하며 모델 미호출
    scholarship = next(r for r in result.responses if r["condition_id"] == "scholarship_class")
    assert scholarship["decision_method"] == "structured_fields" and scholarship["model_result"] is None
    assert all(r["policy_version"] == policy.ref.policy_version for r in result.responses)


def test_no_reviewed_contexts_stay_pending_in_real_service(policy, data):
    sdk = SDK()
    result = execute(policy, data, client(sdk))
    final = finish(policy, data, result)
    assert final.amount is None
    assert {"term_regular","payment_status"} <= set(final.pending_condition_ids)
    assert len(sdk.calls) == 1  # J5만 호출, J6는 구조화 필드, 문맥 없는 J4/J7은 생략


@pytest.mark.parametrize("confirmed", [True, False])
def test_scholarship_absence_completes_j6_without_inventing_a_deduction(policy, data, tmp_path, confirmed):
    bundle, inputs, *_ = data
    extraction, review = bundle["extraction"], bundle["review"]
    extraction["document_type"] = "tuition_receipt"
    row = extraction["tables"][0]
    row["cells"]["item_amount"] = row["cells"]["paid_amount"].copy()
    row["evidence_refs"].extend(row["cells"]["item_amount"]["evidence_refs"])
    for layer in (extraction, review):
        layer["fields"]["scholarship_amount"].update(
            status="not_found", normalized_value=None, raw_value=None, evidence_refs=[])
        if confirmed:
            layer["fields"]["scholarship_row_absence"] = dict(
                status="extracted", normalized_value="scholarship_row_absent", value_type="text",
                method="closed_receipt_scholarship_rows", evidence_refs=["row-label", "row-amount"])
    inputs.money["deductible_amount"].update(state="unavailable", value=None)
    result = execute(policy, data, client(SDK()), contexts=contexts_for(policy, data, tmp_path))
    response = next(r for r in result.responses if r["condition_id"] == "scholarship_class")
    final = finish(policy, data, result)
    assert response["model_result"] is None
    if confirmed:
        assert response["judgment"]["value"] == "scholarship_row_absent"
        assert final.amount == 3_000_000
        assert "scholarship_class" not in final.pending_condition_ids
    else:
        assert response["condition_status"] == "needs_review"
        assert final.amount is None and "scholarship_class" in final.pending_condition_ids
    assert inputs.money["deductible_amount"]["value"] is None


@pytest.mark.parametrize("paid", [3_000_000, 3_100_000])
def test_scholarship_amount_reconciliation_does_not_require_payment_method(policy, data, tmp_path, paid):
    bundle, inputs, *_ = data
    extraction, review = bundle["extraction"], bundle["review"]
    extraction["document_type"] = "tuition_receipt"
    row = extraction["tables"][0]
    row["cells"]["item_amount"] = row["cells"]["paid_amount"].copy()
    row["evidence_refs"].extend(row["cells"]["item_amount"]["evidence_refs"])
    for layer in (extraction, review):
        layer["fields"]["scholarship_payment_balance"] = dict(
            status="extracted", normalized_value="scholarship_amount_reconciled", value_type="text",
            method="printed_scholarship_payment_balance", evidence_refs=["row-label", "row-amount"],
            observed_amounts={"gross": 4_000_000, "scholarship": 1_000_000, "paid": paid})
    inputs.money["deductible_amount"].update(state="unavailable", value=None)
    sdk = SDK()
    result = execute(policy, data, client(sdk), contexts=contexts_for(policy, data, tmp_path))
    response = next(r for r in result.responses if r["condition_id"] == "scholarship_class")
    assert response["model_result"] is None
    assert all("scholarship_class" not in call["questions"] for call in sdk.calls)
    final = finish(policy, data, result)
    if paid == 3_000_000:
        assert response["judgment"]["value"] == "scholarship_amount_reconciled"
        assert final.amount == 3_000_000
    else:
        assert response["condition_status"] == "needs_review"
        assert final.amount is None


@pytest.mark.parametrize("policy", ["amount_only"], indirect=True)
@pytest.mark.parametrize("status, amount, balanced, expected", [
    ("not_found", None, False, "scholarship_field_missing"),
    ("extracted", 0, True, "scholarship_amount_reconciled"),
    ("extracted", 1_000_000, True, "scholarship_amount_reconciled"),
    ("extracted", 0, False, None),
    ("extracted", 1_000_000, False, None),
    ("needs_review", 0, False, None),
])
def test_amount_only_passes_missing_fields_but_checks_observed_amounts(policy, data, tmp_path, status, amount,
                                                                    balanced, expected):
    bundle, inputs, *_ = data
    extraction, review = bundle["extraction"], bundle["review"]
    extraction["document_type"] = "tuition_receipt"
    row = extraction["tables"][0]
    row["cells"]["item_amount"] = row["cells"]["paid_amount"].copy()
    row["evidence_refs"].extend(row["cells"]["item_amount"]["evidence_refs"])
    for layer in (extraction, review):
        layer["fields"].pop("scholarship_reduction")
        layer["fields"].pop("scholarship_direct")
        layer["fields"]["scholarship_amount"].update(status=status, normalized_value=amount,
                                                    method="receipt_reduction_role")
        if balanced:
            layer["fields"]["scholarship_payment_balance"] = dict(
                status="extracted", normalized_value="scholarship_amount_reconciled", value_type="text",
                method="printed_scholarship_payment_balance", evidence_refs=["row-label", "row-amount"],
                observed_amounts={"gross": 3_000_000 + amount, "scholarship": amount, "paid": 3_000_000})
    inputs.money["deductible_amount"].update(state="unavailable", value=None)
    sdk = SDK()
    result = execute(policy, data, client(sdk), contexts=contexts_for(policy, data, tmp_path))
    response = next(r for r in result.responses if r["condition_id"] == "scholarship_class")
    assert response["judgment"]["value"] == expected
    assert response["model_result"] is None
    assert all("scholarship_class" not in call["questions"] for call in sdk.calls)
    final = finish(policy, data, result)
    assert ("scholarship_class" not in final.pending_condition_ids) == (expected is not None)
    assert final.amount == (3_000_000 if expected else None)
    assert inputs.money["deductible_amount"]["value"] is None


def test_real_unpaid_result_is_policy_violation_not_amount_zero(policy, data, tmp_path):
    bundle = data[0]
    next(e for e in bundle["extraction"]["evidence"] if e["id"] == "paid")["text"] = "전체 금액이 미납입니다"
    contexts = contexts_for(policy, data, tmp_path)
    result = execute(policy, data, client(SDK("unpaid")), contexts=contexts)
    final = finish(policy, data, result)
    assert final.status == "policy_violation" and final.amount is None


def test_worker_forwards_general_condition_results_to_calculator(policy, data, tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://test@localhost/test")
    from app.rule_engine.policy_loader import PolicyResolver
    from app.worker.review import ReviewSetup, _review
    from app.worker.review_inputs import policy_input_keys
    contexts = contexts_for(policy, data, tmp_path, submission_id="document-1")
    from app.worker.school_review import SchoolReview
    setup = ReviewSetup(policy, PolicyResolver([policy]), policy_input_keys(policy.definition), data[4],
                        school_registry=SchoolReview(), contexts=contexts)
    outcome = _review(SimpleNamespace(document_id=1, run_id="worker-test", attempt_count=1, max_attempts=2),
                      SimpleNamespace(**data[0], result_id=1, application=None), setup, client(SDK()))
    assert len(outcome.calculation_request["decisions"]) == 3
    assert outcome.calculation_result["amount"] == 3_000_000
    assert outcome.inputs.record["decision_context_source"]["version"] == contexts.version
