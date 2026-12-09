"""HR corrections of a reading (#138): validation, the job hash and how the review-worker lays them over.

A correction never edits the saved extraction result. The review-worker copies `review.fields` and
replaces each corrected field with the HR value (status extracted, method hr_correction), keeping the
field's evidence references so the HR screen and Decision AI still point at the same source lines.
Values are typed by the field's value_type, so a corrected amount stays an integer for the Rule Engine.
"""
import copy
import re
from datetime import date
from typing import Any

from app.worker.bundle import canonical_sha256

CORRECTION_METHOD = "hr_correction"
CORRECTION_REASON = "HR이 확인·수정한 값입니다."
MAX_FIELDS = 30
MAX_TEXT = 200
MAX_AMOUNT = 100_000_000_000  # KRW, far above any benefit
_YYMMDD = re.compile(r"^\d{6}$")


class CorrectionError(ValueError):
    """A correction the API refuses. `code` is the API error code; the message never quotes the value."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _is_int(value: Any) -> bool:
    return type(value) is int  # bool is not a number here


def normalize(field_id: str, field: dict[str, Any], value: Any) -> Any:
    """The value as the Rule Engine reads it for this field, or CorrectionError."""
    kind = field.get("value_type")
    bad = CorrectionError("CORRECTION_VALUE_INVALID", f"{field_id}: 이 칸의 형식에 맞지 않는 값입니다.")
    if kind == "money":
        if not _is_int(value) or not 0 <= value <= MAX_AMOUNT:
            raise bad
        return value
    if kind == "year":
        if not _is_int(value) or not 1900 <= value <= 2100:
            raise bad
        return value
    if kind == "semester":
        if _is_int(value) and 1 <= value <= 4:
            return value
        raise bad
    if kind == "date":
        if not isinstance(value, str):
            raise bad
        try:
            return date.fromisoformat(value.strip()).isoformat()
        except ValueError:
            raise bad from None
    if kind == "birth_date_yymmdd":
        if not isinstance(value, str) or not _YYMMDD.match(value.strip()):
            raise bad
        return value.strip()
    # text, name, school_name and anything else: a short non-empty string.
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > MAX_TEXT:
        raise bad
    return value.strip()


def merge(review_fields: dict[str, Any], previous: dict[str, Any], edit: dict[str, Any]
          ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The corrected fields after this edit, and what it changed.

    `previous` is the latest correction of the same extraction result ({} if none). In `edit`, a value
    sets the field and null takes the correction back (the reading as extracted counts again)."""
    if not isinstance(edit, dict) or not edit:
        raise CorrectionError("CORRECTION_EMPTY", "고칠 칸이 없습니다.")
    if len(edit) > MAX_FIELDS:
        raise CorrectionError("CORRECTION_TOO_MANY", f"한 번에 {MAX_FIELDS}개 칸까지 고칠 수 있습니다.")
    merged = dict(previous)
    changes = []
    for field_id, value in edit.items():
        field = review_fields.get(field_id)
        if not isinstance(field, dict):
            raise CorrectionError("CORRECTION_FIELD_UNKNOWN", f"{field_id}: 판독 결과에 없는 칸입니다.")
        extracted = field.get("normalized_value")
        before = merged.get(field_id, extracted)
        if value is None:
            # Take the correction back. Nothing to take back: no change.
            if field_id in merged:
                del merged[field_id]
                changes.append({"field": field_id, "before": before, "after": extracted, "action": "reverted"})
            continue
        after = normalize(field_id, field, value)
        if field_id in merged and merged[field_id] == after:
            continue
        merged[field_id] = after
        # The same value as read is still a change: HR confirmed a value the reading was not sure of.
        changes.append({"field": field_id, "before": before, "after": after,
                        "action": "confirmed" if field_id not in previous and after == extracted else "corrected"})
    if not changes:
        raise CorrectionError("CORRECTION_NO_CHANGE", "이미 같은 값으로 반영돼 있습니다.")
    return merged, changes


def input_sha256(bundle_sha256: str, fields: dict[str, Any]) -> str:
    """The review job's input hash for a correction. No corrected field left: the reading's own hash,
    so the job reuses the result computed for the reading as extracted."""
    if not fields:
        return bundle_sha256
    return canonical_sha256({"bundle_sha256": bundle_sha256, "corrections": fields})


def apply(review: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
    """A copy of `review` with the corrected fields. The saved review is not touched."""
    out = copy.deepcopy(review)
    for field_id, value in fields.items():
        field = out["fields"].get(field_id)
        if not isinstance(field, dict):
            continue  # validated at save time against the same extraction result
        field.update(status="extracted", raw_value=str(value), normalized_value=value,
                     reason=CORRECTION_REASON, method=CORRECTION_METHOD, corrected=True)
        field.pop("candidates", None)
    return out
