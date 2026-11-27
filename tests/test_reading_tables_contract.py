"""The public reading keeps the producer's original table rows and evidence refs."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace
import unittest

from app.api.claims import _reading


FIXTURE = Path(__file__).parents[1] / "app/worker/mock_data/integrated_receipt.json"


class ReadingTablesContractTests(unittest.TestCase):
    def test_get_reading_preserves_detail_rows_without_reinterpreting_amount(self):
        source = json.loads(FIXTURE.read_text(encoding="utf-8"))
        extraction, review = source["extraction"], source["review"]
        extraction["tables"] = [{
            "id": "paid-row-1", "page": 1, "kind": "detail", "raw_label": "수업료",
            "payment_month": None, "evidence_refs": ["l1", "l2"],
            "cells": {"paid_amount": {"normalized_value": 1000000,
                                      "status": "extracted", "evidence_refs": ["l1", "l2"]}},
        }]
        before = copy.deepcopy(extraction["tables"])
        record = SimpleNamespace(id=1, document_ai_version="synthetic", reused_from_id=None,
            extraction_schema_version=extraction["schema_version"],
            review_schema_version=review["schema_version"], extraction=extraction,
            review=review, timing=source["timing"])
        reading = _reading(record).model_dump(mode="json")
        self.assertEqual(reading["tables"], before)
        self.assertEqual(extraction["tables"], before)

        del extraction["tables"]
        self.assertEqual(_reading(record).tables, [])


if __name__ == "__main__":
    unittest.main()
