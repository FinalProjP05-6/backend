"""Stand-in for document_ai.extract_document following document-ai docs/contract.md
(document-result-v0-draft). Values are fixed; the shape is what matters."""

import hashlib
import random
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.worker.extractor import SCHEMA_VERSION


def _field(raw, value, value_type, status, reason=None, method="table_cell", refs=("L1",)):
    return {
        "raw_value": raw,
        "normalized_value": value,
        "value_type": value_type,
        "unit": "KRW" if value_type == "money" else None,
        "status": status,
        "method": method,
        "evidence_refs": list(refs) if value is not None else [],
        "reason": reason,
    }


_FIELDS = {
    "school_name": _field("목업대학교", "목업대학교", "school_name", "extracted"),
    "applicant_name": _field("신청인A", "신청인A", "name", "extracted"),
    "student_name": _field("학생A", "학생A", "name", "extracted"),
    "student_relationship": _field("자녀", "자녀", "text", "extracted"),
    "academic_year": _field("2026", 2026, "year", "extracted"),
    "semester": _field("1", 1, "semester", "extracted"),
    "payment_month": _field("2026.03", "2026-03", "year_month", "extracted"),
    "issue_date": _field("2026.11.01", "2026-11-01", "date", "extracted"),
    "gross_education_amount": _field("3,500,000", 3_500_000, "money", "extracted"),
    "scholarship_reduction": _field("0", 0, "money", "extracted"),
    "scholarship_direct": _field(None, None, "money", "not_found", "직접지급액 칸을 찾지 못했습니다."),
    "education_burden_amount": _field("3,500,000", 3_500_000, "money", "needs_review", "인식 점수가 기준보다 낮습니다."),
    "use_purpose": _field(None, None, "text", "not_found", "사용 목적 칸을 찾지 못했습니다."),
}


class MockExtractor:
    def __init__(self, sleep: Callable[[float], None] = time.sleep) -> None:
        self._sleep = sleep

    def extract(self, path: Path, *, document_id: str, extraction_run_id: str) -> dict[str, Any]:
        started = time.perf_counter()
        source = Path(path).read_bytes()
        self._sleep(random.uniform(1.0, 2.0))
        issues = [
            {"code": f"field_{f['status']}", "field": key, "reason": f["reason"]}
            for key, f in _FIELDS.items()
            if f["status"] != "extracted"
        ]
        return {
            "schema_version": SCHEMA_VERSION,
            "document_id": document_id,
            "extraction_run_id": extraction_run_id,
            "scenario_id": "tuition",
            "document_type": "education_tax_certificate",
            "document_schema_version": "mock",
            "document_schema_sha256": None,
            "parser_version": "mock",
            "source_sha256": hashlib.sha256(source).hexdigest(),
            "extraction_status": "completed",
            "quality_status": "needs_review" if issues else "extracted",
            "fields": _FIELDS,
            "tables": [],
            "evidence": [{
                "id": "L1", "document_id": document_id, "page": 1, "text": "(mock)",
                "bbox": [0, 0, 0, 0], "coordinate_space": "rendered_image_px",
                "image_width": 1190, "image_height": 1684, "recognition_score": None, "method": "mock",
            }],
            "issues": issues,
            "pages": [{"page": 1, "width": 1190, "height": 1684, "method": "mock"}],
            "seconds": round(time.perf_counter() - started, 3),
            "authenticity_status": "not_checked",
        }
