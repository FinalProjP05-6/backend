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
