"""계산 전 선택과 수치 기준의 지급 대상별 실행 연결을 검증한다."""

from copy import deepcopy

import pytest

from app.rule_engine.errors import PolicyNotExecutableError, PolicyValidationError
from app.rule_engine.policy_compiler import compile_authoring_bytes
from tests.rule_engine.execution_fixtures import authoring_and_bindings, value
from tests.rule_engine.test_policy_compiler import encode, execute


def condition(id, *, targets, checks):
    source = dict(
        id=id,
        label="가상 기준",
        clauses=["가상 조항"],
        status="원문확인",
        criteria=["합성 검증용 기준"],
    )
    connection = dict(
        id=id,
        stage=0,
        method="code",
        clauses=["DEMO-A01-P1"],
        benefit_ids=targets,
        checks=checks,
    )
    return source, connection


def two_benefits():
    author, _, bindings = authoring_and_bindings()
    other = deepcopy(author["benefits"][0])
    other.update(
        id="other_demo",
        amount_krw=100,
        selector=dict(input_id="benefit", equals="other"),
    )
    author["benefits"].append(other)
    for row in bindings["conditions"]:
        row["benefit_ids"].append("other_demo")
    other_plan = deepcopy(bindings["calculations"][0])
    other_plan.update(
        benefit_id="other_demo", fixed_amount_ref="benefits.other_demo.amount_krw"
    )
    bindings["calculations"].append(other_plan)
    return author, bindings


@pytest.mark.parametrize(
    "selector",
    [
        dict(input_id="benefit", equals="fixed"),
        dict(input_id="benefit", equals="child"),
        dict(input_id="role", equals="fixed"),
    ],
)
def test_calculation_cap_requires_matching_source_selector(selector):
    author, _, bindings = authoring_and_bindings()
    source, connection = condition(
        "cap",
        targets=["fixed_demo"],
        checks=[dict(kind="required", fields=["eligible"])],
    )
    connection.update(stage=2)
    source["limits"] = [
        dict(
            id="specific",
            selector=selector,
            label="가상 상한",
            amount_krw=100,
            basis="가상 자료",
            period="일회",
            reference_year=2026,
            status="원문확인",
        )
    ]
    author["conditions"].append(source)
    bindings["conditions"].append(connection)
    bindings["calculations"][0].update(
        limit_kind="fixed",
        maximum_ref="conditions.cap.limits.specific.amount_krw",
        exceed="reduce",
        requested_mode="cap_to_eligible",
    )
    content = encode(author, bindings)
    if selector == dict(input_id="benefit", equals="fixed"):
        result = execute(compile_authoring_bytes(content, bindings))
        assert result.status == "calculated" and result.amount == 100
    else:
        with pytest.raises(PolicyValidationError, match="원본 적용 대상"):
            compile_authoring_bytes(content, bindings)


@pytest.mark.parametrize("alias", ["eligible", "candidate"])
@pytest.mark.parametrize("location", ["benefit", "approval", "course"])
def test_initial_selectors_cannot_depend_on_engine_outputs(alias, location):
    author, _, bindings = authoring_and_bindings()
    selector = dict(input_id=alias, equals=200)
    if location == "benefit":
        author["benefits"][0]["selector"] = selector
    elif location == "approval":
        bindings["calculations"][0]["approval_limit_cases"] = [
            dict(id="bad", selector=selector, plan=dict(kind="none"))
        ]
    else:
        author["benefits"][0]["term_limits"] = [
            dict(id="course", selector=selector, label="가상 과정", max_terms=4)
        ]
    with pytest.raises(PolicyValidationError, match="엔진 산출값"):
        compile_authoring_bytes(encode(author, bindings), bindings)


@pytest.mark.parametrize("targets", [["other_demo"], ["fixed_demo"], []])
def test_benefit_term_limit_is_not_covered_by_another_benefits_condition(targets):
    author, bindings = two_benefits()
    author["inputs"] += [
        dict(id="course", label="과정", fact_key="course", data_type="string"),
        dict(
            id="terms",
            label="횟수",
            fact_key="terms",
            data_type="integer",
            unit="count",
        ),
    ]
    author["benefits"][0]["term_limits"] = [
        dict(
            id="short",
            selector=dict(input_id="course", equals="short"),
            label="가상 과정",
            max_terms=4,
        )
    ]
    source, connection = condition(
        "terms",
        targets=targets,
        checks=[
            dict(
                kind="limit",
                field="terms",
                maximum_ref="benefits.fixed_demo.term_limits.short.max_terms",
            )
        ],
    )
    author["conditions"].append(source)
    bindings["conditions"].append(connection)
    content = encode(author, bindings)
    if targets == ["other_demo"]:
        with pytest.raises(PolicyNotExecutableError, match="지급 표"):
            compile_authoring_bytes(content, bindings)
    else:
        loaded = compile_authoring_bytes(content, bindings)
        result = execute(loaded, facts={"course": value("short"), "terms": value(5)})
        assert result.status == "policy_violation" and result.amount is None
        result = execute(loaded, facts={"course": value("short"), "terms": value(4)})
        assert result.status == "calculated" and result.amount == 200
        assert execute(loaded, kind="other", amount=100).status == "calculated"


