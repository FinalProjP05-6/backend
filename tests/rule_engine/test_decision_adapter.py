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


@pytest.mark.parametrize("method,value", [("structured_fields", "tuition_discount"), ("structured_fields", "direct_scholarship"), ("structured_fields", "no_scholarship"), ("model", True)])
def test_v2_score_and_structured_fields_are_preserved(method, value):
    condition = "readability" if method == "model" else "scholarship_class"
    loaded, result, target = response(condition, "document")
    result.update(schema_version="decision-common-result-v2-draft", decision_method=method,
        judgment=dict(value=value, treatment=None), document_evidence_refs=[dict(document_id="d", extraction_run_id="r", evidence_id="e")],
        model_result=None if method != "model" else dict(kind="score", score=4.5, probabilities={1:0.,2:0.,3:0.,4:.5,5:.5}))
    adapted = adapt_condition_decision(result, request_id="decision-1",condition_id=condition,
        submission_id="sub-1",policy=loaded.ref,target=target,rule_results=[])
    assert adapted.value == value


@pytest.mark.parametrize("change", [dict(condition_id="school_official"), dict(model_result={"kind":"score","score":5.,"probabilities":{"5":1.}}), dict(decision_method="invented")])
def test_v2_rejects_wrong_score_condition_distribution_or_method(change):
    loaded, result, target = response("readability", "document")
    result.update(schema_version="decision-common-result-v2-draft", judgment=dict(value=True,treatment=None),
        model_result=dict(kind="score",score=4.5,probabilities={1:0.,2:0.,3:0.,4:.5,5:.5}))
    result.update(change)
    with pytest.raises(DecisionInputError):
        adapt_condition_decision(result,request_id="decision-1",condition_id=result['condition_id'],
            submission_id="sub-1",policy=loaded.ref,target=target,rule_results=[])


def condition_response(method="model"):
    condition = "readability" if method == "model" else "scholarship_class"
    loaded, result, target = response(condition, "document")
    result.update(
        schema_version="decision-common-result-v2-draft",
        decision_method=method,
        judgment=dict(value=True if method == "model" else "tuition_discount", treatment=None),
        document_evidence_refs=[dict(document_id="d", extraction_run_id="r", evidence_id="e")],
        model_result=(dict(kind="score", score=4.5, probabilities={1: 0., 2: 0., 3: 0., 4: .5, 5: .5})
                      if method == "model" else None),
    )
    return loaded, result, target


def adapt_response(loaded, result, target):
    return adapt_condition_decision(
        result, request_id="decision-1", condition_id=result["condition_id"],
        submission_id="sub-1", policy=loaded.ref, target=target, rule_results=[],
    )


@pytest.mark.parametrize("method", ["model", "structured_fields"])
def test_v1_rejects_v2_only_results(method):
    loaded, result, target = condition_response(method)
    result["schema_version"] = "decision-common-result-v1-draft"
    with pytest.raises(DecisionInputError, match="v1 결과"):
        adapt_response(loaded, result, target)


@pytest.mark.parametrize("kind", ["score", "choice", "noul"])
def test_v2_skipped_result_cannot_contain_model_output(kind):
    loaded, result, target = condition_response()
    result.update(execution_status="skipped", condition_status="needs_review",
                  judgment=dict(value=None, treatment=None))
    result["model_result"]["kind"] = kind
    with pytest.raises(DecisionInputError, match="미실행 판단"):
        adapt_response(loaded, result, target)


def test_v2_skipped_result_without_model_is_preserved():
    loaded, result, target = condition_response()
    result.update(execution_status="skipped", condition_status="needs_review",
                  judgment=dict(value=None, treatment=None), model_result=None)
    adapted = adapt_response(loaded, result, target)
    assert adapted.execution_status == "skipped"
    assert adapted.value is None


@pytest.mark.parametrize("change", [
    dict(condition_id="school_official"),
    dict(model_result=dict(kind="choice")),
    dict(document_evidence_refs=[]),
    dict(judgment=dict(value="work_scholarship", treatment=None)),
    dict(execution_status="skipped"),
    dict(condition_status="needs_review"),
])
def test_v2_rejects_invalid_structured_scholarship(change):
    loaded, result, target = condition_response("structured_fields")
    result.update(change)
    with pytest.raises(DecisionInputError, match="구조화 필드 판단"):
        adapt_response(loaded, result, target)


def test_v2_accepts_json_score_keys_and_omitted_model_method():
    loaded, result, target = condition_response()
    result.pop("decision_method")
    result["model_result"]["probabilities"] = {
        str(k): v for k, v in result["model_result"]["probabilities"].items()
    }
    assert adapt_response(loaded, result, target).value is True
