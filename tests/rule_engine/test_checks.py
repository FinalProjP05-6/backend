"""공통 검사 의미, 불확실 값과 타입 혼동, 조건 실행 경계를 검증한다."""

from copy import deepcopy
from pathlib import Path
import traceback

import pytest
import yaml

from app.rule_engine.checks import evaluate_block
from app.rule_engine.engine import CheckInputError, check, referenced_fact_keys
from app.rule_engine.errors import (
    PolicyNotExecutableError, PolicyNotFoundError, PolicyValidationError, describe_policy_error,
)
from app.rule_engine.policy_loader import PolicyResolver, load_policy_bytes, load_policy_file
from app.rule_engine.policy_schemas import AllowedValuesCheck, EqualsCheck, LimitCheck, NoDuplicateCheck, RequiredCheck
from app.rule_engine.schemas import CheckRequest, EvidenceRef, Value


EXAMPLE = Path(__file__).resolve().parents[2] / "policies/examples/common_checks.yaml"


def value(raw, state="available", refs=()):
    return Value(state=state, value=raw, reason="가상 값의 원본 사유", method="synthetic", evidence_refs=list(refs))


def executable(data=None):
    # 가상 정책을 테스트 안에서만 활성화하며 배포 파일은 초안으로 유지한다.
    data = deepcopy(data) if data is not None else yaml.safe_load(EXAMPLE.read_bytes())
    data.update(approval_status="confirmed", execution_enabled=True)
    return load_policy_bytes(yaml.safe_dump(data, allow_unicode=True).encode())


def request_for(policy):
    return CheckRequest(
        request_id="demo-request", submission_id="demo-submission", policy=policy.ref, documents=[],
        facts={key: value(raw) for key, raw in {
            "claim.amount": 100, "employee.role": "demo_employee", "claim.year": 2026,
            "document.year": 2026, "history.duplicate_exists": False,
        }.items()},
    )


def run(policy, request=None):
    return check(request or request_for(policy), resolver=PolicyResolver([policy]))


@pytest.mark.parametrize("raw", [0, False, "확보된 값"])
def test_required_does_not_confuse_zero_or_false_with_absence(raw):
    assert evaluate_block(RequiredCheck(kind="required", fields=["x"]), {"x": value(raw)}).status == "pass"


@pytest.mark.parametrize("state,raw,expected", [
    ("not_present", None, "fail"), ("unavailable", None, "review"),
    ("unreadable", None, "review"), ("unreadable", 10, "review"),
    ("not_in_template", None, "review"), ("needs_review", 10, "review"),
    ("conflict", 10, "review"), ("available", "", "review"), ("available", "  ", "review"),
])
def test_required_preserves_the_meaning_of_missing_and_uncertain_states(state, raw, expected):
    assert evaluate_block(RequiredCheck(kind="required", fields=["x"]), {"x": value(raw, state)}).status == expected


