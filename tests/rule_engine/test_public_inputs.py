"""BE가 쓰는 공개 계획 선택과 외부 fact 조회의 경계를 검증한다."""

import json
from pathlib import Path

import pytest

from app.rule_engine import external_fact_keys, select_plan
from app.rule_engine.engine import referenced_fact_keys
from app.rule_engine.errors import PolicyValidationError
from app.rule_engine.policy_compiler import compile_authoring_bytes
from app.rule_engine.policy_loader import load_policy_bytes, parse_policy_yaml
from app.rule_engine.schemas import Value
from tests.rule_engine.execution_fixtures import load, value
from tests.rule_engine.test_policy_compiler import encode
from tests.rule_engine.test_policy_compiler_scopes import two_benefits
from tests.rule_engine.test_policy_compiler_semantics import separate_outputs


def definition():
    author, bindings = two_benefits()
    return compile_authoring_bytes(encode(author, bindings), bindings).definition


def revalidate(data):
    return load_policy_bytes(json.dumps(data).encode()).definition


def test_integration_example_includes_selector_and_excludes_engine_outputs():
    root = Path(__file__).resolve().parents[2]
    author = (
        root / "policies/examples/tuition_integration_authoring.yaml"
    ).read_bytes()
    bindings = parse_policy_yaml(
        (root / "policies/examples/tuition_integration_bindings.yaml").read_bytes()
    )
    policy = compile_authoring_bytes(author, bindings).definition
    before = policy.model_dump()
    assert "integration.benefit_type" not in referenced_fact_keys(policy)
    keys = external_fact_keys(policy)
    assert keys == (*referenced_fact_keys(policy)[:-2], "integration.benefit_type")
    assert set(keys) == {
        "integration.benefit_type",
        "integration.review_status",
        "hr.employee_status",
        "history.couple_duplicate",
        "registry.school_type",
        "history.terms_including_current",
        "document.school_name",
        "document.student_name",
        "document.academic_year",
        "document.semester",
    }
    assert not {"requested_amount", "paid_amount", "deductible_amount"} & set(keys)
    assert keys == external_fact_keys(policy)
    assert policy.model_dump() == before


def test_every_cases_derived_keys_are_removed_by_identity_without_prefix_rules():
    author, bindings = separate_outputs()
    policy = compile_authoring_bytes(encode(author, bindings), bindings).definition
    data = policy.model_dump(mode="json")
    replacements = {
        case["plan"][key]: "custom-output-" + str(i) + key
        for i, case in enumerate(data["calculation_cases"])
        for key in ("eligible_fact", "candidate_fact")
    }
    for case in data["calculation_cases"]:
        for key in ("eligible_fact", "candidate_fact"):
            case["plan"][key] = replacements[case["plan"][key]]
    for condition in data["conditions"]:
        for block in condition["checks"]:
            if block["kind"] == "required":
                block["fields"] = [replacements.get(k, k) for k in block["fields"]]
    # engine로 시작한다는 이유만으로 실제 외부 입력을 제거해서는 안 된다.
    data["conditions"][0]["checks"].append(
        dict(kind="required", fields=["engine.external_fact"])
    )
    policy = revalidate(data)
    keys = external_fact_keys(policy)
    assert set(keys) == {"role", "kind", "engine.external_fact"}
    assert not set(replacements.values()) & set(keys)


def test_guards_case_selectors_and_approval_selectors_are_deduplicated():
    data = definition().model_dump(mode="json")
    data["conditions"][0]["checks"][0]["when"] = [dict(field="guard_only", equals=True)]
    for case in data["calculation_cases"]:
        case["approval_limit_cases"] = [
            dict(
                id="school",
                selector_field="school_only",
                selector_value="domestic",
                plan=dict(kind="none"),
            )
        ]
    policy = revalidate(data)
    assert external_fact_keys(policy) == ("role", "guard_only", "kind", "school_only")
    assert referenced_fact_keys(policy) == (
        "role",
        "guard_only",
        "engine.eligible",
        "engine.candidate",
    )


def test_single_plan_external_inputs_need_no_case_selector():
    loaded, _ = load()
    policy = loaded.definition
    assert external_fact_keys(policy) == ("role", "registered")
    plan, conditions = select_plan(policy, {})
    assert plan is policy.calculation
    assert plan.classification_condition_id == "item_class"
    assert conditions is policy.conditions


def test_legacy_policy_without_a_plan_keeps_its_check_inputs():
    path = Path(__file__).with_name("fixtures") / "synthetic_policy.yaml"
    policy = load_policy_bytes(path.read_bytes()).definition
    assert policy.calculation is None and not policy.calculation_cases
    assert external_fact_keys(policy) == referenced_fact_keys(policy)
    assert select_plan(policy, {}) == (None, policy.conditions)


@pytest.mark.parametrize("kind,amount", [("fixed", 200), ("other", 100)])
def test_public_selection_returns_plan_and_only_applicable_conditions(kind, amount):
    data = definition().model_dump(mode="json")
    data["conditions"][0]["benefit_ids"] = ["fixed_demo"]
    policy = revalidate(data)
    facts = {"kind": Value(**value(kind))}
    before = facts["kind"].model_dump()
    plan, conditions = select_plan(policy, facts)
    assert plan.fixed_amount_krw == amount
    assert plan.classification_condition_id is None
    assert ("employee_eligibility" in [c.id for c in conditions]) == (kind == "fixed")
    assert isinstance(conditions, tuple)
    assert facts["kind"].model_dump() == before


@pytest.mark.parametrize(
    "state", ["unavailable", "not_present", "unreadable", "needs_review", "conflict"]
)
def test_uncertain_selector_has_no_fallback_plan(state):
    policy = definition()
    plan, conditions = select_plan(
        policy,
        {
            "kind": Value(
                state=state,
                value=None,
                reason="선택 미확정",
                method="synthetic",
            )
        },
    )
    assert plan is None and conditions is policy.conditions


@pytest.mark.parametrize("raw", [None, "unknown", "", True, 0])
def test_missing_unsupported_or_wrong_type_selector_does_not_select_first_case(raw):
    policy = definition()
    facts = {} if raw is None else {"kind": Value(**value(raw))}
    assert select_plan(policy, facts) == (None, policy.conditions)


@pytest.mark.parametrize("selector,index", [(0, 0), (False, 1)])
def test_plan_selection_distinguishes_zero_from_false(selector, index):
    data = definition().model_dump(mode="json")
    for case, choice in zip(data["calculation_cases"], [0, False]):
        case["selector_value"] = choice
    policy = revalidate(data)
    assert (
        select_plan(policy, {"kind": Value(**value(selector))})[0]
        is policy.calculation_cases[index].plan
    )


def test_ambiguous_selectors_raise_instead_of_selecting_a_plan():
    data = definition().model_dump(mode="json")
    data["calculation_cases"][1]["selector_field"] = "other_kind"
    policy = revalidate(data)
    with pytest.raises(PolicyValidationError, match="복수"):
        select_plan(
            policy,
            {"kind": Value(**value("fixed")), "other_kind": Value(**value("other"))},
        )


def test_one_matching_case_does_not_hide_another_uncertain_selector():
    data = definition().model_dump(mode="json")
    data["calculation_cases"][1]["selector_field"] = "other_kind"
    policy = revalidate(data)
    assert select_plan(policy, {"kind": Value(**value("fixed"))}) == (
        None,
        policy.conditions,
    )
