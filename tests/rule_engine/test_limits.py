"""승인 후보와 최신 이력에 대한 한도 경계. DB·잠금 동작을 가정하지 않는다."""

import pytest
from app.rule_engine.limits import LimitInputError, revalidate_limit
from tests.rule_engine.execution_fixtures import approval, load, runtime_data


@pytest.mark.parametrize(
    "candidate,used,status,amount,remaining",
    [
        (300, 600, "within_limit", 300, 400),
        (400, 600, "within_limit", 400, 400),
        (401, 600, "exceeded", None, 400),
        (0, 1000, "within_limit", 0, 0),
        (1, 1000, "exceeded", None, 0),
        (0, 1001, "exceeded", None, 0),
    ],
)
def test_latest_usage_boundaries(candidate, used, status, amount, remaining):
    loaded, resolver = load()
    result = revalidate_limit(approval(loaded, candidate, used), resolver=resolver)
    assert (result.status, result.amount, result.remaining_amount) == (
        status,
        amount,
        remaining,
    )
    assert (
        result.policy == loaded.ref and result.clauses and result.route == "hr_review"
    )


def test_explicit_reduction_and_newly_approved_payment_change_remaining_limit():
    data = runtime_data()
    data["approval_limit"]["exceed"] = "reduce"
    loaded, resolver = load(data)
    request = approval(loaded, 300, 600)
    assert revalidate_limit(request, resolver=resolver).amount == 300
    request.usage.used_amount.value = 800
    result = revalidate_limit(request, resolver=resolver)
    assert result.status == "reduced" and result.amount == 200


@pytest.mark.parametrize(
    "mutation",
    [
        "unknown_candidate",
        "unknown_usage",
        "incomplete",
        "unknown_maximum",
        "unknown_scope",
        "unknown_period",
        "unknown_action",
        "missing_plan",
    ],
)
def test_uncertain_configuration_or_history_never_implies_zero(mutation):
    data = runtime_data()
    for key, token in [
        ("maximum_krw", "unknown_maximum"),
        ("scope", "unknown_scope"),
        ("period", "unknown_period"),
        ("exceed", "unknown_action"),
    ]:
        if mutation == token:
            data["approval_limit"][key] = None
    if mutation == "missing_plan":
        data["approval_limit"] = None
    loaded, resolver = load(data)
    request = approval(loaded)
    if mutation == "unknown_candidate":
        request.candidate_amount.state = "unavailable"
        request.candidate_amount.value = None
    elif mutation == "unknown_usage":
        request.usage.used_amount.state = "unavailable"
        request.usage.used_amount.value = None
    elif mutation == "incomplete":
        request.usage.complete = False
    result = revalidate_limit(request, resolver=resolver)
    assert result.status == "undetermined" and result.amount is None


@pytest.mark.parametrize(
    "mutation",
    ["period_key", "scope_key", "policy", "scope_type", "period_type", "negative"],
)
def test_wrong_or_mutated_history_is_rejected(mutation):
    loaded, resolver = load()
    request = approval(loaded)
    if mutation in {"period_key", "scope_key", "scope_type", "period_type"}:
        setattr(request.usage, mutation, "other")
    elif mutation == "policy":
        request.usage.policy.policy_sha256 = "b" * 64
    else:
        request.candidate_amount.value = -1
    with pytest.raises(LimitInputError):
        revalidate_limit(request, resolver=resolver)


def test_matching_request_and_history_types_must_also_match_policy():
    loaded, resolver = load()
    request = approval(loaded)
    request.scope_type = request.usage.scope_type = "household"
    with pytest.raises(LimitInputError):
        revalidate_limit(request, resolver=resolver)


def scoped_policy():
    """실제 국내/해외 금액과 무관한 대상별 승인 한도 예제."""
    data = runtime_data()
    data["schema_version"] = "rule-policy-v3-draft"
    plan = data.pop("calculation")
    data.pop("approval_limit")
    data["calculation_cases"] = [
        dict(
            id="college",
            selector_field="benefit",
            selector_value="college",
            plan=plan,
            approval_limit_cases=[
                dict(
                    id="unlimited",
                    selector_field="school",
                    selector_value="local",
                    plan=dict(kind="none"),
                ),
                dict(
                    id="foreign",
                    selector_field="school",
                    selector_value="foreign",
                    plan=dict(
                        kind="fixed",
                        maximum_krw=180,
                        scope="child",
                        period="semester",
                        exceed="reduce",
                    ),
                ),
            ],
        ),
        dict(
            id="school",
            selector_field="benefit",
            selector_value="school",
            plan=plan,
            approval_limit=dict(
                kind="fixed",
                maximum_krw=70,
                scope="child",
                period="semester",
                exceed="violate",
            ),
        ),
    ]
    return load(data)


def scoped_request(loaded, benefit="college", school="local", candidate=100):
    from app.rule_engine.execution_schemas import LimitRevalidationRequest
    from tests.rule_engine.execution_fixtures import value

    return LimitRevalidationRequest(
        request_id="approval-case",
        policy=loaded.ref,
        candidate_amount=value(candidate),
        facts={"benefit": value(benefit), "school": value(school)},
    )


