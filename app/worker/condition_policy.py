"""BE의 선택 정책을 기존 Decision AI 의미 질문과 연결한다. 별도 사규표는 없다."""

from dataclasses import replace
import hashlib
import json

from app.rule_engine.errors import PolicyValidationError
from app.rule_engine.policy_loader import PolicyResolver


VERSION = "be-condition-dispatch-v1"


class RuntimeConditionProvider:
    def __init__(self, policy):
        self.policy = PolicyResolver([policy]).resolve(policy.ref.program_code, policy.ref.policy_version, for_execution=True)

    def build_condition(self, condition_id, policy_version):
        from decision_ai import ConditionPlan
        from decision_ai.criteria import get_criterion, CURRENT_POLICY_VERSION
        from decision_ai.models import Clause

        if policy_version != self.policy.ref.policy_version:
            raise PolicyValidationError("의미 판단과 선택 정책의 버전이 다릅니다.")
        condition = next((c for c in self.policy.definition.conditions if c.id == condition_id), None)
        if condition is None or condition.method == "code" or condition.decision is None:
            raise PolicyValidationError("선택 정책에 AI 판단 해석이 없습니다.")
        template = get_criterion(condition_id, policy_version=CURRENT_POLICY_VERSION)
        domain = ({(str, key) for key in template.options} if template.kind == "choice"
                  else {(bool, True), (bool, False)})
        if condition_id == "scholarship_class":
            # 장학금 0원과 항목 부재는 별도의 구조화 결과다.
            domain.update({(str, "no_scholarship"), (str, "scholarship_row_absent"),
                           (str, "scholarship_amount_reconciled"), (str, "scholarship_field_missing")})
        if any((type(v), v) not in domain for v in (*condition.decision.pass_values, *condition.decision.fail_values)):
            raise PolicyValidationError("정책의 해석값과 의미 판단의 출력 종류가 다릅니다.")
        refs = {c.chunk_id: c for c in self.policy.definition.clauses}
        basis = {"basis": "compiled_condition_not_source_quotation", "policy": self.policy.ref.model_dump(mode="json"),
                 "condition": condition.model_dump(mode="json"),
                 "question_template": {"criteria_version": template.criteria_version, "prompt_version": template.prompt_version},
                 "source_clause_refs": [refs[key].model_dump(mode="json") for key in condition.clauses]}
        text = json.dumps(basis, ensure_ascii=False, sort_keys=True)
        digest = hashlib.sha256(text.encode()).hexdigest()[:16]
        # 질문은 Decision AI의 의미 분류 정의, 정책의 pass/fail 해석은 calculate()의 책임이다.
        criterion = replace(template, policy_version=policy_version,
                            criteria_version=f"{VERSION}:{condition_id}:{digest}",
                            clause="BE 실행 정책의 구조화된 조건 기준 — 사규 원문 인용 아님",
                            grounding="none", clause_ids=(), support_options=())
        clause = Clause(chunk_id=f"BE-CONDITION-{digest}", text=text,
                        source="BE 실행 정책의 구조화된 조건 기준 — 사규 원문 인용 아님",
                        sources=list(condition.sources), policy_version=policy_version)
        return ConditionPlan(condition_id, policy_version, criterion, (clause,))


class RuntimeObservationProvider:
    """Version-bound technical observations, deliberately outside payment conditions."""
    VERSION = 'be-observations-v3-numeric-readability'

    def __init__(self, policy):
        self.policy = PolicyResolver([policy]).resolve(policy.ref.program_code, policy.ref.policy_version, for_execution=True)

    def build_condition(self, condition_id, policy_version):
        from decision_ai import ConditionPlan
        from decision_ai.criteria import get_criterion, CURRENT_POLICY_VERSION
        from decision_ai.models import Clause
        if condition_id not in {'readability'} or policy_version != self.policy.ref.policy_version:
            raise PolicyValidationError('기술 관찰 대상·정책 버전이 다릅니다.')
        criterion = replace(get_criterion(condition_id,policy_version=CURRENT_POLICY_VERSION),
            policy_version=policy_version,grounding='none',clause_ids=(),
            question=(
                "제공된 이미지 영역에 실제로 보이는 금액 또는 날짜의 숫자와 구분 기호를 얼마나 읽을 수 있는가? "
                "이미지에 없는 항목, 주변 표 제목, 여백은 점수에 반영하지 않는다. "
                "주요 숫자가 흐리거나 잘려 여러 값으로 읽히면 재확인이 필요한 단계로 평가한다."
            ),
            score_levels=(
                "1: 대상 숫자를 읽을 수 없음",
                "2: 일부 숫자만 보이고 대부분 구분하기 어려움",
                "3: 대부분 보이지만 하나 이상의 주요 숫자가 모호하여 값이 달라질 수 있음",
                "4: 선명도가 다소 낮거나 배경 표시가 있어도 주요 숫자와 구분 기호를 구분할 수 있음",
                "5: 주요 숫자와 구분 기호가 모두 선명하고 즉시 읽힘",
            ),
            prompt_version='be-readability-prompt-v2',
            criteria_version=f'{self.VERSION}:{condition_id}:{self.policy.ref.policy_sha256[:16]}')
        clause = Clause(chunk_id=f'TECHNICAL-{condition_id}',text='검토된 영역의 기술 관찰. 사규 지급 요건·진위·승인/반려 기준이 아닙니다.',
            source='프로젝트 기술 관찰',sources=['TEAM_ASSUMPTION'],policy_version=policy_version)
        return ConditionPlan(condition_id,policy_version,criterion,(clause,))
