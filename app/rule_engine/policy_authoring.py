"""현업 작성용 정책표 검증. 원문 읽기·실행 정책 변환·규정 판단과 분리한다."""

from collections.abc import Collection, Mapping
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .errors import PolicyValidationError
from .schemas import Identifier, Scalar


class AuthoringModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


Count = Annotated[int, Field(ge=0)]


def _require_unique(values: list[str], message: str) -> None:
    if len(values) != len(set(values)):
        raise ValueError(message)


Period = Literal["반기별", "분기별", "학기별", "연간", "월별", "일회"]
LocalId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]


class InputBinding(AuthoringModel):
    """정책 내부 식별자와 BE fact 키를 구분하며 미합의 연결은 null로 둔다."""

    id: LocalId
    label: Identifier
    fact_key: Identifier | None
    data_type: Literal["string", "integer", "boolean"]
    unit: Literal["KRW", "count", "days", "years", "age", "count_per_year"] | None = None


class InputSelector(AuthoringModel):
    input_id: LocalId
    equals: Scalar | None


class CountLimit(AuthoringModel):
    input_id: LocalId
    maximum: Count
    scope: Identifier | None


class DurationLimit(AuthoringModel):
    input_id: LocalId
    minimum_days: Count
    continuous: bool
    starts: Literal["다음 학기"]


class DayLimit(AuthoringModel):
    """일수 상한(#127, 예: 발급일로부터 신청일까지 90일 이내). 입력은 일 단위 정수다."""

    input_id: LocalId
    maximum_days: Count


class TermLimit(AuthoringModel):
    id: LocalId
    selector: InputSelector | None = None
    label: Identifier
    max_terms: Count


class Benefit(AuthoringModel):
    """지원 종류 분기 없이 지급 표의 단위·금액·기간을 검증한다."""

    id: LocalId
    selector: InputSelector | None = None
    label: Identifier
    # confirmation(#127): 지급액 없이 요건 충족만 확인하는 인정형(예: 자동차등록증).
    kind: Literal["fixed", "reimbursement", "confirmation"]
    clause: Identifier
    period: Period | None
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
        if self.kind == "confirmation" and (
            self.amount_krw is not None or self.amount_basis is not None or self.term_limits
            or self.payments_per_year is not None
        ):
            raise ValueError("인정형에는 지급액·지급 기준·지급 횟수를 작성하지 않습니다.")
        if self.kind != "confirmation" and self.period is None:
            raise ValueError("지급 표에는 지급 주기가 필요합니다.")
        if (self.age_min is None) != (self.age_max is None):
            raise ValueError("나이 범위는 시작과 끝을 함께 작성합니다.")
        if self.age_min is not None and self.age_min > self.age_max:
            raise ValueError("나이 범위의 시작은 끝보다 클 수 없습니다.")
        _require_unique([row.id for row in self.term_limits], "과정별 학기 식별자가 중복됩니다.")
        return self


class AmountLimit(AuthoringModel):
    id: LocalId
    selector: InputSelector | None = None
    label: Identifier
    amount_krw: Count | None
    basis: Identifier
    period: Period | None
    reference_year: Count | None
    status: Literal["원문확인", "현업확인필요"]

    @model_validator(mode="after")
    def validate_confirmation(self):
        unresolved = self.amount_krw is None or self.period is None or self.reference_year is None
        if unresolved and self.status != "현업확인필요":
            raise ValueError("금액·기간·기준 연도가 미확정이면 현업확인필요로 표시합니다.")
        return self


class Provision(AuthoringModel):
    id: LocalId
    duration_limit: DurationLimit | None = None
    notes: list[Identifier] = Field(default_factory=list)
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
    notes: list[Identifier] = Field(default_factory=list)
    count_limit: CountLimit | None = None
    day_limit: DayLimit | None = None
    support: list[Identifier] = Field(default_factory=list)
    exclude: list[Identifier] = Field(default_factory=list)
    review: list[Identifier] = Field(default_factory=list)
    limits: list[AmountLimit] = Field(default_factory=list)

    @property
    def options(self) -> list[str]:
        """선택지는 세 분류에서 생성한다. YAML에 중복 입력하지 않는다."""
        return [*self.support, *self.exclude, *self.review]

    @model_validator(mode="after")
    def validate_choices(self):
        _require_unique(self.options, "지원·제외·확인 항목은 목록 안과 목록 사이에서 중복할 수 없습니다.")
        _require_unique([row.id for row in self.limits], "한도 식별자가 중복됩니다.")
        return self


