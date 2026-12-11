"""review-worker: extraction result -> check() -> Decision AI (test doubles) -> calculate() -> review_results
-> GET /claims/{id}. Policy: the integration example compiled exactly as the image does it.
All documents and values are synthetic."""

import json
import logging
from pathlib import Path

import pytest
from sqlalchemy import select, text

from app.db import SessionLocal, engine
from app.jobs import kinds
from app.jobs.postgres import PostgresJobQueue
from app.models import ExtractionResult, Job, ReviewResult
from app.rule_engine.policy_review import main as policy_review
from app.worker import extract, job_log, review
from app.worker.decision import MockDecisionClient
from app.worker.extract_mock import MockExtractor
from app.worker.review import ReviewConfigError, load_setup, run_once
from app.worker.review_inputs import Fixture, _items_complete
from tests.conftest import make_pdf
from tests.scholarship_fields import as_payment_table_scholarship

ROOT = Path(__file__).resolve().parents[1]
DEMO_FIXTURE = ROOT / "app/worker/review_fixtures/tuition_integration_demo.json"
STUDENT = "김하늘"  # in the mock extraction (synthetic)


@pytest.fixture(scope="session")
def policy_path(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("policy") / "tuition_integration.json"
    code = policy_review([
        str(ROOT / "policies/examples/tuition_integration_authoring.yaml"),
        "--bindings", str(ROOT / "policies/examples/tuition_integration_bindings.yaml"),
        "--runtime-output", str(out), "--require-executable",
    ])
    assert code == 0
    return out


def _fixture(tmp_path: Path, **override) -> Path:
    data = json.loads(DEMO_FIXTURE.read_text(encoding="utf-8"))
    data.update(override)
    path = tmp_path / "fixture.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


class TableExtractor(MockExtractor):
    """The mock receipt turned into a synthetic payment table with detail rows, so items exist.
    paid_amount (field) is the mock's 3,000,000; rows must add up to it."""

    def __init__(self, rows=(("수업료(2026학년도 2학기)", 3_000_000),)) -> None:
        super().__init__(sleep=lambda _: None)
        self._rows = rows

    def extract(self, path, *, document_id, extraction_run_id, scenario_id="tuition"):
        result = super().extract(path, document_id=document_id, extraction_run_id=extraction_run_id)
        result["extraction"]["document_type"] = "tuition_payment_table"
        as_payment_table_scholarship(result["extraction"], result["review"])
        template = result["review"]["fields"]["paid_amount"]
        tables = []
        for n, (label, amount) in enumerate(self._rows, 1):
            cell = {k: template[k] for k in ("value_type", "unit", "method")}
            cell.update(raw_value=f"{amount:,}", normalized_value=amount, status="extracted",
                        evidence_refs=[f"row{n}-amount"], reason="")
            tables.append({"id": f"detail-{n}", "page": 1, "kind": "detail", "payment_month": "2026-08",
                           "raw_label": label, "evidence_refs": [f"row{n}-label"], "cells": {"paid_amount": cell}})
        result["extraction"]["tables"] = tables
        return result


UNSUPPORTED_ISSUE = {"code": "unsupported_document_layout",
                     "reason": "지원 중인 교육비 공제용 표를 확인하지 못했습니다. 원문은 보존합니다."}
ONE_ROW = (("수업료(2026학년도 2학기)", 3_000_000),)


class LayoutExtractor(TableExtractor):
    """TableExtractor with the layout signals (document_type, issues) and the rows chosen by the test."""

    def __init__(self, *, document_type, rows=ONE_ROW, issues=()) -> None:
        super().__init__(rows)
        self._document_type, self._issues = document_type, list(issues)

    def extract(self, path, *, document_id, extraction_run_id, scenario_id="tuition"):
        result = super().extract(path, document_id=document_id, extraction_run_id=extraction_run_id)
        extraction = result["extraction"]
        extraction["document_type"] = self._document_type
        extraction["issues"] = [*extraction.get("issues", []), *self._issues]
        return result


class Recording(MockDecisionClient):
    def __init__(self, respond=None) -> None:
        self.calls = []
        self._respond = respond

    def decide(self, request, **policy_context):
        self.calls.append(request)
        response = super().decide(request, **policy_context)
        return self._respond(response) if self._respond else response


@pytest.mark.parametrize("name", ["가상대학교", "서울대학교 평생교육원"])
def test_unverified_school_is_saved_and_returned_for_hr(client, upload, setup, name):
    class SchoolTable(TableExtractor):
        def extract(self, path, **ids):
            result = super().extract(path, **ids)
            for part in (result["extraction"], result["review"]):
                part["fields"]["school_name"].update(raw_value=name, normalized_value=name)
            return result
    up = _extract(upload, SchoolTable())
    assert run_once(PostgresJobQueue(), setup, MockDecisionClient())
    [saved] = _rows()
    assert saved.calculation_result["amount"] is None
    assert saved.inputs["school_review"]["status"] == "review"
    body = client.get(f"/claims/{up['claim_id']}").json()
    pc = body["documents"][0]["policy_check"]
    assert pc["amount"] is None
    assert next(row for row in pc["condition_results"] if row["condition_id"] == "school_official")["status"] == "review"
    # #202: the money was worked out, so the candidate stays as a reference; the claim amount does not
    assert saved.calculation_result["candidate_amount"] == pc["candidate_amount"] == 3_000_000
    assert body["policy_amount"] is None
    row = next(c for c in client.get("/claims").json()["items"] if c["id"] == up["claim_id"])
    assert row["documents"][0]["policy_check"]["candidate_amount"] == 3_000_000 and row["policy_amount"] is None
    assert pc["inputs"]["school_review"]["provenance"]["snapshot_sha256"]
    if "평생교육원" in name:
        assert saved.decision_requests[0]["condition_id"] == "school_official"
        assert saved.decision_responses[0]["execution_status"] == "skipped"


def _error(code, retryable):
    def respond(r):
        r.update(execution_status="failed", condition_status="error", model_result=None,
                 judgment={"value": None, "treatment": None}, error={"code": code, "retryable": retryable})
        return r
    return respond


def _extract(upload, extractor=None, content=None, application=None):
    up = upload(content, application)
    assert extract.run_once(PostgresJobQueue(), extractor or MockExtractor(sleep=lambda _: None))
    return up


def _rows() -> list[ReviewResult]:
    with SessionLocal() as s:
        return list(s.scalars(select(ReviewResult).order_by(ReviewResult.id)))


def test_tuition_jev_policy_persists_j1_j4_and_registry_j3(upload, tmp_path, monkeypatch):
    import sys
    from types import ModuleType

    from app.rule_engine.policy_compiler import compiled_policy_bytes
    from app.worker.compile_tuition_jev_policy import compile_policy
    from tests.automatic_decision.test_tuition_jev_worker import FixedJev, WorkerTestClient

    _extract(upload, application={"program_code": "TUITION", "beneficiary": "child", "student_name": STUDENT,
                                  "academic_year": 2026, "semester": "2", "requested_amount": 3000000})
    with SessionLocal() as session:
        extracted = session.scalars(select(ExtractionResult)).one()
    policy = compile_policy(ROOT / "policies/examples")
    runtime = tmp_path / "tuition_jev.json"
    runtime.write_bytes(compiled_policy_bytes(policy))
    context = tmp_path / "approved.json"
    context.write_text(json.dumps({
        "schema_version": "be-decision-context-v2", "records": [],
        "document_approvals": [{
            "target": {key: extracted.extraction[key] for key in ("document_id", "extraction_run_id")},
            "policy": policy.ref.model_dump(mode="json"), "bundle_sha256": extracted.bundle_sha256,
            "submission_id": f"document-{extracted.document_id}",
            "text": {"evidence_ids": [line["id"] for line in extracted.extraction["evidence"]],
                     "text_origin": "synthetic", "external_text_reviewed": True, "readability": "readable"},
        }],
    }))
    library = ModuleType("decision_ai")
    library.JevError = type("JevError", (Exception,), {})
    library.is_retryable_error = lambda code: False
    monkeypatch.setitem(sys.modules, "decision_ai", library)
    jev = FixedJev("tuition_payment_certificate", "semester_2")
    assert run_once(PostgresJobQueue(), load_setup(runtime, DEMO_FIXTURE, context), WorkerTestClient(jev))
    [saved] = _rows()
    responses = {r["condition_id"]: r for r in saved.decision_responses}
    assert set(jev.calls) == {"document_kind", "term_regular"}
    assert responses["document_kind"]["judgment"]["value"] == "tuition_payment_certificate"
    assert responses["term_regular"]["judgment"]["value"] == "semester_2"
    conditions = {r["condition_id"]: r["status"] for r in saved.calculation_result["condition_results"]}
    assert all(conditions[key] == "pass" for key in ("document_kind", "school_official", "term_regular"))


def _review_job(document_id) -> Job:
    with SessionLocal() as s:
        return s.scalars(select(Job).where(Job.kind == kinds.REVIEW, Job.document_id == document_id)
                         .order_by(Job.id.desc())).first()


@pytest.fixture
def setup(policy_path, tmp_path):
    return load_setup(policy_path, _fixture(tmp_path, requested_amount=3_000_000))


def test_payment_table_is_checked_classified_and_calculated(client, upload, setup):
    up = _extract(upload, TableExtractor([("수업료(2026학년도 2학기)", 2_800_000), ("기숙사비", 200_000)]))
    decision = Recording()
    # The fixture asks 3,000,000 but only 수업료 is supported: exact mode makes it a violation.
    assert run_once(PostgresJobQueue(), setup, decision) is True
    assert run_once(PostgresJobQueue(), setup, decision) is False

    [row] = _rows()
    assert row.status == "policy_violation"  # requested 3,000,000 != eligible 2,800,000
    assert row.calculation_result["eligible_amount"] == 2_800_000 and row.calculation_result["amount"] is None
    assert len(decision.calls) == len(row.decision_responses) == 2
    # Original responses are kept as returned; requests are stored without the document bundle.
    assert row.decision_responses[1]["judgment"] == {"value": "기숙사비", "treatment": "exclude"}
    assert row.decision_requests[0]["documents"] == [{
        "extraction_result_id": row.extraction_result_id, "document_id": str(up["document_id"]),
        "extraction_run_id": str(row.extraction_run_id)}]
    assert decision.calls[0]["documents"][0]["extraction"]["tables"]  # the full bundle was sent
    assert decision.calls[0]["condition_id"] == "item_class"
    assert row.policy_ref == setup.policy.ref.model_dump()
    assert row.policy_ref["policy_version"] == "TUITION-INTEGRATION-v2-draft"
    assert row.error is None and row.reused_from_id is None


def test_exact_request_is_calculated_and_shown_with_sources(client, upload, setup):
    up = _extract(upload, TableExtractor())
    assert run_once(PostgresJobQueue(), setup, MockDecisionClient())
    body = client.get(f"/claims/{up['claim_id']}").json()
    [doc] = body["documents"]
    pc = doc["policy_check"]
    assert body["policy_check"] == {"status": "completed"}
    assert doc["screen_status"] == body["screen_status"] == "hr_review"
    assert (pc["status"], pc["calculation_status"], pc["amount"]) == ("completed", "calculated", 3_000_000)
    assert pc["pending_condition_ids"] == [] and pc["decision_errors"] == []
    assert pc["policy"]["policy_sha256"] == setup.policy.ref.policy_sha256
    assert pc["items"][0]["classification"]["label"] == "수업료"
    facts = pc["inputs"]["facts"]
    assert facts["registry.school_type"]["source"] == "rag_school_registry"
    school = pc["inputs"]["school_review"]
    assert school["status"] == "verified_candidate"
    assert school["provenance"]["revision"] == "8825faed512a7f7805530d45fef80cb1f912446e"
    assert school["lookup"]["candidates"][0]["school_id"]
    assert facts["document.semester"]["source"] == "document"
    assert facts["document.semester"]["field"] == "review.fields.semester"
    # integration_review is visible as a fixture value, never a silent default.
    assert facts["integration.review_status"]["source"] == "fixture"
    assert facts["integration.review_status"]["value"]["method"] == "review_fixture"
    assert pc["inputs"]["money"]["paid_amount"]["source"] == "document"
    assert pc["inputs"]["money"]["requested_amount"]["source"] == "fixture"
    assert pc["inputs"]["fixture"]["fixture_id"] == "tuition-integration-demo-v1"
    assert pc["inputs"]["items"][0]["source"] == "document"
    assert set(pc["timing"]) == {"rule_ms", "decision_ms"}


def test_receipt_without_detail_rows_makes_no_fake_items(client, upload, setup):
    up = _extract(upload)  # mock receipt: tables == []
    decision = Recording()
    assert run_once(PostgresJobQueue(), setup, decision)
    [row] = _rows()
    assert decision.calls == [] and row.decision_requests == []
    assert row.status == "undetermined" and row.calculation_result["amount"] is None
    assert row.calculation_request["items"] == []
    pc = client.get(f"/claims/{up['claim_id']}").json()["documents"][0]["policy_check"]
    assert pc["calculation_status"] == "undetermined" and pc["reasons"]


# --- items_complete: the document decides before the fixture ------------------------------------------

def _policy_check(client, up) -> dict:
    return client.get(f"/claims/{up['claim_id']}").json()["documents"][0]["policy_check"]


def _item_class(pc) -> str:
    """item_class as shown to the reader: its result when the engine ran it, `pending` when it did not."""
    if "item_class" in pc["pending_condition_ids"]:
        assert all(c["condition_id"] != "item_class" for c in pc["condition_results"])
        return "pending"
    return next(c["status"] for c in pc["condition_results"] if c["condition_id"] == "item_class")


def test_supported_layout_with_rows_keeps_the_fixture_value_and_is_calculated(client, upload, setup):
    up = _extract(upload, TableExtractor())  # tuition_payment_table, one detail row
    assert run_once(PostgresJobQueue(), setup, MockDecisionClient())
    pc = _policy_check(client, up)
    assert pc["inputs"]["items_complete"] == {"source": "fixture", "value": "complete"}
    assert (pc["calculation_status"], pc["amount"], pc["candidate_amount"]) == ("calculated", 3_000_000, 3_000_000)
    assert _item_class(pc) == "pass"


@pytest.mark.parametrize("document_type", ["education_tax_certificate", "tuition_payment_table", "tuition_receipt"])
def test_every_recognized_document_type_with_rows_uses_the_fixture_value(client, upload, setup, document_type):
    up = _extract(upload, LayoutExtractor(document_type=document_type))
    assert run_once(PostgresJobQueue(), setup, MockDecisionClient())
    assert _policy_check(client, up)["inputs"]["items_complete"] == {"source": "fixture", "value": "complete"}


def test_no_detail_rows_is_unknown_even_if_the_fixture_says_complete(client, upload, setup):
    up = _extract(upload, LayoutExtractor(document_type="tuition_payment_table", rows=()))
    decision = Recording()
    assert run_once(PostgresJobQueue(), setup, decision)
    pc = _policy_check(client, up)
    # The overruled fixture value stays visible in the saved inputs.
    assert pc["inputs"]["items_complete"] == {
        "source": "document", "value": "unknown", "reason": "no_rows", "fixture_value": "complete"}
    # Nothing to classify is not "all classified". Which of pending/review the engine uses for it is the
    # Rule Engine's (#44), so only "not pass" is asserted here.
    assert _item_class(pc) != "pass"
    assert (pc["calculation_status"], pc["amount"], pc["candidate_amount"]) == ("undetermined", None, None)
    assert decision.calls == []
    [row] = _rows()
    assert row.calculation_request["items_complete"] == "unknown" and row.calculation_request["items"] == []


@pytest.mark.parametrize(("document_type", "issues", "rows"), [
    ("unknown", [UNSUPPORTED_ISSUE], ()),  # what document-ai returns for a layout it does not recognize
    ("unknown", [], ONE_ROW),  # the type alone
    ("tuition_payment_table", [UNSUPPORTED_ISSUE], ONE_ROW),  # the issue alone
    ("not_in_the_contract", [], ONE_ROW),  # a type the contract does not list
], ids=["unknown+issue+no_rows", "unknown_type_only", "issue_only", "type_not_in_contract"])
def test_unsupported_layout_is_unknown_even_if_the_fixture_says_complete(client, upload, setup, document_type, issues, rows):
    up = _extract(upload, LayoutExtractor(document_type=document_type, rows=rows, issues=issues))
    assert run_once(PostgresJobQueue(), setup, MockDecisionClient())
    pc = _policy_check(client, up)
    assert pc["inputs"]["items_complete"] == {
        "source": "document", "value": "unknown", "reason": "unsupported_layout", "fixture_value": "complete"}
    assert _item_class(pc) != "pass"
    assert (pc["calculation_status"], pc["amount"]) == ("undetermined", None)


def test_mock_receipt_without_rows_is_unknown_with_a_reason(client, upload, setup):
    up = _extract(upload)  # tuition_receipt, tables == []
    assert run_once(PostgresJobQueue(), setup, MockDecisionClient())
    pc = _policy_check(client, up)
    assert pc["inputs"]["items_complete"]["reason"] == "no_rows"
    assert _item_class(pc) != "pass"


def test_no_fixture_and_no_rows_is_unknown_from_the_document(client, upload, policy_path):
    up = _extract(upload, LayoutExtractor(document_type="tuition_payment_table", rows=()))
    assert run_once(PostgresJobQueue(), load_setup(policy_path, None), MockDecisionClient())
    # No fixture value, so there is nothing overruled to show.
    assert _policy_check(client, up)["inputs"]["items_complete"] == {
        "source": "document", "value": "unknown", "reason": "no_rows"}


def test_fixture_without_items_complete_falls_back_to_the_items_sum(client, upload, policy_path, tmp_path):
    data = json.loads(DEMO_FIXTURE.read_text(encoding="utf-8"))
    del data["items_complete"]
    path = tmp_path / "no_items_complete.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    up = _extract(upload, TableExtractor())
    assert run_once(PostgresJobQueue(), load_setup(policy_path, path), MockDecisionClient())
    # No fixture value, so the document decides: the synthetic rows add up to the paid amount.
    assert _policy_check(client, up)["inputs"]["items_complete"] == {
        "source": "document", "basis": "items_sum_equals_paid_amount", "value": "complete"}


def test_items_complete_rule_handles_missing_keys_in_the_saved_result():
    fixture = Fixture("f", "sha", {}, {}, "complete")
    items = [{"amount": {"state": "available", "value": 100}}]
    paid = {"state": "available", "value": 100}
    # No document_type at all: layout not established, so not "complete".
    assert _items_complete({}, fixture, items, paid) == (
        "unknown", {"source": "document", "reason": "unsupported_layout", "fixture_value": "complete"})
    # Recognized type; `issues` missing or null, or holding something that is not an issue object.
    for extraction in ({"document_type": "tuition_receipt"}, {"document_type": "tuition_receipt", "issues": None},
                       {"document_type": "tuition_receipt", "issues": ["text", {"no_code": 1}]}):
        assert _items_complete(extraction, fixture, items, paid) == ("complete", {"source": "fixture"})


def test_results_made_with_older_input_rules_are_not_reused(client, upload, setup, monkeypatch):
    content = make_pdf()
    decision = Recording()
    _extract(upload, TableExtractor(), content=content)
    assert run_once(PostgresJobQueue(), setup, decision)
    # Same file, so the extraction is reused and the review would be too, unless the input rules changed.
    monkeypatch.setattr(review, "INPUT_RULES_VERSION", "review-inputs-next")
    _extract(upload, TableExtractor(), content=content)
    assert run_once(PostgresJobQueue(), setup, decision)
    first, second = _rows()
    assert second.reused_from_id is None and second.reuse_key != first.reuse_key
    assert len(decision.calls) == 2


def test_without_fixture_unknown_inputs_stay_unavailable(client, upload, policy_path):
    setup = load_setup(policy_path, None)
    _extract(upload, TableExtractor())
    assert run_once(PostgresJobQueue(), setup, MockDecisionClient())
    [row] = _rows()
    facts = row.inputs["facts"]
    assert facts["integration.review_status"]["source"] == "none"
    assert facts["integration.review_status"]["value"]["state"] == "unavailable"
    assert row.inputs["money"]["requested_amount"]["value"]["state"] == "unavailable"
    # The synthetic rows add up to the document's paid amount, so the list is complete from the document.
    assert row.inputs["items_complete"] == {"source": "document", "basis": "items_sum_equals_paid_amount",
                                            "value": "complete"}
    assert row.inputs["fixture"] is None
    assert row.status == "undetermined" and row.calculation_result["amount"] is None


def test_not_found_document_value_is_unavailable_not_zero(client, upload, setup):
    # MOCK-UNREADABLE blanks the missing fields to not_found (reupload candidate). Still reviewed.
    up = _extract(upload, TableExtractor(), content=make_pdf(marker="MOCK-UNREADABLE"))
    assert run_once(PostgresJobQueue(), setup, MockDecisionClient())
    [row] = _rows()
    blanked = [k for k, v in row.inputs["facts"].items() if k.startswith("document.")
               and v["value"]["state"] == "unavailable"]
    assert blanked and all(row.inputs["facts"][k]["value"]["value"] is None for k in blanked)
    assert row.status == "undetermined" and row.calculation_result["amount"] is None
    body = client.get(f"/claims/{up['claim_id']}").json()
    assert body["screen_status"] == "reupload_candidate"


def test_retryable_decision_error_retries_then_keeps_not_run(client, upload, setup, monkeypatch):
    up = _extract(upload, TableExtractor())
    decision = Recording(_error("service_unavailable", True))
    monkeypatch.setattr(review.settings, "job_retry_base_seconds", 0)
    for _ in range(2):  # attempts 1 and 2: requeued, nothing saved
        assert run_once(PostgresJobQueue(), setup, decision)
        job = _review_job(up["document_id"])
        assert (job.status, job.last_error_code) == ("queued", "DECISION_UNAVAILABLE")
        assert _rows() == []
        with engine.begin() as conn:
            conn.execute(text("UPDATE jobs SET next_retry_at = now() WHERE id = :id"), {"id": job.id})
    assert run_once(PostgresJobQueue(), setup, decision)  # last attempt: saved as not run
    [row] = _rows()
    assert _review_job(up["document_id"]).status == "succeeded"
    assert row.error == [{"item_id": "detail-1", "code": "service_unavailable", "retryable": True}]
    assert row.status == "undetermined" and row.calculation_result["amount"] is None
    pc = client.get(f"/claims/{up['claim_id']}").json()["documents"][0]["policy_check"]
    assert pc["decision_errors"] == row.error


def test_non_retryable_decision_error_is_saved_without_retry(upload, setup):
    up = _extract(upload, TableExtractor())
    assert run_once(PostgresJobQueue(), setup, Recording(_error("authentication_error", False)))
    assert _review_job(up["document_id"]).status == "succeeded"
    [row] = _rows()
    assert row.error == [{"item_id": "detail-1", "code": "authentication_error", "retryable": False}]
    assert row.status == "undetermined" and row.calculation_result["amount"] is None
    item = row.calculation_request["items"][0]["classification"]
    assert (item["execution_status"], item["treatment"], item["label"]) == ("failed", None, None)


def test_mismatched_decision_response_is_not_used(upload, setup):
    def wrong_target(r):
        r["target"] = {**r["target"], "item_id": "detail-999"}
        return r

    _extract(upload, TableExtractor())
    assert run_once(PostgresJobQueue(), setup, Recording(wrong_target))
    [row] = _rows()
    assert row.error == [{"item_id": "detail-1", "code": "DECISION_RESPONSE_MISMATCH"}]
    assert row.calculation_result["amount"] is None


def test_lost_lease_saves_nothing(upload, setup):
    up = _extract(upload, TableExtractor())

    def steal(r):  # another worker re-claimed the job while Decision AI was running
        with engine.begin() as conn:
            conn.execute(text("UPDATE jobs SET lease_token = gen_random_uuid() WHERE kind = 'review'"))
        return r

    assert run_once(PostgresJobQueue(), setup, Recording(steal))
    assert _rows() == [] and _review_job(up["document_id"]).status == "running"


def test_same_input_reuses_result_without_calling_decision_again(client, upload, setup):
    content = make_pdf()
    decision = Recording()
    _extract(upload, TableExtractor(), content=content)
    assert run_once(PostgresJobQueue(), setup, decision)
    up2 = _extract(upload, TableExtractor(), content=content)  # extraction reused -> same input_sha256
    assert run_once(PostgresJobQueue(), setup, decision)
    first, second = _rows()
    assert len(decision.calls) == 1
    assert second.reused_from_id == first.id and second.document_id == up2["document_id"]
    assert second.calculation_result == first.calculation_result and second.job_id != first.job_id
    pc = client.get(f"/claims/{up2['claim_id']}").json()["documents"][0]["policy_check"]
    assert pc["reused"] is True and pc["amount"] == 3_000_000


def test_changed_extraction_row_fails_the_review_job(client, upload, setup):
    up = _extract(upload, TableExtractor())
    with engine.begin() as conn:
        conn.execute(text("UPDATE extraction_results SET review = jsonb_set(review, '{fields,semester,normalized_value}', '1')"))
    assert run_once(PostgresJobQueue(), setup, MockDecisionClient())
    job = _review_job(up["document_id"])
    assert (job.status, job.last_error_code) == ("failed", "EXTRACTION_RESULT_NOT_FOUND")
    body = client.get(f"/claims/{up['claim_id']}").json()
    pc = body["documents"][0]["policy_check"]
    assert pc["status"] == body["policy_check"]["status"] == "failed"
    assert pc["error"] == {"code": "EXTRACTION_RESULT_NOT_FOUND", "category": "system"}
    assert body["screen_status"] == "system_failed"


def test_running_review_keeps_claim_processing(client, upload, setup):
    up = _extract(upload, TableExtractor())
    PostgresJobQueue().claim(kind=kinds.REVIEW, lease_seconds=60)
    body = client.get(f"/claims/{up['claim_id']}").json()
    assert body["screen_status"] == "processing"
    assert body["documents"][0]["policy_check"]["status"] == body["policy_check"]["status"] == "running"


def test_review_of_older_extraction_is_hidden_after_requeue(client, upload, setup):
    up = _extract(upload, TableExtractor())
    assert run_once(PostgresJobQueue(), setup, MockDecisionClient())
    with SessionLocal() as s, s.begin():
        PostgresJobQueue().enqueue(s, kind=kinds.EXTRACT, document_id=up["document_id"], input_sha256=up["sha256"])
    body = client.get(f"/claims/{up['claim_id']}").json()
    assert body["documents"][0]["policy_check"] == {"status": "pending"}


def test_metrics_line_has_rule_and_decision_time_but_no_values(upload, setup, monkeypatch):
    got = []
    monkeypatch.setattr(job_log, "emit", lambda event, *, warning=False: got.append(event))
    up = _extract(upload, TableExtractor())
    got.clear()
    assert run_once(PostgresJobQueue(), setup, MockDecisionClient())
    [e] = got
    assert (e["event"], e["outcome"], e["document_id"]) == ("review_job", "succeeded", up["document_id"])
    assert e["calculation_status"] == "calculated" and e["decision_calls"] == 1
    assert isinstance(e["rule_ms"], int) and isinstance(e["decision_ms"], int)
    text_ = json.dumps(e, ensure_ascii=False)
    assert STUDENT not in text_ and "3000000" not in text_ and "a.pdf" not in text_


# --- start-up -----------------------------------------------------------------------------------

def test_demo_fixture_matches_the_policy_inputs(policy_path):
    setup = load_setup(policy_path, DEMO_FIXTURE)
    assert setup.fixture.fixture_id == "tuition-integration-demo-v1"
    assert all(not k.startswith("document.") for k in setup.fixture.facts)


def test_no_policy_path_refuses_to_start():
    with pytest.raises(ReviewConfigError) as e:
        load_setup(None, None)
    assert e.value.code == "POLICY_NOT_CONFIGURED"


def test_missing_policy_file_refuses_to_start(tmp_path):
    with pytest.raises(ReviewConfigError) as e:
        load_setup(tmp_path / "nope.json", None)
    assert e.value.code == "POLICY_SOURCE_NOT_FOUND" and str(tmp_path) not in str(e.value)


def test_non_executable_policy_refuses_to_start(policy_path, tmp_path):
    data = json.loads(policy_path.read_text(encoding="utf-8"))
    data["execution_enabled"] = False
    path = tmp_path / "disabled.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ReviewConfigError) as e:
        load_setup(path, None)
    assert e.value.code == "POLICY_NOT_EXECUTABLE"


@pytest.mark.parametrize("override", [
    {"facts": {"document.semester": 2}},          # document values never come from the fixture
    {"facts": {"hr.unknown_key": "x"}},            # typo: not read by the policy
    {"requested_amount": -1},
    {"items_complete": "yes"},
    {"schema_version": "other"},
])
def test_bad_fixture_refuses_to_start(policy_path, tmp_path, override):
    with pytest.raises(ReviewConfigError) as e:
        load_setup(policy_path, _fixture(tmp_path, **override))
    assert e.value.code == "REVIEW_FIXTURE_INVALID"


def test_main_exits_before_claiming_without_policy(monkeypatch, caplog):
    claimed = []
    monkeypatch.setattr(review.settings, "review_policy_path", None)
    monkeypatch.setattr(review, "get_job_queue", lambda: claimed.append(1))
    with caplog.at_level(logging.ERROR), pytest.raises(SystemExit) as e:
        review.main()
    assert e.value.code == 2 and claimed == []
    assert "POLICY_NOT_CONFIGURED" in caplog.text


def test_jev_client_needs_decision_ai_installed(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def no_decision_ai(name, *a, **k):
        if name == "decision_ai":
            raise ImportError(name)
        return real_import(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", no_decision_ai)
    from app.worker.decision import DecisionClientError, make_decision_client

    with pytest.raises(DecisionClientError) as e:
        make_decision_client("jev")
    assert e.value.code == "DECISION_CLIENT_UNAVAILABLE"


def test_mock_is_the_default_client():
    assert type(review.settings).model_fields["decision_client"].default == "mock"
    assert MockDecisionClient().version == "mock"


def test_document_value_outside_the_rule_engine_model_fails_without_retry(upload, setup, caplog):
    class Negative(TableExtractor):
        def extract(self, path, **ids):
            result = super().extract(path, **ids)
            result["review"]["fields"]["paid_amount"]["normalized_value"] = -3_000_000  # not a Won amount
            return result

    up = _extract(upload, Negative())
    with caplog.at_level(logging.WARNING):
        assert run_once(PostgresJobQueue(), setup, MockDecisionClient())
    job = _review_job(up["document_id"])
    assert (job.status, job.last_error_code, job.attempt_count) == ("failed", "RULE_ENGINE_ERROR", 1)
    assert _rows() == [] and "3000000" not in caplog.text and STUDENT not in caplog.text


def test_input_keys_include_approval_limit_selectors():
    # A selector read only by select_approval_limit (not by any check) is still a caller input,
    # so a fixture may supply it. Policy: tests/rule_engine/test_limits.py scoped_policy (synthetic).
    from app.rule_engine.engine import referenced_fact_keys
    from app.worker.review_inputs import policy_input_keys
    from tests.rule_engine.test_limits import scoped_policy

    loaded, _ = scoped_policy()
    assert "school" not in referenced_fact_keys(loaded.definition)
    keys = policy_input_keys(loaded.definition)
    assert {"benefit", "school"} <= set(keys)
    assert not any(k.startswith("engine.") for k in keys)


# --- re-extraction races: GET shows only the review of the latest extraction result -----------------

class Versioned(TableExtractor):
    """A different extractor version (so the earlier result is not reused) with its own content."""

    def __init__(self, version, amount, during=None):
        super().__init__([("수업료(2026학년도 2학기)", amount)])
        self.version, self._during = version, during

    def extract(self, path, **ids):
        if self._during:
            self._during()
        result = super().extract(path, **ids)
        result["review"]["fields"]["paid_amount"]["normalized_value"] = sum(
            r["cells"]["paid_amount"]["normalized_value"] for r in result["extraction"]["tables"])
        return result


def _requeue_extract(up):
    with SessionLocal() as s, s.begin():
        PostgresJobQueue().enqueue(s, kind=kinds.EXTRACT, document_id=up["document_id"], input_sha256=up["sha256"])


def _pc(client, up):
    body = client.get(f"/claims/{up['claim_id']}").json()
    return body, body["documents"][0]["policy_check"]


def test_review_of_extract_a_is_hidden_while_newer_extract_b_waits(client, upload, setup):
    up = upload()
    # B is queued while A is still running; A finishes afterwards, so its review job id > B's id.
    assert extract.run_once(PostgresJobQueue(), Versioned("mock-a", 2_000_000, during=lambda: _requeue_extract(up)))
    assert run_once(PostgresJobQueue(), setup, MockDecisionClient())  # review of A completes
    body, pc = _pc(client, up)
    assert pc == {"status": "pending"} and body["policy_check"] == {"status": "pending"}
    assert body["screen_status"] == "processing"

    assert extract.run_once(PostgresJobQueue(), Versioned("mock-b", 3_000_000))  # B done, its review queued
    body, pc = _pc(client, up)
    assert pc["status"] == "pending" and "amount" not in pc  # A's result still hidden

    assert run_once(PostgresJobQueue(), setup, MockDecisionClient())
    body, pc = _pc(client, up)
    assert (pc["status"], pc["calculation_status"], pc["amount"]) == ("completed", "calculated", 3_000_000)
    with SessionLocal() as s:
        latest = s.scalars(select(ExtractionResult).order_by(ExtractionResult.id.desc())).first()
        assert s.get(ReviewResult, pc["result_id"]).input_sha256 == latest.bundle_sha256


def test_older_extract_finishing_last_does_not_replace_the_latest_review(client, upload, setup):
    up = upload()

    def run_b_first():  # while A runs: B is queued and finishes before A
        _requeue_extract(up)
        assert extract.run_once(PostgresJobQueue(), Versioned("mock-b", 3_000_000))

    assert extract.run_once(PostgresJobQueue(), Versioned("mock-a", 2_000_000, during=run_b_first))
    assert _review_job(up["document_id"]) is not None  # the newest review job is A's
    assert run_once(PostgresJobQueue(), setup, MockDecisionClient())  # review of B (queued first)
    assert run_once(PostgresJobQueue(), setup, MockDecisionClient())  # review of A
    assert len(_rows()) == 2
    _, pc = _pc(client, up)
    # Latest extract job is B: its review is shown, not A's although A's review job id is larger.
    assert (pc["status"], pc["amount"]) == ("completed", 3_000_000)


def test_failed_latest_extract_hides_the_earlier_review(client, upload, setup):
    up = _extract(upload, TableExtractor())
    assert run_once(PostgresJobQueue(), setup, MockDecisionClient())
    _requeue_extract(up)
    from tests.test_worker import FailingExtractor

    failing = FailingExtractor("UNSUPPORTED_FILE")
    failing.version = "mock-fail"  # a different version, so the earlier result is not reused
    assert extract.run_once(PostgresJobQueue(), failing)
    body, pc = _pc(client, up)
    assert pc == {"status": "not_available"} and body["screen_status"] == "system_failed"


def _application(amount: int) -> dict:
    return {"program_code": "TUITION", "beneficiary": "child", "student_name": STUDENT,
            "academic_year": 2026, "semester": "2", "requested_amount": amount}


def test_application_amount_wins_over_the_fixture(client, upload, setup):
    # The fixture asks 3,000,000; the applicant asks 2,800,000 for a 3,000,000 table: exact mode -> violation.
    up = _extract(upload, TableExtractor(), application=_application(2_800_000))
    assert run_once(PostgresJobQueue(), setup, MockDecisionClient())
    [row] = _rows()
    requested = row.inputs["money"]["requested_amount"]
    assert (requested["source"], requested["field"]) == ("application", "claims.application.requested_amount")
    assert {k: requested["value"][k] for k in ("state", "value", "unit", "method")} == {
        "state": "available", "value": 2_800_000, "unit": "KRW", "method": "claim_application"}
    # Not entered by the applicant and never the fixture: the table's 감면 + 직접지급 columns.
    deductible = row.inputs["money"]["deductible_amount"]
    assert (deductible["source"], deductible["value"]["value"]) == ("document", 1_000_000)
    assert deductible["field"] == "review.fields.scholarship_reduction + review.fields.scholarship_direct"
    assert row.status == "policy_violation"
    pc = client.get(f"/claims/{up['claim_id']}").json()["documents"][0]["policy_check"]
    assert pc["inputs"]["money"]["requested_amount"]["source"] == "application"


def test_same_file_with_another_application_is_not_reused(client, upload, setup):
    content = make_pdf()
    decision = Recording()
    _extract(upload, TableExtractor(), content=content, application=_application(3_000_000))
    _extract(upload, TableExtractor(), content=content, application=_application(2_800_000))
    _extract(upload, TableExtractor(), content=content, application=_application(3_000_000))
    for _ in range(3):
        assert run_once(PostgresJobQueue(), setup, decision)
    first, other, same = _rows()
    assert other.reused_from_id is None and other.reuse_key != first.reuse_key
    assert (first.status, other.status) == ("calculated", "policy_violation")
    assert same.reused_from_id == first.id  # same file and same application: reused
