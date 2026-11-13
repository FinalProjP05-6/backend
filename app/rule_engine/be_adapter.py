"""Rule Engine 오류를 기존 BE 큐·API 계약에 맞추는 명시적 변환 경계."""

from dataclasses import dataclass
from typing import Literal, TypedDict

from app import error_codes as be_error_codes

from .errors import ERROR_CATALOG, ErrorInfo, describe_policy_error


class QueueFailure(TypedDict):
    error: str
    code: str
    retryable: bool


class ProcessingError(TypedDict):
    code: str
    category: Literal["input", "system"]


def category(code: str | None) -> be_error_codes.Category:
    """신규 규칙 오류를 먼저 분류하고 기존 오류는 BE 공통 기준에 위임한다."""
    info = ERROR_CATALOG.get(code)
    return info.category if info is not None else be_error_codes.category(code)


def retryable(code: str) -> bool:
    """BE의 미등록 코드 기본값보다 Rule Engine의 명시적 기준을 우선한다."""
    info = ERROR_CATALOG.get(code)
    return info.retryable if info is not None else be_error_codes.retryable(code)


@dataclass(frozen=True)
class BackendFailure:
    info: ErrorInfo

    def queue_kwargs(self) -> QueueFailure:
        """JobQueue.fail()에 넘길 인자. 예외 원문 대신 안전한 코드만 저장한다."""
        return {"error": self.info.code, "code": self.info.code, "retryable": self.info.retryable}

    def processing_error(self) -> ProcessingError:
        """현재 API의 ProcessingError와 같은 code/category 구조를 제공한다."""
        return {"code": self.info.code, "category": "system"}


def to_be_failure(error: Exception) -> BackendFailure:
    """워커가 정책 호출에서 잡은 예외를 변환한다. 큐·DB·API를 호출하지 않는다."""
    return BackendFailure(info=describe_policy_error(error))
