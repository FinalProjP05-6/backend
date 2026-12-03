"""Draft HR sidecar validation and legacy J5 alignment. Never modifies extraction or money.

This validates transport, not financial role/geometry. An extracted source item remains the
producer's claim; it is not independent proof or approval. New item targets require a Decision
contract and cannot enter the legacy table-only J5/calculation pipeline through this module.
"""
import math
import re
from datetime import date
from typing import Any

from app.worker.bundle import canonical_sha256

ITEM_SCHEMA = "document-items-v1-draft"
HANDOFF_SCHEMA = "be-source-items-v1-draft"
STATUSES = {"extracted", "needs_review", "not_found", "unreadable", "conflict", "not_present", "not_in_template"}
ROLES = {"cost", "reduction", "direct_grant", "tax_burden", "paid", "loan", "role_unconfirmed"}
CELL_ROLES = {"item_amount":"cost", "gross_education_amount":"cost", "gross_amount":"cost",
              "scholarship_reduction":"reduction", "scholarship_amount":"reduction",
              "scholarship_direct":"direct_grant", "education_burden_amount":"tax_burden", "paid_amount":"paid"}


ITEM_PROFILE_SUFFIX = "+items-v1"
CATEGORIES = {"tuition", "student_fee", "other", "scholarship", "loan", "role_unconfirmed"}
AMOUNT_STATES = {"present", "zero", "unavailable", "unreadable", "blank", "conflict"}
PERIOD_SOURCES = {"row", "document", "unknown", "derived_from_row_month", "document_term"}
ITEM_KEYS = {"item_id", "page", "row_id", "raw_label", "canonical_label", "category", "raw_amount",
             "normalized_amount", "unit", "amount_role", "kind", "amount_state", "period", "zone",
             "status", "reason", "amount_status", "role_status", "breakdown_status", "value_evidence_refs",
             "label_evidence_refs", "evidence_refs", "origin", "method", "aggregation"}


def _text(value, *, nullable=False, nonempty=False):
    return nullable and value is None or isinstance(value, str) and (not nonempty or bool(value.strip()))


def _period_ok(period, evidence):
    if not isinstance(period, dict) or not {"payment_month", "academic_year", "semester", "source", "evidence_refs"} <= period.keys():
        return False
    year, semester, month = period["academic_year"], period["semester"], period["payment_month"]
    return (period["source"] in PERIOD_SOURCES and _refs(period["evidence_refs"], evidence)
            and (year is None or type(year) is int and 1900 <= year <= 2100)
            and (semester is None or type(semester) is int and semester in (1, 2))
            and (month is None or isinstance(month, str) and bool(re.fullmatch(r"(?:19|20)\d{2}-(?:0[1-9]|1[0-2])", month))))


def _item_shape_ok(item, evidence, pages):
    if not isinstance(item, dict) or not ITEM_KEYS <= item.keys():
        return False
    if type(item["page"]) is not int or item["page"] not in pages:
        return False
    if any(not _text(item[k], nonempty=True) for k in ("item_id", "row_id", "method")):
        return False
    if not all(_text(item[k], nullable=True) for k in ("raw_label", "canonical_label", "raw_amount")) or not _text(item["reason"]):
        return False
    if (item["category"] not in CATEGORIES or item["amount_state"] not in AMOUNT_STATES
            or item["breakdown_status"] not in ("not_applicable", "not_available")
            or item["aggregation"] != "not_automatically_summed" or not _period_ok(item["period"], evidence)):
        return False
    zone=item["zone"]
    if zone is not None and (not isinstance(zone, dict) or not {"zone_id", "role", "bbox"} <= zone.keys()
            or not _text(zone["zone_id"], nonempty=True) or not _text(zone["role"], nonempty=True) or not _bbox(zone["bbox"])):
        return False
    return True


def _bbox(value):
    return (isinstance(value, list) and len(value) == 4
            and all(type(n) in (int, float) and math.isfinite(n) for n in value)
            and value[0] <= value[2] and value[1] <= value[3])


def _refs(value, evidence, page=None):
    return (isinstance(value, list) and all(isinstance(r, str) and r in evidence
            and (page is None or evidence[r]["page"] == page) for r in value))


