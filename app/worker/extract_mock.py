"""Stand-in for document_ai.review.extract_for_review for tests, CI and api development.

Data comes from document-ai docs/examples at main 4d0e2cf (#18 and #27 merged), copied unchanged into mock_data/:
- integrated_receipt.json: a full {extraction, review, timing} for a synthetic receipt (normal case).
- unreadable_followup.json: only the review `followup` of an unreadable document (TC-021).
  The unreadable case below is the normal result with that followup and its missing fields
  blanked out, because document-ai has no full example for it.

The scenario is chosen by a marker anywhere in the uploaded bytes, so the real API can produce
every case (e.g. a PDF with `%MOCK-UNREADABLE` appended as a comment line):
- b"MOCK-UNREADABLE"      -> followup reject_and_request_reupload
- b"MOCK-FAIL-<CODE>"     -> raises ExtractionError(<CODE>)
- anything else           -> normal result (ready_for_policy_check)
"""

import copy
import hashlib
import json
import random
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.error_codes import INVALID_SCENARIO
from app.worker.extractor import ExtractionError

_DATA = Path(__file__).with_name("mock_data")
_NORMAL = json.loads((_DATA / "integrated_receipt.json").read_text(encoding="utf-8"))
_UNREADABLE = json.loads((_DATA / "unreadable_followup.json").read_text(encoding="utf-8"))
_FAIL = re.compile(rb"MOCK-FAIL-([A-Z0-9_]+)")  # codes may contain digits (INPUT_SHA256_MISMATCH)

MOCK_VERSION = "mock"


def _blank(field: dict[str, Any]) -> None:
    field.update(raw_value=None, normalized_value=None, status="not_found", evidence_refs=[],
                 reason="(mock) 값을 확보하지 못했습니다.")


def _unreadable(result: dict[str, Any]) -> dict[str, Any]:
    followup = copy.deepcopy(_UNREADABLE["followup"])
    for key in followup["missing_field_ids"]:
        for part in ("extraction", "review"):
            if key in result[part]["fields"]:
                _blank(result[part]["fields"][key])
    result["extraction"]["quality_status"] = "needs_review"
    result["review"]["followup"] = followup
    return result


class MockExtractor:
    version = MOCK_VERSION

    def __init__(self, sleep: Callable[[float], None] = time.sleep) -> None:
        self._sleep = sleep

    def warm_up(self) -> float:
        return 0.0

    def extract(self, path: Path, *, document_id: str, extraction_run_id: str,
                scenario_id: str = "tuition") -> dict[str, Any]:
        if scenario_id != "tuition":
            # The mock has tuition data only; it must not answer another scenario with tuition values.
            raise ExtractionError(INVALID_SCENARIO, "(mock) 학자금 외 시나리오는 지원하지 않습니다.")
        source = Path(path).read_bytes()
        self._sleep(random.uniform(1.0, 2.0))
        if m := _FAIL.search(source):
            raise ExtractionError(m.group(1).decode(), "(mock) 실패 시나리오")

        result = copy.deepcopy(_NORMAL)
        ids = {"document_id": document_id, "extraction_run_id": extraction_run_id,
               "source_sha256": hashlib.sha256(source).hexdigest()}
        result["extraction"].update(ids)
        result["review"].update(ids)
        for e in result["extraction"]["evidence"]:
            e["document_id"] = document_id
        if b"MOCK-UNREADABLE" in source:
            result = _unreadable(result)
        return result
