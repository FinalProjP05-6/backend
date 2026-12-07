import copy
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.rule_engine.policy_loader import PolicyResolver
from app.worker.decision import MockDecisionClient
from app.worker.review_inputs import load_fixture, policy_input_keys
from tests.scholarship_fields import as_payment_table_scholarship


ROOT = Path(__file__).resolve().parents[2]


def worker_parts(loaded, schools, monkeypatch, name="서울대학교"):
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://test@localhost/test")
    from app.worker.review import ReviewSetup
    keys = policy_input_keys(loaded.definition)
    fixture = load_fixture(ROOT / "app/worker/review_fixtures/tuition_integration_demo.json", input_keys=keys)
    fixture = replace(fixture, money={**fixture.money, "requested_amount": 3_000_000})
    setup = ReviewSetup(loaded, PolicyResolver([loaded]), keys, fixture, schools)
    bundle = json.loads((ROOT / "app/worker/mock_data/integrated_receipt.json").read_text())
    bundle["extraction"]["document_type"] = "tuition_payment_table"
    as_payment_table_scholarship(bundle["extraction"], bundle["review"])
    for part in (bundle["extraction"], bundle["review"]):
        part["fields"]["school_name"].update(raw_value=name, normalized_value=name)
    cell = copy.deepcopy(bundle["review"]["fields"]["paid_amount"])
    bundle["extraction"]["tables"] = [{"id": "row-1", "kind": "detail", "raw_label": "수업료",
        "evidence_refs": [], "cells": {"paid_amount": cell}}]
    data = SimpleNamespace(**bundle, result_id=1, application=None)
    job = SimpleNamespace(document_id=1, run_id="demo", attempt_count=1, max_attempts=2)
    return setup, data, job


def test_actual_worker_uses_registry_and_preserves_provenance(loaded, schools, monkeypatch):
    setup, data, job = worker_parts(loaded, schools, monkeypatch)
    from app.worker.review import _review
    outcome = _review(job, data, setup, MockDecisionClient())
    assert outcome.calculation_result["amount"] == 3_000_000
    facts = outcome.inputs.record["facts"]
    assert facts["registry.school_type"]["source"] == "rag_school_registry"
    assert facts["registry.school_type"]["value"]["value"] == "대학교"
    assert outcome.inputs.record["school_review"]["lookup"]["candidates"][0]["school_id"]


@pytest.mark.parametrize("name", ["가상대학교", "서울대학교 평생교육원"])
def test_uncertain_school_never_produces_payment(loaded, schools, monkeypatch, name):
    setup, data, job = worker_parts(loaded, schools, monkeypatch, name)
    from app.worker.review import _review
    outcome = _review(job, data, setup, MockDecisionClient())
    assert outcome.calculation_result["amount"] is None
    school = next(r for r in outcome.check_result["results"] if r["condition_id"] == "school_official")
    assert school["status"] == "review"
    if "평생교육원" in name:
        assert outcome.decision_requests[0]["condition_id"] == "school_official"
        assert outcome.decision_responses[0]["execution_status"] == "skipped"


def test_high_model_probability_cannot_override_subunit(loaded, schools, monkeypatch):
    class Confident(MockDecisionClient):
        def classify_school(self, request):
            return {"execution_status": "completed", "condition_status": "classified",
                    "judgment": {"value": "4년제 대학"}, "model_result": {"confidence": 1.0}}
    setup, data, job = worker_parts(loaded, schools, monkeypatch, "서울대학교 평생교육원")
    from app.worker.review import _review
    outcome = _review(job, data, setup, Confident())
    assert outcome.inputs.record["school_review"]["j3_response"]["model_result"]["confidence"] == 1.0
    assert outcome.calculation_result["amount"] is None


def test_transient_j3_errors_follow_worker_retry_budget(loaded, schools, monkeypatch):
    class Timeout(MockDecisionClient):
        def classify_school(self, request):
            return {"execution_status": "failed", "condition_status": "error",
                    "error": {"code": "timeout", "retryable": True}}
    setup, data, job = worker_parts(loaded, schools, monkeypatch, "서울대학교 평생교육원")
    from app.worker.review import _review, RetryLater
    with pytest.raises(RetryLater):
        _review(job, data, setup, Timeout())
    job.attempt_count = job.max_attempts
    outcome = _review(job, data, setup, Timeout())
    assert outcome.calculation_result["amount"] is None
    assert outcome.errors[0]["condition_id"] == "school_official"


def test_existing_policy_failure_skips_j3(loaded, schools, monkeypatch):
    class MustNotCall(MockDecisionClient):
        def classify_school(self, request):
            raise AssertionError("J3 must not run")
    setup, data, job = worker_parts(loaded, schools, monkeypatch, "서울대학교 평생교육원")
    setup = replace(setup, fixture=replace(setup.fixture,
        facts={**setup.fixture.facts, "history.couple_duplicate": True}))
    from app.worker.review import _review
    outcome = _review(job, data, setup, MustNotCall())
    assert outcome.decision_responses[0]["execution_status"] == "skipped"
    assert outcome.calculation_result["status"] == "policy_violation"


def test_registry_version_changes_result_reuse_key(loaded, schools, monkeypatch):
    setup, _, job = worker_parts(loaded, schools, monkeypatch)
    job.input_sha256 = "a" * 64
    from app.worker.review import _reuse_key
    original = _reuse_key(job, setup, MockDecisionClient(), None)
    schools.version += ":changed"
    assert _reuse_key(job, setup, MockDecisionClient(), None) != original


def test_school_review_preserves_actual_application_amount(loaded, schools, monkeypatch):
    setup, data, job = worker_parts(loaded, schools, monkeypatch)
    setup = replace(setup, fixture=replace(setup.fixture,
        money={**setup.fixture.money, "requested_amount": 4_000_000}))
    data.application = {"requested_amount": 3_000_000}
    from app.worker.review import _review
    outcome = _review(job, data, setup, MockDecisionClient())
    assert outcome.calculation_result["amount"] == 3_000_000
    assert outcome.inputs.record["money"]["requested_amount"]["source"] == "application"
    assert outcome.inputs.record["facts"]["registry.school_type"]["source"] == "rag_school_registry"


def test_application_and_input_rules_independently_invalidate_school_result(loaded, schools, monkeypatch):
    setup, _, job = worker_parts(loaded, schools, monkeypatch)
    job.input_sha256 = "a" * 64
    from app.worker import review
    client = MockDecisionClient()
    application = {"requested_amount": 3_000_000}
    original = review._reuse_key(job, setup, client, application)
    assert review._reuse_key(job, setup, client, {"requested_amount": 4_000_000}) != original
    monkeypatch.setattr(review, "INPUT_RULES_VERSION", review.INPUT_RULES_VERSION + ":changed")
    assert review._reuse_key(job, setup, client, application) != original
