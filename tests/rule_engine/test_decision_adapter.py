"""Decision AI를 호출하지 않고 기존 공통 응답의 대상·문맥 일치를 검증한다."""

from copy import deepcopy
import pytest

from app.rule_engine.decision_adapter import (
    DecisionInputError,
    adapt_condition_decision,
    adapt_item_classification,
)
from tests.rule_engine.execution_fixtures import load


def response(condition="item_class", kind="row"):
    loaded, _ = load()
    target = dict(kind=kind, document_id="d", extraction_run_id="r")
    if kind == "row":
        target["item_id"] = "one"
    result = dict(
        schema_version="decision-common-result-v1-draft",
        request_id="decision-1",
        condition_id=condition,
        policy_version=loaded.ref.policy_version,
        target=target,
        rule_results=[],
        execution_status="completed",
        condition_status="classified",
        judgment=dict(value="tuition", treatment="support"),
        document_evidence_refs=[],
    )
    return loaded, result, target


def test_item_adapter_preserves_label_and_treatment_for_policy_cross_check():
    loaded, result, target = response()
    item = adapt_item_classification(
        result,
        condition_id="item_class",
        request_id="decision-1",
        policy=loaded.ref,
        target=target,
        rule_results=[],
    )
    assert item.label == "tuition" and item.treatment == "support"
    assert result["judgment"] == dict(value="tuition", treatment="support")


@pytest.mark.parametrize(
    "field,value",
    [
        ("request_id", "other"),
        ("condition_id", "other"),
        ("policy_version", "other"),
        ("target", {}),
        ("rule_results", [{}]),
        ("schema_version", "other"),
    ],
)
def test_response_cannot_be_reused_for_another_request_or_context(field, value):
    loaded, result, target = response()
    result = deepcopy(result)
    result[field] = value
    with pytest.raises(DecisionInputError):
        adapt_item_classification(
            result,
            condition_id="item_class",
            request_id="decision-1",
            policy=loaded.ref,
            target=target,
            rule_results=[],
        )


def test_failed_item_remains_failed_and_has_no_invented_treatment_or_label():
    loaded, result, target = response()
    result.update(
        execution_status="failed",
        condition_status="error",
        judgment=dict(value=None, treatment=None),
    )
    item = adapt_item_classification(
        result,
        condition_id="item_class",
        request_id="decision-1",
        policy=loaded.ref,
        target=target,
        rule_results=[],
    )
    assert item.treatment is None and item.label is None


def test_generic_adapter_preserves_boolean_without_interpreting_it_as_approval():
    loaded, result, target = response("school_official", "document")
    result["judgment"] = dict(value=True, treatment=None)
    decision = adapt_condition_decision(
        result,
        request_id="decision-1",
        condition_id="school_official",
        submission_id="sub-1",
        policy=loaded.ref,
        target=target,
        rule_results=[],
    )
    assert decision.value is True and decision.condition_id == "school_official"


def test_unrelated_evidence_is_rejected():
    loaded, result, target = response("school_official", "document")
    result["document_evidence_refs"] = [
        dict(document_id="other", extraction_run_id="r", evidence_id="x")
    ]
    with pytest.raises(DecisionInputError):
        adapt_condition_decision(
            result,
            request_id="decision-1",
            condition_id="school_official",
            submission_id="sub-1",
            policy=loaded.ref,
            target=target,
            rule_results=[],
        )


def test_item_adapter_requires_expected_policy_classification_id_without_remapping_response():
    loaded, result, target = response("tuition_items")
    item = adapt_item_classification(
        result,
        condition_id="tuition_items",
        request_id="decision-1",
        policy=loaded.ref,
        target=target,
        rule_results=[],
    )
    assert item.label == "tuition" and item.treatment == "support"
    assert result["condition_id"] == "tuition_items"
    with pytest.raises(DecisionInputError):
        adapt_item_classification(
            result,
            condition_id="item_class",
            request_id="decision-1",
            policy=loaded.ref,
            target=target,
            rule_results=[],
        )