def validate_item_result(extraction: dict, view: Any) -> bool:
    """Validate the existing producer shape/binding. No status promotion, OCR or lookup."""
    try:
        if not isinstance(view, dict) or view.get("schema_version") != ITEM_SCHEMA:
            return False
        if any(view.get(k) != extraction[k] for k in ("document_id", "source_sha256")):
            return False
        if (not {"schema_version", "document_id", "source_sha256", "items", "calculations", "evidence", "diagnostics", "notice"} <= view.keys()
                or not isinstance(view["diagnostics"], list) or not _text(view["notice"])
                or view.get("evidence") != extraction["evidence"]):
            return False
        evidence = {e["id"]:e for e in extraction["evidence"]}
        pages = {p["page"] for p in extraction["pages"]}
        if len(evidence) != len(extraction["evidence"]) or not all(_bbox(e["bbox"]) for e in evidence.values()):
            return False
        items = view["items"]
        if not isinstance(items, list) or not isinstance(view["calculations"], list):
            return False
        ids = [i["item_id"] for i in items]
        if any(not isinstance(i, str) or not i for i in ids) or len(ids) != len(set(ids)):
            return False
        for item in items:
            if not _item_shape_ok(item, evidence, pages):
                return False
            page = item["page"]
            if page not in pages or not isinstance(item["row_id"], str):
                return False
            if item["kind"] not in ("detail", "subtotal", "total") or item["origin"] != "observed":
                return False
            if item["amount_role"] not in ROLES or item["unit"] != "KRW":
                return False
            if item["raw_label"] is not None and not isinstance(item["raw_label"], str):
                return False
            value = item["normalized_amount"]
            if value is not None and type(value) is not int:
                return False
            if any(item[k] not in STATUSES for k in ("status", "amount_status", "role_status")):
                return False
            for k in ("evidence_refs", "label_evidence_refs", "value_evidence_refs"):
                if not _refs(item[k], evidence, page):
                    return False
            if not set(item["label_evidence_refs"] + item["value_evidence_refs"]) <= set(item["evidence_refs"]):
                return False
            if not _refs(item["period"]["evidence_refs"], evidence):
                return False
            if item["status"] == "extracted" and (value is None or not item["raw_label"]
                    or not item["value_evidence_refs"] or not item["label_evidence_refs"]
                    or item["amount_status"] != "extracted" or item["role_status"] != "extracted"
                    or item["amount_role"] == "role_unconfirmed"):
                return False
        for calc in view["calculations"]:
            required={"calculation_id", "field", "normalized_amount", "raw_amount", "unit", "origin", "status", "reason", "formula", "evidence_refs"}
            if (not isinstance(calc, dict) or not required <= calc.keys()
                    or any(not _text(calc[k], nonempty=True) for k in ("calculation_id", "field"))
                    or not _text(calc["reason"]) or calc["status"] not in STATUSES
                    or calc["unit"] != "KRW" or calc["raw_amount"] is not None
                    or (calc["normalized_amount"] is not None and type(calc["normalized_amount"]) is not int)
                    or not isinstance(calc["formula"], dict)
                    or calc["formula"].get("operator") not in ("sum", "subtract")
                    or not isinstance(calc["formula"].get("operands"), list)):
                return False
            for op in calc["formula"]["operands"]:
                if (not isinstance(op, dict) or not {"field", "value", "item_ids"} <= op.keys()
                        or not _text(op["field"], nonempty=True) or type(op["value"]) is not int
                        or not isinstance(op["item_ids"], list) or any(not isinstance(i, str) for i in op["item_ids"])):
                    return False
            if calc["origin"] != "calculated" or not _refs(calc["evidence_refs"], evidence):
                return False
            if any(not set(op["item_ids"]) <= set(ids) for op in calc["formula"]["operands"]):
                return False
        return True
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def _j5_cell_key(extraction, row):
    # Exactly the key selection in the pinned Decision AI prepare_item(); not the Rule Engine amount.
    return ("item_amount" if "item_amount" in row.get("cells", {}) else "paid_amount") if (
        extraction["document_type"] == "tuition_receipt") else "gross_education_amount"


