"""DB·큐·AI 패키지에 의존하지 않는 P3 입출력 계약 초안.

모델은 데이터 구조와 잘못된 값 조합을 검증하며, 회사 규정 충족 여부는 판단하지 않는다.
미확정된 데이터 의미와 구현 범위는 docs/rule-engine/preparation.md에 정리했다.
"""

from typing import Annotated, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, model_validator

Identifier = Annotated[str, Field(min_length=1, pattern=r"\S")]
Won = Annotated[int, Field(ge=0)]
Scalar = str | int | bool
T = TypeVar("T")
ValueState = Literal[
    "available", "not_present", "unreadable", "unavailable",
    "not_in_template", "needs_review", "conflict",
]
SourceCode = Literal[
    "REAL_POLICY", "PROF_PPT", "TEAM_ASSUMPTION",
    "DATASET_CAREERNET", "DATASET_ACADEMYINFO", "SYNTHETIC",
]


class DraftModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class DocumentRef(DraftModel):
    document_id: Identifier
    extraction_run_id: Identifier


class EvidenceRef(DocumentRef):
    evidence_id: Identifier


class Value(DraftModel, Generic[T]):
    """값과 확보 상태를 구분한다. available은 HR 승인을 뜻하지 않는다.

    needs_review와 conflict에는 불확실한 후보값이 남을 수 있다.
    값이 null이 아니라는 이유만으로 계산에 사용하지 않는다.
    not_found는 미기재로 단정하지 않고 unavailable로 전달한다.
    """

    state: ValueState
    value: T | None
    reason: Identifier
    method: Identifier
    evidence_refs: list[EvidenceRef] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_availability(self):
        if self.state == "available" and self.value is None:
            raise ValueError("available requires a value; zero is a valid value")
        if self.state in {"not_present", "unavailable", "not_in_template"} and self.value is not None:
            raise ValueError("an absent value must be null, not an invented amount")
        return self


class Money(Value[Won]):
    """원화 입력. 문자열·불리언·실수·음수를 금액으로 자동 변환하지 않는다."""

    unit: Literal["KRW"] = "KRW"


class PolicyRef(DraftModel):
    program_code: Identifier
    policy_version: Identifier
    # YAML 파일명과 별개로 선택한 정책 원본 바이트의 해시를 기록한다.
    policy_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class ClauseRef(DraftModel):
    chunk_id: Identifier
    clause_label: Identifier
    policy_version: Identifier
    sources: list[SourceCode] = Field(min_length=1)


class RuleResult(DraftModel):
    condition_id: Identifier
    status: Literal["pass", "fail", "review"]
    reason: Identifier
    clauses: list[ClauseRef] = Field(default_factory=list)
    evidence_refs: list[EvidenceRef] = Field(default_factory=list)
    # 위반의 후속 조치(#127). resubmit: 불인정이 아니라 새 문서 제출 요청. 없으면 직렬화하지 않는다.
    action: Literal["resubmit"] | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def validate_action(self):
        if self.action is not None and self.status != "fail":
            raise ValueError("후속 조치는 위반 결과에만 지정합니다.")
        return self

    def to_decision_rule(self) -> dict[str, str]:
        """추가 메타데이터를 허용하지 않는 기존 Decision AI의 세 필드만 반환한다."""
        return {"condition_id": self.condition_id, "status": self.status, "reason": self.reason}


class CheckRequest(DraftModel):
    schema_version: Literal["rule-check-request-v1-draft"] = "rule-check-request-v1-draft"
    request_id: Identifier
    submission_id: Identifier
    policy: PolicyRef
    documents: list[DocumentRef]
    # 워커가 신청·구성원·이력 값을 확보 상태와 함께 전달한다.
    facts: dict[str, Value[Scalar]]


class CheckResult(DraftModel):
    schema_version: Literal["rule-check-result-v1-draft"] = "rule-check-result-v1-draft"
    request_id: Identifier
    submission_id: Identifier
    policy: PolicyRef
    results: list[RuleResult]
    # 아직 실행하지 않은 AI·계산 후 검사 조건을 명시하며 통과로 처리하지 않는다.
    pending_condition_ids: list[Identifier]

    @model_validator(mode="after")
    def validate_conditions(self):
        ids = [result.condition_id for result in self.results]
        if len(ids) != len(set(ids)) or len(self.pending_condition_ids) != len(set(self.pending_condition_ids)):
            raise ValueError("condition IDs must be unique")
        if set(ids) & set(self.pending_condition_ids):
            raise ValueError("an executed condition cannot also be pending")
        for result in self.results:
            if any(c.policy_version != self.policy.policy_version for c in result.clauses):
                raise ValueError("clause and selected policy versions must match")
        return self