def test_unlimited_preflight_and_result_need_no_history_or_fake_zero():
    from app.rule_engine.limits import resolve_approval_limit

    loaded, resolver = scoped_policy()
    request = scoped_request(loaded)
    assert request.usage is None
    assert resolve_approval_limit(request, resolver=resolver).kind == "none"
    result = revalidate_limit(request, resolver=resolver)
    assert result.status == "not_applicable" and result.amount == 100
    assert result.remaining_amount is None and result.route == "hr_review"


@pytest.mark.parametrize(
    "benefit,school,maximum", [("college", "foreign", 180), ("school", "local", 70)]
)
def test_case_specific_preflight_requires_history_for_fixed_limit(
    benefit, school, maximum
):
    from app.rule_engine.limits import resolve_approval_limit

    loaded, resolver = scoped_policy()
    request = scoped_request(loaded, benefit, school)
    assert resolve_approval_limit(request, resolver=resolver).maximum_krw == maximum
    result = revalidate_limit(request, resolver=resolver)
    assert result.status == "undetermined" and result.amount is None
    with_history = approval(loaded, 100, 120 if maximum == 180 else 0)
    with_history.facts = request.facts
    result = revalidate_limit(with_history, resolver=resolver)
    assert (result.status, result.amount, result.remaining_amount) == (
        ("reduced", 60, 60) if maximum == 180 else ("exceeded", None, 70)
    )


@pytest.mark.parametrize(
    "mutation",
    [
        "missing_benefit",
        "missing_school",
        "unknown_school",
        "wrong_school_type",
        "unavailable_school",
        "unavailable_benefit",
    ],
)
def test_unknown_selector_never_falls_back_to_unlimited(mutation):
    from app.rule_engine.limits import resolve_approval_limit
    from tests.rule_engine.execution_fixtures import value

    loaded, resolver = scoped_policy()
    request = scoped_request(loaded)
    if mutation.startswith("missing_"):
        request.facts.pop(mutation.removeprefix("missing_"))
    elif mutation == "unknown_school":
        request.facts["school"] = value("unknown")
    elif mutation == "wrong_school_type":
        request.facts["school"] = value(True)
    else:
        key = mutation.removeprefix("unavailable_")
        request.facts[key] = dict(
            state="unavailable", value=None, reason="가상 미확보", method="synthetic"
        )
    assert resolve_approval_limit(request, resolver=resolver) is None
    result = revalidate_limit(request, resolver=resolver)
    assert result.status == "undetermined" and result.amount is None


def test_unlimited_does_not_confirm_an_unknown_candidate():
    loaded, resolver = scoped_policy()
    request = scoped_request(loaded)
    request.candidate_amount.state = "unavailable"
    request.candidate_amount.value = None
    assert revalidate_limit(request, resolver=resolver).status == "undetermined"


@pytest.mark.parametrize(
    "candidate,status,amount", [(1, "exceeded", None), (0, "within_limit", 0)]
)
def test_exhausted_reduce_limit_does_not_reduce_positive_candidate_to_zero(
    candidate, status, amount
):
    data = runtime_data()
    data["approval_limit"]["exceed"] = "reduce"
    loaded, resolver = load(data)
    result = revalidate_limit(
        approval(loaded, candidate=candidate, used=1000), resolver=resolver
    )
    assert (result.status, result.amount, result.remaining_amount) == (
        status,
        amount,
        0,
    )


@pytest.mark.parametrize(
    "mutation",
    [
        "v2_unlimited",
        "v2_scoped",
        "mixed_global",
        "duplicate_case",
        "mixed_case_modes",
        "unlimited_with_amount",
    ],
)
def test_invalid_approval_configuration_is_rejected(mutation):
    import json
    from app.rule_engine.errors import PolicyValidationError
    from app.rule_engine.policy_loader import load_policy_bytes

    loaded, _ = scoped_policy()
    data = loaded.definition.model_dump(mode="json")
    if mutation == "v2_unlimited":
        data = runtime_data()
        data["approval_limit"] = dict(kind="none")
    elif mutation == "v2_scoped":
        data["schema_version"] = "rule-policy-v2-draft"
    elif mutation == "mixed_global":
        data["approval_limit"] = dict(kind="none")
    elif mutation == "duplicate_case":
        data["calculation_cases"][0]["approval_limit_cases"] *= 2
    elif mutation == "mixed_case_modes":
        data["calculation_cases"][0]["approval_limit"] = dict(kind="none")
    else:
        data["calculation_cases"][0]["approval_limit_cases"][0]["plan"][
            "maximum_krw"
        ] = 0
    with pytest.raises(PolicyValidationError):
        load_policy_bytes(json.dumps(data).encode())


def test_legacy_request_version_is_not_silently_upgraded():
    from pydantic import ValidationError
    from app.rule_engine.execution_schemas import LimitRevalidationRequest

    loaded, _ = load()
    payload = approval(loaded).model_dump()
    payload["schema_version"] = "rule-limit-request-v1-draft"
    with pytest.raises(ValidationError):
        LimitRevalidationRequest.model_validate(payload)
