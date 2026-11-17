"""같은 단위의 다른 입력·분류 해석·계산 후 산출값 소유권을 대조한다."""

import json

import pytest

from app.rule_engine.calculator import calculate
from app.rule_engine.engine import check
from app.rule_engine.errors import PolicyNotExecutableError, PolicyValidationError
from app.rule_engine.execution_schemas import ConditionDecision
from app.rule_engine.policy_compiler import compile_authoring_bytes
from app.rule_engine.policy_loader import PolicyResolver, load_policy_bytes
from tests.rule_engine.execution_fixtures import (
    authoring_and_bindings,
    calculation,
    value,
)
from tests.rule_engine.test_policy_compiler import encode, execute
from tests.rule_engine.test_policy_compiler_scopes import condition, two_benefits


def numeric_policy(measure, kind, field):
    author, _, bindings = authoring_and_bindings()
    unit = "count" if measure == "count" else "days"
    author["inputs"] += [
        dict(id=id, label="가상 측정값", fact_key=id, data_type="integer", unit=unit)
        for id in ["measured", "other_measured"]
    ]
    path = (
        "conditions.threshold.count_limit.maximum"
        if measure == "count"
        else "provisions.pause.duration_limit.minimum_days"
    )
    block = dict(kind=kind, field=field)
    block.update(maximum_ref=path) if kind == "limit" else block.update(
        operator="lt", threshold_ref=path
    )
    source, connection = condition("threshold", targets=["fixed_demo"], checks=[block])
    if measure == "count":
        source["count_limit"] = dict(
            input_id="other_measured", maximum=4, scope="가상 집계"
        )
    else:
        author["provisions"] = [
            dict(
                id="pause",
                label="가상 기간",
                clause="가상 조항",
                criteria=["가상 기준"],
                duration_limit=dict(
                    input_id="other_measured",
                    minimum_days=90,
                    continuous=True,
                    starts="다음 학기",
                ),
            )
        ]
        bindings["provision_bindings"] = dict(pause=["threshold"])
    author["conditions"].append(source)
    bindings["conditions"].append(connection)
    return author, bindings


@pytest.mark.parametrize("measure", ["count", "duration"])
@pytest.mark.parametrize("kind", ["limit", "compare"])
def test_same_unit_does_not_authorize_using_another_declared_input(measure, kind):
    author, bindings = numeric_policy(measure, kind, "measured")
    with pytest.raises(PolicyValidationError, match="선언된 입력"):
        compile_authoring_bytes(encode(author, bindings), bindings)
    bindings["conditions"][-1]["checks"][0]["field"] = "other_measured"
    loaded = compile_authoring_bytes(encode(author, bindings), bindings)
    wrong, correct = (3, 5) if measure == "count" else (89, 91)
    result = execute(
        loaded, facts={"measured": value(wrong), "other_measured": value(correct)}
    )
    assert result.status == "policy_violation" and result.amount is None


def classification_policy(targets, *, other_reimbursement=False, decision=None):
    author, bindings = two_benefits()
    selected = [0, 1] if other_reimbursement else [0]
    for index in selected:
        author["benefits"][index].update(
            kind="reimbursement", amount_basis="가상 실납입액"
        )
        author["benefits"][index].pop("amount_krw")
        plan = bindings["calculations"][index]
        plan.update(
            kind="reimbursement",
            classification_condition_id="items",
            support_ref="conditions.items.support",
            exclude_ref="conditions.items.exclude",
        )
        plan.pop("fixed_amount_ref")
    source, connection = condition("items", targets=targets, checks=[])
    source.update(support=["tuition"], exclude=["dorm"])
    connection.update(stage=1, method="jev", decision=decision)
    author["conditions"].append(source)
    bindings["conditions"].append(connection)
    return author, bindings


def classified_request(loaded, kind="fixed"):
    resolver = PolicyResolver([loaded])
    request = calculation(loaded, resolver)
    request.initial_check.facts["kind"] = value(kind)
    request.checks = check(request.initial_check, resolver=resolver)
    request.decisions = []
    return request, resolver


