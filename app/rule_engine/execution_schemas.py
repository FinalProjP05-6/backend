"""계산·판단 인계·승인 재검증 계약. DB·큐·AI 서비스에 의존하지 않는다."""

from typing import Annotated, Literal
from pydantic import BeforeValidator, ConfigDict, Field, model_validator

from .schemas import (
    CalculationRequest,
    CheckRequest,
    ClauseRef,
    DraftModel,
    EvidenceRef,
    Identifier,
    Money,
    Value,
    PolicyRef,
    Scalar,
    Won,
    CalculationItem,
    ItemClassification,
)


def _values(value):
    if not isinstance(value, (list, tuple)):
        raise ValueError("판단값은 목록이어야 합니다.")
    return tuple(value)


class FrozenPlan(DraftModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Requirement(FrozenPlan):
    """앞선 조건의 결과가 이 조건의 적용 전제다(#127). 값이 없으면 앞선 조건의 통과가 전제다."""

    condition_id: Identifier
    values: Annotated[tuple[Scalar, ...], BeforeValidator(_values)] = ()


ReasonCode = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_]{2,63}$")]


class DecisionRule(FrozenPlan):
    scope: Literal["all_documents", "all_items"]
    pass_values: Annotated[
        tuple[Scalar, ...], BeforeValidator(_values), Field(min_length=1)
    ]
    fail_values: Annotated[tuple[Scalar, ...], BeforeValidator(_values)] = ()
    scholarship_mode: Literal["structured", "amount_only"] | None = Field(
        default=None, exclude_if=lambda mode: mode is None
    )
    # 아래 확장(#127)은 기본값이면 직렬화하지 않는다. 기존 정책의 원본 해시가 바뀌지 않는다.
    # 앞선 조건 결과가 전제를 충족할 때만 요청하고, 충족하지 않으면 이 조건은 적용 대상이 아니다.
    requires: Annotated[tuple[Requirement, ...], BeforeValidator(_values)] = Field(
        default=(), exclude_if=lambda rows: not rows
    )
    # 요청 문맥 키 -> 같은 문서의 앞선 조건. 그 조건의 원본 판단 결과를 문맥으로 전달한다.
    inputs_from: dict[Identifier, Identifier] = Field(
        default_factory=dict, exclude_if=lambda rows: not rows
    )
    # 모델이 실행됐지만 확정하지 못한 결과(보류)의 처리. 미실행(skipped) 보류는 항상 확인 필요다.
    hold: Literal["review", "resubmit"] = Field(
        default="review", exclude_if=lambda value: value == "review"
    )
    # 확정 판단의 사유 코드가 이 중 하나이면 판단값과 관계없이 재제출 요청 위반이다.
    resubmit_reason_codes: Annotated[tuple[ReasonCode, ...], BeforeValidator(_values)] = Field(
        default=(), exclude_if=lambda rows: not rows
    )
    # code+jev 조건에서 코드 검사가 모두 통과하면 AI를 부르지 않고 통과한다(규칙 우선).
    ai_fallback_only: bool = Field(default=False, exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def unique_values(self):
        values = [(type(v), v) for v in self.pass_values + self.fail_values]
        if len(values) != len(set(values)):
            raise ValueError(
                "판단값은 중복하거나 통과·위반에 동시에 지정할 수 없습니다."
            )
        required = [row.condition_id for row in self.requires]
        if len(required) != len(set(required)):
            raise ValueError("같은 선행 조건을 중복 지정할 수 없습니다.")
        if len(self.resubmit_reason_codes) != len(set(self.resubmit_reason_codes)):
            raise ValueError("재제출 사유 코드가 중복되었습니다.")
        if (self.hold != "review" or self.resubmit_reason_codes) and self.scope != "all_documents":
            raise ValueError("재제출 처리는 문서 단위 판단에만 지정합니다.")
        return self


class ApprovalLimitPlan(FrozenPlan):
    # 기존 실행 정책 v2는 fixed로 읽는다. 없음은 kind=none으로만 명시한다.
    kind: Literal["none", "fixed"] = "fixed"
    maximum_krw: Won | None = None
    scope: Identifier | None = None
    period: Identifier | None = None
    exceed: Literal["reduce", "violate"] | None = None

    @model_validator(mode="after")
    def validate_unlimited(self):
        if self.kind == "none" and any(
            v is not None
            for v in (self.maximum_krw, self.scope, self.period, self.exceed)
        ):
            raise ValueError(
                "한도 없음에는 금액·집계 범위·초과 처리를 혼합하지 않습니다."
            )
        return self


class ApprovalLimitCase(FrozenPlan):
    id: Identifier
    selector_field: Identifier
    selector_value: Scalar
    plan: ApprovalLimitPlan


class CalculationPlan(FrozenPlan):
    # confirmation(#127): 지급액이 없는 인정형(예: 자동차등록증). 금액·분류·한도 필드를 모두 비운다.
    kind: Literal["reimbursement", "fixed", "confirmation"]
    amount_condition_id: Identifier | None = None
    classification_condition_id: Identifier | None = None
    fixed_amount_krw: Won | None = None
    # additional은 항목 실납입액에 아직 반영되지 않은 금액만 차감한다.
    deduction_mode: Literal["additional", "already_reflected"] | None = None
    requested_mode: Literal["exact", "cap_to_eligible", "within_eligible"] | None = None
    limit_kind: Literal["none", "fixed"] | None = None
    maximum_krw: Won | None = None
    exceed: Literal["reduce", "violate"] | None = None
    support_labels: Annotated[tuple[Identifier, ...], BeforeValidator(_values)] = ()
    exclude_labels: Annotated[tuple[Identifier, ...], BeforeValidator(_values)] = ()
    eligible_fact: Identifier | None = None
    candidate_fact: Identifier | None = None

    @property
    def produced_facts(self) -> tuple[Identifier, ...]:
        """엔진이 만드는 산출 입력 키. 인정형에는 없다."""
        return tuple(k for k in (self.eligible_fact, self.candidate_fact) if k is not None)

    @model_validator(mode="after")
    def validate_plan(self):
        money = (self.amount_condition_id, self.deduction_mode, self.requested_mode, self.limit_kind,
                 self.exceed, self.eligible_fact, self.candidate_fact)
        if self.kind == "confirmation":
            if (any(v is not None for v in money) or self.classification_condition_id is not None
                    or self.fixed_amount_krw is not None or self.maximum_krw is not None
                    or self.support_labels or self.exclude_labels):
                raise ValueError("인정형에는 금액·분류·한도 기준을 지정하지 않습니다.")
            return self
        if any(v is None for v in money):
            raise ValueError("지급 계산에는 금액 조건·처리 방식·산출 입력이 모두 필요합니다.")
        if set(self.support_labels) & set(self.exclude_labels):
            raise ValueError("지원·제외 분류명이 겹칠 수 없습니다.")
        if self.kind == "reimbursement" and not self.support_labels:
            raise ValueError("실비 계산에는 명시적인 지원 분류명이 필요합니다.")
        if self.eligible_fact == self.candidate_fact:
            raise ValueError("산정액과 지급 후보 입력 키는 달라야 합니다.")
        if self.kind == "fixed" and (
            self.fixed_amount_krw is None
            or self.classification_condition_id is not None
        ):
            raise ValueError(
                "정액은 확정 지급액이 필요하며 항목 분류 조건을 지정하지 않습니다."
            )
        if self.kind == "reimbursement" and (
            self.classification_condition_id is None
            or self.fixed_amount_krw is not None
        ):
            raise ValueError(
                "실비는 분류 조건이 필요하며 고정 지급액을 지정하지 않습니다."
            )
        if (self.limit_kind == "fixed") != (self.maximum_krw is not None):
            raise ValueError("한도 없음과 확정 금액 한도를 명시적으로 구분해야 합니다.")
        return self


class CalculationCase(FrozenPlan):
    id: Identifier
    selector_field: Identifier
    selector_value: Scalar
    plan: CalculationPlan
    approval_limit: ApprovalLimitPlan | None = None
    approval_limit_cases: Annotated[
        tuple[ApprovalLimitCase, ...], BeforeValidator(_values)
    ] = ()

    @model_validator(mode="after")
    def validate_approval_cases(self):
        if self.approval_limit is not None and self.approval_limit_cases:
            raise ValueError("단일 승인 한도와 대상별 승인 한도를 혼용하지 않습니다.")
        rows = self.approval_limit_cases
        if len({r.id for r in rows}) != len(rows) or len(
            {(r.selector_field, type(r.selector_value), r.selector_value) for r in rows}
        ) != len(rows):
            raise ValueError("승인 한도 구분의 식별자·입력값 연결이 중복됩니다.")
        return self


class ConditionDecision(DraftModel):
    """워커가 원본 공통 판단과 요청 대조 후 전달하는 결과. HR 승인이 아니다."""

    request_id: Identifier
    submission_id: Identifier
    policy: PolicyRef
    condition_id: Identifier
    target_kind: Literal["document", "row"]
    document_id: Identifier
    extraction_run_id: Identifier
    item_id: Identifier | None = None
    execution_status: Literal["completed", "skipped", "failed"]
    condition_status: Literal["classified", "needs_review", "error"]
    value: Scalar | None
    evidence_refs: list[EvidenceRef] = Field(default_factory=list)
    # 공급자 사유의 고정 코드(예: C3_COMMERCIAL_ANNOTATION, #127). 비어 있으면 직렬화하지 않는다.
    reason_codes: list[ReasonCode] = Field(default_factory=list, exclude_if=lambda rows: not rows)

    @model_validator(mode="after")
    def validate_target(self):
        if (self.target_kind == "row") != (self.item_id is not None):
            raise ValueError("행 판단에만 항목 ID가 필요합니다.")
        if self.value is not None and (
            self.execution_status != "completed"
            or self.condition_status != "classified"
        ):
            raise ValueError("미완료 판단의 후보를 확정값으로 전달할 수 없습니다.")
        if any(
            (ref.document_id, ref.extraction_run_id)
            != (self.document_id, self.extraction_run_id)
            for ref in self.evidence_refs
        ):
            raise ValueError("판단과 증빙의 문서 참조가 다릅니다.")
        return self


class ItemClassificationV2(ItemClassification):
    evidence_refs: list[EvidenceRef] = Field(default_factory=list)
    label: Identifier | None

    @model_validator(mode="after")
    def validate_label(self):
        if self.condition_status == "classified" and self.label is None:
            raise ValueError("완료한 분류에는 정책 대조용 분류명이 필요합니다.")
        if self.condition_status != "classified" and self.label is not None:
            raise ValueError("미확정 분류명은 계산 입력에서 사용할 수 없습니다.")
        return self


class CalculationItemV2(CalculationItem):
    classification: ItemClassificationV2


class CalculationRequestV2(CalculationRequest):
    schema_version: Literal["rule-calculate-request-v2-draft"] = (
        "rule-calculate-request-v2-draft"
    )
    items: list[CalculationItemV2]
    initial_check: CheckRequest
    decisions: list[ConditionDecision] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_handoff(self):
        if (
            self.initial_check.policy != self.policy
            or self.initial_check.submission_id != self.submission_id
        ):
            raise ValueError("계산과 최초 검사 요청의 제출본·정책이 다릅니다.")
        docs = {
            (d.document_id, d.extraction_run_id) for d in self.initial_check.documents
        }
        if len(docs) != len(self.initial_check.documents):
            raise ValueError("검사 문서 참조는 중복할 수 없습니다.")
        items = {(i.document_id, i.extraction_run_id, i.item_id) for i in self.items}
        if any((i.document_id, i.extraction_run_id) not in docs for i in self.items):
            raise ValueError("계산 항목이 검사 문서에 속하지 않습니다.")
        for item in self.items:
            if any(
                (r.document_id, r.extraction_run_id)
                != (item.document_id, item.extraction_run_id)
                for r in item.amount.evidence_refs + item.classification.evidence_refs
            ):
                raise ValueError("항목 금액의 증빙 참조가 항목 문서와 다릅니다.")
        for amount in (self.requested_amount, self.paid_amount, self.deductible_amount):
            if any(
                (r.document_id, r.extraction_run_id) not in docs
                for r in amount.evidence_refs
            ):
                raise ValueError("계산 금액의 증빙이 제출 문서에 속하지 않습니다.")
        request_ids = [i.classification.request_id for i in self.items] + [
            d.request_id for d in self.decisions
        ]
        if len(request_ids) != len(set(request_ids)):
            raise ValueError("판단 요청 ID를 공유할 수 없습니다.")
        keys = []
        for decision in self.decisions:
            if (
                decision.policy != self.policy
                or decision.submission_id != self.submission_id
            ):
                raise ValueError("판단과 계산의 정책·제출본이 다릅니다.")
            target = (
                decision.document_id,
                decision.extraction_run_id,
                decision.item_id,
            )
            if target[:2] not in docs or (
                decision.target_kind == "row" and target not in items
            ):
                raise ValueError("판단 대상이 검사 문서·계산 항목에 속하지 않습니다.")
            keys.append((decision.condition_id, *target))
        if len(keys) != len(set(keys)):
            raise ValueError("같은 조건·대상의 판단을 중복 전달할 수 없습니다.")
        return self


class LimitUsage(DraftModel):
    policy: PolicyRef
    scope_key: Identifier
    scope_type: Identifier
    period_key: Identifier
    period_type: Identifier
    used_amount: Money
    complete: bool


class LimitRevalidationRequest(DraftModel):
    schema_version: Literal["rule-limit-request-v2-draft"] = (
        "rule-limit-request-v2-draft"
    )
    request_id: Identifier
    policy: PolicyRef
    candidate_amount: Money
    facts: dict[Identifier, Value[Scalar]] = Field(default_factory=dict)
    scope_key: Identifier | None = None
    scope_type: Identifier | None = None
    period_key: Identifier | None = None
    period_type: Identifier | None = None
    usage: LimitUsage | None = None

    @model_validator(mode="after")
    def validate_usage_identity(self):
        if self.usage is None:
            return self
        if (
            self.usage.policy != self.policy
            or self.usage.scope_key != self.scope_key
            or self.usage.period_key != self.period_key
            or self.usage.scope_type != self.scope_type
            or self.usage.period_type != self.period_type
        ):
            raise ValueError("한도와 이력의 정책·집계 대상·기간이 다릅니다.")
        return self


class LimitRevalidationResult(DraftModel):
    schema_version: Literal["rule-limit-result-v2-draft"] = "rule-limit-result-v2-draft"
    request_id: Identifier
    policy: PolicyRef
    status: Literal[
        "within_limit", "reduced", "exceeded", "undetermined", "not_applicable"
    ]
    amount: Won | None
    remaining_amount: Won | None
    reasons: list[Identifier] = Field(min_length=1)
    clauses: list[ClauseRef]
    route: Literal["hr_review"] = "hr_review"

    @model_validator(mode="after")
    def validate_status(self):
        if self.status in {"within_limit", "reduced"}:
            if (
                self.amount is None
                or self.remaining_amount is None
                or self.amount > self.remaining_amount
            ):
                raise ValueError("확정 후보는 남은 한도 이하여야 합니다.")
        elif self.status == "not_applicable":
            if self.amount is None or self.remaining_amount is not None:
                raise ValueError(
                    "한도 없음은 확정 후보를 보존하며 잔여 한도는 null입니다."
                )
        elif self.amount is not None:
            raise ValueError("미확정·한도 초과 결과의 후보 금액은 null이어야 합니다.")
        return self
