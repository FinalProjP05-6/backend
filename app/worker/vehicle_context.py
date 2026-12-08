"""자동차등록증(VEHICLE, #127) Decision AI 요청 문맥 준비.

decision-ai docs/common-decision-contract.md의 차량 C1~C6 입력을 만든다. 문서의 scenario_id로 고르며
지원 종류(program_code)로 분기하지 않는다. 판단은 하지 않는다(값 대조 결과는 확인 여부 boolean만).

- C1 document_kind: Document AI 문서 종류 근거(classification.evidence_refs) 중 승인된 줄. 소유자·번호·
  생년월일 값 줄은 decision-ai가 다시 뺀다.
- C3·C2·C4·C5: 소유자 칸 값 줄(owner_name.value_evidence_refs) 중 승인된 줄.
- C6 readability: 차량번호·소유자·발급일 세 칸만 자른 이미지 영역(검토·승인은 호출자 몫).
- HR 표현·생년월일 대조·배우자(enrich): 생년월일 앞 6자리는 BE에서 비교하고 확인 여부만 넘긴다.
  값은 요청에도, 저장 기록에도 넣지 않는다.
"""

from __future__ import annotations

import re
from typing import Any

from app.worker.hr_profiles import HrProfile

SCENARIO_ID = "vehicle_registration"
TEXT_CONDITIONS = frozenset({"document_kind", "ownership_type", "owner_match", "co_owner_match", "current_owner"})
IMAGE_CONDITIONS = frozenset({"readability"})
OWNER_CONDITIONS = frozenset({"ownership_type", "owner_match", "co_owner_match", "current_owner"})
# C6 대상 칸(decision-ai #92 계약: 세 칸 모두 위치가 있어야 채점).
READABILITY_FIELDS = ("vehicle_registration_number", "owner_name", "issue_date")
# 크롭 영역 안이면 대상 칸과 겹쳐도 항상 가리는 식별 값 줄(차대번호·생년월일)과 식별 문구.
IDENTIFYING_FIELDS = ("vehicle_identification_number", "owner_birth_date", "co_owner_birth_date")
PRIVATE_LINE = re.compile(r"주민|생년|법인등록번호|\d{6}\s*[-–]\s*[\d*]|IDENTIFIER_REDACTED")
# BE가 HR 정보와 대조하는 값(생년월일 앞 6자리). 대조 후에는 Decision AI로 넘기는 문서 묶음에서 값을 비운다(#135).
# 근거 참조는 남긴다: decision-ai가 그 줄을 문서 종류(C1) 발췌에서 빼는 데 쓴다.
CALLER_ONLY_FIELDS = ("owner_birth_date", "co_owner_birth_date")
# 등록원부의 현재 소유 판단(C5)에 쓰는 소유자·소유 이력 줄.
OWNERSHIP_LINE = re.compile(r"소유자|소유권|최종소유|이전등록|신규등록")
TITLE = re.compile(r"자동차등록(?:증|원부)|등록증|원부|계약서|증권|면허증")
PADDING = 8


def is_vehicle(bundle: dict) -> bool:
    return bundle["extraction"].get("scenario_id") == SCENARIO_ID


def provider_bundle(bundle: dict) -> dict:
    """Decision AI에 넘길 문서 묶음. 차량 문서면 대조 전용 값(생년월일)을 비운 복사본, 아니면 그대로."""
    if not is_vehicle(bundle):
        return bundle
    import copy
    out = copy.deepcopy(bundle)
    for layer in ("extraction", "review"):
        for name in CALLER_ONLY_FIELDS:
            field = (out.get(layer) or {}).get("fields", {}).get(name)
            if isinstance(field, dict):
                field.update(raw_value=None, normalized_value=None)
                field.pop("candidates", None)
                # Document AI 검토 단계는 정규화 결과의 사본(normalization)에도 값을 둔다(#136 리뷰).
                if isinstance(field.get("normalization"), dict):
                    field["normalization"] = {k: v for k, v in field["normalization"].items()
                                              if k not in ("raw_value", "normalized_value", "value", "candidates")}
    return out


def _identity(extraction):
    return {key: extraction[key] for key in ("document_id", "extraction_run_id")}


def _field(extraction, name) -> dict:
    field = extraction.get("fields", {}).get(name)
    return field if isinstance(field, dict) else {}


def _value_refs(field) -> list[str]:
    return list(field.get("value_evidence_refs") or field.get("evidence_refs") or [])


