"""지급 구분과 승인 한도를 고정 식별자로 선택한다. 표시명·지원 종류로 분기하지 않는다."""

from .errors import PolicyValidationError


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


def select_plan(policy, facts):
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
