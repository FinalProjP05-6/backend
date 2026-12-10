"""의료비(진료비 계산서·영수증) Decision AI 입력 준비(backend #153).

decision-ai 의료비 경로(docs/medical-scenario.md)는 원문 발췌를 받지 않는다.
- M5 수납 여부(payment_status): 발췌 없이 판독 상태·출처만 넘긴다. decision-ai가 허용 어휘 라벨·금액만 새로 만들어
  보낸다. 출처는 업로드 자동 준비(REVIEW_AUTO_MASKED_TEXT)면 auto_masked이고, 아니면 넘기지 않아 모델 경로는 보류된다
  (명시 수납액이 있는 구조화 판단은 출처와 관계없이 동작).
- M2 환자 동일인(patient_match): 모델을 부르지 않는 구조화 판단. Document AI 의료비 결과에는 생년월일이 없어,
  환자명이 신청 직원의 HR 등록 가구(직원 본인·배우자 직원·등록 가족) 안에서 정확히 한 명과 같을 때만 그 이름을
  표현으로 넘기고 식별 근거 확인으로 표시한다. 둘 이상이거나 없으면 넘기지 않아 HR 확인이 된다.
이름 값은 로그·검수 입력 기록에 남기지 않는다(요청 문맥에만 들어간다. 차량 #127과 같다).
"""
from __future__ import annotations

import re
from typing import Any

SCENARIO_ID = "medical"
TEXT_CONDITIONS = frozenset({"payment_status"})


def is_medical(bundle: dict) -> bool:
    return bundle["extraction"].get("scenario_id") == SCENARIO_ID


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text)


def text_context(condition_id: str, text_origin: str | None) -> dict[str, Any]:
    """M5 문맥. 발췌(evidence_refs)는 비운다(decision-ai가 비어 있지 않으면 보류)."""
    if condition_id not in TEXT_CONDITIONS:
        return {}
    context: dict[str, Any] = {"readability": "readable"}
    if text_origin is not None:
        context.update(text_origin=text_origin, external_text_reviewed=False)
    return context


def patient_name(bundle: dict) -> str | None:
    """검토 단계에서 확정 판독한 환자명. 아니면 None(decision-ai도 같은 조건을 다시 본다)."""
    field = (bundle.get("review") or {}).get("fields", {}).get("patient_name") or {}
    value = field.get("normalized_value")
    if field.get("status") != "extracted" or field.get("value_state") != "present" or not isinstance(value, str):
        return None
    return value if value.strip() else None


def household_match(bundle: dict, household: tuple[str, ...]) -> str | None:
    """환자명과 공백 무시로 정확히 같은 가구원 이름이 하나면 그 이름, 아니면 None."""
    name = patient_name(bundle)
    if name is None:
        return None
    matches = {n for n in household if _compact(n) == _compact(name)}
    return next(iter(matches)) if len(matches) == 1 else None


def enrich(condition_id: str, context: dict, *, bundle: dict, household: tuple[str, ...],
           prior: dict[str, dict]) -> dict:
    """M2에 HR 가구 대조 결과를 더한다. 의료비 문서가 아니면 그대로."""
    if not is_medical(bundle):
        return context
    context = {**context, **prior}
    if condition_id != "patient_match":
        return context
    match = household_match(bundle, household)
    if match is None:
        return context
    return {**context, "patient_reference": match, "reference_verified": True,
            "identity_corroboration_reviewed": True}


def identity_summary(bundle: dict, household: tuple[str, ...]) -> dict[str, Any]:
    """검수 입력 기록용. 이름 없이 대조 결과만 남긴다."""
    name = patient_name(bundle)
    matches = 0 if name is None else sum(1 for n in set(household) if _compact(n) == _compact(name))
    return {"household_size": len(set(household)), "patient_name_read": name is not None,
            "household_matches": matches}
