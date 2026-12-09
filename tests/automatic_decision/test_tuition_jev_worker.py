import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

import pytest

from app.rule_engine.policy_compiler import compiled_policy_bytes
from app.worker.bundle import bundle_sha256
from app.worker.compile_tuition_jev_policy import compile_policy
from app.worker.decision import MockDecisionClient
from app.worker.tuition_jev import classify_approved_document


ROOT = Path(__file__).resolve().parents[2]


class FixedJev:
    def __init__(self, document_choice, term_choice):
        self.choices = {"document_kind": document_choice, "term_regular": term_choice}
        self.calls = []

    def classify(self, **kwargs):
        condition = kwargs["question_id"]
        self.calls.append(condition)
        choice = self.choices[condition]
        return SimpleNamespace(choice=choice, confidence=.99, model_dump=lambda **_: {
            "choice": choice, "confidence": .99, "probabilities": {choice: 1.0},
            "model": "test-jev", "elapsed_seconds": 0,
        })


class WorkerTestClient(MockDecisionClient):
    def __init__(self, jev):
        self.jev = jev

    def decide(self, request, *, policy, plan):
        if request["condition_id"] in self.jev.choices:
            return classify_approved_document(request, self.jev)
        return super().decide(request, policy=policy, plan=plan)


@pytest.mark.parametrize(("approved", "document_choice", "expected"), [
    (True, "tuition_payment_certificate", "pass"),
    (True, "tuition_invoice", "review"),
    (False, "tuition_payment_certificate", None),
])
def test_worker_runs_and_saves_j1_j4_with_reviewed_evidence(tmp_path, monkeypatch, approved, document_choice, expected):
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://test@localhost/test")
    from app.worker.review import _review, load_setup

    library = ModuleType("decision_ai")
    library.JevError = type("JevError", (Exception,), {})
    library.is_retryable_error = lambda code: False
    monkeypatch.setitem(sys.modules, "decision_ai", library)
    policy = compile_policy(ROOT / "policies/examples")
    destination = tmp_path / "runtime.json"
    destination.write_bytes(compiled_policy_bytes(policy))
    bundle = json.loads((ROOT / "app/worker/mock_data/integrated_receipt.json").read_text())
    extraction, review = bundle["extraction"], bundle["review"]
    identity = {key: extraction[key] for key in ("document_id", "extraction_run_id")}
    evidence = [line["id"] for line in extraction["evidence"]]
    contexts = tmp_path / "context.json"
    contexts.write_text(json.dumps({
        "schema_version": "be-decision-context-v2", "records": [],
        "document_approvals": [{
            "target": identity, "policy": policy.ref.model_dump(mode="json"),
            "bundle_sha256": bundle_sha256(extraction, review), "submission_id": "document-1",
            "text": {"evidence_ids": evidence, "text_origin": "synthetic",
                     "external_text_reviewed": approved, "readability": "readable"},
        }],
    }))
    setup = load_setup(destination, ROOT / "app/worker/review_fixtures/tuition_integration_demo.json", contexts)
    jev = FixedJev(document_choice, "semester_2")
    data = SimpleNamespace(**bundle, result_id=1, application={
        "beneficiary": "child", "student_name": "가상 학생", "academic_year": 2026, "semester": "2",
        "requested_amount": 3_000_000,
    })
    job = SimpleNamespace(document_id=1, run_id="run", attempt_count=1, max_attempts=2)
    outcome = _review(job, data, setup, WorkerTestClient(jev))
    assert set(jev.calls) == ({"document_kind", "term_regular"} if approved else set())
    responses = {r["condition_id"]: r for r in outcome.decision_responses}
    assert responses["document_kind"]["execution_status"] == ("completed" if approved else "skipped")
    assert responses["term_regular"]["execution_status"] == ("completed" if approved else "skipped")
    conditions = {r["condition_id"]: r["status"] for r in outcome.calculation_result["condition_results"]}
    assert conditions.get("document_kind") == expected
    assert conditions.get("term_regular") == ("pass" if approved else None)
    assert conditions["school_official"] == "pass"
    stored = next(r for r in outcome.decision_requests if r["condition_id"] == "document_kind")
    assert stored["documents"] == [{"extraction_result_id": 1, **identity}]


@pytest.mark.parametrize(("leak", "called"), [(False, True), (True, False)])
def test_auto_masked_upload_excerpt_calls_jev_without_human_review(tmp_path, monkeypatch, leak, called):
    """#151: auto_masked 발췌는 사람 검토 없이 J1·J4를 부르고, 보낼 줄에 식별자가 남으면 보류한다."""
    pytest.importorskip("decision_ai.transmission")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://test@localhost/test")
    from app.worker.review import _review, load_setup

    policy = compile_policy(ROOT / "policies/examples")
    destination = tmp_path / "runtime.json"
    destination.write_bytes(compiled_policy_bytes(policy))
    bundle = json.loads((ROOT / "app/worker/mock_data/integrated_receipt.json").read_text())
    extraction, review = bundle["extraction"], bundle["review"]
    if leak:
        first = extraction["evidence"][0]
        first["text"] = first["text"] + " 010-1234-5678"
    identity = {key: extraction[key] for key in ("document_id", "extraction_run_id")}
    evidence = [line["id"] for line in extraction["evidence"]]
    contexts = tmp_path / "context.json"
    contexts.write_text(json.dumps({
        "schema_version": "be-decision-context-v2", "records": [],
        "document_approvals": [{
            "target": identity, "policy": policy.ref.model_dump(mode="json"),
            "bundle_sha256": bundle_sha256(extraction, review), "submission_id": "document-1",
            "text": {"evidence_ids": evidence, "text_origin": "auto_masked",
                     "external_text_reviewed": False, "readability": "readable"},
        }],
    }))
    setup = load_setup(destination, ROOT / "app/worker/review_fixtures/tuition_integration_demo.json", contexts)
    jev = FixedJev("tuition_payment_certificate", "semester_2")
    data = SimpleNamespace(**bundle, result_id=1, application={
        "beneficiary": "child", "student_name": "가상 학생", "academic_year": 2026, "semester": "2",
        "requested_amount": 3_000_000,
    })
    job = SimpleNamespace(document_id=1, run_id="run", attempt_count=1, max_attempts=2)
    outcome = _review(job, data, setup, WorkerTestClient(jev))
    responses = {r["condition_id"]: r for r in outcome.decision_responses}
    if called:
        assert set(jev.calls) == {"document_kind", "term_regular"}
        assert responses["document_kind"]["execution_status"] == "completed"
    else:
        assert "document_kind" not in jev.calls
        assert responses["document_kind"]["reasons"] == ["AUTO_MASKED_IDENTIFIER_LEFT"]
