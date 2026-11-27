"""build_inputs() is pure: items_complete from the document when no fixture value is given."""
from app.worker.review_inputs import Fixture, build_inputs

KEYS = ("document.school_name",)


def _field(value, status="extracted"):
    return {"raw_value": None if value is None else f"{value:,}", "normalized_value": value,
            "value_type": "money", "unit": "KRW", "status": status, "method": "test",
            "evidence_refs": ["e1"], "reason": "" if status == "extracted" else "확인 필요"}


def _doc(paid, rows, paid_status="extracted"):
    extraction = {"document_id": "doc-1", "extraction_run_id": "run-1", "tables": [
        {"id": f"detail-{n}", "kind": "detail", "raw_label": label, "cells": {"paid_amount": _field(amount, status)}}
        for n, (label, amount, status) in enumerate(rows, 1)]}
    review = {"fields": {"paid_amount": _field(paid, paid_status),
                         "school_name": {**_field(None), "value_type": "school_name", "unit": None,
                                         "normalized_value": "가상대학교", "raw_value": "가상대학교"}}}
    return extraction, review


def test_items_adding_up_to_paid_amount_are_complete():
    inputs = build_inputs(*_doc(4_010_000, [("수업료", 4_000_000, "extracted"), ("학생회비", 10_000, "extracted")]),
                          input_keys=KEYS, fixture=None)
    assert inputs.items_complete == "complete"
    assert inputs.record["items_complete"] == {"source": "document", "basis": "items_sum_equals_paid_amount",
                                               "value": "complete"}


def test_items_short_of_paid_amount_stay_unknown():
    inputs = build_inputs(*_doc(4_010_000, [("수업료", 4_000_000, "extracted")]), input_keys=KEYS, fixture=None)
    assert inputs.items_complete == "unknown"
    assert inputs.record["items_complete"] == {"source": "none", "value": "unknown"}


def test_unconfirmed_item_or_paid_amount_stays_unknown():
    rows = [("수업료", 4_000_000, "needs_review")]
    assert build_inputs(*_doc(4_000_000, rows), input_keys=KEYS, fixture=None).items_complete == "unknown"
    rows = [("수업료", 4_000_000, "extracted")]
    assert build_inputs(*_doc(4_000_000, rows, "needs_review"), input_keys=KEYS, fixture=None).items_complete == "unknown"


def test_no_items_stay_unknown():
    assert build_inputs(*_doc(4_000_000, []), input_keys=KEYS, fixture=None).items_complete == "unknown"


def test_fixture_value_wins():
    fixture = Fixture("f", "0" * 64, {}, {}, "unknown")
    inputs = build_inputs(*_doc(4_000_000, [("수업료", 4_000_000, "extracted")]), input_keys=KEYS, fixture=fixture)
    assert inputs.items_complete == "unknown"
    assert inputs.record["items_complete"] == {"source": "fixture", "value": "unknown"}


def test_total_rows_are_not_counted_as_items():
    # A printed subtotal/total row (kind=total) is not an item: only kind=detail rows are summed.
    extraction, review = _doc(4_010_000, [("수업료", 4_000_000, "extracted"), ("학생회비", 10_000, "extracted")])
    extraction["tables"].append({"id": "total-1", "kind": "total", "raw_label": "합계",
                                 "cells": {"paid_amount": _field(4_010_000)}})
    inputs = build_inputs(extraction, review, input_keys=KEYS, fixture=None)
    assert [i["item_id"] for i in inputs.items] == ["detail-1", "detail-2"]
    assert inputs.items_complete == "complete"


def test_aggregate_row_duplicated_with_its_details_stays_unknown():
    # An aggregate row (자율경비 합계) reported as a detail next to its own details counts the same money
    # twice, so the sum no longer matches the paid amount: never complete. Telling aggregate and detail
    # rows apart is document-ai's job; BE only refuses a list that does not add up.
    rows = [("수업료", 4_000_000, "extracted"), ("자율경비 합계", 10_000, "extracted"), ("학생회비", 10_000, "extracted")]
    assert build_inputs(*_doc(4_010_000, rows), input_keys=KEYS, fixture=None).items_complete == "unknown"
