"""Document AI 필드의 확보 상태를 기존 Rule Engine 값 모델로 옮긴다."""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from .errors import RuleEngineError
from .schemas import DocumentRef, EvidenceRef, Identifier, Scalar, Value, ValueState


class DocumentValueError(RuleEngineError, ValueError):
    """잘못된 추출 필드의 계약 오류. 미기재·규정 위반·신청자 반려가 아니다."""


DocumentStatus = Literal[
    "extracted", "not_found", "needs_review", "conflict",
    "not_present", "unreadable", "not_in_template",
]

_STATES: Mapping[DocumentStatus, ValueState] = MappingProxyType({
    "extracted": "available",
    "not_found": "unavailable",
    "needs_review": "needs_review",
    "conflict": "conflict",
    "not_present": "not_present",
    "unreadable": "unreadable",
    "not_in_template": "not_in_template",
})


class _DocumentField(BaseModel):
    """필요한 필드만 검증한다. 원본·보완 후보 등 추가 메타데이터는 호출자가 보관한다."""

    model_config = ConfigDict(extra="ignore", strict=True, allow_inf_nan=False)

    status: DocumentStatus
    normalized_value: Scalar | None
    reason: str
    method: Identifier
    evidence_refs: list[Identifier]


def to_rule_value(field: Mapping[str, object], *, document: DocumentRef) -> Value[Scalar]:
    """단일 추출·검토 필드를 변환한다. I/O·OCR·정규화·규정 검사는 하지 않는다.

    document는 해당 필드의 원본 문서·추출 실행 참조다. 이 함수가 문서 ID나
    근거의 실재 여부를 조회하지 않으므로 워커가 원본과의 연결을 검증해야 한다.
    불확실한 후보는 그대로 유지하며 계산 가능 여부는 후속 엔진에서 판단한다.
    """
    if not isinstance(field, Mapping) or not isinstance(document, DocumentRef):
        raise DocumentValueError("추출 필드와 검증된 문서 참조를 전달해야 합니다.")
    try:
        source = _DocumentField.model_validate(dict(field))
        # 정상 추출의 빈 사유는 실제 생산자 출력이다. 관찰 근거를 만들어내지 않고
        # 원본 사유가 비어 있다는 변환 설명만 추가하며 원본 필드는 그대로 보관한다.
        reason = source.reason
        if source.status == "extracted" and reason == "":
            reason = "Document AI 추출 후보입니다. 원본 필드의 reason은 비어 있습니다."
        return Value[Scalar](
            state=_STATES[source.status], value=source.normalized_value,
            reason=reason, method=source.method,
            evidence_refs=[
                EvidenceRef(
                    document_id=document.document_id,
                    extraction_run_id=document.extraction_run_id,
                    evidence_id=evidence_id,
                )
                for evidence_id in source.evidence_refs
            ],
        )
    except ValidationError:
        # 검증 예외의 입력 원문이나 개인정보를 호출 경계의 오류 문구에 노출하지 않는다.
        raise DocumentValueError("추출 필드의 구조·값 타입 또는 확보 상태 조합이 올바르지 않습니다.") from None
