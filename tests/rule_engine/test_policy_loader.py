"""파일과 순수 검증의 분리, 규정 참조 및 버전 선택 경계를 검증한다."""

from copy import deepcopy
from hashlib import sha256
from pathlib import Path

from pydantic import ValidationError
import pytest
import yaml

from app.rule_engine.policy_loader import (
    MAX_POLICY_BYTES, LoadedPolicy, PolicyNotExecutableError, PolicyNotFoundError,
    PolicyParseError, PolicyResolver, PolicyValidationError,
    load_policy_bytes, load_policy_file, parse_policy_yaml, read_policy_file, validate_policy,
)

FIXTURE = Path(__file__).parent / "fixtures/synthetic_policy.yaml"
CONTENT = FIXTURE.read_bytes()
DATA = yaml.safe_load(CONTENT)


def test_file_and_storage_bytes_use_identical_validation_and_original_hash(tmp_path):
    path = tmp_path / "arbitrary-filename.yaml"
    path.write_bytes(CONTENT)
    assert read_policy_file(path) == CONTENT
    file_policy = load_policy_file(path)
    assert file_policy == load_policy_bytes(CONTENT)
    assert file_policy.ref.policy_version == "SYNTHETIC-REG-v1"
    assert file_policy.ref.policy_sha256 == sha256(CONTENT).hexdigest()
    assert load_policy_bytes(CONTENT + b"\n").source_sha256 != file_policy.source_sha256


