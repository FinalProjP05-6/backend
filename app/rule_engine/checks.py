"""전달받은 값만 사용하는 공통 검사 블록. I/O·정규화·AI 판정을 수행하지 않는다."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from .policy_schemas import (
    AllowedValuesCheck, CheckBlock, EqualsCheck, LimitCheck, NoDuplicateCheck, RequiredCheck, CompareCheck,
)
from .schemas import EvidenceRef, Scalar, Value


@dataclass(frozen=True)
class BlockResult:
    status: Literal["pass", "fail", "review"]
    reason: str
    evidence_refs: tuple[EvidenceRef, ...]


def _value_fields(block: CheckBlock) -> tuple[str, ...]:
    """YAML에서 참조한 fact 키를 반환한다. 점을 포함한 키도 문자열 그대로 조회한다."""
    if isinstance(block, RequiredCheck):
        return block.fields
    if isinstance(block, EqualsCheck):
        return (block.left, block.right)
    if isinstance(block, (AllowedValuesCheck, LimitCheck, CompareCheck)):
        return (block.field,)
    if isinstance(block, NoDuplicateCheck):
        return (block.flag_field,)
    raise TypeError("지원하지 않는 검사 블록입니다.")


def referenced_fields(block: CheckBlock) -> tuple[str, ...]:
    return tuple(dict.fromkeys((*_value_fields(block), *(match.field for match in block.when))))


def collect_evidence(values: tuple[Value[Scalar] | None, ...]) -> tuple[EvidenceRef, ...]:
    """문서·추출 실행·증빙 ID가 모두 같은 참조만 중복 제거한다."""
    refs = {}
    for value in values:
        if value is not None:
            for ref in value.evidence_refs:
                refs.setdefault((ref.document_id, ref.extraction_run_id, ref.evidence_id), ref)
    return tuple(ref.model_copy(deep=True) for ref in refs.values())


def evaluate_block(block: CheckBlock, facts: Mapping[str, Value[Scalar]]) -> BlockResult:
    """확보된 값만 비교하며 불확실한 후보·타입을 정상 값으로 강제 변환하지 않는다."""
    values = tuple(facts.get(key) for key in _value_fields(block))
    evidence = collect_evidence(tuple(facts.get(key) for key in referenced_fields(block)))

    def result(status, reason):
        # 원본 값과 자유 입력 사유는 결과 문구에 삽입하지 않는다.
        return BlockResult(status, reason, evidence)

    matches = [(match, facts.get(match.field)) for match in block.when]
    if any(value is not None and value.state == "available" and type(value.value) is type(match.equals)
           and value.value != match.equals
           and not (type(value.value) is str and not value.value.strip())
           for match, value in matches):
        return result("pass", "현재 대상에 적용하지 않는 검사 기준입니다.")
    if any(value is None or value.state != "available" or type(value.value) is not type(match.equals)
           or (type(value.value) is str and not value.value.strip())
           for match, value in matches):
        return result("review", "검사 기준의 적용 대상을 확정할 수 없습니다.")

    if isinstance(block, RequiredCheck):
        if any(value is not None and value.state == "not_present" for value in values):
            return result("fail", "필수값의 미기재가 확인되었습니다.")
        if any(value is None or value.state != "available" for value in values):
            return result("review", "필수값을 확정할 수 없어 확인이 필요합니다.")
        if any(type(value.value) is str and not value.value.strip() for value in values):
            return result("review", "빈 문자열은 확보된 필수값으로 사용할 수 없습니다.")
        return result("pass", "필수값이 확보되었습니다.")

    if any(value is None or value.state != "available" for value in values):
        return result("review", "비교에 필요한 값이 없거나 불확실합니다.")
    raw = tuple(value.value for value in values)
    if any(type(value) is str and not value.strip() for value in raw):
        return result("review", "빈 문자열은 비교값으로 사용할 수 없습니다.")

    if isinstance(block, EqualsCheck):
        if type(raw[0]) is not type(raw[1]):
            return result("review", "비교값의 타입이 달라 확인이 필요합니다.")
        if raw[0] == raw[1]:
            return result("pass", "두 값이 일치합니다.")
        return result(block.on_miss, block.miss_reason or ("두 값이 일치하지 않아 확인이 필요합니다."
                      if block.on_miss == "review" else "두 값이 일치하지 않습니다."))

    if isinstance(block, AllowedValuesCheck):
        same_type = tuple(value for value in block.values if type(value) is type(raw[0]))
        if not same_type:
            return result("review", "입력값과 허용값의 타입이 달라 확인이 필요합니다.")
        if raw[0] in same_type:
            return result("pass", "명시한 허용값에 해당합니다.")
        return result(block.on_miss, block.miss_reason or ("입력에 적용할 기준을 확인해야 합니다."
                      if block.on_miss == "review" else "명시한 허용값에 해당하지 않습니다."))

    if isinstance(block, LimitCheck):
        if block.maximum is None:
            return result("review", "한도 기준이 확정되지 않았습니다.")
        if type(raw[0]) is not int or raw[0] < 0:
            return result("review", "한도 비교에는 비음수 정수가 필요합니다.")
        if raw[0] <= block.maximum:
            return result("pass", "명시한 한도 이내입니다.")
        return result("fail", "명시한 한도를 초과했습니다.")

    if isinstance(block, CompareCheck):
        if block.threshold is None or type(raw[0]) is not int or raw[0] < 0:
            return result("review", "비교 기준 또는 비음수 정수 입력을 확정할 수 없습니다.")
        comparisons = {"lt": raw[0] < block.threshold, "lte": raw[0] <= block.threshold,
                       "gt": raw[0] > block.threshold, "gte": raw[0] >= block.threshold}
        return result("pass", "명시된 수치 조건을 충족합니다.") if comparisons[block.operator] else result("fail", "명시된 수치 조건을 위반했습니다.")
    if isinstance(block, NoDuplicateCheck):
        if type(raw[0]) is not bool:
            return result("review", "중복 조회 결과는 불리언으로 확보해야 합니다.")
        if raw[0]:
            return result("fail", "지정한 조회 범위에 중복이 있습니다.")
        return result("pass", "지정한 조회 범위에 중복이 없습니다.")
    raise TypeError("지원하지 않는 검사 블록입니다.")
