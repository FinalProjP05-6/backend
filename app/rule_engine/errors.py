"""정책 실행 오류의 코드·분류·기본 재시도 기준. BE·DB·큐에 의존하지 않는다."""

from dataclasses import dataclass
import errno
from types import MappingProxyType
from typing import Literal

ErrorCategory = Literal["config", "transient", "internal"]


@dataclass(frozen=True)
class ErrorInfo:
    code: str
    category: ErrorCategory
    retryable: bool
    message: str

    def to_result(self) -> dict:
        """규정 검사 결과와 구분되는 실행 오류 JSON을 반환한다."""
        return {
            "schema_version": "rule-error-v1-draft",
            "execution_status": "failed",
            "error": {
                "code": self.code, "category": self.category,
                "retryable": self.retryable, "message": self.message,
            },
        }


ERROR_CATALOG = MappingProxyType({
    info.code: info for info in (
        ErrorInfo("POLICY_PARSE_FAILED", "config", False, "정책 원본의 YAML 형식을 확인해야 합니다."),
        ErrorInfo("POLICY_VALIDATION_FAILED", "config", False, "정책 구조와 규정 참조를 확인해야 합니다."),
        ErrorInfo("POLICY_NOT_FOUND", "config", False, "적용할 지원 종류와 규정 버전을 확인해야 합니다."),
        ErrorInfo("POLICY_CONDITION_NOT_FOUND", "config", False, "정책의 검사 조건 구성을 확인해야 합니다."),
        ErrorInfo("POLICY_NOT_EXECUTABLE", "config", False, "실행 가능한 정책이 설정되지 않았습니다."),
        ErrorInfo("POLICY_SOURCE_NOT_FOUND", "config", False, "정책 원본이 지정한 위치에 없습니다."),
        ErrorInfo("POLICY_SOURCE_FORBIDDEN", "config", False, "정책 원본에 접근할 권한을 확인해야 합니다."),
        ErrorInfo("POLICY_SOURCE_UNAVAILABLE", "transient", True, "정책 원본을 일시적으로 읽을 수 없습니다."),
        ErrorInfo("POLICY_SOURCE_READ_FAILED", "internal", False, "정책 원본을 읽는 중 오류가 발생했습니다."),
        ErrorInfo("RULE_ENGINE_ERROR", "internal", False, "규칙 처리 중 확인이 필요한 오류가 발생했습니다."),
    )
})


class RuleEngineError(Exception):
    """규정 위반이나 신청자 반려를 뜻하지 않는 실행 오류의 기본 예외."""

    code = "RULE_ENGINE_ERROR"


class PolicyParseError(RuleEngineError, ValueError):
    """YAML 형식이 잘못됐거나 허용된 파싱 범위를 벗어난 경우."""

    code = "POLICY_PARSE_FAILED"


class PolicyValidationError(RuleEngineError, ValueError):
    """정책 스키마 또는 규정 참조가 잘못된 경우."""

    code = "POLICY_VALIDATION_FAILED"


class PolicyNotFoundError(RuleEngineError, LookupError):
    """지정한 지원 종류·버전을 찾지 못한 경우."""

    code = "POLICY_NOT_FOUND"


class PolicyConditionNotFoundError(PolicyNotFoundError):
    """정책은 있지만 요청한 조건을 찾지 못한 경우."""

    code = "POLICY_CONDITION_NOT_FOUND"


class PolicyNotExecutableError(RuleEngineError, ValueError):
    """참조용 초안 정책을 실행용으로 요청한 경우."""

    code = "POLICY_NOT_EXECUTABLE"


_TEMPORARY_ERRNOS = frozenset({
    errno.EAGAIN, errno.EWOULDBLOCK, errno.EBUSY, errno.ETIMEDOUT,
    errno.ECONNRESET, errno.ECONNREFUSED, errno.ENETUNREACH, errno.EHOSTUNREACH,
})


def describe_policy_error(error: Exception) -> ErrorInfo:
    """정책 호출 경계에서 예외를 안전한 오류 정보로 변환한다.

    파일 경로·정책 원문·공급자 메시지가 섞일 수 있는 str(error)는 응답에 넣지 않는다.
    정책 외부의 임의 I/O 오류에는 이 변환을 적용하지 않는다.
    """
    if not isinstance(error, Exception):
        raise TypeError("규정 검사 결과가 아닌 실행 예외만 전달해야 합니다.")
    if isinstance(error, RuleEngineError):
        return ERROR_CATALOG.get(error.code, ERROR_CATALOG["RULE_ENGINE_ERROR"])
    if isinstance(error, FileNotFoundError):
        return ERROR_CATALOG["POLICY_SOURCE_NOT_FOUND"]
    if isinstance(error, PermissionError):
        return ERROR_CATALOG["POLICY_SOURCE_FORBIDDEN"]
    if isinstance(error, (TimeoutError, ConnectionError)):
        return ERROR_CATALOG["POLICY_SOURCE_UNAVAILABLE"]
    if isinstance(error, OSError):
        code = "POLICY_SOURCE_UNAVAILABLE" if error.errno in _TEMPORARY_ERRNOS else "POLICY_SOURCE_READ_FAILED"
        return ERROR_CATALOG[code]
    return ERROR_CATALOG["RULE_ENGINE_ERROR"]
