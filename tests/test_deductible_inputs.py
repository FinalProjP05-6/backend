"""Deductible amount (사규 제13조 장학금등) from the document, never the fixture (app/worker/review_inputs).

The mock receipt shows 총액 4,000,000 / 장학금 1,000,000 / 실납입액 3,000,000. A payment table or a
certificate reads 감면 and 직접지급 in two columns: the deductible is their sum, and only when both
were read; an unread column is never counted as 0."""
import copy
import json
from pathlib import Path

import pytest

from app.worker.review_inputs import FixtureError, build_inputs, load_fixture

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "app/worker/review_fixtures/tuition_integration_demo.json"
RECEIPT = ROOT / "app/worker/mock_data/integrated_receipt.json"


def _bundle(document_type="tuition_receipt", **columns):
    bundle = json.loads(RECEIPT.read_text())
    bundle["extraction"]["document_type"] = document_type
    for part in (bundle["extraction"], bundle["review"]):
        base = part["fields"]["scholarship_amount"]
        for name, change in columns.items():
            part["fields"][name] = {**copy.deepcopy(base), **change}
        if columns:
            del part["fields"]["scholarship_amount"]
    return bundle


def _deductible(bundle):
    keys = tuple(json.loads(FIXTURE.read_text())["facts"])
    fixture = load_fixture(FIXTURE, input_keys=keys)
    inputs = build_inputs(bundle["extraction"], bundle["review"], input_keys=keys, fixture=fixture)
    return inputs.money["deductible_amount"], inputs.record["money"]["deductible_amount"]


def _read(value):
    return {"normalized_value": value, "raw_value": f"{value:,}", "status": "extracted"}


def test_receipt_uses_its_scholarship_field_not_the_fixture():
    value, source = _deductible(_bundle())
    assert (value["state"], value["value"]) == ("available", 1_000_000)
    assert value["evidence_refs"] and value["method"] != "review_fixture"
    assert (source["source"], source["field"]) == ("document", "review.fields.scholarship_amount")


@pytest.mark.parametrize("document_type", ["tuition_payment_table", "education_tax_certificate"])
def test_two_columns_are_added_when_both_were_read(document_type):
    value, source = _deductible(_bundle(document_type, scholarship_reduction=_read(700_000),
                                        scholarship_direct=_read(300_000)))
    assert (value["state"], value["value"]) == ("available", 1_000_000)
    assert len(value["evidence_refs"]) == 2
    assert source["field"] == "review.fields.scholarship_reduction + review.fields.scholarship_direct"


def test_explicit_zero_is_kept_as_zero():
    value, _ = _deductible(_bundle("tuition_payment_table", scholarship_reduction=_read(0),
                                   scholarship_direct=_read(0)))
    assert (value["state"], value["value"]) == ("available", 0)


@pytest.mark.parametrize(("status", "read"), [("needs_review", 0), ("not_found", None), ("unreadable", None)])
def test_an_unread_column_is_not_counted_as_zero(status, read):
    # needs_review 0 is an OCR candidate, not a confirmed 0: the sum is not made.
    unread = {"normalized_value": read, "status": status, "reason": "판독 확인 필요", "evidence_refs": []}
    value, _ = _deductible(_bundle("tuition_payment_table", scholarship_reduction=_read(700_000),
                                   scholarship_direct=unread))
    assert value["state"] != "available" and value["value"] != 700_000


def test_unknown_document_has_no_deductible_and_no_fixture_fallback():
    value, source = _deductible(_bundle("unknown"))
    assert (value["state"], value["value"], source["source"]) == ("unavailable", None, "none")


def test_missing_field_stays_unavailable():
    bundle = _bundle()
    for part in (bundle["extraction"], bundle["review"]):
        del part["fields"]["scholarship_amount"]
    value, source = _deductible(bundle)
    assert (value["state"], source["source"]) == ("unavailable", "document")


@pytest.mark.parametrize("field", ["deductible_amount", "paid_amount"])
def test_fixture_with_a_document_amount_is_refused(tmp_path, field):
    """A fixed deductible or paid amount would look as if the fixture decided it: refused, not ignored."""
    data = json.loads(FIXTURE.read_text())
    data[field] = 1_000_000
    path = tmp_path / "fixture.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(FixtureError, match=field):
        load_fixture(path, input_keys=tuple(data["facts"]))


def test_demo_fixture_carries_no_document_amount():
    data = json.loads(FIXTURE.read_text())
    assert not {"deductible_amount", "paid_amount"} & set(data)