def text_context(condition_id: str, bundle: dict, approval) -> dict[str, Any]:
    """승인된 근거 줄 범위 안에서 조건별 발췌를 고른다. 승인이 없으면 빈 문맥(decision-ai가 보류)."""
    if condition_id not in TEXT_CONDITIONS or approval is None:
        return {}
    extraction = bundle["extraction"]
    owned = {e["id"]: e for e in extraction.get("evidence", []) if e.get("document_id") == extraction["document_id"]}
    allowed = [ref for ref in approval.evidence_ids if ref in owned]
    if condition_id == "document_kind":
        # Document AI 문서 종류 근거 줄과 제목처럼 보이는 줄. 값 줄은 decision-ai가 다시 뺀다.
        wanted = set((extraction.get("classification") or {}).get("evidence_refs") or [])
        refs = [ref for ref in allowed
                if ref in wanted or TITLE.search(re.sub(r"\s+", "", owned[ref].get("text", "")))]
    else:
        wanted = set(_value_refs(_field(extraction, "owner_name")))
        refs = [ref for ref in allowed if ref in wanted]
        if condition_id == "current_owner" and not refs:
            # 등록원부는 Document AI가 owner_name을 채우지 않는다(원부 추출 미지원). 승인 범위에서 소유자·이력
            # 줄만 고르고 식별정보 줄은 뺀다. 고를 줄이 없으면 비워 두어 decision-ai가 보류한다(#135·#136 리뷰).
            identifiers = {ref for name in IDENTIFYING_FIELDS for ref in _value_refs(_field(extraction, name))}
            refs = [ref for ref in allowed if ref not in identifiers
                    and not owned[ref].get("privacy_redacted")
                    and OWNERSHIP_LINE.search(re.sub(r"\s+", "", owned[ref].get("text", "")))
                    and not PRIVATE_LINE.search(re.sub(r"\s+", "", owned[ref].get("text", "")))]
    context = {
        "evidence_refs": [{**_identity(extraction), "evidence_id": ref} for ref in refs[:48]],
        "readability": approval.readability,
        "text_origin": approval.text_origin,
        "external_text_reviewed": approval.external_text_reviewed,
    }
    if condition_id == "document_kind":
        title = next((owned[ref]["text"] for ref in refs if TITLE.search(re.sub(r"\s+", "", owned[ref]["text"]))), "")
        context["title"] = title[:300]
    return context


def readability_region(bundle: dict, size: tuple[int, int]) -> dict | None:
    """세 대상 칸을 모두 담는 한 페이지의 사각형과 가릴 식별 줄. 하나라도 위치를 못 찾으면 None."""
    from app.worker.readability_regions import _box

    extraction = bundle["extraction"]
    owned = {e["id"]: e for e in extraction.get("evidence", []) if e.get("document_id") == extraction["document_id"]}
    targets, boxes, page = [], [], None
    for name in READABILITY_FIELDS:
        refs = _value_refs(_field(extraction, name))
        if not refs or any(ref not in owned for ref in refs):
            return None
        for ref in refs:
            entry = owned[ref]
            page = entry.get("page") if page is None else page
            box = _box(entry, size, page) if type(page) is int and entry.get("page") == page else None
            if box is None:
                return None
            targets.append(ref)
            boxes.append(box)
    width, height = size
    region = [max(0, min(b[0] for b in boxes) - PADDING), max(0, min(b[1] for b in boxes) - PADDING),
              min(width, max(b[2] for b in boxes) + PADDING), min(height, max(b[3] for b in boxes) + PADDING)]
    # 세 대상 칸의 값과 라벨만 보인다. 영역 안의 다른 줄(주소·차대번호·생년월일 등)은 가린다(#135).
    keep = set(targets) | {ref for name in READABILITY_FIELDS
                           for ref in _field(extraction, name).get("label_evidence_refs") or []}
    # 식별정보 줄은 대상 칸과 겹쳐도 항상 가리고, 위치를 모르면 이미지를 만들지 않는다(#136 리뷰).
    # 대상 칸을 일부 덮어 판독 점수가 낮아지면 HR 확인으로 가므로 안전한 쪽이다.
    private = {ref for name in IDENTIFYING_FIELDS for ref in _value_refs(_field(extraction, name))}
    private |= {ref for ref, entry in owned.items() if entry.get("privacy_redacted")
                or PRIVATE_LINE.search(re.sub(r"\s+", "", entry.get("text", "")))}

    def overlaps(a, b):
        return max(a[0], b[0]) < min(a[2], b[2]) and max(a[1], b[1]) < min(a[3], b[3])

    redactions = []
    for ref in sorted(set(owned) - keep):
        entry = owned[ref]
        if entry.get("page") != page:
            continue
        box = _box(entry, size, page)
        if box is None:
            if ref in private:
                return None  # 가려야 할 식별정보 줄의 위치를 모르면 이미지를 만들지 않는다.
            continue  # 그 밖의 줄은 위치를 모르면 건너뛴다(먼 줄 하나로 크롭 전체를 포기하지 않음).
        if not overlaps(box, region):
            continue
        # 식별정보가 아닌 줄이 대상 칸과 겹치면 같은 칸의 다른 판독일 수 있어 대상 값을 덮지 않게 남긴다.
        if ref in private or not any(overlaps(box, target) for target in boxes):
            redactions.append(box)
    return {"evidence_ids": list(dict.fromkeys(targets)), "page": page, "render_size": [width, height],
            "region": region, "redactions": redactions}


