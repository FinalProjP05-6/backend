"""지급 구분 선택·비교·판단 범위 및 불변 정책의 경계 회귀."""

from copy import deepcopy
import pytest
from pydantic import ValidationError

from app.rule_engine.calculator import CalculationInputError, calculate
from app.rule_engine.checks import evaluate_block
from app.rule_engine.engine import check
from app.rule_engine.errors import PolicyValidationError
from app.rule_engine.policy_loader import load_policy_bytes
from app.rule_engine.policy_schemas import CompareCheck
from tests.rule_engine.execution_fixtures import calculation, load, runtime_data, value


@pytest.mark.parametrize(
    "operator,boundary,below,above",
    [
        ("lt", "fail", "pass", "fail"),
        ("lte", "pass", "pass", "fail"),
        ("gt", "fail", "fail", "pass"),
        ("gte", "pass", "fail", "pass"),
    ],
)
def test_numeric_comparison_is_inclusive_only_when_declared(
    operator, boundary, below, above
):
    block = CompareCheck(kind="compare", field="count", operator=operator, threshold=90)
    for number, expected in [(90, boundary), (89, below), (91, above)]:
        from app.rule_engine.schemas import Value

        assert (
            evaluate_block(block, {"count": Value(**value(number))}).status == expected
        )


@pytest.mark.parametrize("raw", [True, "90"])
def test_comparison_does_not_coerce_types(raw):
    from app.rule_engine.schemas import Value

    assert (
        evaluate_block(
            CompareCheck(kind="compare", field="n", operator="lt", threshold=90),
            {"n": Value(**value(raw))},
        ).status
        == "review"
    )


def test_v1_cannot_silently_receive_v2_execution_extensions():
    import json

    data = runtime_data()
    data["schema_version"] = "rule-policy-v1-draft"
    with pytest.raises(PolicyValidationError):
        load_policy_bytes(json.dumps(data).encode())


def test_plan_and_its_decision_values_are_immutable():
    loaded, _ = load()
    with pytest.raises(ValidationError):
        loaded.definition.calculation.fixed_amount_krw = 100
    assert isinstance(loaded.definition.conditions[1].decision.pass_values, tuple)
    with pytest.raises(ValidationError):
        loaded.definition.conditions[1].decision.pass_values = ("changed",)


def test_multiple_benefits_select_conditions_without_requiring_irrelevant_item_classification():
    data = runtime_data()
    paid_plan = data.pop("calculation")
    fixed_plan = dict(
        kind="fixed",
        amount_condition_id="amount_match",
        fixed_amount_krw=200,
        deduction_mode="already_reflected",
        requested_mode="exact",
        limit_kind="none",
        exceed="violate",
        eligible_fact="engine.eligible",
        candidate_fact="engine.candidate",
    )
    data["calculation_cases"] = [
        dict(id="paid", selector_field="kind", selector_value="paid", plan=paid_plan),
        dict(
            id="fixed", selector_field="kind", selector_value="fixed", plan=fixed_plan
        ),
    ]
    data["conditions"][2]["benefit_ids"] = ["paid"]
    loaded, resolver = load(data)
    request = calculation(loaded, resolver)
    request.initial_check.facts["kind"] = value("fixed")
    request.requested_amount.value = 200
    request.items = []
    request.items_complete = "unknown"
    request.checks = check(request.initial_check, resolver=resolver)
    result = calculate(request, resolver=resolver)
    assert result.status == "calculated" and result.amount == 200
    assert "item_class" not in result.required_condition_ids
    request.initial_check.facts["kind"] = value("unknown")
    request.checks = check(request.initial_check, resolver=resolver)
    result = calculate(request, resolver=resolver)
    assert result.amount is None and len(result.pending_condition_ids) == 4


def test_all_document_ai_scope_does_not_allow_partial_coverage_or_unknown_value_to_pass():
    loaded, resolver = load()
    request = calculation(loaded, resolver)
    from app.rule_engine.schemas import DocumentRef

    request.initial_check.documents.append(
        DocumentRef(document_id="d2", extraction_run_id="r2")
    )
    request.checks = check(request.initial_check, resolver=resolver)
    result = calculate(request, resolver=resolver)
    assert "school_official" in result.pending_condition_ids
    request.initial_check.documents.pop()
    request.checks = check(request.initial_check, resolver=resolver)
    request.decisions[0].value = "판단 불가"
    result = calculate(request, resolver=resolver)
    assert result.status == "undetermined"
    assert (
        next(
            row
            for row in result.condition_results
            if row.condition_id == "school_official"
        ).status
        == "review"
    )


def test_all_item_ai_scope_requires_every_row_and_respects_strict_boolean_vs_integer():
    data = runtime_data()
    data["conditions"][1]["decision"] = dict(
        scope="all_items", pass_values=[True], fail_values=[False]
    )
    loaded, resolver = load(data)
    request = calculation(loaded, resolver)
    first = request.decisions[0]
    first.target_kind = "row"
    first.item_id = "one"
    first.value = True
    assert (
        "school_official" in calculate(request, resolver=resolver).pending_condition_ids
    )
    second = first.model_copy(deep=True)
    second.request_id = "school-2"
    second.item_id = "two"
    request.decisions.append(second)
    assert calculate(request, resolver=resolver).status == "calculated"
    first.value = 1
    assert calculate(request, resolver=resolver).status == "undetermined"


def test_caller_cannot_supply_a_decision_for_an_inapplicable_target_scope():
    loaded, resolver = load()
    request = calculation(loaded, resolver)
    request.decisions[0].target_kind = "row"
    request.decisions[0].item_id = "one"
    with pytest.raises(CalculationInputError):
        calculate(request, resolver=resolver)


def test_unknown_extra_conditions_remain_required_and_pending_instead_of_disappearing():
    data = runtime_data()
    extra = deepcopy(data["conditions"][2])
    extra["id"] = "manual_condition"
    data["conditions"].append(extra)
    loaded, resolver = load(data)
    request = calculation(loaded, resolver)
    result = calculate(request, resolver=resolver)
    assert "manual_condition" in result.required_condition_ids
    assert "manual_condition" in result.pending_condition_ids
    assert result.amount is None


@pytest.mark.parametrize("kind", ["required", "limit"])
@pytest.mark.parametrize(
    "recipient,status",
    [
        ("", "review"),
        (" ", "review"),
        ("\t\n", "review"),
        ("child", "fail"),
        ("employee", "pass"),
    ],
)
def test_conditional_checks_do_not_treat_blank_recipient_as_confirmed_non_applicability(
    kind, recipient, status
):
    from app.rule_engine.policy_schemas import RequiredCheck, LimitCheck
    from app.rule_engine.schemas import Value

    when = [dict(field="recipient", equals="child")]
    block = (
        RequiredCheck(kind="required", fields=["amount"], when=when)
        if kind == "required"
        else LimitCheck(kind="limit", field="amount", maximum=50, when=when)
    )
    recipient_value = Value(**value(recipient))
    amount = (
        Value(state="not_present", value=None, reason="가상 미기재", method="synthetic")
        if kind == "required"
        else Value(**value(100))
    )
    result = evaluate_block(block, {"recipient": recipient_value, "amount": amount})
    assert result.status == status
    assert recipient_value.value == recipient
