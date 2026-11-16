"""현업 작성용 정책표 검증. 원문 읽기·실행 정책 변환·규정 판단과 분리한다."""

from collections.abc import Collection, Mapping
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .errors import PolicyValidationError
from .schemas import Identifier


class AuthoringModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


Count = Annotated[int, Field(ge=0)]


def _require_unique(values: list[str], message: str) -> None:
    if len(values) != len(set(values)):
        raise ValueError(message)


class TermLimit(AuthoringModel):
    label: Identifier
    max_terms: Count


class Benefit(AuthoringModel):
    """지원 종류 분기 없이 지급 표의 단위·금액·기간을 검증한다."""

    label: Identifier
    kind: Literal["fixed", "reimbursement"]
    clause: Identifier
    period: Identifier
    amount_krw: Count | None = None
    amount_basis: Identifier | None = None
    years: Count | None = None
    age_min: Count | None = None
    age_max: Count | None = None
    payments_per_year: Count | None = None
    term_limits: list[TermLimit] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_benefit(self):
        if self.kind == "fixed" and self.amount_krw is None:
            raise ValueError("정액 지급액은 확정된 원 단위 정수가 필요합니다.")
        if self.kind == "reimbursement" and (self.amount_basis is None or self.amount_krw is not None):
            raise ValueError("실비는 고정 지급액 대신 지급 기준을 작성합니다.")
        if (self.age_min is None) != (self.age_max is None):
            raise ValueError("나이 범위는 시작과 끝을 함께 작성합니다.")
        if self.age_min is not None and self.age_min > self.age_max:
            raise ValueError("나이 범위의 시작은 끝보다 클 수 없습니다.")
        _require_unique([row.label for row in self.term_limits], "과정별 학기 기준이 중복됩니다.")
        return self


class AmountLimit(AuthoringModel):
    label: Identifier
    amount_krw: Count | None
    basis: Identifier
    period: Identifier | None
    reference_year: Count | None
    status: Literal["원문확인", "현업확인필요"]

    @model_validator(mode="after")
    def validate_confirmation(self):
        unresolved = self.amount_krw is None or self.period is None or self.reference_year is None
        if unresolved and self.status != "현업확인필요":
            raise ValueError("금액·기간·기준 연도가 미확정이면 현업확인필요로 표시합니다.")
        return self


class Provision(AuthoringModel):
    label: Identifier
    clause: Identifier
    criteria: list[Identifier] = Field(min_length=1)


class AuthoringSource(AuthoringModel):
    filename: Identifier
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    section: Identifier
    revision_date: Identifier | None
    effective_date: Identifier | None


class PreviousReference(AuthoringModel):
    path: Identifier
    repository: Identifier
    commit: str = Field(pattern=r"^[a-f0-9]{40}$")
    version: Identifier
    notice: Identifier


class PendingCondition(AuthoringModel):
    id: Identifier
    label: Identifier
    note: Identifier


class AuthoringCondition(AuthoringModel):
    id: Identifier
    label: Identifier
    clauses: list[Identifier] = Field(min_length=1)
    status: Literal["원문확인", "부분확인"]
    criteria: list[Identifier] = Field(min_length=1)
    options: list[Identifier] = Field(default_factory=list)
    support: list[Identifier] = Field(default_factory=list)
    exclude: list[Identifier] = Field(default_factory=list)
    limits: list[AmountLimit] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_choices(self):
        for values in (self.options, self.support, self.exclude):
            _require_unique(values, "선택지와 지원·제외 항목은 중복할 수 없습니다.")
        if not set(self.support + self.exclude) <= set(self.options):
            raise ValueError("지원·제외 항목은 선택지에 포함되어야 합니다.")
        if set(self.support) & set(self.exclude):
            raise ValueError("같은 항목을 지원과 제외에 동시에 지정할 수 없습니다.")
        _require_unique([row.label for row in self.limits], "한도 대상이 중복됩니다.")
        return self


class AuthoringPolicy(AuthoringModel):
    # v2의 구분/설정 포장 대신 지급 표와 조건 단위로 관리한다.
    schema_version: Literal["rule-policy-authoring-v3-draft"]
    name: Identifier
    program_code: Identifier
    policy_version: Identifier | None
    review_status: Literal["초안", "검토완료"]
    execution_enabled: bool
    source: AuthoringSource
    previous_reference: PreviousReference | None = None
    benefits: list[Benefit] = Field(min_length=1)
    conditions: list[AuthoringCondition] = Field(min_length=1)
    pending_conditions: list[PendingCondition] = Field(default_factory=list)
    provisions: list[Provision] = Field(default_factory=list)
    open_questions: list[Identifier]

    @model_validator(mode="after")
    def validate_references(self):
        if self.execution_enabled:
            raise ValueError("현업 작성용 정책표는 실행 정책이 아니므로 자동 실행할 수 없습니다.")
        _require_unique([row.label for row in self.benefits], "지급 표의 대상이 중복됩니다.")
        _require_unique([row.label for row in self.provisions], "추가 기준의 이름이 중복됩니다.")
        _require_unique([row.id for row in [*self.conditions, *self.pending_conditions]], "조건 ID가 중복됩니다.")
        return self


def validate_authoring_policy(
    data: Mapping, *, allowed_condition_ids: Collection[str] | None = None,
) -> AuthoringPolicy:
    """전달된 정책표만 검증한다. 승인·버전 발급·실행 설정 생성은 하지 않는다."""
    if not isinstance(data, Mapping):
        raise PolicyValidationError("현업 작성용 정책표는 객체여야 합니다.")
    try:
        policy = AuthoringPolicy.model_validate(dict(data))
    except ValidationError as exc:
        # 원문 값·예외 체인을 사용자 응답이나 기본 traceback에 포함하지 않는다.
        field_names = {
            name
            for model in (AuthoringPolicy, Benefit, TermLimit, AmountLimit, Provision, PendingCondition,
                          AuthoringSource, PreviousReference, AuthoringCondition)
            for name in model.model_fields
        }
        locations = []
        for error in exc.errors(include_input=False, include_context=False, include_url=False)[:3]:
            path = ""
            for part in error["loc"]:
                if isinstance(part, int):
                    path += f"[{part}]"
                else:
                    label = part if part in field_names else "추가필드"
                    path += ("." if path else "") + label
            locations.append(path or "정책표 전체")
        raise PolicyValidationError(
            f"정책표의 타입·단위·참조·확인 상태를 확인하세요: {exc.error_count()}개 오류. "
            f"위치(목록은 0부터): {', '.join(locations)}"
        ) from None
    if allowed_condition_ids is not None:
        ids = {condition.id for condition in [*policy.conditions, *policy.pending_conditions]}
        if not ids <= set(allowed_condition_ids):
            raise PolicyValidationError("명칭 사전에 없는 조건 ID가 있습니다.")
    return policy
