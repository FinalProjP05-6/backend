"""가상 작성표에서 실제 실행 정책을 생성하고 YAML 변경을 검사·계산에 반영한다."""

from hashlib import sha256
from pathlib import Path
import pytest
import yaml

from app.rule_engine.calculator import calculate
from app.rule_engine.engine import check
from app.rule_engine.errors import PolicyNotExecutableError, PolicyValidationError
from app.rule_engine.execution_schemas import CalculationRequestV2
from app.rule_engine.policy_compiler import compile_authoring_bytes
from app.rule_engine.policy_loader import PolicyResolver
from app.rule_engine.schemas import CheckRequest
from tests.rule_engine.execution_fixtures import authoring_and_bindings, value


def encode(author, bindings):
    content = yaml.safe_dump(author, allow_unicode=True, sort_keys=False).encode()
    bindings["authoring_sha256"] = sha256(content).hexdigest()
    return content


def execute(loaded, amount=200, kind="fixed", facts=None):
    resolver = PolicyResolver([loaded])
    initial = CheckRequest(
        request_id="check",
        submission_id="submission",
        policy=loaded.ref,
        documents=[],
        facts={"role": value("employee"), "kind": value(kind), **(facts or {})},
    )
    request = CalculationRequestV2(
        request_id="calculate",
        submission_id="submission",
        policy=loaded.ref,
        initial_check=initial,
        checks=check(initial, resolver=resolver),
        items=[],
        items_complete="unknown",
        facts={},
        requested_amount=value(amount),
        paid_amount=dict(
            state="unavailable", value=None, reason="정액 미사용", method="synthetic"
        ),
        deductible_amount=dict(
            state="unavailable", value=None, reason="정액 미사용", method="synthetic"
        ),
    )
    return calculate(request, resolver=resolver)


def test_compilation_is_pure_and_compiled_policy_executes_fixed_amount_without_paid_placeholders(
    monkeypatch,
):
    author, content, bindings = authoring_and_bindings()

    def forbidden(*args, **kwargs):
        raise AssertionError("컴파일 중 파일 I/O가 발생했습니다.")

    monkeypatch.setattr(Path, "open", forbidden)
    loaded = compile_authoring_bytes(content, bindings)
    assert loaded.definition.authoring_sha256 == sha256(content).hexdigest()
    assert loaded.ref.policy_sha256 != loaded.definition.authoring_sha256
    result = execute(loaded)
    assert result.amount == 200 and result.status == "calculated"
    assert result.required_condition_ids == ["employee_eligibility", "amount_match"]


def test_yaml_amount_change_changes_result_after_explicit_binding_review_and_old_hash_cannot_execute():
    author, content, bindings = authoring_and_bindings()
    original = compile_authoring_bytes(content, bindings)
    author["benefits"][0]["amount_krw"] = 300
    changed = yaml.safe_dump(author, allow_unicode=True, sort_keys=False).encode()
    with pytest.raises(PolicyValidationError):
        compile_authoring_bytes(changed, bindings)
    bindings["authoring_sha256"] = sha256(changed).hexdigest()
    new = compile_authoring_bytes(changed, bindings)
    assert original.ref != new.ref
    assert execute(original).amount == 200
    assert execute(new).status == "policy_violation"
    assert execute(new, 300).amount == 300


def test_unknown_or_unavailable_selector_does_not_guess_a_benefit():
    author, content, bindings = authoring_and_bindings()
    loaded = compile_authoring_bytes(content, bindings)
    result = execute(loaded, kind="unknown")
    assert result.status == "undetermined" and result.amount is None
    assert result.pending_condition_ids == result.required_condition_ids


@pytest.mark.parametrize(
    "mutation",
    [
        "unreviewed",
        "questions",
        "pending",
        "partial",
        "input",
        "selector",
        "missing_condition",
        "unknown_fact",
        "unknown_reference",
        "wrong_version",
        "wrong_program",
        "unused_parameter",
        "extra_check_field",
        "free_text_reference",
    ],
)
def test_compiler_blocks_incomplete_coverage_and_unsafe_bindings(mutation):
    author, content, bindings = authoring_and_bindings()
    if mutation == "unreviewed":
        bindings["reviewed"] = False
    elif mutation == "questions":
        author["open_questions"] = ["미확정"]
    elif mutation == "pending":
        author["pending_conditions"] = [
            dict(id="doc_seal", label="날인", note="근거 없음")
        ]
    elif mutation == "partial":
        author["conditions"][0]["status"] = "부분확인"
    elif mutation == "input":
        author["inputs"][0]["fact_key"] = None
    elif mutation == "selector":
        author["benefits"][0]["selector"]["equals"] = None
    elif mutation == "missing_condition":
        bindings["conditions"].pop()
    elif mutation == "unknown_fact":
        bindings["conditions"][0]["checks"][0]["field"] = "unknown"
    elif mutation == "unknown_reference":
        bindings["calculations"][0]["fixed_amount_ref"] = "benefits.unknown.amount_krw"
    elif mutation == "wrong_version":
        bindings["policy_version"] = "OTHER"
    elif mutation == "wrong_program":
        bindings["program_code"] = "OTHER"
    elif mutation == "unused_parameter":
        author["benefits"][0]["years"] = 2
    elif mutation == "extra_check_field":
        bindings["conditions"][0]["checks"][0]["left"] = "role"
    else:
        bindings["conditions"][0]["checks"][0]["values_ref"] = (
            "conditions.employee_eligibility.criteria"
        )
    content = encode(author, bindings)
    with pytest.raises((PolicyNotExecutableError, PolicyValidationError)):
        compile_authoring_bytes(content, bindings)


