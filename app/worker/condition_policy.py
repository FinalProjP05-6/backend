"""BE의 선택 정책을 기존 Decision AI 의미 질문과 연결한다. 별도 사규표는 없다."""

from dataclasses import replace
import hashlib
import json

from app.rule_engine.errors import PolicyValidationError
from app.rule_engine.policy_loader import PolicyResolver
from app.worker.jev_questions import runtime_questions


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
        question = runtime_questions().readability
        criterion = replace(get_criterion(condition_id,policy_version=CURRENT_POLICY_VERSION),
            policy_version=policy_version,grounding='none',clause_ids=(),
            question=question.ask, score_levels=tuple(question.score_levels),
            prompt_version=question.prompt_version,
            criteria_version=f'{self.VERSION}:{condition_id}:{self.policy.ref.policy_sha256[:16]}')
        clause = Clause(chunk_id=f'TECHNICAL-{condition_id}',text='검토된 영역의 기술 관찰. 사규 지급 요건·진위·승인/반려 기준이 아닙니다.',
            source='프로젝트 기술 관찰',sources=['TEAM_ASSUMPTION'],policy_version=policy_version)
        return ConditionPlan(condition_id,policy_version,criterion,(clause,))
