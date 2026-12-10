"""Jev 판단별 확신 값과 기준선 (#195).

HR 검수 이력 · 상세 화면은 Jev가 판단한 조건마다 확신 % 막대와 기준선을 보여 준다.
판정(통과 · 확인 · 실패)은 지금처럼 decision-ai · 정책이 정하고, 여기서는 그때 쓴 값만 실행 기록
(`inputs.decision_execution[]`)에 덧붙인다. 판정을 바꾸지 않는다.

- 값은 Jev를 실제로 호출해 응답이 온 판단(`execution_status == "completed"`)에만 남긴다.
  호출 안 함 · 실패 · 규칙 판단 · 구조화 필드 판단(`model_result` 없음)은 아무것도 넣지 않는다.
- `model`: Jev 원응답의 확신 관련 값만 (확률 분포 · 모델명 · 시간은 넣지 않음)
  - choice: `{kind, choice, confidence}` (SDK confidence)
  - noul:   `{kind, probability}` (예일 확률)
  - score:  `{kind, score, confidence}`
- `threshold`: 그 판단에 쓴 확신 기준선. noul 은 `negative_threshold`(아니오 기준)도 같이.
  학자금은 BE 질문 설정(`jev_questions.yaml`), 그 밖은 decision-ai 판단 기준(패키지 시나리오는 그 정책 버전).
  찾지 못하면 `null` — 기준선을 지어내지 않는다.
"""
from collections.abc import Mapping
import math

from app.worker.jev_questions import runtime_questions


def _num(v):
    return float(v) if type(v) in (int, float) and math.isfinite(v) and 0 <= v <= 1 else None


def _model(model_result) -> dict | None:
    if not isinstance(model_result, Mapping):
        return None
    kind = model_result.get("kind")
    if kind == "choice" and _num(model_result.get("confidence")) is not None:
        return {"kind": kind, "choice": model_result.get("choice"), "confidence": _num(model_result["confidence"])}
    if kind == "noul" and _num(model_result.get("probability")) is not None:
        return {"kind": kind, "probability": _num(model_result["probability"])}
    if kind == "score" and _num(model_result.get("confidence")) is not None:
        return {"kind": kind, "score": model_result.get("score"), "confidence": _num(model_result["confidence"])}
    return None


def _criterion(condition_id: str, policy_version: str):
    from decision_ai.criteria import CURRENT_POLICY_VERSION, get_criterion

    from app.worker.decision import packaged_scenario_profile

    if packaged_scenario_profile(policy_version):
        return get_criterion(condition_id, policy_version=policy_version)
    return get_criterion(condition_id, policy_version=CURRENT_POLICY_VERSION)


def thresholds(condition_id: str, policy_version: str, kind: str) -> dict:
    """그 판단에 쓴 기준선. 모르면 threshold: None."""
    from app.worker.decision import packaged_scenario_profile

    if not packaged_scenario_profile(policy_version):
        question = getattr(runtime_questions(), condition_id, None)
        own = _num(getattr(question, "confidence_threshold", None))
        if own is not None and kind != "noul":
            return {"threshold": own}
    try:
        criterion = _criterion(condition_id, policy_version)
    except Exception:  # 설정되지 않은 조건 · 시나리오: 기준선을 모른다
        return {"threshold": None}
    out = {"threshold": _num(criterion.confidence_threshold)}
    if kind == "noul":
        out["negative_threshold"] = _num(criterion.negative_threshold)
    return out


def confidence_record(response, *, condition_id: str, policy_version: str, execution_status: str) -> dict:
    """실행 기록에 덧붙일 값. 남길 것이 없으면 빈 dict."""
    if execution_status != "completed" or not isinstance(response, Mapping):
        return {}
    model = _model(response.get("model_result"))
    if model is None:
        return {}
    return {"model": model, **thresholds(condition_id, policy_version, model["kind"])}
