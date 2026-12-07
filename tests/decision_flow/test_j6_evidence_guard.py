"""J6 (scholarship_class) structured results that BE accepts into calculation
(app/worker/decision_flow.verify_condition_evidence), review on backend #114 / decision-ai #82:

- scholarship_field_missing: the original AND the reviewed result must each carry the same scholarship
  fields, all unread with no candidate. Only-in-extraction (review without the key) is refused.
- scholarship_row_absent: besides the row-absence proof, the receipt's scholarship_amount in neither
  layer may hold a value or a candidate (a 1,000,000 candidate left in the original or the review holds).
- scholarship_amount_reconciled: the reviewed paid_amount must be extracted and equal to the checked
  paid amount; needs_review / conflict / missing are refused."""
import copy
from types import SimpleNamespace

import pytest

from app.rule_engine.decision_adapter import DecisionInputError
from app.worker.decision_flow import verify_condition_evidence

DOC, RUN, SHA = "DOC-1", "RUN-1", "a" * 64
UNREAD = {"status": "not_found", "normalized_value": None, "evidence_refs": [], "reason": "없음"}
BALANCE = {"status": "extracted", "normalized_value": "scholarship_amount_reconciled", "value_type": "text",
           "method": "printed_scholarship_payment_balance", "evidence_refs": ["e-row"],
           "observed_amounts": {"gross": 4_000_000, "scholarship": 1_000_000, "paid": 3_000_000}}
ABSENT = {"status": "extracted", "normalized_value": "scholarship_row_absent", "value_type": "text",
          "method": "closed_receipt_scholarship_rows", "evidence_refs": ["e-row"]}
CANDIDATE = {**UNREAD, "candidates": [{"normalized_value": 1_000_000}]}
PAID = {"status": "extracted", "normalized_value": 3_000_000, "evidence_refs": ["e-paid"]}


def _bundle(extraction_fields, review_fields, document_type="tuition_receipt"):
    ident = {"document_id": DOC, "extraction_run_id": RUN, "source_sha256": SHA}
    return {"extraction": {**ident, "document_type": document_type, "fields": copy.deepcopy(extraction_fields),
                           "evidence": [{"id": "e-row", "document_id": DOC}, {"id": "e-paid", "document_id": DOC}]},
            "review": {**ident, "fields": copy.deepcopy(review_fields)}}


def _decision(value, refs=()):
    return SimpleNamespace(
        condition_id="scholarship_class", value=value, execution_status="completed", condition_status="classified",
        document_id=DOC, extraction_run_id=RUN,
        evidence_refs=[SimpleNamespace(document_id=DOC, extraction_run_id=RUN, evidence_id=r) for r in refs])


def test_field_missing_in_both_layers_is_accepted():
    fields = {"scholarship_amount": UNREAD}
    verify_condition_evidence(_decision("scholarship_field_missing"), _bundle(fields, fields))


@pytest.mark.parametrize(("extraction", "review"), [
    ({"scholarship_amount": UNREAD}, {}),                              # review has no scholarship key
    ({}, {"scholarship_amount": UNREAD}),                              # extraction has none
    ({"scholarship_amount": UNREAD}, {"scholarship_reduction": UNREAD}),  # different fields per layer
    ({"scholarship_amount": UNREAD},
     {"scholarship_amount": {**UNREAD, "candidates": [{"normalized_value": 1_000_000}]}}),  # review candidate
    ({"scholarship_amount": UNREAD}, {"scholarship_amount": {**UNREAD, "status": "needs_review"}}),
])
def test_field_missing_needs_each_layer_unread(extraction, review):
    with pytest.raises(DecisionInputError):
        verify_condition_evidence(_decision("scholarship_field_missing"), _bundle(extraction, review))


def test_reconciled_with_settled_equal_paid_amount_is_accepted():
    fields = {"scholarship_payment_balance": BALANCE, "paid_amount": PAID}
    verify_condition_evidence(_decision("scholarship_amount_reconciled", ["e-row"]), _bundle(fields, fields))


@pytest.mark.parametrize("paid", [
    {**PAID, "status": "needs_review", "candidates": [{"normalized_value": 3_100_000}]},
    {**PAID, "status": "conflict"},
    {**PAID, "normalized_value": 3_100_000},
    None,
])
def test_reconciled_needs_a_settled_reviewed_paid_amount(paid):
    extraction = {"scholarship_payment_balance": BALANCE, "paid_amount": PAID}
    review = {"scholarship_payment_balance": BALANCE, **({"paid_amount": paid} if paid else {})}
    with pytest.raises(DecisionInputError):
        verify_condition_evidence(_decision("scholarship_amount_reconciled", ["e-row"]), _bundle(extraction, review))


def test_row_absent_without_amount_values_or_candidates_is_accepted():
    fields = {"scholarship_row_absence": ABSENT, "scholarship_amount": UNREAD}
    verify_condition_evidence(_decision("scholarship_row_absent", ["e-row"]), _bundle(fields, fields))


@pytest.mark.parametrize(("extraction_amount", "review_amount"), [
    (CANDIDATE, UNREAD),                                                   # candidate in the original
    (UNREAD, CANDIDATE),                                                   # candidate in the review
    ({**UNREAD, "status": "extracted", "normalized_value": 1_000_000}, UNREAD),  # a read amount
    (UNREAD, {**UNREAD, "status": "needs_review"}),                        # review still unsettled
    (UNREAD, None),                                                        # review without the field
])
def test_row_absent_is_refused_while_an_amount_is_left(extraction_amount, review_amount):
    extraction = {"scholarship_row_absence": ABSENT, "scholarship_amount": extraction_amount}
    review = {"scholarship_row_absence": ABSENT,
              **({"scholarship_amount": review_amount} if review_amount is not None else {})}
    with pytest.raises(DecisionInputError):
        verify_condition_evidence(_decision("scholarship_row_absent", ["e-row"]), _bundle(extraction, review))