class ItemClassification(DraftModel):
    """워커가 기존 item_class 결과에서 추린 계산용 입력 모델.

    분류 AI를 구현하지 않는다. 원본 Decision JSON, 기준·프롬프트 버전과
    모델 응답은 워커의 감사 기록에 보존하고 request_id로 연결한다.
    """

    request_id: Identifier
    policy_version: Identifier
    execution_status: Literal["completed", "skipped", "failed"]
    condition_status: Literal["classified", "needs_review", "error"]
    treatment: Literal["support", "exclude"] | None

    @model_validator(mode="after")
    def validate_treatment(self):
        if self.condition_status == "classified" and (
            self.execution_status != "completed" or self.treatment is None
        ):
            raise ValueError("a classified item requires completed execution and a treatment")
        if self.treatment is not None and (
            self.execution_status != "completed" or self.condition_status != "classified"
        ):
            raise ValueError("an unclassified or failed item cannot have a usable treatment")
        return self


class CalculationItem(DocumentRef):
    item_id: Identifier
    amount: Money
    # 총교육비나 공제용 교육비부담액을 실납입액으로 임의 치환하지 않는다.
    amount_basis: Literal["paid_amount", "gross_education_amount", "education_burden_amount"]
    classification: ItemClassification


class CalculationRequest(DraftModel):
    schema_version: Literal["rule-calculate-request-v1-draft"] = "rule-calculate-request-v1-draft"
    request_id: Identifier
    submission_id: Identifier
    policy: PolicyRef
    checks: CheckResult
    items: list[CalculationItem]
    requested_amount: Money
    # 미확보 J6·J7 입력은 상태와 null을 유지하며 차감액을 0원으로 채우지 않는다.
    deductible_amount: Money
    paid_amount: Money
    # 항목 목록의 완전성을 명시해 누락되거나 빈 목록을 0원으로 계산하지 않게 한다.
    items_complete: Literal["complete", "unknown"]
    # 워커가 stage 2 검사에 필요한 자격·한도·이력 값을 전달한다.
    facts: dict[str, Value[Scalar]]

    @model_validator(mode="after")
    def validate_identity(self):
        if self.checks.submission_id != self.submission_id or self.checks.policy != self.policy:
            raise ValueError("check and calculation must refer to the same submission and policy bytes")
        keys = [(item.document_id, item.extraction_run_id, item.item_id) for item in self.items]
        if len(keys) != len(set(keys)):
            raise ValueError("calculation items must not be duplicated")
        if any(item.classification.policy_version != self.policy.policy_version for item in self.items):
            raise ValueError("classification and calculation policy versions must match")
        classification_ids = [item.classification.request_id for item in self.items]
        if len(classification_ids) != len(set(classification_ids)):
            raise ValueError("classification request IDs must not be shared across items")
        return self