def test_extra_provisions_cannot_be_silently_omitted():
    author, content, bindings = authoring_and_bindings()
    author["provisions"] = [
        dict(
            id="special",
            label="별도 기준",
            clause="가상",
            criteria=["수동 검토가 필요한 조건"],
        )
    ]
    content = encode(author, bindings)
    with pytest.raises(PolicyNotExecutableError):
        compile_authoring_bytes(content, bindings)


def test_real_tuition_policy_remains_disabled_and_its_unknown_version_is_not_filled_in():
    _, _, bindings = authoring_and_bindings()
    path = Path(__file__).resolve().parents[2] / "policies/drafts/tuition_v1.yaml"
    content = path.read_bytes()
    bindings["authoring_sha256"] = sha256(content).hexdigest()
    with pytest.raises(PolicyValidationError):
        compile_authoring_bytes(content, bindings)


def test_compiled_cli_output_round_trips_with_exact_runtime_hash(tmp_path, capsys):
    import json
    from app.rule_engine.policy_loader import load_policy_bytes
    from app.rule_engine.policy_review import main

    _, content, bindings = authoring_and_bindings()
    author = tmp_path / "author.yaml"
    author.write_bytes(content)
    manifest = tmp_path / "bindings.yaml"
    manifest.write_text(yaml.safe_dump(bindings))
    output = tmp_path / "runtime.json"
    assert (
        main(
            [
                str(author),
                "--bindings",
                str(manifest),
                "--runtime-output",
                str(output),
                "--json",
            ]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    loaded = load_policy_bytes(output.read_bytes())
    assert report["runtime_policy_ref"] == loaded.ref.model_dump()
    assert report["execution_ready"] is True
    assert execute(loaded).amount == 200
    original = author.read_bytes()
    assert (
        main(
            [str(author), "--bindings", str(manifest), "--runtime-output", str(author)]
        )
        == 1
    )
    assert author.read_bytes() == original


def test_cli_does_not_write_blocked_runtime_file(tmp_path, capsys):
    from app.rule_engine.policy_review import main

    _, content, bindings = authoring_and_bindings()
    bindings["reviewed"] = False
    author = tmp_path / "author.yaml"
    author.write_bytes(content)
    manifest = tmp_path / "bindings.yaml"
    manifest.write_text(yaml.safe_dump(bindings))
    output = tmp_path / "runtime.json"
    assert (
        main(
            [str(author), "--bindings", str(manifest), "--runtime-output", str(output)]
        )
        == 2
    )
    assert not output.exists()
    assert "변환 보류" in capsys.readouterr().out


@pytest.mark.parametrize(
    "course,count,status",
    [
        ("short", 4, "calculated"),
        ("short", 5, "policy_violation"),
        ("long", 6, "calculated"),
        ("long", 7, "policy_violation"),
        ("unknown", 4, "undetermined"),
    ],
)
def test_nested_course_limits_are_guarded_by_their_source_selectors(
    course, count, status
):
    author, _, bindings = authoring_and_bindings()
    author["inputs"] += [
        dict(id="course", label="과정", fact_key="course", data_type="string"),
        dict(
            id="terms",
            label="이번 신청 포함 학기 수",
            fact_key="terms",
            data_type="integer",
            unit="count",
        ),
    ]
    author["benefits"][0]["term_limits"] = [
        dict(
            id="short",
            label="가상 단기 과정",
            max_terms=4,
            selector=dict(input_id="course", equals="short"),
        ),
        dict(
            id="long",
            label="가상 장기 과정",
            max_terms=6,
            selector=dict(input_id="course", equals="long"),
        ),
    ]
    bindings["conditions"][0]["checks"] += [
        dict(
            kind="limit",
            field="terms",
            maximum_ref=f"benefits.fixed_demo.term_limits.{id}.max_terms",
        )
        for id in ["short", "long"]
    ]
    loaded = compile_authoring_bytes(encode(author, bindings), bindings)
    result = execute(loaded, facts={"course": value(course), "terms": value(count)})
    assert result.status == status


def test_uninterpreted_ai_condition_is_not_marked_execution_ready():
    author, _, bindings = authoring_and_bindings()
    author["conditions"][0]["support"] = []
    bindings["conditions"][0].update(method="jev", checks=[])
    with pytest.raises(PolicyNotExecutableError):
        compile_authoring_bytes(encode(author, bindings), bindings)


def test_compile_failure_does_not_expose_yaml_parser_input_in_traceback():
    import traceback

    _, _, bindings = authoring_and_bindings()
    from app.rule_engine.errors import PolicyParseError

    invalid_content = b"private-source-value: [broken"
    with pytest.raises(PolicyParseError) as error:
        compile_authoring_bytes(invalid_content, bindings)
    assert "private-source-value" not in "".join(
        traceback.format_exception(error.value)
    )


def test_wrong_units_cannot_turn_a_duration_into_a_money_or_count_limit():
    author, _, bindings = authoring_and_bindings()
    author["benefits"][0]["years"] = 2
    author["inputs"].append(
        dict(
            id="duration",
            label="기간",
            fact_key="duration",
            data_type="integer",
            unit="days",
        )
    )
    bindings["conditions"][0]["checks"].append(
        dict(kind="limit", field="duration", maximum_ref="benefits.fixed_demo.years")
    )
    with pytest.raises(PolicyValidationError):
        compile_authoring_bytes(encode(author, bindings), bindings)


def test_legacy_v5_can_be_reviewed_but_not_compiled_without_unit_migration():
    from app.rule_engine.policy_authoring import validate_authoring_policy

    author, _, bindings = authoring_and_bindings()
    author["schema_version"] = "rule-policy-authoring-v5-draft"
    for row in author["inputs"]:
        row.pop("unit", None)
    assert (
        validate_authoring_policy(author).schema_version
        == "rule-policy-authoring-v5-draft"
    )
    with pytest.raises(PolicyNotExecutableError):
        compile_authoring_bytes(encode(author, bindings), bindings)


def test_compiler_preserves_explicit_unlimited_approval_per_benefit():
    from app.rule_engine.execution_schemas import LimitRevalidationRequest
    from app.rule_engine.limits import revalidate_limit, resolve_approval_limit
    from app.rule_engine.policy_loader import PolicyResolver

    author, content, bindings = authoring_and_bindings()
    bindings["calculations"][0]["approval_limit"] = dict(kind="none")
    loaded = compile_authoring_bytes(content, bindings)
    resolver = PolicyResolver([loaded])
    request = LimitRevalidationRequest(
        request_id="approval",
        policy=loaded.ref,
        candidate_amount=value(200),
        facts={"kind": value("fixed")},
    )
    assert loaded.definition.schema_version == "rule-policy-v3-draft"
    assert resolve_approval_limit(request, resolver=resolver).kind == "none"
    assert revalidate_limit(request, resolver=resolver).status == "not_applicable"


def test_compiler_connects_school_variants_without_copying_approval_amounts():
    from app.rule_engine.execution_schemas import LimitRevalidationRequest
    from app.rule_engine.limits import resolve_approval_limit
    from app.rule_engine.policy_loader import PolicyResolver

    author, _, bindings = authoring_and_bindings()
    author["inputs"].append(
        dict(id="school", label="가상 학교 구분", fact_key="school", data_type="string")
    )
    content = yaml.safe_dump(author, allow_unicode=True, sort_keys=False).encode()
    bindings["authoring_sha256"] = sha256(content).hexdigest()
    bindings["calculations"][0]["approval_limit_cases"] = [
        dict(
            id="local",
            selector=dict(input_id="school", equals="local"),
            plan=dict(kind="none"),
        ),
        dict(
            id="foreign",
            selector=dict(input_id="school", equals="foreign"),
            plan=dict(
                kind="fixed",
                maximum_ref="benefits.fixed_demo.amount_krw",
                scope_ref="benefits.fixed_demo.label",
                period_ref="benefits.fixed_demo.period",
                exceed="violate",
            ),
        ),
    ]
    loaded = compile_authoring_bytes(content, bindings)
    resolver = PolicyResolver([loaded])
    for school, expected in [
        ("local", "none"),
        ("foreign", "fixed"),
        ("unlisted", None),
    ]:
        request = LimitRevalidationRequest(
            request_id="approval",
            policy=loaded.ref,
            candidate_amount=value(200),
            facts={"kind": value("fixed"), "school": value(school)},
        )
        plan = resolve_approval_limit(request, resolver=resolver)
        assert (plan.kind if plan else None) == expected
        if expected == "fixed":
            assert plan.maximum_krw == 200
    bindings["calculations"][0]["approval_limit_cases"][1]["selector"]["equals"] = True
    with pytest.raises(PolicyValidationError):
        compile_authoring_bytes(content, bindings)


def test_compiler_cannot_apply_a_benefit_specific_approval_limit_globally():
    _, content, bindings = authoring_and_bindings()
    bindings["approval_limit"] = dict(
        kind="fixed",
        maximum_ref="benefits.fixed_demo.amount_krw",
        scope_ref="benefits.fixed_demo.label",
        period_ref="benefits.fixed_demo.period",
        exceed="violate",
    )
    with pytest.raises(PolicyValidationError):
        compile_authoring_bytes(content, bindings)


@pytest.mark.parametrize(
    "version", ["rule-execution-bindings-v1-draft", "rule-execution-bindings-v2-draft"]
)
def test_old_binding_contract_requires_explicit_migration(version):
    _, content, bindings = authoring_and_bindings()
    bindings["schema_version"] = version
    with pytest.raises(PolicyValidationError):
        compile_authoring_bytes(content, bindings)


@pytest.mark.parametrize("field", ["scope_ref", "period_ref"])
def test_compiler_cannot_borrow_approval_scope_or_period_from_another_benefit(field):
    from copy import deepcopy

    author, _, bindings = authoring_and_bindings()
    other = deepcopy(author["benefits"][0])
    other.update(id="other_demo", selector=dict(input_id="benefit", equals="other"))
    author["benefits"].append(other)
    for row in bindings["conditions"]:
        row["benefit_ids"].append("other_demo")
    other_binding = deepcopy(bindings["calculations"][0])
    other_binding.update(
        benefit_id="other_demo", fixed_amount_ref="benefits.other_demo.amount_krw"
    )
    bindings["calculations"].append(other_binding)
    limit = dict(
        kind="fixed",
        maximum_ref="benefits.fixed_demo.amount_krw",
        scope_ref="benefits.fixed_demo.label",
        period_ref="benefits.fixed_demo.period",
        exceed="violate",
    )
    limit[field] = "benefits.other_demo." + (
        "label" if field == "scope_ref" else "period"
    )
    bindings["calculations"][0]["approval_limit"] = limit
    content = encode(author, bindings)
    with pytest.raises(PolicyValidationError):
        compile_authoring_bytes(content, bindings)


@pytest.mark.parametrize("limit_benefit", ["fixed_demo", "fixed_other"])
def test_calculation_cap_cannot_reference_another_benefits_payment(limit_benefit):
    from copy import deepcopy

    author, _, bindings = authoring_and_bindings()
    other = deepcopy(author["benefits"][0])
    other.update(
        id="fixed_other",
        amount_krw=100,
        selector=dict(input_id="benefit", equals="other"),
    )
    author["benefits"].append(other)
    for condition in bindings["conditions"]:
        condition["benefit_ids"].append("fixed_other")
    other_binding = deepcopy(bindings["calculations"][0])
    other_binding.update(
        benefit_id="fixed_other", fixed_amount_ref="benefits.fixed_other.amount_krw"
    )
    bindings["calculations"].append(other_binding)
    bindings["calculations"][0].update(
        limit_kind="fixed",
        maximum_ref=f"benefits.{limit_benefit}.amount_krw",
        exceed="reduce",
        requested_mode="cap_to_eligible",
    )
    content = encode(author, bindings)
    if limit_benefit == "fixed_other":
        with pytest.raises(PolicyValidationError):
            compile_authoring_bytes(content, bindings)
    else:
        loaded = compile_authoring_bytes(content, bindings)
        assert execute(loaded).amount == 200


@pytest.mark.parametrize("symlink", [False, True])
def test_cli_never_overwrites_previous_policy_with_runtime_output(
    tmp_path, capsys, symlink
):
    from app.rule_engine.policy_review import main
    import json

    _, content, bindings = authoring_and_bindings()
    policy = tmp_path / "current.yaml"
    baseline = tmp_path / "previous.yaml"
    connection = tmp_path / "bindings.yaml"
    policy.write_bytes(content)
    baseline.write_bytes(content)
    connection.write_text(json.dumps(bindings))
    output = baseline
    if symlink:
        output = tmp_path / "output-link.json"
        output.symlink_to(baseline)
    assert (
        main(
            [
                str(policy),
                "--bindings",
                str(connection),
                "--previous",
                str(baseline),
                "--runtime-output",
                str(output),
            ]
        )
        == 1
    )
    assert baseline.read_bytes() == content
    assert policy.read_bytes() == content
    message = capsys.readouterr().out
    assert "이전 정책 원본" in message
    assert str(baseline) not in message and str(output) not in message
