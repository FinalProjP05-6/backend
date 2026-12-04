"""HR list summary (#108): document type, unconfirmed fields and review reason codes per document,
so the FE groups the 검토 필요 tab without loading every claim. All values are synthetic."""
import pytest

from app.api.review_codes import attention_fields, review_codes
from tests.test_hr_decisions import reviewed  # noqa: F401 (fixture)
from tests.test_review_worker import policy_path, setup  # noqa: F401 (fixtures)


def codes(results=(), *, document_type="education_tax_certificate", pending=(), errors=()):
    return review_codes(document_type=document_type,
                        condition_results=[{"condition_id": c, "status": s} for c, s in results],
                        pending_condition_ids=list(pending), decision_errors=list(errors))


def test_nothing_to_look_at_gives_no_codes():
    assert codes([("document_kind", "pass"), ("amount_match", "pass")]) == []


@pytest.mark.parametrize(("results", "expected"), [
    ([("document_kind", "review")], ["DOC_TYPE_UNKNOWN"]),
    ([("term_regular", "review")], ["APPLICATION_MISMATCH"]),
    ([("school_official", "review")], ["APPLICATION_MISMATCH"]),
    ([("amount_match", "review")], ["AMOUNT_UNREADABLE"]),
    ([("amount_match", "fail")], ["POLICY_VIOLATION", "AMOUNT_MISMATCH"]),
    ([("doc_required", "review")], ["FIELD_UNREADABLE"]),
    ([("term_count", "fail")], ["POLICY_VIOLATION"]),
    ([("some_new_condition", "review")], ["OTHER_REVIEW"]),
])
def test_conditions_map_to_fixed_codes(results, expected):
    assert codes(results) == expected


def test_unknown_document_and_held_ai_judgement():
    assert codes(document_type="unknown", pending=["payment_status"]) == ["DOC_TYPE_UNKNOWN", "AI_PENDING"]
    assert codes(errors=[{"code": "DECISION_UNAVAILABLE"}]) == ["AI_PENDING"]


def test_codes_come_in_a_fixed_order_without_duplicates():
    got = codes([("amount_match", "review"), ("term_regular", "review"), ("school_official", "review"),
                 ("document_kind", "fail")], pending=["item_class"])
    assert got == ["POLICY_VIOLATION", "DOC_TYPE_UNKNOWN", "APPLICATION_MISMATCH", "AMOUNT_UNREADABLE", "AI_PENDING"]


def test_attention_fields_are_the_unconfirmed_ones_only():
    fields = {"a": {"status": "extracted"}, "b": {"status": "needs_review"}, "c": {"status": "conflict"},
              "d": {"status": "unreadable"}, "e": {"status": "not_found"}, "f": {"status": "not_present"},
              "g": {"status": "not_in_template"}}
    assert attention_fields(fields) == [{"field": "b", "status": "needs_review"}, {"field": "c", "status": "conflict"},
                                        {"field": "d", "status": "unreadable"}, {"field": "e", "status": "not_found"}]


def test_list_row_matches_the_detail(client, reviewed):  # noqa: F811
    detail = client.get(f"/claims/{reviewed}").json()["documents"][0]
    row = next(c for c in client.get("/claims").json()["items"] if c["id"] == reviewed)["documents"][0]
    assert row["document_type"] == detail["reading"]["document_type"]
    assert row["attention_fields"] == attention_fields(detail["reading"]["fields"])
    pc = detail["policy_check"]
    assert row["policy_check"]["review_codes"] == pc["review_codes"] == review_codes(
        document_type=detail["reading"]["document_type"], condition_results=pc["condition_results"],
        pending_condition_ids=pc["pending_condition_ids"], decision_errors=pc["decision_errors"])


def test_before_the_reading_the_row_has_no_type_or_fields(client, upload):
    up = upload()
    row = next(c for c in client.get("/claims").json()["items"] if c["id"] == up["claim_id"])["documents"][0]
    assert (row["document_type"], row["attention_fields"]) == (None, [])
    assert "review_codes" not in row["policy_check"]