class CalculationResult(DraftModel):
    schema_version: Literal["rule-calculate-result-v2-draft"] = "rule-calculate-result-v2-draft"
    request_id: Identifier
    submission_id: Identifier
    policy: PolicyRef
    # confirmed(#127): 지급액이 없는 인정형 정책에서 모든 필수 조건이 통과했다. 금액은 없다.
    status: Literal["calculated", "confirmed", "undetermined", "policy_violation"]
    # 지급 후보 금액이다. HR 최종 결정과 지급 트랜잭션은 Backend가 담당한다.
    amount: Won | None
    eligible_amount: Won | None
    reasons: list[Identifier] = Field(min_length=1)
    condition_results: list[RuleResult]
    # 선택한 정책에서 엔진이 확보할 필수 조건이다. 빈 목록이나 생략을 허용하지 않는다.
    required_condition_ids: list[Identifier] = Field(min_length=1)
    pending_condition_ids: list[Identifier]
    result_code: Literal["NORMAL", "REVIEW_REQUIRED", "POLICY_VIOLATION"]
    route: Literal["hr_review"] = "hr_review"
    # 인정형 정책의 판정 권고(#127): 인정·불인정·재제출 요청·HR 확인. 최종 결정은 HR이다.
    # 지급 계산 정책에는 없으며 직렬화하지 않는다.
    outcome: Literal["recognized", "not_recognized", "resubmit", "hr_review"] | None = Field(
        default=None, exclude_if=lambda value: value is None)
    # 앞선 조건 결과로 적용 대상이 아니게 된 조건(#127). 결과·미실행 어디에도 넣지 않는다.
    not_applicable_condition_ids: list[Identifier] = Field(
        default_factory=list, exclude_if=lambda rows: not rows)
    # none: 지급액이 없는 인정형(confirmation, #127·#128). 금액이 null이어도 누락이 아니라 금액 개념이 없음.
    payout: Literal["amount", "none"] = "amount"
    # 확인 필요 상태의 지급 후보(#202). 금액 전제(_money)는 통과했지만 다른 필수 조건이 확인 필요·미실행이라
    # amount를 확정하지 않은 경우의 참고값이다. 승인·지급 근거가 아니며 amount 의미는 바꾸지 않는다.
    # calculated면 amount와 같고, 위반·금액 미확정·인정형이면 null. null이면 직렬화하지 않는다.
    candidate_amount: Won | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def validate_amount(self):
        expected_code = {
            "calculated": "NORMAL", "confirmed": "NORMAL", "undetermined": "REVIEW_REQUIRED",
            "policy_violation": "POLICY_VIOLATION",
        }[self.status]
        if self.status == "confirmed" and (
            self.amount is not None or self.eligible_amount is not None or self.outcome != "recognized"
            or self.pending_condition_ids or any(r.status != "pass" for r in self.condition_results)
        ):
            raise ValueError("confirmed has no amount and requires every condition to pass")
        expected_outcome = {"confirmed": {"recognized"}, "undetermined": {"hr_review"},
                            "policy_violation": {"not_recognized", "resubmit"}, "calculated": set()}
        if self.outcome is not None and self.outcome not in expected_outcome[self.status]:
            raise ValueError("outcome must agree with calculation status")
        if self.result_code != expected_code:
            raise ValueError("result code must agree with calculation status")
        if self.payout == "none" and (self.amount is not None or self.eligible_amount is not None):
            raise ValueError("a benefit without payment has no amount")
        if self.candidate_amount is not None:
            if self.payout == "none" or self.status not in ("calculated", "undetermined"):
                raise ValueError("only a paying calculated or undetermined result has a candidate amount")
            if self.eligible_amount is None or self.candidate_amount > self.eligible_amount:
                raise ValueError("candidate amount needs an eligible amount it does not exceed")
            if self.status == "calculated" and self.candidate_amount != self.amount:
                raise ValueError("a calculated result's candidate amount is its amount")
        if self.status == "calculated":
            if self.payout == "amount" and (self.amount is None or self.eligible_amount is None):
                raise ValueError("calculated requires candidate and eligible amounts")
            if self.payout == "amount" and self.amount > self.eligible_amount:
                raise ValueError("candidate amount cannot exceed eligible amount")
            if not self.condition_results or any(result.status != "pass" for result in self.condition_results):
                raise ValueError("unresolved or failed conditions cannot yield a calculated amount")
        elif self.amount is not None:
            raise ValueError("an undetermined or violating request has no confirmed candidate amount")
        ids = [result.condition_id for result in self.condition_results]
        if len(ids) != len(set(ids)):
            raise ValueError("condition IDs must be unique")
        required = set(self.required_condition_ids)
        pending = set(self.pending_condition_ids)
        if len(required) != len(self.required_condition_ids) or len(pending) != len(self.pending_condition_ids):
            raise ValueError("required and pending condition IDs must be unique")
        if set(ids) & pending:
            raise ValueError("an executed condition cannot also be pending")
        if not pending <= required:
            raise ValueError("pending conditions must belong to required conditions")
        skipped = set(self.not_applicable_condition_ids)
        if len(skipped) != len(self.not_applicable_condition_ids) or skipped & (set(ids) | pending) or not skipped <= required:
            raise ValueError("not applicable conditions must be required, unique and neither executed nor pending")
        if not required <= set(ids) | pending | skipped:
            raise ValueError("missing required results must be explicitly pending")
        if self.status == "calculated" and pending:
            raise ValueError("pending conditions cannot yield a calculated amount")
        for result in self.condition_results:
            if any(c.policy_version != self.policy.policy_version for c in result.clauses):
                raise ValueError("clause and selected policy versions must match")
        return self
