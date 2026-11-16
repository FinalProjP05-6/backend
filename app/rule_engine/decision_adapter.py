"""기존 Decision AI 공통 JSON을 기대 요청·대상과 대조하는 순수 어댑터."""

from collections.abc import Mapping
from pydantic import ValidationError

from .errors import RuleEngineError
from .execution_schemas import ConditionDecision, ItemClassificationV2
from .schemas import PolicyRef


class DecisionInputError(RuleEngineError, ValueError):
    """판단 결과 계약·대상 불일치. 공급자 원문을 오류에 넣지 않는다."""


def _verify(result, *, request_id, condition_id, policy, target, rule_results):
    if not isinstance(result, Mapping):
        raise DecisionInputError("공통 판단 결과 객체가 필요합니다.")
    if (
        result.get("schema_version") != "decision-common-result-v1-draft"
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
        )
    except ValidationError:
        raise DecisionInputError(
            "판단의 상태·대상·증빙 참조가 올바르지 않습니다."
        ) from None
