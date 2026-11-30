import json

import pytest

from app.rule_engine.errors import PolicyNotExecutableError, PolicyValidationError
from app.rule_engine.policy_loader import load_policy_bytes
from app.rule_engine.runtime import select_plan
from app.rule_engine.schemas import Value
from app.worker.decision_policy import RuntimePolicyProvider


def reload_policy(loaded, edit):
    raw = loaded.definition.model_dump(mode="json")
    edit(raw)
    return load_policy_bytes(json.dumps(raw, ensure_ascii=False).encode())


def test_basis_comes_from_selected_be_policy(loaded, plan):
    provider = RuntimePolicyProvider(loaded, plan)
    basis = json.loads(provider.basis_text)
    assert basis["policy"] == loaded.ref.model_dump(mode="json")
    assert basis["support_labels"] == list(plan.support_labels)
    assert basis["exclude_labels"] == list(plan.exclude_labels)
    assert basis["source_clause_refs"][0]["chunk_id"] == "INTEGRATION-TU-442-3"
    assert "not_source_quotation" in basis["basis"]


def test_inactive_policy_is_not_promoted_to_execution(loaded, plan):
    inactive = reload_policy(loaded, lambda raw: raw.update(execution_enabled=False))
    with pytest.raises(PolicyNotExecutableError):
        RuntimePolicyProvider(inactive, plan)


def test_foreign_plan_is_rejected(loaded, plan):
    foreign = plan.model_copy(update={"support_labels": ("다른 기준",)})
    with pytest.raises(PolicyValidationError):
        RuntimePolicyProvider(loaded, foreign)


def test_reserved_review_label_is_not_a_business_class(loaded):
    changed = reload_policy(loaded, lambda raw: raw["calculation_cases"][0]["plan"]["support_labels"].append("판단 불가"))
    with pytest.raises(PolicyValidationError):
        RuntimePolicyProvider(changed, changed.definition.calculation_cases[0].plan)


def test_two_benefits_keep_their_own_classification_criteria(loaded):
    def edit(raw):
        first = raw["calculation_cases"][0]
        second = json.loads(json.dumps(first))
        second.update(id="other_benefit", selector_value="other_benefit")
        second["plan"]["support_labels"].remove("학생회비")
        second["plan"]["exclude_labels"].append("학생회비")
        raw["calculation_cases"].append(second)
        for condition in raw["conditions"]:
            condition["benefit_ids"] = []
    changed = reload_policy(loaded, edit)
    def selected(value):
        return select_plan(changed.definition, {"integration.benefit_type": Value(
            state="available", value=value, reason="합성 테스트", method="synthetic",
        )})[0]
    first = RuntimePolicyProvider(changed, selected("domestic_university"))
    second = RuntimePolicyProvider(changed, selected("other_benefit"))
    assert "학생회비" in first.support_labels
    assert "학생회비" in second.exclude_labels
    assert first.criteria_version != second.criteria_version
