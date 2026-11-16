"""공통 실행 시 지급 구분과 적용 조건을 선택한다. 표시명·지원 종류로 분기하지 않는다."""

from .errors import PolicyValidationError


def select_plan(policy, facts):
    if not policy.calculation_cases:
        return policy.calculation, policy.conditions
    matches = []
    uncertain = False
    for case in policy.calculation_cases:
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
        raise PolicyValidationError("지급 구분이 복수의 계산 계획에 해당합니다.")
    if not matches or uncertain:
        return None, policy.conditions
    selected = matches[0]
    conditions = tuple(
        c
        for c in policy.conditions
        if not c.benefit_ids or selected.id in c.benefit_ids
    )
    return selected.plan, conditions