def test_common_classification_needs_an_interpreter_for_the_fixed_benefit():
    author, bindings = classification_policy([])
    with pytest.raises(PolicyNotExecutableError, match="적용 지급 표"):
        compile_authoring_bytes(encode(author, bindings), bindings)


def test_restricted_classification_does_not_block_an_unrelated_fixed_benefit():
    author, bindings = classification_policy(["fixed_demo"])
    loaded = compile_authoring_bytes(encode(author, bindings), bindings)
    request, resolver = classified_request(loaded)
    assert calculate(request, resolver=resolver).amount == 120
    assert execute(loaded, kind="other", amount=100).status == "calculated"


def test_common_classification_is_supported_when_both_benefits_use_it():
    author, bindings = classification_policy([], other_reimbursement=True)
    loaded = compile_authoring_bytes(encode(author, bindings), bindings)
    for kind in ["fixed", "other"]:
        request, resolver = classified_request(loaded, kind)
        assert calculate(request, resolver=resolver).amount == 120


@pytest.mark.parametrize(
    "judgment,status", [("clear", "calculated"), ("unknown", "undetermined")]
)
def test_explicit_decision_interprets_common_ai_for_a_non_classification_case(
    judgment, status
):
    author, bindings = classification_policy(
        [], decision=dict(scope="all_documents", pass_values=["clear"], fail_values=[])
    )
    loaded = compile_authoring_bytes(encode(author, bindings), bindings)
    request, resolver = classified_request(loaded, "other")
    request.requested_amount.value = 100
    request.decisions = [
        ConditionDecision(
            request_id="items-document",
            submission_id=request.submission_id,
            policy=loaded.ref,
            condition_id="items",
            target_kind="document",
            document_id="d",
            extraction_run_id="r",
            execution_status="completed",
            condition_status="classified",
            value=judgment,
        )
    ]
    assert calculate(request, resolver=resolver).status == status


def separate_outputs():
    author, bindings = two_benefits()
    author["inputs"] += [
        dict(
            id=id,
            label="다른 지급 표 산출",
            fact_key="engine." + id,
            data_type="integer",
            unit="KRW",
        )
        for id in ["other_eligible", "other_candidate"]
    ]
    bindings["conditions"][1]["benefit_ids"] = ["fixed_demo"]
    source, connection = condition(
        "other_amount",
        targets=["other_demo"],
        checks=[dict(kind="required", fields=["other_eligible", "other_candidate"])],
    )
    connection["stage"] = 2
    author["conditions"].append(source)
    bindings["conditions"].append(connection)
    bindings["calculations"][1].update(
        amount_condition_id="other_amount",
        eligible_fact="engine.other_eligible",
        candidate_fact="engine.other_candidate",
    )
    return author, bindings


@pytest.mark.parametrize("alias", ["other_eligible", "other_candidate"])
@pytest.mark.parametrize("kind", ["required", "equals"])
def test_stage_two_cannot_read_another_benefits_outputs(alias, kind):
    author, bindings = separate_outputs()
    bindings["conditions"][1]["checks"] = [
        dict(kind="required", fields=[alias])
        if kind == "required"
        else dict(kind="equals", left="eligible", right=alias)
    ]
    with pytest.raises(PolicyValidationError, match="다른 지급 표의 산출값"):
        compile_authoring_bytes(encode(author, bindings), bindings)


def test_each_case_may_read_its_own_distinct_derived_values():
    author, bindings = separate_outputs()
    loaded = compile_authoring_bytes(encode(author, bindings), bindings)
    assert execute(loaded).amount == 200
    assert execute(loaded, kind="other", amount=100).amount == 100