@pytest.mark.parametrize("block,facts,expected", [
    (EqualsCheck(kind="equals", left="x", right="y"), {"x": value(1), "y": value(1)}, "pass"),
    (EqualsCheck(kind="equals", left="x", right="y"), {"x": value(1), "y": value(2)}, "fail"),
    # on_miss=review: only the mismatch result changes; types and missing values behave the same.
    (EqualsCheck(kind="equals", left="x", right="y", on_miss="review"), {"x": value(1), "y": value(2)}, "review"),
    (EqualsCheck(kind="equals", left="x", right="y", on_miss="review"), {"x": value(1), "y": value(1)}, "pass"),
    (EqualsCheck(kind="equals", left="x", right="y"), {"x": value(1), "y": value(True)}, "review"),
    (EqualsCheck(kind="equals", left="x", right="y"), {"x": value(1), "y": value("1")}, "review"),
    (EqualsCheck(kind="equals", left="x", right="y"), {"x": value("a"), "y": value(" a")}, "fail"),
    (AllowedValuesCheck(kind="allowed_values", field="x", values=[1]), {"x": value(1)}, "pass"),
    (AllowedValuesCheck(kind="allowed_values", field="x", values=[1]), {"x": value(2)}, "fail"),
    (AllowedValuesCheck(kind="allowed_values", field="x", values=[1]), {"x": value(True)}, "review"),
    (AllowedValuesCheck(kind="allowed_values", field="x", values=[False, 1]), {"x": value(True)}, "fail"),
    (NoDuplicateCheck(kind="no_duplicate", flag_field="x"), {"x": value(False)}, "pass"),
    (NoDuplicateCheck(kind="no_duplicate", flag_field="x"), {"x": value(True)}, "fail"),
    (NoDuplicateCheck(kind="no_duplicate", flag_field="x"), {"x": value(0)}, "review"),
    (NoDuplicateCheck(kind="no_duplicate", flag_field="x"), {"x": value("false")}, "review"),
])
def test_comparison_and_duplicate_blocks_do_not_coerce_types_or_normalize(block, facts, expected):
    assert evaluate_block(block, facts).status == expected


@pytest.mark.parametrize("maximum,raw,expected", [
    (100, 99, "pass"), (100, 100, "pass"), (100, 101, "fail"),
    (0, 0, "pass"), (0, 1, "fail"), (None, 0, "review"),
    (100, True, "review"), (100, "100", "review"), (100, -1, "review"),
])
def test_limit_boundary_and_unconfirmed_limit(maximum, raw, expected):
    assert evaluate_block(LimitCheck(kind="limit", field="x", maximum=maximum), {"x": value(raw)}).status == expected


@pytest.mark.parametrize("block", [
    RequiredCheck(kind="required", fields=["x"]), EqualsCheck(kind="equals", left="x", right="y"),
    AllowedValuesCheck(kind="allowed_values", field="x", values=[1]),
    LimitCheck(kind="limit", field="x", maximum=10), NoDuplicateCheck(kind="no_duplicate", flag_field="x"),
])
@pytest.mark.parametrize("facts", [{}, {"x": value(0, "needs_review")}, {"x": value(None, "unavailable")}])
def test_blocks_never_use_missing_values_or_uncertain_candidates(block, facts):
    assert evaluate_block(block, facts).status == "review"


def test_check_executes_code_only_and_preserves_all_other_conditions_as_pending():
    policy = executable()
    result = run(policy)
    assert [r.condition_id for r in result.results] == [
        "demo_required", "demo_match", "demo_eligibility", "demo_limit", "demo_duplicate",
    ]
    assert {r.status for r in result.results} == {"pass"}
    assert result.pending_condition_ids == ["demo_item_class", "demo_after_calculation"]
    assert result.policy == policy.ref
    assert all(c.policy_version == policy.ref.policy_version for r in result.results for c in r.clauses)
    assert result.model_dump(mode="json")["schema_version"] == "rule-check-result-v1-draft"


def test_changing_only_yaml_limit_changes_the_result_and_keeps_old_policy_reproducible():
    original = executable()
    data = yaml.safe_load(EXAMPLE.read_bytes())
    data["conditions"][3]["checks"][0]["maximum"] = 99
    data["policy_version"] = "DEMO-REG-v2"
    data["clauses"][0]["policy_version"] = "DEMO-REG-v2"
    edited = executable(data)
    assert run(original).results[3].status == "pass"
    assert run(edited).results[3].status == "fail"
    assert run(original).results[3].status == "pass"
    assert original.ref.policy_sha256 != edited.ref.policy_sha256


def test_changing_yaml_eligibility_changes_the_result_without_program_specific_code():
    data = yaml.safe_load(EXAMPLE.read_bytes())
    data["program_code"] = "OTHER_DEMO_SUPPORT"
    data["conditions"][2]["checks"][0]["values"] = ["other_demo_employee"]
    assert run(executable(data)).results[2].status == "fail"