# --- HR 표현과 독립 식별(생년월일) ---------------------------------------------------------------

def _same_name(observed: str, reference: str) -> bool:
    return re.sub(r"\s+", "", observed).casefold() == re.sub(r"\s+", "", reference).casefold()


def _owners(bundle) -> list[str]:
    owner = _field(bundle["extraction"], "owner_name")
    return [str(o.get("normalized_name") or "") for o in owner.get("observed_owners") or [] if isinstance(o, dict)]


def _birth(bundle, name) -> str | None:
    """원본·검토 모두 확정된 같은 앞 6자리만 쓴다. 확인 필요·가림은 대조하지 않는다."""
    values = []
    for layer in (bundle["extraction"], bundle["review"]):
        field = _field(layer, name)
        value = field.get("normalized_value")
        if field.get("status") != "extracted" or not isinstance(value, str) or not re.fullmatch(r"\d{6}", value):
            return None
        values.append(value)
    return values[0] if values[0] == values[1] else None


# 관측 소유자 순서와 생년월일 필드: 소유자 칸(0번)은 owner_birth_date, 공동소유자(1번)는 co_owner_birth_date.
_BIRTH_FIELD = {0: "owner_birth_date", 1: "co_owner_birth_date"}


def _corroborated(bundle, index: int | None, birth: str | None) -> bool:
    if index is None or birth is None or index not in _BIRTH_FIELD:
        return False
    observed = _birth(bundle, _BIRTH_FIELD[index])
    return observed is not None and observed == birth


def identity_summary(bundle: dict, hr: HrProfile | None) -> dict[str, Any]:
    """대조 결과(확인 여부·위치)만. 이름·생년월일 값은 담지 않는다. 저장 기록과 요청 문맥이 같은 값을 쓴다."""
    owners = _owners(bundle)
    if hr is None:
        return {"hr_profile": "not_found", "applicant_index": None, "co_owner_index": None,
                "applicant_corroborated": False, "spouse_corroborated": False}
    matches = [i for i, name in enumerate(owners) if hr.name and _same_name(name, hr.name)]
    # 신청 직원 위치는 정확히 같은 이름 하나일 때만. 로마자 순서 차이 등은 위치를 정하지 않는다(HR 확인).
    applicant = matches[0] if len(matches) == 1 else (0 if len(owners) == 1 else None)
    co_owner = (1 - applicant) if len(owners) == 2 and applicant in (0, 1) else None
    return {
        "hr_profile": hr.source,
        "applicant_index": applicant,
        "co_owner_index": co_owner,
        "applicant_corroborated": _corroborated(bundle, applicant, hr.birth_yymmdd),
        "spouse_corroborated": bool(hr.spouse_registered) and _corroborated(bundle, co_owner, hr.spouse_birth_yymmdd),
    }


def enrich(condition_id: str, context: dict, *, bundle: dict, hr: HrProfile | None,
           prior: dict[str, dict]) -> dict:
    """HR 표현·대조 결과·앞선 조건 결과를 더한다. HR 정보가 없으면 표현을 넣지 않아 decision-ai가 보류한다."""
    if not is_vehicle(bundle):
        return context
    context = {**context, **prior}
    if condition_id not in {"owner_match", "co_owner_match", "current_owner"} or hr is None:
        return context
    summary = identity_summary(bundle, hr)
    context.update(applicant_reference=hr.name, reference_verified=hr.reference_verified,
                   identity_corroboration_reviewed=summary["applicant_corroborated"])
    if condition_id == "co_owner_match":
        context.update(spouse_registered=hr.spouse_registered,
                       identity_corroboration_reviewed=summary["spouse_corroborated"],
                       co_owner_index=summary["co_owner_index"])
        if hr.spouse_name:
            context["spouse_reference"] = hr.spouse_name
    return context
