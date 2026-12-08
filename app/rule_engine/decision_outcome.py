"""AI 판단 하나의 정책 해석과 선행 조건 충족 여부(#127). 계산기와 워커가 같은 규칙을 쓴다.

순수 함수다. 판단값·사유 코드·정책 해석만 읽고 금액·DB·AI 호출과 무관하다.
"""

from dataclasses import dataclass
from typing import Literal

from .execution_schemas import ConditionDecision, DecisionRule, Requirement

Status = Literal["pass", "fail", "review"]


def decision_status(rule: DecisionRule, decision: ConditionDecision) -> tuple[Status | None, str | None]:
    """(상태, 후속 조치). 완료되지 않은 판단(미실행·실패)은 (None, None)으로 결과를 만들지 않는다.

    - 확정값의 사유 코드가 재제출 코드이면 판단값과 관계없이 재제출 요청 위반
    - 통과값은 통과, 위반값은 위반, 그 밖의 확정값은 확인 필요
    - 모델이 실행됐지만 확정하지 못한 보류는 정책의 hold(기본 확인 필요, 또는 재제출 요청)
    """
    if decision.execution_status != "completed":
        return None, None
    value = decision.value
    if decision.condition_status != "classified" or value is None:
        return ("fail", "resubmit") if rule.hold == "resubmit" else ("review", None)
    if set(decision.reason_codes) & set(rule.resubmit_reason_codes):
        return "fail", "resubmit"
    if any(type(value) is type(v) and value == v for v in rule.pass_values):
        return "pass", None
    if any(type(value) is type(v) and value == v for v in rule.fail_values):
        return "fail", None
    return "review", None


@dataclass(frozen=True)
class Outcome:
    """한 조건의 현재 결과. status None은 아직 결과가 없음(미실행·보류 전 단계)."""

    status: Status | None
    # 같은 조건의 확정 AI 판단값. 코드로만 결정됐으면 비어 있다.
    values: tuple = ()
    pass_values: tuple = ()
    # 앞선 조건 결과로 적용 대상이 아니게 된 조건. 이 조건을 전제로 하는 조건도 적용 대상이 아니다(#135).
    not_applicable: bool = False


def requirement_state(row: Requirement, outcome: Outcome | None) -> Literal["met", "unmet", "unresolved"]:
    if outcome is not None and outcome.not_applicable:
        return "unmet"
    if outcome is None or outcome.status is None:
        return "unresolved"
    if not row.values:
        return {"pass": "met", "fail": "unmet"}.get(outcome.status, "unresolved")

    def contains(values, wanted):
        return all(any(type(v) is type(w) and v == w for w in wanted) for v in values)

    if outcome.values:
        return "met" if contains(outcome.values, row.values) else "unmet"
    if outcome.status == "fail":
        return "unmet"
    if outcome.status == "pass" and outcome.pass_values:
        # 코드로 통과했다면 값은 통과값 중 하나다. 모두 전제 값이면 충족, 하나도 아니면 미충족.
        if contains(outcome.pass_values, row.values):
            return "met"
        if not any(contains((v,), row.values) for v in outcome.pass_values):
            return "unmet"
    return "unresolved"


def applicability(rule: DecisionRule | None, outcomes: dict[str, Outcome]
                  ) -> Literal["applicable", "not_applicable", "unresolved"]:
    """선행 조건 하나라도 확정적으로 미충족이면 적용 대상이 아니다. 확인 전이면 보류."""
    if rule is None or not rule.requires:
        return "applicable"
    states = [requirement_state(row, outcomes.get(row.condition_id)) for row in rule.requires]
    if "unmet" in states:
        return "not_applicable"
    if "unresolved" in states:
        return "unresolved"
    return "applicable"
