"""계약 초안 검증. check()·calculate() 구현이나 AI 호출은 포함하지 않는다."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest
from pydantic import ValidationError
import yaml

from app.rule_engine.schemas import (
    CalculationRequest, CalculationResult, CheckRequest, CheckResult,
    ItemClassification, Money, RuleResult,
)
from app.rule_engine.calculator import calculate
from tests.rule_engine.execution_fixtures import calculation, load

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = json.loads((Path(__file__).parent / "fixtures/calculation_cases.json").read_text())
POLICY = yaml.safe_load((ROOT / "policies/references/tuition_rag_v0_2.yaml").read_text())


def request_for(case):
    """기준 요청에 사례별 변경값을 적용한다. 검사나 금액 계산은 수행하지 않는다."""
    request = deepcopy(FIXTURES["base_request"])
    for path, value in case["request_overrides"].items():
        parts = [int(p) if p.isdigit() else p for p in path.split(".")]
        target = request
        for part in parts[:-1]:
            target = target[part]
        target[parts[-1]] = deepcopy(value)
    return request


def result_for(case, request):
    expected = case["expected"]
    return {
        **deepcopy(expected), "request_id": request["request_id"],
        "submission_id": request["submission_id"], "policy": request["policy"],
    }


@pytest.mark.parametrize("case", FIXTURES["cases"], ids=lambda case: case["id"])
def test_design_examples_validate_contract_only(case):
    # 기대 출력은 설계용으로 작성한 값이며 이 테스트에서 계산한 결과가 아니다.
    request = CalculationRequest.model_validate(request_for(case))
    expected = CalculationResult.model_validate(result_for(case, request.model_dump()))
    assert CalculationRequest.model_validate_json(request.model_dump_json()) == request
    assert json.loads(expected.model_dump_json())["amount"] == case["expected"]["amount"]
    assert expected.route == "hr_review"


@pytest.mark.parametrize("value", [True, False, "0", "1000", 1.5, -1])
def test_money_does_not_coerce_invalid_inputs(value):
    with pytest.raises(ValidationError):
        Money(state="available", value=value, reason="test", method="synthetic")


@pytest.mark.parametrize("state", ["not_present", "unavailable", "not_in_template"])
def test_absent_value_cannot_hide_an_invented_zero(state):
    with pytest.raises(ValidationError):
        Money(state=state, value=0, reason="test", method="synthetic")


def test_available_requires_value_but_preserves_zero_and_uncertain_candidates():
    with pytest.raises(ValidationError):
        Money(state="available", value=None, reason="test", method="synthetic")
    assert Money(state="available", value=0, reason="test", method="synthetic").value == 0
    for state in ["needs_review", "conflict"]:
        candidate = Money(state=state, value=1000, reason="test", method="synthetic")
        assert candidate.state == state and candidate.value == 1000


def test_check_facts_preserve_zero_and_missing_states_without_tuition_branch():
    base = FIXTURES["base_request"]
    checked = CheckRequest(
        request_id="check", submission_id="submission", policy=base["policy"], documents=[],
        facts={
            "requested": {"state": "available", "value": 0, "reason": "test", "method": "synthetic"},
            "paid": {"state": "unavailable", "value": None, "reason": "test", "method": "synthetic"},
        },
    )
    assert checked.policy.program_code == "DEMO_SUPPORT"
    assert checked.facts["requested"].value == 0
    assert checked.facts["paid"].state == "unavailable"


@pytest.mark.parametrize("mutation", ["duplicate", "pending_overlap", "clause_version"])
def test_check_rejects_ambiguous_condition_records(mutation):
    checked = deepcopy(FIXTURES["base_request"]["checks"])
    if mutation == "duplicate":
        checked["results"] *= 2
    elif mutation == "pending_overlap":
        checked["pending_condition_ids"].append("claim_match")
    else:
        checked["results"][0]["clauses"] = [{
            "chunk_id": "TEST-A01-P1", "clause_label": "synthetic clause",
            "policy_version": "OTHER-REG-v1", "sources": ["SYNTHETIC"],
        }]
    with pytest.raises(ValidationError):
        CheckResult.model_validate(checked)


def test_decision_projection_contains_only_the_three_existing_contract_fields():
    result = RuleResult(
        condition_id="claim_match", status="review", reason="verify candidate",
        evidence_refs=[{"document_id": "d", "extraction_run_id": "r", "evidence_id": "L1"}],
    )
    assert result.to_decision_rule() == {
        "condition_id": "claim_match", "status": "review", "reason": "verify candidate",
    }
    assert result.evidence_refs[0].evidence_id == "L1"


@pytest.mark.parametrize("mutation", ["duplicate_item", "submission", "policy_hash", "classification_version"])
def test_calculation_rejects_cross_submission_or_mixed_policy_inputs(mutation):
    request = deepcopy(FIXTURES["base_request"])
    if mutation == "duplicate_item":
        request["items"] *= 2
    elif mutation == "submission":
        request["submission_id"] = "another-submission"
    elif mutation == "policy_hash":
        request["policy"]["policy_sha256"] = "b" * 64
    else:
        request["items"][0]["classification"]["policy_version"] = "OTHER-REG-v1"
    with pytest.raises(ValidationError):
        CalculationRequest.model_validate(request)


@pytest.mark.parametrize("shared", [True, False])
def test_classification_request_id_cannot_be_shared_across_distinct_items(shared):
    request = deepcopy(FIXTURES["base_request"])
    other = deepcopy(request["items"][0])
    other["item_id"] = "row-2"
    if not shared:
        other["classification"]["request_id"] = "synthetic-decision-2"
    request["items"].append(other)
    if shared:
        with pytest.raises(ValidationError, match="request IDs must not be shared"):
            CalculationRequest.model_validate(request)
    else:
        assert len(CalculationRequest.model_validate(request).items) == 2


@pytest.mark.parametrize("mutation", [
    "missing_result", "pending", "required_empty", "required_duplicate",
    "pending_duplicate", "overlap", "unknown_pending", "missing_required_field",
    "missing_pending_field", "old_schema_version",
])
def test_calculation_result_requires_explicit_condition_coverage(mutation):
    result = result_for(FIXTURES["cases"][0], FIXTURES["base_request"])
    if mutation == "missing_result":
        result["condition_results"] = result["condition_results"][1:]
    elif mutation == "pending":
        result["condition_results"] = result["condition_results"][1:]
        result["pending_condition_ids"] = ["claim_match"]
    elif mutation == "required_empty":
        result["required_condition_ids"] = []
    elif mutation == "required_duplicate":
        result["required_condition_ids"] *= 2
    elif mutation == "pending_duplicate":
        result["pending_condition_ids"] = ["claim_match", "claim_match"]
    elif mutation == "overlap":
        result["pending_condition_ids"] = ["claim_match"]
    elif mutation == "unknown_pending":
        result["pending_condition_ids"] = ["unknown"]
    elif mutation == "missing_required_field":
        del result["required_condition_ids"]
    elif mutation == "missing_pending_field":
        del result["pending_condition_ids"]
    else:
        result["schema_version"] = "rule-calculate-result-v1-draft"
    with pytest.raises(ValidationError):
        CalculationResult.model_validate(result)


def test_unexecuted_required_condition_is_explicitly_pending_and_amount_is_null():
    result = result_for(FIXTURES["cases"][0], FIXTURES["base_request"])
    result.update(status="undetermined", result_code="REVIEW_REQUIRED", amount=None,
                  pending_condition_ids=["claim_match"])
    result["condition_results"] = result["condition_results"][1:]
    validated = CalculationResult.model_validate(result)
    assert validated.pending_condition_ids == ["claim_match"]
    assert validated.amount is None
    assert validated.schema_version == "rule-calculate-result-v2-draft"
    assert CalculationResult.model_validate_json(validated.model_dump_json()) == validated


@pytest.mark.parametrize("execution,status", [("skipped", "needs_review"), ("failed", "error"), ("completed", "needs_review")])
def test_unresolved_ai_classification_cannot_offer_support(execution, status):
    with pytest.raises(ValidationError):
        ItemClassification(
            request_id="decision", policy_version="TEST-v1", execution_status=execution,
            condition_status=status, treatment="support",
        )


@pytest.mark.parametrize("execution", ["completed", "skipped", "failed"])
def test_classified_item_requires_a_treatment(execution):
    with pytest.raises(ValidationError, match="classified item requires"):
        ItemClassification(
            request_id="decision", policy_version="TEST-v1", execution_status=execution,
            condition_status="classified", treatment=None,
        )


@pytest.mark.parametrize("treatment", ["support", "exclude"])
def test_completed_classification_preserves_treatment(treatment):
    classification = ItemClassification(
        request_id="decision", policy_version="TEST-v1", execution_status="completed",
        condition_status="classified", treatment=treatment,
    )
    assert classification.treatment == treatment


@pytest.mark.parametrize("execution,status", [
    ("completed", "needs_review"), ("skipped", "needs_review"), ("failed", "error"),
])
def test_unresolved_classification_preserves_missing_treatment(execution, status):
    # 분류 미완료와 처리 결과 없음의 조합은 그대로 유지한다.
    classification = ItemClassification(
        request_id="decision", policy_version="TEST-v1",
        execution_status=execution, condition_status=status, treatment=None,
    )
    assert classification.treatment is None


@pytest.mark.parametrize("status,code", [
    ("calculated", "NORMAL"), ("undetermined", "REVIEW_REQUIRED"),
    ("policy_violation", "POLICY_VIOLATION"),
])
@pytest.mark.parametrize("conflicting", [False, True])
def test_calculation_result_rejects_duplicate_condition_ids(status, code, conflicting):
    result = result_for(FIXTURES["cases"][0], FIXTURES["base_request"])
    result.update(status=status, result_code=code)
    if status != "calculated":
        result["amount"] = None
    duplicate = deepcopy(result["condition_results"][0])
    if conflicting:
        duplicate["status"] = "fail"
    result["condition_results"].append(duplicate)
    message = "unresolved or failed conditions" if status == "calculated" and conflicting else "condition IDs must be unique"
    with pytest.raises(ValidationError, match=message):
        CalculationResult.model_validate(result)


@pytest.mark.parametrize("status,code", [("undetermined", "REVIEW_REQUIRED"), ("policy_violation", "POLICY_VIOLATION")])
def test_uncertain_or_violating_result_cannot_be_converted_to_zero(status, code):
    result = result_for(FIXTURES["cases"][0], FIXTURES["base_request"])
    result.update(status=status, result_code=code, amount=0)
    with pytest.raises(ValidationError):
        CalculationResult.model_validate(result)


@pytest.mark.parametrize("mutation", ["no_conditions", "review", "too_large", "wrong_code"])
def test_calculated_result_cannot_claim_unchecked_or_inconsistent_success(mutation):
    result = result_for(FIXTURES["cases"][0], FIXTURES["base_request"])
    if mutation == "no_conditions":
        result["condition_results"] = []
    elif mutation == "review":
        result["condition_results"][0]["status"] = "review"
    elif mutation == "too_large":
        result["amount"] = result["eligible_amount"] + 1
    else:
        result["result_code"] = "REVIEW_REQUIRED"
    with pytest.raises(ValidationError):
        CalculationResult.model_validate(result)


def test_policy_snapshot_is_disabled_and_all_references_are_same_version():
    assert POLICY["status"] == "draft" and POLICY["execution_enabled"] is False
    assert POLICY["policy_version"] == "TU-REG-v0.2"
    ids = [c["id"] for c in POLICY["conditions"]]
    assert len(ids) == len(set(ids)) == 19
    # 같은 조항을 여러 조건이 참조하므로 전체 참조 수와 고유 조항 수를 구분한다.
    clause_ids = [clause for condition in POLICY["conditions"] for clause in condition["clauses"]]
    assert len(clause_ids) == 49
    assert len(set(clause_ids)) == 47
    for condition in POLICY["conditions"]:
        assert condition["implementation_status"] == "pending"
        assert condition["sources"] and condition["clause_sources"]
        for clause_id in condition["clauses"]:
            clause = POLICY["clause_index"][clause_id]
            assert clause["policy_version"] == POLICY["policy_version"]
            assert clause["clause_label"] and clause["sources"]
    assert all(entry["value"] is None for entry in POLICY["unresolved"])


def test_contract_import_does_not_load_database_workers_or_ai():
    code = '''
import sys
import app.rule_engine.schemas
for prefix in ("app.db", "app.config", "app.jobs", "app.worker", "decision_ai", "document_ai"):
    assert not any(name == prefix or name.startswith(prefix + ".") for name in sys.modules), prefix
'''
    subprocess.run([sys.executable, "-c", code], cwd=ROOT, check=True, capture_output=True, text=True)


def _calculated_result():
    loaded, resolver = load()
    return calculate(calculation(loaded, resolver), resolver=resolver).model_dump(mode="json")


@pytest.mark.parametrize("mutation", ["violation", "over_eligible", "calculated_mismatch", "no_payout"])
def test_candidate_amount_contract(mutation):
    """#202: 후보 금액은 지급 정책의 calculated·undetermined에만, 산정액 이하로, calculated면 amount와 같게."""
    result = _calculated_result()
    if mutation == "violation":
        failed = dict(result["condition_results"][0], status="fail")
        result |= {"status": "policy_violation", "result_code": "POLICY_VIOLATION", "amount": None,
                   "condition_results": [failed, *result["condition_results"][1:]]}
    elif mutation == "over_eligible":
        result |= {"status": "undetermined", "result_code": "REVIEW_REQUIRED", "amount": None,
                   "candidate_amount": result["eligible_amount"] + 1}
    elif mutation == "calculated_mismatch":
        result["candidate_amount"] = result["amount"] - 1
    else:
        result |= {"payout": "none", "amount": None, "eligible_amount": None}
    with pytest.raises(ValidationError):
        CalculationResult.model_validate(result)


def test_candidate_amount_is_optional_for_results_stored_before_it():
    result = _calculated_result()
    result.pop("candidate_amount")
    assert CalculationResult.model_validate(result).candidate_amount is None
