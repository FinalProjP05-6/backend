"""현업 작성용 정책표 검증. 원문 읽기·실행 정책 변환·규정 판단과 분리한다."""

from collections.abc import Collection, Mapping
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .errors import PolicyValidationError
from .schemas import Identifier, Scalar


class AuthoringModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class AuthoringSetting(AuthoringModel):
    """기술적인 검사식 대신 이름·값·단위·근거 설명으로 기준을 관리한다."""

    name: Identifier = Field(alias="항목")
    kind: Literal["금액", "정수", "여부", "문구", "목록"] = Field(alias="값_종류")
    value: Scalar | list[Scalar] | None = Field(alias="값")
    unit: Identifier | None = Field(alias="단위")
    confirmation: Literal["원문확인", "현업확인필요"] = Field(alias="확인_상태")
    description: Identifier = Field(alias="설명")

    @model_validator(mode="after")
    def validate_setting(self):
        if self.value is None:
            if self.confirmation != "현업확인필요":
                raise ValueError("미확보 값은 현업확인필요로 표시해야 합니다.")
            return self
        if self.kind in {"금액", "정수"}:
            if type(self.value) is not int or self.value < 0 or self.unit is None:
                raise ValueError("금액·정수 기준은 비음수 정수와 단위가 필요합니다.")
        elif self.kind == "여부":
            if type(self.value) is not bool:
                raise ValueError("여부 기준은 true 또는 false로 작성해야 합니다.")
        elif self.kind == "문구":
            if type(self.value) is not str or not self.value.strip():
                raise ValueError("문구 기준은 빈 값이 아닌 문자열이어야 합니다.")
        elif self.kind == "목록":
            if not isinstance(self.value, list) or not self.value or any(
                type(item) is not str or not item.strip() for item in self.value
            ):
                raise ValueError("목록 기준은 비어 있지 않은 문자열 목록이어야 합니다.")
        return self


class AuthoringSection(AuthoringModel):
    name: Identifier = Field(alias="구분")
    source: Identifier = Field(alias="근거")
    settings: list[AuthoringSetting] = Field(alias="설정", min_length=1)

    @model_validator(mode="after")
    def validate_names(self):
        names = [setting.name for setting in self.settings]
        if len(names) != len(set(names)):
            raise ValueError("같은 구분 안의 항목 이름은 중복할 수 없습니다.")
        return self


class AuthoringSource(AuthoringModel):
    filename: Identifier = Field(alias="파일명")
    sha256: str = Field(alias="원본_SHA256", pattern=r"^[a-f0-9]{64}$")
    section: Identifier = Field(alias="문서_내_위치")
    revision_date: Identifier | None = Field(alias="원문_개정일")
    effective_date: Identifier | None = Field(alias="전체_시행일")


class PreviousReference(AuthoringModel):
    path: Identifier = Field(alias="보존_파일")
    repository: Identifier = Field(alias="RAG_리포지토리")
    commit: str = Field(alias="확인한_커밋", pattern=r"^[a-f0-9]{40}$")
    version: Identifier = Field(alias="기존_RAG_버전")
    notice: Identifier = Field(alias="주의")


class AuthoringCondition(AuthoringModel):
    id: Identifier
    name: Identifier = Field(alias="표시명")
    source_sections: list[Identifier] = Field(alias="관련_구분")
    status: Literal["원문확인", "부분확인", "원문근거없음"] = Field(alias="원문_대조")
    note: Identifier = Field(alias="설명")


class AuthoringPolicy(AuthoringModel):
    schema_version: Literal["rule-policy-authoring-v1-draft"] = Field(alias="문서_형식")
    name: Identifier = Field(alias="정책명")
    program_code: Identifier = Field(alias="지원_종류")
    policy_version: Identifier | None = Field(alias="적용_규정_버전")
    review_status: Literal["초안", "검토완료"] = Field(alias="검토_상태")
    execution_enabled: bool = Field(alias="자동_실행")
    source: AuthoringSource = Field(alias="원문")
    previous_reference: PreviousReference | None = Field(default=None, alias="이전_참조")
    sections: list[AuthoringSection] = Field(alias="기준", min_length=1)
    conditions: list[AuthoringCondition] = Field(min_length=1)
    open_questions: list[Identifier] = Field(alias="확인_필요")

    @model_validator(mode="after")
    def validate_references(self):
        if self.execution_enabled:
            raise ValueError("현업 작성용 정책표는 실행 정책이 아니므로 자동 실행할 수 없습니다.")
        names = [section.name for section in self.sections]
        ids = [condition.id for condition in self.conditions]
        if len(names) != len(set(names)) or len(ids) != len(set(ids)):
            raise ValueError("구분 이름과 조건 ID는 각각 중복할 수 없습니다.")
        if any(not set(condition.source_sections) <= set(names) for condition in self.conditions):
            raise ValueError("조건이 존재하지 않는 기준 구분을 참조합니다.")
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
        aliases = {
            field.alias or name
            for model in (AuthoringPolicy, AuthoringSection, AuthoringSetting,
                          AuthoringSource, PreviousReference, AuthoringCondition)
            for name, field in model.model_fields.items()
        }
        locations = []
        for error in exc.errors(include_input=False, include_context=False, include_url=False)[:3]:
            path = ""
            for part in error["loc"]:
                if isinstance(part, int):
                    path += f"[{part}]"
                else:
                    label = part if part in aliases else "추가필드"
                    path += ("." if path else "") + label
            locations.append(path or "정책표 전체")
        raise PolicyValidationError(
            f"정책표의 타입·단위·참조·확인 상태를 확인하세요: {exc.error_count()}개 오류. "
            f"위치(목록은 0부터): {', '.join(locations)}"
        ) from None
    if allowed_condition_ids is not None:
        if not {condition.id for condition in policy.conditions} <= set(allowed_condition_ids):
            raise PolicyValidationError("명칭 사전에 없는 조건 ID가 있습니다.")
    return policy
