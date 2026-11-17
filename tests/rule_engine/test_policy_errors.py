"""정책 오류의 분류·안전한 응답·기존 BE 계약과의 변환 경계를 검증한다."""

import ast
import errno
import json
from pathlib import Path
import subprocess
import sys
from typing import Literal, get_args

from pydantic import BaseModel
import pytest

from app import error_codes as be_errors
from app.rule_engine.be_adapter import category, retryable, to_be_failure
from app.rule_engine.errors import (
    ERROR_CATALOG, PolicyConditionNotFoundError, PolicyNotExecutableError,
    PolicyNotFoundError, PolicyParseError, PolicyValidationError, RuleEngineError,
    describe_policy_error,
)
from app.rule_engine.policy_loader import PolicyResolver, load_policy_file

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("error,code,expected_category,expected_retry", [
    (PolicyParseError("비공개 원문"), "POLICY_PARSE_FAILED", "config", False),
    (PolicyValidationError("비공개 원문"), "POLICY_VALIDATION_FAILED", "config", False),
    (PolicyNotFoundError("비공개 원문"), "POLICY_NOT_FOUND", "config", False),
    (PolicyConditionNotFoundError("비공개 원문"), "POLICY_CONDITION_NOT_FOUND", "config", False),
    (PolicyNotExecutableError("비공개 원문"), "POLICY_NOT_EXECUTABLE", "config", False),
    (FileNotFoundError("비공개 경로"), "POLICY_SOURCE_NOT_FOUND", "config", False),
    (PermissionError("비공개 경로"), "POLICY_SOURCE_FORBIDDEN", "config", False),
    (TimeoutError("비공개 공급자 응답"), "POLICY_SOURCE_UNAVAILABLE", "transient", True),
    (ConnectionError("비공개 공급자 응답"), "POLICY_SOURCE_UNAVAILABLE", "transient", True),
    (OSError(errno.EAGAIN, "비공개 원문"), "POLICY_SOURCE_UNAVAILABLE", "transient", True),
    (OSError(errno.EIO, "비공개 원문"), "POLICY_SOURCE_READ_FAILED", "internal", False),
    (OSError("비공개 원문"), "POLICY_SOURCE_READ_FAILED", "internal", False),
    (RuleEngineError("비공개 원문"), "RULE_ENGINE_ERROR", "internal", False),
    (RuntimeError("비공개 원문"), "RULE_ENGINE_ERROR", "internal", False),
])
def test_exception_classification_and_safe_serialization(error, code, expected_category, expected_retry):
    info = describe_policy_error(error)
    assert (info.code, info.category, info.retryable) == (code, expected_category, expected_retry)
    result = info.to_result()
    assert result["schema_version"] == "rule-error-v1-draft"
    assert result["execution_status"] == "failed"
    assert "비공개" not in json.dumps(result, ensure_ascii=False)
    assert "amount" not in result and "result_code" not in result
    assert to_be_failure(error).queue_kwargs() == {"error": code, "code": code, "retryable": expected_retry}


@pytest.mark.parametrize("code", ERROR_CATALOG)
def test_rule_error_catalog_uses_be_category_names_and_explicit_retry_policy(code):
    info = ERROR_CATALOG[code]
    assert info.category in get_args(be_errors.Category)
    assert category(code) == info.category
    assert retryable(code) == info.retryable
    assert info.retryable == (info.category == "transient")
    # BE가 이미 등록한 코드는 P3 분류와 같아야 한다. 미등록 상태 자체는 요구하지 않는다.
    if code in be_errors.INPUT | be_errors.CONFIG | be_errors.INTERNAL:
        assert be_errors.category(code) == info.category
        assert be_errors.retryable(code) == info.retryable


@pytest.mark.parametrize("code", sorted(
    be_errors.INPUT | be_errors.CONFIG | be_errors.INTERNAL
    | {be_errors.WORKER_ERROR, be_errors.RESULT_SAVE_FAILED, be_errors.LEASE_EXPIRED, "FUTURE_BE_ERROR"}
))
def test_existing_be_error_codes_keep_their_current_behavior(code):
    assert category(code) == be_errors.category(code)
    assert retryable(code) == be_errors.retryable(code)