def test_common_stage_two_cannot_assume_one_cases_private_output_exists_in_all_cases():
    author, bindings = separate_outputs()
    source, connection = condition(
        "common", targets=[], checks=[dict(kind="required", fields=["eligible"])]
    )
    connection["stage"] = 2
    author["conditions"].append(source)
    bindings["conditions"].append(connection)
    with pytest.raises(PolicyValidationError, match="다른 지급 표의 산출값"):
        compile_authoring_bytes(encode(author, bindings), bindings)


def test_common_stage_two_can_read_keys_produced_by_every_case():
    author, bindings = two_benefits()
    bindings["conditions"][1]["benefit_ids"] = []
    loaded = compile_authoring_bytes(encode(author, bindings), bindings)
    assert execute(loaded).amount == 200
    assert execute(loaded, kind="other", amount=100).amount == 100


@pytest.mark.parametrize("alias", ["eligible", "other_eligible"])
def test_case_guard_limits_the_derived_ownership_check_to_executed_blocks(alias):
    author, bindings = separate_outputs()
    source, connection = condition(
        "guarded",
        targets=[],
        checks=[
            dict(
                kind="limit", field=alias, maximum_ref="benefits.fixed_demo.amount_krw"
            )
        ],
    )
    connection["stage"] = 2
    author["conditions"].append(source)
    bindings["conditions"].append(connection)
    content = encode(author, bindings)
    if alias == "other_eligible":
        with pytest.raises(PolicyValidationError, match="다른 지급 표의 산출값"):
            compile_authoring_bytes(content, bindings)
    else:
        loaded = compile_authoring_bytes(content, bindings)
        assert execute(loaded).amount == 200
        assert execute(loaded, kind="other", amount=100).amount == 100


@pytest.mark.parametrize("mutation", ["classification", "derived"])
def test_runtime_v3_loader_also_rejects_uninterpreted_or_foreign_case_inputs(mutation):
    if mutation == "classification":
        author, bindings = classification_policy(["fixed_demo"])
        compiled = compile_authoring_bytes(encode(author, bindings), bindings)
        runtime = compiled.definition.model_dump(mode="json")
        next(c for c in runtime["conditions"] if c["id"] == "items")["benefit_ids"] = []
    else:
        author, bindings = separate_outputs()
        compiled = compile_authoring_bytes(encode(author, bindings), bindings)
        runtime = compiled.definition.model_dump(mode="json")
        next(c for c in runtime["conditions"] if c["id"] == "amount_match")["checks"][
            0
        ]["fields"] = ["engine.other_eligible"]
    with pytest.raises(PolicyValidationError):
        load_policy_bytes(json.dumps(runtime).encode())


@pytest.mark.parametrize("stage", [1, 2])
@pytest.mark.parametrize("alias", ["eligible", "other_eligible"])
def test_generated_when_rejects_derived_selectors_before_block_validation(stage, alias):
    author, bindings = separate_outputs()
    author["inputs"].append(
        dict(
            id="observed",
            label="가상 외부 금액",
            fact_key="observed",
            data_type="integer",
            unit="KRW",
        )
    )
    source, connection = condition(
        "guarded",
        targets=[],
        checks=[
            dict(
                kind="limit",
                field="observed",
                maximum_ref="conditions.guarded.limits.cap.amount_krw",
            )
        ],
    )
    source["limits"] = [
        dict(
            id="cap",
            selector=dict(input_id=alias, equals=200),
            label="가상 가드 기준",
            amount_krw=200,
            basis="가상 자료",
            period="일회",
            reference_year=2026,
            status="원문확인",
        )
    ]
    connection["stage"] = stage
    author["conditions"].append(source)
    bindings["conditions"].append(connection)
    # when은 원본 selector에서 생성되므로 별칭 검사 전에 순환 연결로 거부한다.
    with pytest.raises(PolicyValidationError, match="대상 선택 기준은 엔진 산출값"):
        compile_authoring_bytes(encode(author, bindings), bindings)