def _scope_corresponds(extraction, row, item):
    """Compare existing source identities, not infer a new label/period/financial role."""
    evidence={e["id"]:e for e in extraction.get("evidence", [])}
    labels=item.get("label_evidence_refs", [])
    if (not labels or not set(labels) <= set(row.get("evidence_refs", []))
            or any(ref not in evidence or evidence[ref]["page"] != row.get("page") for ref in labels)):
        return False
    # Same spelling alone is insufficient, but a foreign valid ID is not label correspondence.
    compact=lambda s: re.sub(r"\s+", "", str(s))
    label=compact(row.get("raw_label") or "")
    if not label or label not in "".join(compact(evidence[r]["text"]) for r in labels):
        return False
    period=item["period"]; fields=extraction.get("fields", {})
    allowed=set(); required=set(); expected={}
    row_month=row.get("payment_month")
    if row_month:
        try:
            parsed=date.fromisoformat(row_month+"-01")
        except (ValueError, TypeError):
            return False
        expected={"payment_month":row_month, "academic_year":parsed.year, "semester":1 if parsed.month<=6 else 2}
        for ref in row.get("evidence_refs", []):
            entry=evidence.get(ref, {})
            text=compact(entry.get("text", ""))
            months=re.findall(r"(?<!\d)((?:19|20)\d{2})[-./년](0?[1-9]|1[0-2])(?:월|$|[-./])",text)
            if entry.get("page")==row.get("page") and any(f"{y}-{int(m):02d}"==row_month for y,m in months):
                allowed.add(ref)
    else:
        for key in ("payment_month", "academic_year", "semester"):
            f=fields.get(key, {})
            if f.get("status")=="extracted" and f.get("normalized_value") is not None:
                field_refs=f.get("evidence_refs", [])
                if not field_refs:
                    return False
                expected[key]=f["normalized_value"]
                allowed.update(field_refs);required.update(field_refs)
            else:
                expected[key]=None
    if any(period.get(key) != value for key,value in expected.items()):
        return False
    refs=period.get("evidence_refs", [])
    if any(v is not None for v in expected.values()) and not refs:
        return False
    return required <= set(refs) <= allowed


def j5_alignment(extraction: dict, view: dict) -> dict:
    """Explain correspondence, not eligibility. Actual prepare_item may still reject a legacy row."""
    rows = [r for r in extraction.get("tables", []) if r.get("kind") == "detail"]
    legacy = [{"row_id":r["id"], "raw_label":r.get("raw_label"),
               "j5_amount_key":_j5_cell_key(extraction, r),
               "j5_cell":r.get("cells", {}).get(_j5_cell_key(extraction, r)),
               "calculation_amount_key":"paid_amount", "evidence_refs":r.get("evidence_refs", [])}
              for r in rows]
    diagnostics = []
    for item in view["items"]:
        matched = []
        for row in rows:
            key = _j5_cell_key(extraction, row)
            cell = row.get("cells", {}).get(key, {})
            # IDs + source cell + role + period: matching numbers alone are not correspondence.
            if (item["row_id"] == row["id"] and item["page"] == row.get("page")
                    and item["raw_label"] == row.get("raw_label")
                    and item["normalized_amount"] is not None
                    and item["normalized_amount"] == cell.get("normalized_value")
                    and item["amount_role"] == CELL_ROLES.get(key)
                    and set(item["value_evidence_refs"]) <= set(cell.get("evidence_refs", []))
                    and bool(item["value_evidence_refs"])
                    and _scope_corresponds(extraction, row, item)):
                matched.append(row["id"])
        if item["kind"] != "detail": code = "AGGREGATE_EXCLUDED"
        elif item["status"] == "unreadable" or item["amount_status"] == "unreadable": code = "AMOUNT_UNREADABLE"
        elif item["normalized_amount"] is None: code = "AMOUNT_UNAVAILABLE"
        elif any(item[k] != "extracted" for k in ("status", "amount_status", "role_status")): code = "SOURCE_REVIEW_REQUIRED"
        elif item["amount_role"] not in ("cost", "paid"): code = "NON_EXPENSE_ROLE"
        elif len(matched) == 1: code = "LEGACY_TARGET_CORRESPONDENCE"
        else: code = "CONTRACT_PENDING"
        diagnostics.append({"item_id":item["item_id"], "code":code, "legacy_row_ids":matched,
                            "new_j5_target":False, "calculation_eligible":False})
    return {"mode":"legacy_tables_only", "legacy_targets":legacy, "items":diagnostics,
            "notice":"대응 진단이며 J5 실행·지원 승인 상태가 아닙니다. 새 항목은 계약 합의 전 전송하지 않습니다."}


def hr_handoff(record) -> dict:
    view = record.item_result
    return {"schema_version":HANDOFF_SCHEMA, "status":"available" if view is not None else "not_available",
        "reason":None if view is not None else "NO_SAVED_ITEM_PROJECTION",
        "extraction_result_id":record.id, "document_id":record.extraction["document_id"],
        "extraction_run_id":record.extraction["extraction_run_id"],
        "source_sha256":record.extraction["source_sha256"], "document_ai_version":record.document_ai_version,
        "projection_sha256":canonical_sha256(view) if view is not None else None,
        "item_result":view, "pages":record.extraction["pages"],
        "j5_alignment":j5_alignment(record.extraction, view) if view is not None else None}
