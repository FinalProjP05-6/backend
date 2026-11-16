"""BE가 최신 이력을 확보한 뒤 호출하는 승인 직전 순수 한도 재검증."""

from pydantic import ValidationError

from .errors import PolicyValidationError, RuleEngineError
from .execution_schemas import (
    ApprovalLimitPlan,
    LimitRevalidationRequest,
    LimitRevalidationResult,
)
from .runtime import select_approval_limit
from .schemas import ClauseRef


class LimitInputError(RuleEngineError, ValueError):
    """승인 후보·최신 이력 계약 위반."""


def _resolve(request, resolver):
    if not isinstance(request, LimitRevalidationRequest):
        raise LimitInputError("검증 가능한 한도 재검증 요청이 필요합니다.")
    try:
        request = LimitRevalidationRequest.model_validate(
            request.model_dump(warnings=False)
        )
    except ValidationError:
        raise LimitInputError(
            "한도 요청의 값 상태 또는 이력 참조가 올바르지 않습니다."
        ) from None
    loaded = resolver.resolve(
        request.policy.program_code, request.policy.policy_version, for_execution=True
    )
    if loaded.ref != request.policy:
        raise PolicyValidationError("한도 요청과 선택 정책의 원본 참조가 다릅니다.")
    return request, loaded, select_approval_limit(loaded.definition, request.facts)


def resolve_approval_limit(
    request: LimitRevalidationRequest, *, resolver
) -> ApprovalLimitPlan | None:
    """이력 조회 전 사용할 순수 정책 조회. None은 미확정이며 한도 없음이 아니다."""
    return _resolve(request, resolver)[2]


def revalidate_limit(
    request: LimitRevalidationRequest, *, resolver
) -> LimitRevalidationResult:
    request, loaded, plan = _resolve(request, resolver)

    def result(status, reason, amount=None, remaining=None):
        return LimitRevalidationResult(
            request_id=request.request_id,
            policy=request.policy,
            status=status,
            amount=amount,
            remaining_amount=remaining,
            reasons=[reason],
            clauses=[
                ClauseRef(**c.model_dump(mode="json"))
                for c in loaded.definition.clauses
            ],
        )

    if plan is None:
        return result(
            "undetermined", "승인 한도 설정 또는 적용 대상을 확정할 수 없습니다."
        )
    if plan.kind == "none":
        if request.candidate_amount.state != "available":
            return result(
                "undetermined", "한도는 없지만 승인 후보 금액이 미확정입니다."
            )
        return result(
            "not_applicable",
            "선택한 규정에 승인 한도가 없다고 명시되어 있습니다.",
            request.candidate_amount.value,
        )
    if any(v is None for v in (plan.maximum_krw, plan.scope, plan.period, plan.exceed)):
        return result(
            "undetermined", "승인 한도·집계 범위·기간·초과 처리 기준이 미확정입니다."
        )
    if request.usage is None:
        return result(
            "undetermined", "확정 한도 재검증에 필요한 최신 지급 이력이 없습니다."
        )
    if plan.scope != request.scope_type or plan.period != request.period_type:
        raise LimitInputError("이력의 집계 대상·기간 유형이 정책과 다릅니다.")
    if (
        not request.usage.complete
        or request.usage.used_amount.state != "available"
        or request.candidate_amount.state != "available"
    ):
        return result(
            "undetermined", "후보 금액 또는 최신 지급 이력을 확정할 수 없습니다."
        )
    used, candidate = request.usage.used_amount.value, request.candidate_amount.value
    remaining = max(0, plan.maximum_krw - used)
    if used > plan.maximum_krw or (remaining == 0 and candidate > 0):
        return result(
            "exceeded",
            "기존 지급 이력으로 승인 한도가 소진되었거나 초과했습니다.",
            remaining=remaining,
        )
    if candidate <= remaining:
        return result(
            "within_limit", "최신 이력 기준 남은 한도 이내입니다.", candidate, remaining
        )
    if plan.exceed == "reduce":
        return result(
            "reduced",
            "명시적 감액 기준에 따라 남은 한도로 후보를 조정했습니다.",
            remaining,
            remaining,
        )
    return result(
        "exceeded", "최신 이력을 반영하면 승인 한도를 초과합니다.", remaining=remaining
    )
