"""실행 정책의 구조와 참조를 검증하는 불변 모델. 검사 블록 실행은 후속 구현한다."""

from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from .schemas import Identifier, Scalar, SourceCode
from .execution_schemas import ApprovalLimitPlan, CalculationCase, CalculationPlan, DecisionRule


def _sequence(value):
    """YAML 목록을 불변 튜플로 바꾸되 다른 타입은 자동 변환하지 않는다."""
    if not isinstance(value, (list, tuple)):
        raise ValueError("목록 또는 튜플이 필요합니다.")
    return tuple(value)


Names = Annotated[tuple[Identifier, ...], BeforeValidator(_sequence), Field(min_length=1)]
Sources = Annotated[tuple[SourceCode, ...], BeforeValidator(_sequence), Field(min_length=1)]


class PolicyModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)


class FactMatch(PolicyModel):
    field: Identifier
    equals: Scalar


# Mismatch wording a policy gives an equals/allowed_values check (#99). It becomes RuleResult.reason, which
# must have a visible character, so a blank wording is refused when the policy loads, not at review time.
MissReason = Annotated[str, Field(min_length=1, max_length=200, pattern=r"\S")]


class PolicyCheck(PolicyModel):
    when: Annotated[tuple[FactMatch, ...], BeforeValidator(_sequence)] = ()


class RequiredCheck(PolicyCheck):
    kind: Literal["required"]
    fields: Names


class EqualsCheck(PolicyCheck):
    # fail: a mismatch violates the policy. review: a mismatch goes to HR (e.g. applicant value vs a
    # document value that OCR may have misread).
    on_miss: Literal["fail", "review"] = "fail"
    # Shown when the values differ, in the policy's words (e.g. which application value disagrees).
    miss_reason: MissReason | None = None
    kind: Literal["equals"]
    left: Identifier
    right: Identifier


class AllowedValuesCheck(PolicyCheck):
    on_miss: Literal["fail", "review"] = "fail"
    miss_reason: MissReason | None = None
    kind: Literal["allowed_values"]
    field: Identifier
    values: Annotated[tuple[Scalar, ...], BeforeValidator(_sequence), Field(min_length=1)]


class LimitCheck(PolicyCheck):
    kind: Literal["limit"]
    field: Identifier
    maximum: Annotated[int, Field(ge=0)] | None


class CompareCheck(PolicyCheck):
    kind: Literal["compare"]
    field: Identifier
    operator: Literal["lt", "lte", "gt", "gte"]
    threshold: Annotated[int, Field(ge=0)] | None


class NoDuplicateCheck(PolicyCheck):
    kind: Literal["no_duplicate"]
    # 조회 범위에 맞는 중복 존재 여부를 워커가 불리언 fact로 전달한다.
    flag_field: Identifier


CheckBlock = Annotated[
    RequiredCheck | EqualsCheck | AllowedValuesCheck | LimitCheck | NoDuplicateCheck | CompareCheck,
    Field(discriminator="kind"),
]


class PolicyClause(PolicyModel):
    chunk_id: Identifier
    clause_label: Identifier
    policy_version: Identifier
    sources: Sources


class PolicyCondition(PolicyModel):
    id: Identifier
    stage: Literal[0, 1, 2]
    method: Literal["code", "jev", "code+jev"]
    configuration_status: Literal["confirmed", "unconfirmed"]
    sources: Sources
    clauses: Names
    checks: Annotated[tuple[CheckBlock, ...], BeforeValidator(_sequence)] = ()
    decision: DecisionRule | None = None
    benefit_ids: Annotated[tuple[Identifier, ...], BeforeValidator(_sequence)] = ()
    # 이 조건의 위반은 불인정이 아니라 재제출 요청이다(#127, 예: 문서 종류·판독 불가·발급일 경과).
    fail_action: Literal["resubmit"] | None = Field(default=None, exclude_if=lambda value: value is None)
    # 이 조건이 확인 필요(review)면 다른 조건의 위반이 있어도 전체 결과를 확인 필요로 둔다(#135, 예: 여러
    # 문서가 섞인 제출본은 그 안에서 읽은 위반도 믿을 수 없다). 기본값이면 직렬화하지 않는다.
    hold_outcome_on_review: bool = Field(default=False, exclude_if=lambda value: not value)

    @model_validator(mode="before")
    @classmethod
    def validate_stage_type(cls, data):
        # Literal[0, 1, 2]의 값 비교에서 True가 1로 처리되지 않게 한다.
        if isinstance(data, dict) and "stage" in data and type(data["stage"]) is not int:
            raise ValueError("stage는 정수 0, 1, 2 중 하나여야 합니다.")
        return data

    @model_validator(mode="after")
    def validate_checks(self):
        if len(set(self.clauses)) != len(self.clauses):
            raise ValueError("조건 안의 조항 참조가 중복되었습니다.")
        if self.method == "jev" and self.checks:
            raise ValueError("jev 전용 조건에는 코드 검사 블록을 넣을 수 없습니다.")
        if self.decision is not None and self.decision.ai_fallback_only and (
            self.method != "code+jev" or not self.checks
        ):
            raise ValueError("규칙 우선 AI 보조는 코드 검사가 있는 혼합 조건에만 지정합니다.")
        if self.configuration_status == "confirmed":
            if self.method != "jev" and not self.checks:
                raise ValueError("확정된 코드 조건에는 검사 블록이 필요합니다.")
            if any((isinstance(block, LimitCheck) and block.maximum is None) or (isinstance(block, CompareCheck) and block.threshold is None) for block in self.checks):
                raise ValueError("미확정 한도를 확정된 조건으로 표시할 수 없습니다.")
        return self