def test_validation_and_resolution_do_not_read_files(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("순수 검증·조회 중 파일에 접근했습니다.")

    monkeypatch.setattr(Path, "open", fail)
    policy = validate_policy(deepcopy(DATA))
    loaded = load_policy_bytes(CONTENT)
    assert loaded.definition == policy
    assert PolicyResolver([loaded]).resolve("DEMO_SUPPORT", "SYNTHETIC-REG-v1") == loaded


@pytest.mark.parametrize("content", [
    b"a: 1\na: 2\n", b"a: {b: 1, b: 2}", b"[]", b"", b"null",
    b"a: [", b"a: 1\n---\na: 2", b"a: !!python/object/apply:os.system ['echo unsafe']",
    b"a: &x [1]\nb: *x", b"a: &x [*x]", b"a: {<<: {b: 1}}", b"true: 1", b"\xff",
    b"a: " + b"[" * 40 + b"0" + b"]" * 40,
    b" " * (MAX_POLICY_BYTES + 1),
])
def test_yaml_rejects_ambiguous_unsafe_or_invalid_documents(content):
    with pytest.raises(PolicyParseError):
        parse_policy_yaml(content)


@pytest.mark.parametrize("content", [
    b"program_code: !!int bad\n",
    b"program_code: !!float bad\n",
    b"program_code: !!timestamp 2026-99-99\n",
])
def test_invalid_yaml_scalar_is_a_policy_parse_error(content):
    with pytest.raises(PolicyParseError) as caught:
        parse_policy_yaml(content)
    assert isinstance(caught.value.__cause__, ValueError)
    assert "program_code" not in str(caught.value)


def test_file_limit_and_io_error_remain_distinct(tmp_path):
    path = tmp_path / "too-large.yaml"
    path.write_bytes(b" " * (MAX_POLICY_BYTES + 1))
    with pytest.raises(PolicyParseError):
        read_policy_file(path)
    with pytest.raises(FileNotFoundError):
        load_policy_file(tmp_path / "absent.yaml")


@pytest.mark.parametrize("mutation", [
    "condition_duplicate", "clause_duplicate", "missing_clause", "mixed_version",
    "unknown_block", "unknown_field", "wrong_version", "bool_stage", "float_stage",
    "string_stage", "negative_limit", "string_limit", "bool_limit", "empty_conditions",
    "empty_sources", "duplicate_clause_ref", "ai_with_code", "confirmed_missing_limit",
    "confirmed_empty_code", "enabled_draft", "enabled_unconfirmed",
])
def test_validation_rejects_inconsistent_policies(mutation):
    data = deepcopy(DATA)
    if mutation == "condition_duplicate":
        data["conditions"].append(deepcopy(data["conditions"][0]))
    elif mutation == "clause_duplicate":
        data["clauses"] *= 2
    elif mutation == "missing_clause":
        data["conditions"][0]["clauses"] = ["MISSING"]
    elif mutation == "mixed_version":
        data["clauses"][0]["policy_version"] = "OTHER-v1"
    elif mutation == "unknown_block":
        data["conditions"][0]["checks"][0]["kind"] = "eval"
    elif mutation == "unknown_field":
        data["silent_override"] = True
    elif mutation == "wrong_version":
        data["schema_version"] = "rule-policy-v999"
    elif mutation in {"bool_stage", "float_stage", "string_stage"}:
        data["conditions"][0]["stage"] = {"bool_stage": True, "float_stage": 1.0, "string_stage": "0"}[mutation]
    elif mutation in {"negative_limit", "string_limit", "bool_limit"}:
        data["conditions"][4]["checks"][0]["maximum"] = {"negative_limit": -1, "string_limit": "100", "bool_limit": True}[mutation]
    elif mutation == "empty_conditions":
        data["conditions"] = []
    elif mutation == "empty_sources":
        data["clauses"][0]["sources"] = []
    elif mutation == "duplicate_clause_ref":
        data["conditions"][0]["clauses"] *= 2
    elif mutation == "ai_with_code":
        data["conditions"][0]["method"] = "jev"
    elif mutation == "confirmed_missing_limit":
        data["conditions"][4]["configuration_status"] = "confirmed"
    elif mutation == "confirmed_empty_code":
        data["conditions"][0]["checks"] = []
    elif mutation == "enabled_draft":
        data["execution_enabled"] = True
    elif mutation == "enabled_unconfirmed":
        data.update(approval_status="confirmed", execution_enabled=True)
    with pytest.raises(PolicyValidationError):
        validate_policy(data)


def test_optional_naming_registry_rejects_unknown_condition_ids():
    ids = {c["id"] for c in DATA["conditions"]}
    assert validate_policy(DATA, allowed_condition_ids=ids).program_code == "DEMO_SUPPORT"
    with pytest.raises(PolicyValidationError):
        validate_policy(DATA, allowed_condition_ids=ids - {"item_class"})


def test_tuition_authoring_document_is_not_an_executable_policy():
    draft = Path(__file__).resolve().parents[2] / "policies/drafts/tuition_v1.yaml"
    with pytest.raises(PolicyValidationError):
        load_policy_file(draft)


def test_archived_rag_snapshot_is_still_not_an_executable_policy():
    reference = Path(__file__).resolve().parents[2] / "policies/references/tuition_rag_v0_2.yaml"
    with pytest.raises(PolicyValidationError):
        load_policy_file(reference)


def test_validated_definition_cannot_be_mutated_or_changed_through_original_data():
    source = deepcopy(DATA)
    policy = validate_policy(source)
    source["conditions"][0]["id"] = "changed"
    assert policy.conditions[0].id == "doc_required"
    with pytest.raises(ValidationError):
        policy.conditions[0].checks[0].fields = ("changed",)
    with pytest.raises(ValidationError):
        policy.execution_enabled = True


def test_resolver_selects_explicit_program_and_version_without_fallback():
    first = load_policy_bytes(CONTENT)
    second_data = deepcopy(DATA)
    second_data["program_code"] = "OTHER_SUPPORT"
    second = load_policy_bytes(yaml.safe_dump(second_data).encode())
    newer_data = deepcopy(DATA)
    newer_data["policy_version"] = "SYNTHETIC-REG-v2"
    newer_data["clauses"][0]["policy_version"] = "SYNTHETIC-REG-v2"
    newer = load_policy_bytes(yaml.safe_dump(newer_data).encode())
    resolver = PolicyResolver([first, second, newer])
    assert resolver.resolve("DEMO_SUPPORT", "SYNTHETIC-REG-v1") == first
    assert resolver.resolve("OTHER_SUPPORT", "SYNTHETIC-REG-v1") == second
    assert resolver.resolve("DEMO_SUPPORT", "SYNTHETIC-REG-v2") == newer
    for program, version in [("DEMO_SUPPORT", "latest"), ("MISSING", "SYNTHETIC-REG-v1")]:
        with pytest.raises(PolicyNotFoundError):
            resolver.resolve(program, version)
    assert [c.id for c in resolver.conditions("DEMO_SUPPORT", "SYNTHETIC-REG-v1", stage=2)] == ["amount_match"]
    assert resolver.condition("DEMO_SUPPORT", "SYNTHETIC-REG-v1", "item_class").method == "jev"
    with pytest.raises(PolicyNotFoundError):
        resolver.condition("DEMO_SUPPORT", "SYNTHETIC-REG-v1", "unknown")


def test_resolver_rejects_duplicate_versions_instead_of_overwriting():
    with pytest.raises(PolicyValidationError):
        PolicyResolver([load_policy_bytes(CONTENT), load_policy_bytes(CONTENT + b"\n")])


def test_execution_selection_requires_explicitly_enabled_confirmed_configuration():
    resolver = PolicyResolver([load_policy_bytes(CONTENT)])
    with pytest.raises(PolicyNotExecutableError):
        resolver.resolve("DEMO_SUPPORT", "SYNTHETIC-REG-v1", for_execution=True)
    data = deepcopy(DATA)
    data.update(approval_status="confirmed", execution_enabled=True)
    data["conditions"][4].update(configuration_status="confirmed")
    data["conditions"][4]["checks"][0]["maximum"] = 0
    # 0은 명시적인 가상 한도다. null과 달리 구조 검증을 통과해야 한다.
    loaded = load_policy_bytes(yaml.safe_dump(data).encode())
    assert PolicyResolver([loaded]).resolve("DEMO_SUPPORT", "SYNTHETIC-REG-v1", for_execution=True) == loaded


@pytest.mark.parametrize("stage", [True, 1.0, "1", -1, 3])
def test_resolver_rejects_invalid_stage_filter(stage):
    with pytest.raises(ValueError):
        PolicyResolver([load_policy_bytes(CONTENT)]).conditions("DEMO_SUPPORT", "SYNTHETIC-REG-v1", stage=stage)
