"""#157: 학자금 v3 J1·J4 규칙 우선 + 규칙이 못 정하면 Jev. 가상 영수증, 고정 Jev 응답(네트워크 없음)."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.rule_engine.policy_compiler import compile_authoring_bytes, compiled_policy_bytes
from app.rule_engine.policy_loader import parse_policy_yaml
from app.worker.bundle import bundle_sha256
from tests.automatic_decision.test_tuition_jev_worker import FixedJev, WorkerTestClient

ROOT = Path(__file__).resolve().parents[2]
EX = ROOT / "policies/examples"


def _run(tmp_path, monkeypatch, change=None, application=None, document="tuition_payment_certificate",
         term="semester_2", client=None):
    pytest.importorskip("decision_ai.transmission")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://test@localhost/test")
    from app.worker.review import _review, load_setup
    policy = compile_authoring_bytes((EX / "tuition_automatic_v3_authoring.yaml").read_bytes(),
                                     parse_policy_yaml((EX / "tuition_automatic_v3_bindings.yaml").read_bytes()))
    destination = tmp_path / "v3.json"
    destination.write_bytes(compiled_policy_bytes(policy))
    bundle = json.loads((ROOT / "app/worker/mock_data/integrated_receipt.json").read_text())
    if change:
        change(bundle)
    extraction, review = bundle["extraction"], bundle["review"]
    identity = {key: extraction[key] for key in ("document_id", "extraction_run_id")}
    contexts = tmp_path / "context.json"
    contexts.write_text(json.dumps({
        "schema_version": "be-decision-context-v2", "records": [],
        "document_approvals": [{
            "target": identity, "policy": policy.ref.model_dump(mode="json"),
            "bundle_sha256": bundle_sha256(extraction, review), "submission_id": "document-1",
            "text": {"evidence_ids": [e["id"] for e in extraction["evidence"]], "text_origin": "auto_masked",
                     "external_text_reviewed": False, "readability": "readable"},
        }],
    }))
    setup = load_setup(destination, ROOT / "app/worker/review_fixtures/tuition_integration_demo.json", contexts)
    jev = FixedJev(document, term)
    data = SimpleNamespace(**bundle, result_id=1, application=application or {
        "beneficiary": "child", "student_name": "가상 학생", "academic_year": 2026, "semester": "2",
        "requested_amount": 3_000_000})
    job = SimpleNamespace(document_id=1, run_id="run", attempt_count=1, max_attempts=2)
    outcome = _review(job, data, setup, client or WorkerTestClient(jev))
    rows = {r["condition_id"]: r for r in outcome.calculation_result["condition_results"]}
    assert None not in outcome.decision_responses
    responses = {r["condition_id"]: r for r in outcome.decision_responses}
    return jev, rows, responses


def _set(bundle, name, **values):
    for layer in ("extraction", "review"):
        field = bundle[layer]["fields"].get(name)
        if field is not None:
            field.update(values)


def test_rule_pass_does_not_call_jev(tmp_path, monkeypatch):
    jev, rows, responses = _run(tmp_path, monkeypatch)
    assert "document_kind" not in jev.calls and "term_regular" not in jev.calls
    assert rows["document_kind"]["status"] == "pass" and rows["term_regular"]["status"] == "pass"
    assert "document_kind" not in responses and "term_regular" not in responses


def test_unrecognized_document_type_is_judged_by_jev(tmp_path, monkeypatch):
    jev, rows, _ = _run(tmp_path, monkeypatch, lambda b: b["extraction"].update(document_type="unknown"),
                        document="receipt")
    assert "document_kind" in jev.calls
    assert rows["document_kind"]["status"] == "pass"


def test_unread_semester_passes_only_with_the_applied_semester(tmp_path, monkeypatch):
    unread = lambda b: _set(b, "semester", status="needs_review", reason="가상 판독 보류")  # noqa: E731
    jev, rows, _ = _run(tmp_path, monkeypatch, unread, term="semester_2")
    assert "term_regular" in jev.calls and rows["term_regular"]["status"] == "pass"
    jev, rows, responses = _run(tmp_path, monkeypatch, unread, term="semester_1")
    assert "term_regular" in jev.calls and rows["term_regular"]["status"] == "review"
    assert responses["term_regular"]["condition_status"] == "needs_review"


def test_year_mismatch_stays_hr_even_if_jev_agrees_on_the_semester(tmp_path, monkeypatch):
    app = {"beneficiary": "child", "student_name": "가상 학생", "academic_year": 2025, "semester": "2",
           "requested_amount": 3_000_000}
    jev, rows, responses = _run(tmp_path, monkeypatch, application=app, term="semester_2")
    assert "term_regular" not in jev.calls
    assert rows["term_regular"]["status"] == "review"
    assert responses["term_regular"]["reasons"] == ["TERM_YEAR_MISMATCH"]


def test_real_decision_client_keeps_the_j4_result(tmp_path, monkeypatch):
    """실제 DecisionAiClient(모델 호출만 고정)로 J4 대체 경로가 결과를 잃지 않는다(#157 실호출에서 발견)."""
    pytest.importorskip("decision_ai.transmission")
    from tests.vehicle_review_support import jev_client
    client, fixed = jev_client(monkeypatch, {"term_regular": "semester_2"})
    unread = lambda b: _set(b, "semester", status="needs_review", reason="가상 판독 보류")  # noqa: E731
    jev, rows, responses = _run(tmp_path, monkeypatch, unread, client=client)
    assert [c["question_id"] for c in fixed.calls] == ["term_regular"]
    assert responses["term_regular"]["judgment"]["value"] == "semester_2"
    assert rows["term_regular"]["status"] == "pass"