@pytest.mark.parametrize("mutation,error", [
    ("disabled", PolicyNotExecutableError), ("hash", PolicyValidationError),
    ("version", PolicyNotFoundError), ("program", PolicyNotFoundError),
])
def test_check_rejects_disabled_or_different_policy_instead_of_returning_a_violation(mutation, error):
    policy = executable()
    request = request_for(policy)
    if mutation == "disabled":
        policy = load_policy_file(EXAMPLE)
        request = request_for(policy)
    else:
        setattr(request.policy, {"hash": "policy_sha256", "version": "policy_version", "program": "program_code"}[mutation],
                "0" * 64 if mutation == "hash" else "missing")
    with pytest.raises(error):
        run(policy, request)


@pytest.mark.parametrize("statuses,expected", [
    (["pass", "pass"], "pass"), (["pass", "review"], "review"),
    (["fail", "review"], "fail"), (["review", "fail"], "fail"),
])
def test_multiple_blocks_require_all_to_pass_and_definite_failure_is_preserved(statuses, expected):
    data = yaml.safe_load(EXAMPLE.read_bytes())
    data["conditions"][0]["checks"] = [
        {"kind": "required", "fields": ["x"]}, {"kind": "required", "fields": ["y"]},
    ]
    policy = executable(data)
    request = request_for(policy)
    for field, status in zip(["x", "y"], statuses):
        request.facts[field] = {"pass": value(0), "review": value(None, "unavailable"),
                                "fail": value(None, "not_present")}[status]
    assert run(policy, request).results[0].status == expected


def test_mixed_ai_condition_is_not_marked_pass_based_only_on_code():
    data = yaml.safe_load(EXAMPLE.read_bytes())
    data["conditions"][0]["method"] = "code+jev"
    result = run(executable(data))
    assert "demo_required" not in {r.condition_id for r in result.results}
    assert "demo_required" in result.pending_condition_ids


def test_evidence_keeps_document_and_run_identity_without_leaking_source_values():
    policy = executable()
    request = request_for(policy)
    refs = [EvidenceRef(document_id=doc, extraction_run_id=run_id, evidence_id="e")
            for doc, run_id in [("d1", "r1"), ("d1", "r2"), ("d2", "r1")]]
    request.facts["claim.amount"] = value(100, refs=refs + refs)
    request.facts["employee.role"] = value("private-candidate", "needs_review", refs=refs)
    original = request.model_dump()
    result = run(policy, request)
    assert result.results[0].evidence_refs == refs
    assert "private-candidate" not in result.model_dump_json()
    assert "가상 값의 원본 사유" not in result.model_dump_json()
    assert request.model_dump() == original
    result.results[0].evidence_refs[0].document_id = "changed"
    assert request.facts["claim.amount"].evidence_refs[0].document_id == "d1"


def test_mutated_invalid_request_is_revalidated_and_classified_as_execution_error():
    policy = executable()
    request = request_for(policy)
    request.facts["claim.amount"].value = None
    with pytest.raises(CheckInputError) as caught:
        run(policy, request)
    assert describe_policy_error(caught.value).code == "RULE_ENGINE_ERROR"
    assert describe_policy_error(caught.value).retryable is False


def test_fact_inventory_includes_deferred_conditions_without_guessing_db_mapping():
    keys = referenced_fact_keys(executable().definition)
    assert keys == ("claim.amount", "employee.role", "claim.year", "document.year",
                    "history.duplicate_exists", "calculation.amount")


def test_engine_does_not_read_files_or_call_external_systems(monkeypatch):
    policy = executable()
    def forbidden(*args, **kwargs):
        raise AssertionError("검사 실행 중 파일에 접근했습니다.")
    monkeypatch.setattr(Path, "open", forbidden)
    assert run(policy).results[0].status == "pass"


