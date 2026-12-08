"""선택한 BE 실행 정책을 Decision AI의 기존 QuestionProvider 계약으로 연결한다.

업무 기준을 별도 복제하지 않는다. 조항 원문이 없는 실행 정책에서 원문을 만들지
않고, 구조화된 지원·제외 기준과 원래 조항 참조를 명시적인 실행 근거로 전달한다.
"""

import hashlib
import json

from app.rule_engine.errors import PolicyValidationError
from app.rule_engine.execution_schemas import CalculationPlan
from app.rule_engine.policy_loader import LoadedPolicy, PolicyResolver
from app.worker.jev_questions import runtime_questions


ADAPTER_VERSION = "be-runtime-item-class-v1"
REVIEW_LABEL = "판단 불가"


class RuntimePolicyProvider:
    """워커가 선택한 단일 지급 계획에만 적용되는 J5 질문 제공자."""

    @property
    def allowed_fee_names(self):
        from decision_ai.outbound import ALLOWED_FEE_NAMES, PROVIDED_POLICY_FEE_NAMES
        return ALLOWED_FEE_NAMES | PROVIDED_POLICY_FEE_NAMES

    def __init__(self, policy: LoadedPolicy, plan: CalculationPlan):
        PolicyResolver([policy]).resolve(
            policy.ref.program_code, policy.ref.policy_version, for_execution=True,
        )
        definition = policy.definition
        plans = [case.plan for case in definition.calculation_cases]
        if definition.calculation is not None:
            plans.append(definition.calculation)
        if plan not in plans or plan.kind != "reimbursement" or plan.classification_condition_id != "item_class":
            raise PolicyValidationError("선택 정책의 항목 분류 계산 계획이 필요합니다.")
        labels = (*plan.support_labels, *plan.exclude_labels)
        if REVIEW_LABEL in labels:
            raise PolicyValidationError("정책 분류명과 판단 보류 선택지가 겹칩니다.")
        condition = next(c for c in definition.conditions if c.id == plan.classification_condition_id)
        clauses = {c.chunk_id: c for c in definition.clauses}
        self.policy_ref = policy.ref.model_copy(deep=True)
        self.support_labels = tuple(plan.support_labels)
        self.exclude_labels = tuple(plan.exclude_labels)
        # JSON으로 직렬화한 실행 기준이다. 사규 조항의 원문이라고 표시하지 않는다.
        self.basis = {
            "basis": "compiled_policy_classification_not_source_quotation",
            "policy": self.policy_ref.model_dump(mode="json"),
            "support_labels": list(self.support_labels),
            "exclude_labels": list(self.exclude_labels),
            "source_clause_refs": [clauses[key].model_dump(mode="json") for key in condition.clauses],
        }
        self.basis_text = json.dumps(self.basis, ensure_ascii=False, sort_keys=True)
        digest = hashlib.sha256(self.basis_text.encode()).hexdigest()
        self.criteria_version = f"{ADAPTER_VERSION}:{digest[:16]}"

    def build(self, item: dict, policy_version: str):
        # Decision AI는 optional dependency다. mock 경로의 import·시작에는 필요 없다.
        from decision_ai.models import Clause, QuestionPlan
        from decision_ai.outbound import build_outbound_item, LABEL_PATTERN

        if policy_version != self.policy_ref.policy_version:
            raise PolicyValidationError("판단 요청과 BE 실행 정책의 버전이 다릅니다.")
        outbound = build_outbound_item(item, allowed_fee_names=self.allowed_fee_names)
        fee = LABEL_PATTERN.fullmatch(outbound["raw_name"])["fee"]
        labels = (*self.support_labels, *self.exclude_labels)
        # 기존 제공 사규 공급자와 동일하게 명시 비용만 확정 후보로 인정한다.
        allowed = ([fee] if fee in labels else []) + [REVIEW_LABEL]
        question = runtime_questions().item_class
        descriptions = {
            **{label: question.support_option_description.format(label=label) for label in self.support_labels},
            **{label: question.exclude_option_description.format(label=label) for label in self.exclude_labels},
            REVIEW_LABEL: question.review_option_description,
        }
        sources = list(dict.fromkeys(
            source for clause in self.basis["source_clause_refs"] for source in clause["sources"]
        ))
        return QuestionPlan(
            policy_version=self.policy_ref.policy_version,
            criteria_version=self.criteria_version,
            prompt_version=question.prompt_version,
            instructions=question.ask,
            options=[*labels, REVIEW_LABEL],
            option_descriptions=descriptions,
            support_options=list(self.support_labels),
            review_options=[REVIEW_LABEL],
            allowed_choices=allowed,
            # 기존 J5의 초안 확신도 기준을 유지한다. 업무 정책 수치가 아니다.
            confidence_threshold=question.confidence_threshold,
            clauses=[Clause(
                chunk_id=f"BE-RUNTIME-CLASSIFICATION-{self.criteria_version.rsplit(':', 1)[1]}",
                text=self.basis_text,
                source="BE 실행 정책의 구조화된 분류 기준 — 사규 원문 인용 아님",
                sources=sources,
                policy_version=self.policy_ref.policy_version,
            )],
        )
