"""자동차등록증 검수(#127) 테스트 공용 도구. 가상 자료만 쓴다(실제 이름·문서·이미지 없음).

- compiled_policy / write_policy: policies/examples/vehicle_registration_v1_* 컴파일 결과
- synthetic(name): decision-ai 가상 차량 추출(tests/fixtures/vehicle/decision_ai/synthetic_cases.json)
- FixedJev: decision-ai가 부르는 JevClient 자리의 고정 응답(classify·assess·score). 네트워크 없음
- review(...): DB 없이 워커의 _review(check → Decision → calculate)를 한 번 실행
"""

from __future__ import annotations

import copy
import json
import uuid
from dataclasses import replace
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from app.rule_engine.policy_compiler import compile_authoring_bytes, compiled_policy_bytes
from app.rule_engine.policy_loader import parse_policy_yaml
from app.worker.hr_profiles import FixtureHrProfiles

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "policies" / "examples"
SYNTHETIC = ROOT / "tests" / "fixtures" / "vehicle" / "decision_ai" / "synthetic_cases.json"
SERVICE_EVAL = ROOT / "tests" / "fixtures" / "vehicle" / "decision_ai" / "service_eval_cases.json"
POLICY_VERSION = "VH-DESIGN-20261207-v1-draft"
SUBMITTED_ON = date(2026, 12, 8)  # synthetic 발급일 2026-11-20 -> 18일


def compiled_policy():
    authoring = (EXAMPLES / "vehicle_registration_v1_authoring.yaml").read_bytes()
    bindings = parse_policy_yaml((EXAMPLES / "vehicle_registration_v1_bindings.yaml").read_bytes())
    return compile_authoring_bytes(authoring, bindings)


def write_policy(tmp_path: Path) -> Path:
    path = tmp_path / "vehicle_registration_v1.json"
    path.write_bytes(compiled_policy_bytes(compiled_policy()))
    return path


def synthetic(name: str) -> dict:
    """{extraction, review, timing}. 증거 줄에 문서 ID를 붙인다(실제 Document AI 출력과 같은 모양)."""
    case = copy.deepcopy(json.loads(SYNTHETIC.read_text())["cases"][name])
    extraction = case["extraction"]
    for entry in extraction["evidence"]:
        entry.setdefault("document_id", extraction["document_id"])
    return {"extraction": extraction, "review": case["review"], "timing": {}}


def set_field(bundle: dict, name: str, **values) -> None:
    """원본·검토 두 계층에 같은 필드 값을 넣는다(가상 값)."""
    for layer in ("extraction", "review"):
        field = bundle[layer]["fields"].setdefault(name, {
            "raw_value": None, "normalized_value": None, "status": "not_found", "reason": "",
            "method": "test", "evidence_refs": [], "reason_codes": [], "value_type": "text", "unit": None})
        field.update(values)


def hr_file(tmp_path: Path, profiles: dict) -> FixtureHrProfiles:
    path = tmp_path / "hr_profiles.json"
    path.write_text(json.dumps({"schema_version": "review-hr-profiles-v1-draft", "profiles": profiles},
                               ensure_ascii=False))
    return FixtureHrProfiles(path)


class FixedJev:
    """decision-ai JevClient 자리. question_id별 고정 응답과 호출 기록(전송 state 포함)."""

    def __init__(self, answers: dict):
        self.answers, self.calls = answers, []

    def _answer(self, kwargs):
        self.calls.append({"question_id": kwargs.get("question_id"), "state": kwargs.get("state")})
        return self.answers[kwargs.get("question_id")]

    def classify(self, *, options, **kwargs):
        from decision_ai.models import ChoiceResult
        label = self._answer(kwargs)
        return ChoiceResult(choice=label, confidence=.99, probabilities={o: float(o == label) for o in options},
                            model="offline-fixed", elapsed_seconds=0.)

    def assess(self, **kwargs):
        from decision_ai.common_models import NoulModelResult
        return NoulModelResult(probability=self._answer(kwargs), model="offline-fixed", elapsed_seconds=0.)

    def score(self, **kwargs):
        from decision_ai.common_models import ScoreModelResult
        probabilities = self._answer(kwargs)
        return ScoreModelResult(score=sum(k * v for k, v in probabilities.items()), confidence=.99,
                                probabilities=probabilities, model="offline-fixed", elapsed_seconds=0.)

    def close(self):
        pass


def jev_client(monkeypatch, answers: dict):
    """실제 DecisionAiClient + decision_ai.decide, 모델 호출만 FixedJev."""
    import decision_ai
    from app.worker.decision import DecisionAiClient
    jev = FixedJev(answers)
    monkeypatch.setattr(decision_ai.JevClient, "from_env", lambda: jev)
    monkeypatch.setattr("app.worker.decision._installed_version", lambda: "offline-source")
    return DecisionAiClient(), jev


def setup(tmp_path: Path, *, hr=None, contexts_path: Path | None = None):
    from app.worker.review import load_setup
    return replace(load_setup(write_policy(tmp_path), None, contexts_path), hr_profiles=hr)


def review(bundle: dict, review_setup, client, *, applicant_id="T-1", submitted_on=SUBMITTED_ON,
           storage_key=None):
    """DB 없이 한 문서를 검수한다. 반환: 워커 _Outcome."""
    from app.worker.review import _Loaded, _review
    job = SimpleNamespace(run_id=uuid.UUID(int=1), document_id=1, attempt_count=1, max_attempts=3)
    data = _Loaded(1, bundle["extraction"]["extraction_run_id"], bundle["extraction"], bundle["review"],
                   bundle["timing"], None, "reuse", None, storage_key, None, applicant_id, submitted_on)
    return _review(job, data, review_setup, client)


def results(outcome) -> dict:
    return {row["condition_id"]: row for row in outcome.calculation_result["condition_results"]}