def test_binding_cannot_inject_an_explicit_when_guard():
    author, bindings = separate_outputs()
    bindings["conditions"][1]["checks"][0]["when"] = [
        dict(field="other_eligible", equals=100)
    ]
    with pytest.raises(PolicyValidationError, match="실행 연결의 필드·타입·참조"):
        compile_authoring_bytes(encode(author, bindings), bindings)


def test_own_output_guarded_by_benefit_compiles_reloads_and_runs_both_cases():
    author, bindings = separate_outputs()
    source, connection = condition(
        "guarded",
        targets=[],
        checks=[
            dict(
                kind="limit",
                field="eligible",
                maximum_ref="benefits.fixed_demo.amount_krw",
            )
        ],
    )
    connection["stage"] = 2
    author["conditions"].append(source)
    bindings["conditions"].append(connection)
    compiled = compile_authoring_bytes(encode(author, bindings), bindings)
    runtime = compiled.definition.model_dump(mode="json")
    block = next(c for c in runtime["conditions"] if c["id"] == "guarded")["checks"][-1]
    assert block["when"] == [dict(field="kind", equals="fixed")]
    reloaded = load_policy_bytes(json.dumps(runtime).encode())
    assert reloaded.definition == compiled.definition
    assert execute(reloaded).amount == 200
    assert execute(reloaded, kind="other", amount=100).amount == 100


@pytest.mark.parametrize("with_decision", [False, True])
def test_mixed_classification_is_not_an_executable_classification_method(with_decision):
    author, bindings = classification_policy(["fixed_demo"])
    connection = bindings["conditions"][-1]
    connection["method"] = "code+jev"
    if with_decision:
        connection["decision"] = dict(
            scope="all_documents", pass_values=["clear"], fail_values=["other"]
        )
    error = PolicyValidationError if with_decision else PolicyNotExecutableError
    with pytest.raises(error):
        compile_authoring_bytes(encode(author, bindings), bindings)


@pytest.mark.parametrize("with_decision", [False, True])
def test_direct_loader_also_rejects_mixed_classification_even_with_decision(
    with_decision,
):
    author, bindings = classification_policy(["fixed_demo"])
    compiled = compile_authoring_bytes(encode(author, bindings), bindings)
    runtime = compiled.definition.model_dump(mode="json")
    classification = next(c for c in runtime["conditions"] if c["id"] == "items")
    classification["method"] = "code+jev"
    if with_decision:
        classification["decision"] = dict(
            scope="all_documents", pass_values=["clear"], fail_values=["other"]
        )
    with pytest.raises(PolicyValidationError):
        load_policy_bytes(json.dumps(runtime).encode())


@pytest.mark.parametrize(
    "with_decision,judgment,status",
    [
        (False, None, None),
        (True, None, "undetermined"),
        (True, "clear", "calculated"),
        (True, "other", "policy_violation"),
    ],
)
def test_mixed_non_classification_requires_and_executes_explicit_decision(
    with_decision, judgment, status
):
    author, bindings = classification_policy(["fixed_demo"])
    source, connection = condition(
        "school",
        targets=["fixed_demo"],
        checks=[dict(kind="required", fields=["role"])],
    )
    connection.update(stage=1, method="code+jev")
    if with_decision:
        connection["decision"] = dict(
            scope="all_documents", pass_values=["clear"], fail_values=["other"]
        )
    author["conditions"].append(source)
    bindings["conditions"].append(connection)
    if not with_decision:
        with pytest.raises(PolicyNotExecutableError, match="적용 지급 표"):
            compile_authoring_bytes(encode(author, bindings), bindings)
        return
    loaded = compile_authoring_bytes(encode(author, bindings), bindings)
    request, resolver = classified_request(loaded)
    if judgment is not None:
        request.decisions = [
            ConditionDecision(
                request_id="school-document",
                submission_id=request.submission_id,
                policy=loaded.ref,
                condition_id="school",
                target_kind="document",
                document_id="d",
                extraction_run_id="r",
                execution_status="completed",
                condition_status="classified",
                value=judgment,
            )
        ]
    assert calculate(request, resolver=resolver).status == status
