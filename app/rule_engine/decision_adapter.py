"""기존 Decision AI 공통 JSON을 기대 요청·대상과 대조하는 순수 어댑터."""

from collections.abc import Mapping
import math
import re

from pydantic import ValidationError

from .errors import RuleEngineError
from .execution_schemas import ConditionDecision, ItemClassificationV2
from .schemas import PolicyRef
from .score_validation import rounded_score_consistent


class DecisionInputError(RuleEngineError, ValueError):
    """판단 결과 계약·대상 불일치. 공급자 원문을 오류에 넣지 않는다."""


# 모델 없이 구조화 필드로 확정할 수 있는 조건과 값(decision-common-result-v2-draft).
# 장학금(J6)과 자동차등록증(#127, decision-ai #90·#91·#98): C3 단독·공동명의, C2·C4 정확 일치.
# 리스·렌트·법인(C3)과 불일치(C2·C4 false)는 모델 경로나 보류로만 나온다.
STRUCTURED_VALUES = {
    "scholarship_class": {"tuition_discount", "direct_scholarship", "no_scholarship",
                          "scholarship_row_absent", "scholarship_amount_reconciled", "scholarship_field_missing"},
    "ownership_type": {"sole_individual", "joint"},
    "owner_match": {True},
    "co_owner_match": {True},
    # 의료비(#153, decision-ai #107·#106): M2 환자 동일인 정확 일치, M5 명시 수납액.
    "patient_match": {True},
    "payment_status": {"paid"},
}
# 사유 문장 앞의 고정 코드(예: "C3_COMMERCIAL_ANNOTATION: …"). 문장 내용은 정책에 쓰지 않는다.
_REASON_CODE = re.compile(r"^([A-Z][A-Z0-9_]{2,63}):")


def _reason_codes(result) -> list[str]:
    reasons = result.get("reasons")
    if not isinstance(reasons, list):
        return []
    codes = (_REASON_CODE.match(r) for r in reasons if isinstance(r, str))
    return list(dict.fromkeys(m.group(1) for m in codes if m))


def _verify(result, *, request_id, condition_id, policy, target, rule_results):
    if not isinstance(result, Mapping):
        raise DecisionInputError("공통 판단 결과 객체가 필요합니다.")
    if (
        result.get("schema_version") not in {"decision-common-result-v1-draft", "decision-common-result-v2-draft"}
        or result.get("request_id") != request_id
        or result.get("condition_id") != condition_id
        or result.get("policy_version") != policy.policy_version
        or result.get("target") != target
        or result.get("rule_results") != rule_results
    ):
        raise DecisionInputError(
            "판단 응답이 기대 요청·조건·정책·대상·규칙 결과와 다릅니다."
        )
    if not isinstance(result.get("judgment"), Mapping):
        raise DecisionInputError("구조화된 판단값이 필요합니다.")
    if result["judgment"].get("value") in (
        "scholarship_row_absent", "scholarship_amount_reconciled", "scholarship_field_missing"
    ) and (
        result.get("schema_version") != "decision-common-result-v2-draft"
        or result.get("decision_method") != "structured_fields"
    ):
        raise DecisionInputError("장학금 항목 부재와 금액 검산에는 구조화 원문 근거가 필요합니다.")
    if result.get("schema_version") == "decision-common-result-v2-draft":
        _verify_v2(result, condition_id)
    elif result.get("decision_method", "model") != "model" or (
        isinstance(result.get("model_result"), Mapping)
        and result["model_result"].get("kind") == "score"
    ):
        raise DecisionInputError("v1 결과에는 구조화 필드 판단이나 Score를 쓸 수 없습니다.")


