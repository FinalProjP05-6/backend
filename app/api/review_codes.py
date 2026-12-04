"""Review reason codes for the HR list (#108): why a document needs HR, from its 규정 검사 result.

The FE groups the 검토 필요 tab by these codes instead of its own rules, so the list and the BE's
judgement cannot drift apart. Codes only summarize condition_results and the reading; they decide
nothing and never change a status or an amount.

Condition ids are the tuition policy's (policies/examples/tuition_automatic_v*). A condition not
listed here still shows up: fail as POLICY_VIOLATION, review as OTHER_REVIEW. A new program adds its
condition ids here.
"""
from typing import Any

DOC_TYPE_UNKNOWN = "DOC_TYPE_UNKNOWN"
FIELD_UNREADABLE = "FIELD_UNREADABLE"
AMOUNT_UNREADABLE = "AMOUNT_UNREADABLE"
AMOUNT_MISMATCH = "AMOUNT_MISMATCH"
APPLICATION_MISMATCH = "APPLICATION_MISMATCH"
POLICY_VIOLATION = "POLICY_VIOLATION"
AI_PENDING = "AI_PENDING"
OTHER_REVIEW = "OTHER_REVIEW"

# Fixed order, so the FE gets the same list for the same result.
ORDER = (POLICY_VIOLATION, DOC_TYPE_UNKNOWN, APPLICATION_MISMATCH, AMOUNT_MISMATCH, AMOUNT_UNREADABLE,
         FIELD_UNREADABLE, AI_PENDING, OTHER_REVIEW)

# condition_id -> (code when review, code when fail)
CONDITIONS: dict[str, tuple[str, str]] = {
    "document_kind": (DOC_TYPE_UNKNOWN, DOC_TYPE_UNKNOWN),
    # 신청값·학교 명부와 문서를 맞춰 보는 조건(#93)
    "term_regular": (APPLICATION_MISMATCH, APPLICATION_MISMATCH),
    "school_official": (APPLICATION_MISMATCH, APPLICATION_MISMATCH),
    "amount_match": (AMOUNT_UNREADABLE, AMOUNT_MISMATCH),
    "doc_required": (FIELD_UNREADABLE, FIELD_UNREADABLE),
}

# Field states the HR has to look at: not confirmed by the reading. not_present (a blank the document
# shows) and not_in_template (the form has no such field) are answers, not problems.
ATTENTION_STATES = frozenset({"needs_review", "conflict", "unreadable", "not_found"})


def attention_fields(fields: dict[str, Any]) -> list[dict[str, str]]:
    return [{"field": name, "status": f["status"]} for name, f in fields.items()
            if isinstance(f, dict) and f.get("status") in ATTENTION_STATES]


def review_codes(*, document_type: str | None, condition_results: list[dict[str, Any]],
                 pending_condition_ids: list[str], decision_errors: list[dict[str, Any]]) -> list[str]:
    codes = set()
    if document_type == "unknown":
        codes.add(DOC_TYPE_UNKNOWN)
    for r in condition_results:
        status = r.get("status")
        if status not in ("review", "fail"):
            continue
        if status == "fail":
            codes.add(POLICY_VIOLATION)
        mapped = CONDITIONS.get(r.get("condition_id"))
        if mapped is not None:
            codes.add(mapped[0] if status == "review" else mapped[1])
        elif status == "review":
            codes.add(OTHER_REVIEW)
    # Jev judgement not made yet (unreviewed excerpt, held) or a call error: HR decides without it.
    if pending_condition_ids or decision_errors:
        codes.add(AI_PENDING)
    return [c for c in ORDER if c in codes]
