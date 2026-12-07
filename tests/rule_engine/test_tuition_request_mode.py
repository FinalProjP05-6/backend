"""학자금 정책의 신청 금액 비교 방식(#118, 사규 제14조): v3는 within_eligible, 배포된 v2는 exact 그대로."""
import json
from pathlib import Path

import pytest

from app.rule_engine.policy_compiler import compile_authoring_bytes, parse_policy_yaml

POLICIES = Path(__file__).resolve().parents[2] / "policies/examples"


def _modes(version):
    loaded = compile_authoring_bytes((POLICIES / f"tuition_automatic_{version}_authoring.yaml").read_bytes(),
                                     parse_policy_yaml((POLICIES / f"tuition_automatic_{version}_bindings.yaml").read_bytes()))
    raw = json.dumps(loaded.definition.model_dump(mode="json"), ensure_ascii=False)
    return loaded.definition.policy_version, {m for m in ("exact", "cap_to_eligible", "within_eligible")
                                              if f'"requested_mode": "{m}"' in raw}


@pytest.mark.parametrize(("version", "policy_version", "mode"), [
    ("v3", "TUITION-AUTOMATIC-v3-draft", "within_eligible"),
    ("v2", "TUITION-AUTOMATIC-v2-draft", "exact"),
])
def test_request_mode_per_policy_version(version, policy_version, mode):
    assert _modes(version) == (policy_version, {mode})