@pytest.mark.parametrize("registered", [False, True])
@pytest.mark.parametrize("code", ERROR_CATALOG)
def test_policy_conversion_is_safe_before_and_after_be_registration(monkeypatch, registered, code):
    # 양쪽 상태를 독립적으로 구성하여 BE 공통 등록 여부와 관계없이 안전한 변환을 검증한다.
    for name, expected_category in (("INPUT", "input"), ("CONFIG", "config"), ("INTERNAL", "internal")):
        codes = set(getattr(be_errors, name)) - set(ERROR_CATALOG)
        if registered:
            codes.update(c for c, info in ERROR_CATALOG.items() if info.category == expected_category)
        monkeypatch.setattr(be_errors, name, frozenset(codes))
    info = ERROR_CATALOG[code]
    assert category(code) == info.category
    assert retryable(code) == info.retryable
    if registered:
        assert be_errors.category(code) == info.category
        assert be_errors.retryable(code) == info.retryable
    else:
        assert be_errors.category(code) == "transient"
    failure = to_be_failure(PolicyParseError("비공개 원문"))
    assert failure.queue_kwargs() == {
        "error": "POLICY_PARSE_FAILED", "code": "POLICY_PARSE_FAILED", "retryable": False,
    }


def test_api_projection_matches_the_actual_processing_error_model():
    # API를 import해 DB 의존성을 로딩하지 않고 실제 응답 모델 정의만 검증한다.
    tree = ast.parse((ROOT / "app/api/claims.py").read_text())
    model = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "ProcessingError")
    namespace = {"BaseModel": BaseModel, "Literal": Literal}
    exec(compile(ast.Module(body=[model], type_ignores=[]), "claims.py", "exec"), namespace)
    payload = to_be_failure(PolicyParseError()).processing_error()
    assert namespace["ProcessingError"].model_validate(payload).model_dump() == payload
    assert payload == {"code": "POLICY_PARSE_FAILED", "category": "system"}


def test_queue_projection_matches_the_actual_job_queue_failure_keywords():
    tree = ast.parse((ROOT / "app/jobs/base.py").read_text())
    queue = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "JobQueue")
    fail = next(node for node in queue.body if isinstance(node, ast.FunctionDef) and node.name == "fail")
    keywords = {arg.arg for arg in fail.args.kwonlyargs}
    assert set(to_be_failure(PolicyParseError()).queue_kwargs()) == keywords


def test_real_loader_errors_keep_compatibility_and_are_converted_at_the_boundary(tmp_path):
    path = tmp_path / "invalid.yaml"
    path.write_text("key: [")
    with pytest.raises(PolicyParseError) as caught:
        load_policy_file(path)
    assert isinstance(caught.value, ValueError)
    assert to_be_failure(caught.value).info.code == "POLICY_PARSE_FAILED"
    with pytest.raises(FileNotFoundError) as missing:
        load_policy_file(tmp_path / "absent.yaml")
    assert to_be_failure(missing.value).info.code == "POLICY_SOURCE_NOT_FOUND"
    with pytest.raises(PolicyValidationError) as invalid_stage:
        PolicyResolver([]).conditions("TUITION", "TU-REG-v0.2", stage=True)
    assert to_be_failure(invalid_stage.value).info.code == "POLICY_VALIDATION_FAILED"


@pytest.mark.parametrize("scalar", ["!!int bad", "!!float bad", "!!timestamp 2026-99-99"])
def test_invalid_yaml_scalar_keeps_safe_non_retryable_parse_failure(tmp_path, scalar):
    path = tmp_path / "private-policy.yaml"
    path.write_text(f"program_code: {scalar}\n", encoding="utf-8")
    with pytest.raises(PolicyParseError) as caught:
        load_policy_file(path)
    failure = to_be_failure(caught.value)
    assert failure.info.code == "POLICY_PARSE_FAILED"
    assert failure.info.category == "config"
    assert failure.queue_kwargs() == {
        "error": "POLICY_PARSE_FAILED", "code": "POLICY_PARSE_FAILED", "retryable": False,
    }
    assert failure.processing_error() == {"code": "POLICY_PARSE_FAILED", "category": "system"}
    # 원본 YAML·파일 경로·하위 예외 문구는 응답에 포함하지 않는다.
    response = json.dumps(failure.info.to_result(), ensure_ascii=False)
    for private_value in [scalar, str(path), str(caught.value.__cause__)]:
        assert private_value not in response


@pytest.mark.parametrize("value", [None, {"status": "fail"}, {"status": "review", "amount": None}])
def test_business_results_cannot_be_converted_to_execution_errors(value):
    with pytest.raises(TypeError):
        describe_policy_error(value)


def test_core_is_independent_and_adapter_imports_only_the_be_error_module():
    code = '''
import sys
import app.rule_engine.errors
import app.rule_engine.policy_loader
import app.rule_engine.engine
assert "app.error_codes" not in sys.modules
import app.rule_engine.be_adapter
assert "app.error_codes" in sys.modules
for prefix in ("app.db", "app.config", "app.jobs", "app.worker", "app.api", "decision_ai", "document_ai"):
    assert not any(name == prefix or name.startswith(prefix + ".") for name in sys.modules), prefix
'''
    subprocess.run([sys.executable, "-c", code], cwd=ROOT, check=True, capture_output=True, text=True)