class AuthoringPolicy(AuthoringModel):
    # v5의 고정 입력 참조를 유지하고 v6에서 정수 입력 단위를 필수로 검증한다.
    schema_version: Literal["rule-policy-authoring-v5-draft", "rule-policy-authoring-v6-draft"]
    name: Identifier
    program_code: Identifier
    policy_version: Identifier | None
    review_status: Literal["초안", "검토완료"]
    execution_enabled: bool
    source: AuthoringSource
    previous_reference: PreviousReference | None = None
    inputs: list[InputBinding] = Field(default_factory=list)
    benefits: list[Benefit] = Field(min_length=1)
    conditions: list[AuthoringCondition] = Field(min_length=1)
    pending_conditions: list[PendingCondition] = Field(default_factory=list)
    provisions: list[Provision] = Field(default_factory=list)
    open_questions: list[Identifier]

    @model_validator(mode="after")
    def validate_references(self):
        if self.execution_enabled:
            raise ValueError("현업 작성용 정책표는 실행 정책이 아니므로 자동 실행할 수 없습니다.")
        _require_unique([row.id for row in self.benefits], "지급 표의 식별자가 중복됩니다.")
        _require_unique([row.id for row in self.provisions], "추가 기준의 식별자가 중복됩니다.")
        _require_unique([row.id for row in [*self.conditions, *self.pending_conditions]], "조건 ID가 중복됩니다.")
        _require_unique([row.id for row in self.inputs], "입력 식별자가 중복됩니다.")
        if self.schema_version == "rule-policy-authoring-v6-draft":
            if any(row.data_type == "integer" and row.unit is None for row in self.inputs):
                raise ValueError("정수 입력에는 금액·횟수·일수 등 단위가 필요합니다.")
        elif any(row.unit is not None for row in self.inputs):
            raise ValueError("단위 선언이 있는 정책은 작성용 v6가 필요합니다.")
        if any(row.data_type != "integer" and row.unit is not None for row in self.inputs):
            raise ValueError("숫자가 아닌 입력에는 수치 단위를 지정하지 않습니다.")
        connected_keys = [row.fact_key for row in self.inputs if row.fact_key is not None]
        _require_unique(connected_keys, "하나의 fact 키를 여러 입력으로 중복 연결할 수 없습니다.")
        inputs = {row.id: row for row in self.inputs}
        selectors = [row.selector for row in self.benefits]
        selectors += [row.selector for benefit in self.benefits for row in benefit.term_limits]
        selectors += [row.selector for condition in self.conditions for row in condition.limits]
        for selector in selectors:
            if selector is None:
                continue
            if selector.input_id not in inputs:
                raise ValueError("대상 선택 기준이 존재하지 않는 입력을 참조합니다.")
            expected = {"string": str, "integer": int, "boolean": bool}[inputs[selector.input_id].data_type]
            if selector.equals is not None and type(selector.equals) is not expected:
                raise ValueError("대상 선택 값의 타입이 연결된 입력 타입과 다릅니다.")
        thresholds = [row.count_limit for row in self.conditions if row.count_limit is not None]
        thresholds += [row.day_limit for row in self.conditions if row.day_limit is not None]
        thresholds += [row.duration_limit for row in self.provisions if row.duration_limit is not None]
        for threshold in thresholds:
            if threshold.input_id not in inputs or inputs[threshold.input_id].data_type != "integer":
                raise ValueError("횟수·일수 기준은 선언된 정수 입력을 참조해야 합니다.")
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
                          AuthoringSource, PreviousReference, AuthoringCondition, InputBinding,
                          InputSelector, CountLimit, DurationLimit, DayLimit)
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
            last = error["loc"][-1] if error["loc"] else None
            hint = {
                "amount_krw": "금액에는 원 단위 비음수 정수를 입력하세요.",
                "period": "주기는 반기별·분기별·학기별·연간·월별·일회 중에서 선택하세요.",
                "maximum": "최대 횟수에는 비음수 정수를 입력하세요.",
                "minimum_days": "기준 일수에는 비음수 정수를 입력하세요.",
                "maximum_days": "최대 일수에는 비음수 정수를 입력하세요.",
            }.get(last, "값의 타입과 기준 간 연결을 확인하세요.")
            locations.append((path or "정책표 전체") + ": " + hint)
        raise PolicyValidationError(
            f"정책표의 타입·단위·참조·확인 상태를 확인하세요: {exc.error_count()}개 오류. "
            f"위치(목록은 0부터): {', '.join(locations)}"
        ) from None
    if allowed_condition_ids is not None:
        ids = {condition.id for condition in [*policy.conditions, *policy.pending_conditions]}
        if not ids <= set(allowed_condition_ids):
            raise PolicyValidationError("명칭 사전에 없는 조건 ID가 있습니다.")
    return policy