def _verify_v2(result, condition_id):
    """v2의 모델 미호출·Score를 다른 업무 판단으로 오인하지 않는다."""
    method = result.get("decision_method", "model")
    model = result.get("model_result")
    if method not in {"model", "structured_fields"}:
        raise DecisionInputError("알 수 없는 판단 방법입니다.")
    if result.get("execution_status") == "skipped" and model is not None:
        raise DecisionInputError("미실행 판단에는 모델 결과를 쓸 수 없습니다.")
    if method == "structured_fields":
        value = result["judgment"].get("value")
        allowed = STRUCTURED_VALUES.get(condition_id, set())
        if (model is not None
                or result.get("execution_status") != "completed"
                or result.get("condition_status") != "classified"
                or (not result.get("document_evidence_refs")
                    and not (condition_id == "scholarship_class" and value == "scholarship_field_missing"))
                # True와 1, False와 0을 같은 값으로 보지 않는다.
                or not any(type(value) is type(v) and value == v for v in allowed)):
            raise DecisionInputError("구조화 필드 판단 계약이 맞지 않습니다.")
    elif result.get("execution_status") == "completed":
        if not isinstance(model, Mapping):
            raise DecisionInputError("모델 실행 결과가 필요합니다.")
        if model.get("kind") == "score":
            probabilities = model.get("probabilities")
            if not isinstance(probabilities, Mapping):
                raise DecisionInputError("Score 확률이 필요합니다.")
            try:
                keys = {str(k) for k in probabilities}
                ps = list(probabilities.values())
                valid = (condition_id == "readability" and keys == {"1", "2", "3", "4", "5"}
                    and len(probabilities) == 5 and all(type(p) in (float, int) and math.isfinite(p) and 0 <= p <= 1 for p in ps)
                    and type(model.get("score")) in (float, int)
                    and math.isfinite(model["score"]) and 1<=model["score"]<=5
                    and rounded_score_consistent(model["score"],{int(k):v for k,v in probabilities.items()}))
            except (ValueError, TypeError, OverflowError):
                valid = False
            if not valid:
                raise DecisionInputError("Score 조건·확률·점수가 맞지 않습니다.")
        elif model.get("kind") not in {"choice", "noul"}:
            raise DecisionInputError("알 수 없는 모델 결과입니다.")



def adapt_item_classification(
    result,
    *,
    request_id: str,
    condition_id: str,
    policy: PolicyRef,
    target: dict,
    rule_results: list,
) -> ItemClassificationV2:
    _verify(
        result,
        request_id=request_id,
        condition_id=condition_id,
        policy=policy,
        target=target,
        rule_results=rule_results,
    )
    if target.get("kind") != "row":
        raise DecisionInputError("항목 분류에는 단일 행 대상이 필요합니다.")
    try:
        return ItemClassificationV2(
            request_id=request_id,
            policy_version=policy.policy_version,
            execution_status=result.get("execution_status"),
            condition_status=result.get("condition_status"),
            treatment=result["judgment"].get("treatment"),
            label=result["judgment"].get("value"),
            evidence_refs=result.get("document_evidence_refs", []),
        )
    except ValidationError:
        raise DecisionInputError(
            "항목 분류의 상태와 인정·제외 결과가 일치하지 않습니다."
        ) from None


def adapt_condition_decision(
    result,
    *,
    request_id: str,
    condition_id: str,
    submission_id: str,
    policy: PolicyRef,
    target: dict,
    rule_results: list,
) -> ConditionDecision:
    _verify(
        result,
        request_id=request_id,
        condition_id=condition_id,
        policy=policy,
        target=target,
        rule_results=rule_results,
    )
    if condition_id == "item_class":
        raise DecisionInputError("항목 분류에는 전용 분류 어댑터를 사용하세요.")
    try:
        return ConditionDecision(
            request_id=request_id,
            submission_id=submission_id,
            policy=policy,
            condition_id=condition_id,
            target_kind=target.get("kind"),
            document_id=target.get("document_id"),
            extraction_run_id=target.get("extraction_run_id"),
            item_id=target.get("item_id"),
            execution_status=result.get("execution_status"),
            condition_status=result.get("condition_status"),
            value=result["judgment"].get("value"),
            evidence_refs=result.get("document_evidence_refs", []),
            reason_codes=_reason_codes(result),
        )
    except ValidationError:
        raise DecisionInputError(
            "판단의 상태·대상·증빙 참조가 올바르지 않습니다."
        ) from None