@pytest.mark.parametrize("field,raw,state,expected", [
    ("claim.amount", 0, "available", {"demo_required": "pass", "demo_limit": "pass"}),
    ("claim.amount", 101, "available", {"demo_required": "pass", "demo_limit": "fail"}),
    ("claim.amount", None, "not_present", {"demo_required": "fail", "demo_limit": "review"}),
    ("claim.amount", None, "unavailable", {"demo_required": "review", "demo_limit": "review"}),
    ("claim.amount", 100, "conflict", {"demo_required": "review", "demo_limit": "review"}),
    ("claim.amount", 100, "unreadable", {"demo_required": "review", "demo_limit": "review"}),
    ("employee.role", "other", "available", {"demo_eligibility": "fail"}),
    ("document.year", 2025, "available", {"demo_match": "fail"}),
    ("document.year", 2026, "needs_review", {"demo_match": "review"}),
    ("history.duplicate_exists", True, "available", {"demo_duplicate": "fail"}),
    ("history.duplicate_exists", None, "unavailable", {"demo_duplicate": "review"}),
])
def test_engine_preserves_pending_conditions_for_normal_violating_and_uncertain_inputs(field, raw, state, expected):
    policy = executable()
    request = request_for(policy)
    request.facts[field] = value(raw, state)
    result = run(policy, request)
    actual = {item.condition_id: item.status for item in result.results}
    assert {key: actual[key] for key in expected} == expected
    assert result.pending_condition_ids == ["demo_item_class", "demo_after_calculation"]
    assert {item.id for item in policy.definition.conditions} == set(actual) | set(result.pending_condition_ids)


def test_missing_fact_keys_are_review_and_never_synthesized_as_zero():
    policy = executable()
    request = request_for(policy)
    request.facts = {}
    result = run(policy, request)
    assert len(result.results) == 5
    assert {item.status for item in result.results} == {"review"}
    assert result.pending_condition_ids == ["demo_item_class", "demo_after_calculation"]
    assert request.facts == {}


def test_mixed_and_deferred_conditions_are_preserved_when_nothing_can_run():
    data = yaml.safe_load(EXAMPLE.read_bytes())
    for condition in data["conditions"]:
        if condition["method"] == "code" and condition["stage"] != 2:
            condition["method"] = "code+jev"
    policy = executable(data)
    result = run(policy)
    assert result.results == []
    assert result.pending_condition_ids == [condition.id for condition in policy.definition.conditions]


def test_input_validation_traceback_and_error_projection_do_not_disclose_original_values():
    policy = executable()
    request = request_for(policy)
    private_value = "private-employee-identifier"
    request.facts["claim.amount"].state = private_value
    with pytest.raises(CheckInputError) as caught:
        run(policy, request)
    assert private_value not in "".join(traceback.format_exception(caught.value))
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__ is True
    assert describe_policy_error(caught.value).to_result()["error"]["retryable"] is False


@pytest.mark.parametrize("invalid", [None, {}, "private-input"])
def test_engine_requires_a_request_model_and_does_not_treat_invalid_input_as_a_violation(invalid):
    policy = executable()
    with pytest.raises(CheckInputError):
        check(invalid, resolver=PolicyResolver([policy]))


def test_miss_reason_replaces_only_the_mismatch_sentence():
    block = EqualsCheck(kind="equals", left="x", right="y", on_miss="review", miss_reason="신청 값과 문서 값이 다릅니다.")
    assert evaluate_block(block, {"x": value(1), "y": value(2)}).reason == "신청 값과 문서 값이 다릅니다."
    assert evaluate_block(block, {"x": value(1), "y": value(1)}).reason == "두 값이 일치합니다."
    # A missing or uncertain value is not a mismatch: the policy's mismatch wording does not apply.
    assert evaluate_block(block, {"x": value(1), "y": value(None, "unavailable")}).reason != block.miss_reason
