"""DB 없이 실행하는 선택 정책 → Decision AI 연결 검증."""

from pathlib import Path

import pytest

from app.rule_engine.policy_compiler import compile_authoring_bytes
from app.rule_engine.policy_loader import parse_policy_yaml


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def loaded():
    return compile_authoring_bytes(
        (ROOT / "policies/examples/tuition_integration_authoring.yaml").read_bytes(),
        parse_policy_yaml((ROOT / "policies/examples/tuition_integration_bindings.yaml").read_bytes()),
    )


@pytest.fixture
def plan(loaded):
    return loaded.definition.calculation_cases[0].plan
