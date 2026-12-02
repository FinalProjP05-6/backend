"""Draft HR sidecar validation and legacy J5 alignment. Never modifies extraction or money.

This validates transport, not financial role/geometry. An extracted source item remains the
producer's claim; it is not independent proof or approval. New item targets require a Decision
contract and cannot enter the legacy table-only J5/calculation pipeline through this module.
"""
import math
from typing import Any

from app.worker.bundle import canonical_sha256

ITEM_SCHEMA = "document-items-v1-draft"
HANDOFF_SCHEMA = "be-source-items-v1-draft"
STATUSES = {"extracted", "needs_review", "not_found", "unreadable", "conflict", "not_present", "not_in_template"}
ROLES = {"cost", "reduction", "direct_grant", "tax_burden", "paid", "loan", "role_unconfirmed"}
CELL_ROLES = {"item_amount":"cost", "gross_education_amount":"cost", "gross_amount":"cost",
              "scholarship_reduction":"reduction", "scholarship_amount":"reduction",
              "scholarship_direct":"direct_grant", "education_burden_amount":"tax_burden", "paid_amount":"paid"}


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
        if view.get("evidence") != extraction["evidence"]:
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
                    and (not row.get("payment_month") or row["payment_month"] == item["period"].get("payment_month"))):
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
