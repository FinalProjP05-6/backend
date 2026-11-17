"""지급 구분과 승인 한도를 고정 식별자로 선택한다. 표시명·지원 종류로 분기하지 않는다."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from .errors import PolicyValidationError

if TYPE_CHECKING:
    from .execution_schemas import CalculationPlan
    from .policy_schemas import PolicyCondition, PolicyDefinition
    from .schemas import Scalar, Value


def _select(cases, facts):
    matches = []
    uncertain = False
    for case in cases:
        value = facts.get(case.selector_field)
        if value is None or value.state != "available":
            uncertain = True
            continue
        if (
            type(value.value) is type(case.selector_value)
            and value.value == case.selector_value
        ):
            matches.append(case)
    if len(matches) > 1:
        raise PolicyValidationError("입력이 복수의 정책 구분에 해당합니다.")
    return matches[0] if len(matches) == 1 and not uncertain else None


def select_plan(
    policy: PolicyDefinition, facts: Mapping[str, Value[Scalar]]
) -> tuple[CalculationPlan | None, tuple[PolicyCondition, ...]]:
    """검증된 정책·상태 있는 facts로 계산 계획과 적용 조건을 선택한다.

    미확보·미지원 선택값은 (None, 전체 조건), 복수 일치는 PolicyValidationError다.
    단일 계획은 선택 키 없이 반환하며 정액의 classification_condition_id는 None이다.
    이 조회는 정책 실행 허가·요청 PolicyRef 대조나 조건 검사를 대신하지 않는다.
    """
    if not policy.calculation_cases:
        return policy.calculation, policy.conditions
    selected = _select(policy.calculation_cases, facts)
    if selected is None:
        return None, policy.conditions
    conditions = tuple(
        c
        for c in policy.conditions
        if not c.benefit_ids or selected.id in c.benefit_ids
    )
    return selected.plan, conditions


def select_approval_limit(policy, facts):
    """미선택·미설정은 None, 한도 없음은 명시적인 kind=none 계획으로 구분한다."""
    if not policy.calculation_cases:
        return policy.approval_limit
    selected = _select(policy.calculation_cases, facts)
    if selected is None:
        return None
    if selected.approval_limit_cases:
        limit_case = _select(selected.approval_limit_cases, facts)
        return limit_case.plan if limit_case is not None else None
    return selected.approval_limit or policy.approval_limit