class PolicyDefinition(PolicyModel):
    schema_version: Literal["rule-policy-v1-draft", "rule-policy-v2-draft", "rule-policy-v3-draft"]
    program_code: Identifier
    policy_version: Identifier
    approval_status: Literal["draft", "confirmed"]
    execution_enabled: bool
    clauses: Annotated[tuple[PolicyClause, ...], BeforeValidator(_sequence), Field(min_length=1)]
    conditions: Annotated[tuple[PolicyCondition, ...], BeforeValidator(_sequence), Field(min_length=1)]

    calculation: CalculationPlan | None = None
    calculation_cases: Annotated[tuple[CalculationCase, ...], BeforeValidator(_sequence)] = ()
    approval_limit: ApprovalLimitPlan | None = None
    authoring_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")] | None = None

    @model_validator(mode="after")
    def validate_references(self):
        scoped_approval = any(c.approval_limit is not None or c.approval_limit_cases for c in self.calculation_cases)
        if scoped_approval and self.approval_limit is not None:
            raise ValueError("정책 전체 한도와 지급 대상별 승인 한도를 혼용하지 않습니다.")
        if self.schema_version != "rule-policy-v3-draft" and (scoped_approval or (self.approval_limit is not None and self.approval_limit.kind == "none")):
            raise ValueError("한도 없음·대상별 승인 한도는 실행 정책 v3가 필요합니다.")
        if self.schema_version == "rule-policy-v1-draft" and (
            self.calculation is not None or self.approval_limit is not None or self.authoring_sha256 is not None
            or any(isinstance(block, CompareCheck) or block.when or (isinstance(block, (AllowedValuesCheck, EqualsCheck)) and (block.on_miss != "fail" or block.miss_reason is not None)) for c in self.conditions for block in c.checks)
            or self.calculation_cases or any(condition.decision is not None or condition.benefit_ids for condition in self.conditions)
        ):
            raise ValueError("실행 계획·판단 해석 확장은 정책 v2가 필요합니다.")
        case_ids = [case.id for case in self.calculation_cases]
        if len(case_ids) != len(set(case_ids)) or (self.calculation is not None and self.calculation_cases):
            raise ValueError("계산 구분은 중복하거나 단일 계산 계획과 혼용할 수 없습니다.")
        selectors = [(case.selector_field, type(case.selector_value), case.selector_value) for case in self.calculation_cases]
        if len(selectors) != len(set(selectors)):
            raise ValueError("동일 입력·값에 계산 구분을 중복 연결할 수 없습니다.")
        for condition in self.conditions:
            if len(condition.benefit_ids) != len(set(condition.benefit_ids)) or not set(condition.benefit_ids) <= set(case_ids):
                raise ValueError("조건의 적용 지급 구분을 확인하세요.")
        plans = [(None, self.calculation)] if self.calculation is not None else [(case.id, case.plan) for case in self.calculation_cases]
        for case_id, plan in plans:
            by_id = {condition.id: condition for condition in self.conditions}
            if plan.kind == "confirmation":
                # 인정형은 금액 조건이 없다. 계산 산출값을 읽는 stage 2 조건도 둘 수 없다.
                if any(condition.stage == 2 for condition in self.conditions):
                    raise ValueError("인정형 정책에는 계산 후(stage 2) 조건을 둘 수 없습니다.")
                continue
            amount = by_id.get(plan.amount_condition_id)
            if amount is None or amount.stage != 2 or amount.method != "code" or (case_id and amount.benefit_ids and case_id not in amount.benefit_ids):
                raise ValueError("금액 조건은 stage 2 코드 조건이어야 합니다.")
            if plan.classification_condition_id is not None:
                classification = by_id.get(plan.classification_condition_id)
                if classification is None or classification.method != "jev" or classification.stage != 1 or (case_id and classification.benefit_ids and case_id not in classification.benefit_ids):
                    raise ValueError("항목 분류는 stage 1 AI 조건이어야 합니다.")
        if any(condition.method == "code" and condition.decision is not None for condition in self.conditions):
            raise ValueError("코드 전용 조건에는 AI 판단 해석을 지정하지 않습니다.")
        # 선행 조건·결과 전달은 앞에 나온 문서 단위 조건만 가리킨다(실행 순서 = 정책 순서).
        earlier: dict[str, PolicyCondition] = {}
        for condition in self.conditions:
            rule = condition.decision
            if rule is not None:
                for row in rule.requires:
                    before = earlier.get(row.condition_id)
                    if before is None or before.stage > condition.stage:
                        raise ValueError("선행 조건은 같은 단계 이하의 앞선 조건이어야 합니다.")
                    if row.values and (before.decision is None or before.decision.scope != "all_documents"):
                        raise ValueError("값 선행 조건은 앞선 문서 단위 AI 조건이어야 합니다.")
                for source in rule.inputs_from.values():
                    before = earlier.get(source)
                    if before is None or before.decision is None or before.decision.scope != "all_documents" or rule.scope != "all_documents":
                        raise ValueError("결과 전달은 앞선 문서 단위 AI 조건에서만 받을 수 있습니다.")
            earlier[condition.id] = condition
        clause_ids = [clause.chunk_id for clause in self.clauses]
        condition_ids = [condition.id for condition in self.conditions]
        if len(clause_ids) != len(set(clause_ids)):
            raise ValueError("정책 조항 ID가 중복되었습니다.")
        if len(condition_ids) != len(set(condition_ids)):
            raise ValueError("정책 조건 ID가 중복되었습니다.")
        if any(clause.policy_version != self.policy_version for clause in self.clauses):
            raise ValueError("정책과 조항의 규정 버전이 다릅니다.")
        known = set(clause_ids)
        if any(not set(condition.clauses) <= known for condition in self.conditions):
            raise ValueError("존재하지 않는 조항을 참조한 조건이 있습니다.")
        if self.execution_enabled and (
            self.approval_status != "confirmed"
            or any(condition.configuration_status != "confirmed" for condition in self.conditions)
        ):
            raise ValueError("초안 또는 미확정 조건이 있는 정책은 실행을 활성화할 수 없습니다.")
        if self.schema_version == "rule-policy-v3-draft" and self.execution_enabled:
            self._validate_case_inputs(plans)
        return self

    def _validate_case_inputs(self, plans):
        """컴파일러를 거치지 않은 활성 v3도 동일한 실행 가능 범위로 제한한다."""
        derived = {key for _, plan in plans for key in plan.produced_facts}
        case_map = {case.id: case for case in self.calculation_cases}
        for case_id, plan in plans:
            case = case_map.get(case_id)
            for condition in self.conditions:
                if case_id and condition.benefit_ids and case_id not in condition.benefit_ids:
                    continue
                if (
                    condition.method != "code" and condition.decision is None
                    and not (condition.method == "jev" and condition.id == plan.classification_condition_id)
                ):
                    raise ValueError("AI 조건은 적용 지급 표마다 해석할 수 있어야 합니다.")
                for block in condition.checks:
                    # 확정된 다른 지급 표에만 적용되는 블록은 입력을 읽지 않는다.
                    if case and any(
                        g.field == case.selector_field
                        and type(g.equals) is type(case.selector_value)
                        and g.equals != case.selector_value
                        for g in block.when
                    ):
                        continue
                    fields = block.model_dump()
                    read = set(fields.get("fields", []))
                    read.update(fields[key] for key in ("field", "left", "right", "flag_field") if key in fields)
                    read.update(g.field for g in block.when)
                    calculated = read & derived
                    if calculated and condition.stage != 2:
                        raise ValueError("계산 전 검사는 산출값을 읽을 수 없습니다.")
                    if not calculated <= set(plan.produced_facts):
                        raise ValueError("계산 후 검사는 적용 지급 표의 산출값만 읽어야 합니다.")
