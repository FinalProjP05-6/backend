"""실행 정책의 구조와 참조를 검증하는 불변 모델. 검사 블록 실행은 후속 구현한다."""

from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from .schemas import Identifier, Scalar, SourceCode


def _sequence(value):
    """YAML 목록을 불변 튜플로 바꾸되 다른 타입은 자동 변환하지 않는다."""
    if not isinstance(value, (list, tuple)):
        raise ValueError("목록 또는 튜플이 필요합니다.")
    return tuple(value)


Names = Annotated[tuple[Identifier, ...], BeforeValidator(_sequence), Field(min_length=1)]
Sources = Annotated[tuple[SourceCode, ...], BeforeValidator(_sequence), Field(min_length=1)]


class PolicyModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)


class RequiredCheck(PolicyModel):
    kind: Literal["required"]
    fields: Names


class EqualsCheck(PolicyModel):
    kind: Literal["equals"]
    left: Identifier
    right: Identifier


class AllowedValuesCheck(PolicyModel):
    kind: Literal["allowed_values"]
    field: Identifier
    values: Annotated[tuple[Scalar, ...], BeforeValidator(_sequence), Field(min_length=1)]


class LimitCheck(PolicyModel):
    kind: Literal["limit"]
    field: Identifier
    maximum: Annotated[int, Field(ge=0)] | None


class NoDuplicateCheck(PolicyModel):
    kind: Literal["no_duplicate"]
    # 조회 범위에 맞는 중복 존재 여부를 워커가 불리언 fact로 전달한다.
    flag_field: Identifier


CheckBlock = Annotated[
    RequiredCheck | EqualsCheck | AllowedValuesCheck | LimitCheck | NoDuplicateCheck,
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
        if self.configuration_status == "confirmed":
            if self.method != "jev" and not self.checks:
                raise ValueError("확정된 코드 조건에는 검사 블록이 필요합니다.")
            if any(isinstance(block, LimitCheck) and block.maximum is None for block in self.checks):
                raise ValueError("미확정 한도를 확정된 조건으로 표시할 수 없습니다.")
        return self


class PolicyDefinition(PolicyModel):
    schema_version: Literal["rule-policy-v1-draft"]
    program_code: Identifier
    policy_version: Identifier
    approval_status: Literal["draft", "confirmed"]
    execution_enabled: bool
    clauses: Annotated[tuple[PolicyClause, ...], BeforeValidator(_sequence), Field(min_length=1)]
    conditions: Annotated[tuple[PolicyCondition, ...], BeforeValidator(_sequence), Field(min_length=1)]

    @model_validator(mode="after")
    def validate_references(self):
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
        return self