@pytest.mark.parametrize("source_targets", [["fixed_demo", "other_demo"], []])
@pytest.mark.parametrize("mode", ["one", "all", "split"])
def test_shared_numeric_condition_must_be_connected_for_each_applicable_benefit(
    source_targets, mode
):
    author, bindings = two_benefits()
    author["inputs"].append(
        dict(
            id="count",
            label="가상 횟수",
            fact_key="count",
            data_type="integer",
            unit="count",
        )
    )
    source, connection = condition(
        "shared",
        targets=source_targets,
        checks=[dict(kind="required", fields=["role"])],
    )
    source["count_limit"] = dict(input_id="count", maximum=4, scope="가상 집계")
    author["conditions"].append(source)
    bindings["conditions"].append(connection)
    groups = (
        [["fixed_demo"]]
        if mode == "one"
        else ([[]] if mode == "all" else [["fixed_demo"], ["other_demo"]])
    )
    for index, targets in enumerate(groups):
        source, connection = condition(
            f"usage_{index}",
            targets=targets,
            checks=[
                dict(
                    kind="limit",
                    field="count",
                    maximum_ref="conditions.shared.count_limit.maximum",
                )
            ],
        )
        author["conditions"].append(source)
        bindings["conditions"].append(connection)
    content = encode(author, bindings)
    if mode == "one":
        with pytest.raises(PolicyNotExecutableError, match="지급 표"):
            compile_authoring_bytes(content, bindings)
    else:
        loaded = compile_authoring_bytes(content, bindings)
        for kind, amount in [("fixed", 200), ("other", 100)]:
            assert (
                execute(
                    loaded, kind=kind, amount=amount, facts={"count": value(4)}
                ).status
                == "calculated"
            )
            assert (
                execute(
                    loaded, kind=kind, amount=amount, facts={"count": value(5)}
                ).status
                == "policy_violation"
            )


@pytest.mark.parametrize("targets", [["fixed_demo"], []])
def test_provision_coverage_includes_every_benefit_of_its_mapped_conditions(targets):
    author, bindings = two_benefits()
    author["inputs"].append(
        dict(
            id="days",
            label="가상 일수",
            fact_key="days",
            data_type="integer",
            unit="days",
        )
    )
    author["provisions"] = [
        dict(
            id="pause",
            label="가상 중단",
            clause="가상 조항",
            criteria=["가상 검증"],
            duration_limit=dict(
                input_id="days", minimum_days=90, continuous=True, starts="다음 학기"
            ),
        )
    ]
    bindings["provision_bindings"] = dict(pause=["employee_eligibility"])
    source, connection = condition(
        "pause",
        targets=targets,
        checks=[
            dict(
                kind="compare",
                field="days",
                operator="lt",
                threshold_ref="provisions.pause.duration_limit.minimum_days",
            )
        ],
    )
    author["conditions"].append(source)
    bindings["conditions"].append(connection)
    content = encode(author, bindings)
    if targets:
        with pytest.raises(PolicyNotExecutableError, match="지급 표"):
            compile_authoring_bytes(content, bindings)
    else:
        loaded = compile_authoring_bytes(content, bindings)
        for kind, amount in [("fixed", 200), ("other", 100)]:
            assert (
                execute(
                    loaded, kind=kind, amount=amount, facts={"days": value(89)}
                ).status
                == "calculated"
            )
            assert (
                execute(
                    loaded, kind=kind, amount=amount, facts={"days": value(90)}
                ).status
                == "policy_violation"
            )


@pytest.mark.parametrize("location", ["benefit", "approval"])
def test_selector_cannot_borrow_another_plans_derived_fact(location):
    author, bindings = two_benefits()
    author["inputs"].append(
        dict(
            id="other_eligible",
            label="다른 산정액",
            fact_key="engine.other_eligible",
            data_type="integer",
            unit="KRW",
        )
    )
    bindings["conditions"][1]["benefit_ids"] = ["fixed_demo"]
    source, connection = condition(
        "other_amount",
        targets=["other_demo"],
        checks=[dict(kind="required", fields=["other_eligible", "candidate"])],
    )
    connection["stage"] = 2
    author["conditions"].append(source)
    bindings["conditions"].append(connection)
    bindings["calculations"][1].update(
        eligible_fact="engine.other_eligible", amount_condition_id="other_amount"
    )
    selector = dict(input_id="other_eligible", equals=100)
    if location == "benefit":
        author["benefits"][0]["selector"] = selector
    else:
        bindings["calculations"][0]["approval_limit_cases"] = [
            dict(id="bad", selector=selector, plan=dict(kind="none"))
        ]
    with pytest.raises(PolicyValidationError, match="엔진 산출값"):
        compile_authoring_bytes(encode(author, bindings), bindings)


@pytest.mark.parametrize("targets", [["unknown"], ["fixed_demo", "fixed_demo"]])
def test_invalid_condition_scopes_are_rejected_before_reference_tracking(targets):
    author, _, bindings = authoring_and_bindings()
    bindings["conditions"][0]["benefit_ids"] = targets
    with pytest.raises(PolicyValidationError, match="적용 지급 표"):
        compile_authoring_bytes(encode(author, bindings), bindings)
