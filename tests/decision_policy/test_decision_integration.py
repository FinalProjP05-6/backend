"""실제 Decision AI·JevClient, 고정 SDK 응답. 네트워크·API 키·DB 없음.

Decision AI는 BE의 optional dependency다. PYTHONPATH로 검토할 소스를 지정하거나
설치한 환경에서 실행한다. 미설치 CI에서는 순수 정책 연결 테스트만 실행한다.
"""

import copy
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

decision_ai = pytest.importorskip("decision_ai")

from app.rule_engine import check, calculate, select_plan
from app.rule_engine.errors import PolicyValidationError
from app.rule_engine.execution_schemas import CalculationRequestV2
from app.rule_engine.policy_loader import PolicyResolver, load_policy_bytes
from app.rule_engine.schemas import CheckRequest
from app.rule_engine.decision_adapter import adapt_item_classification
from app.worker.decision import DecisionAiClient
from app.worker.decision_policy import RuntimePolicyProvider
from app.worker.review_inputs import build_inputs, load_fixture, policy_input_keys
from tests.scholarship_fields import as_payment_table_scholarship

ROOT = Path(__file__).resolve().parents[2]


class FixedSDK:
    def __init__(self, choice):
        self.choice = choice
        self.calls = []

    def system_one(self, **kwargs):
        self.calls.append(kwargs)
        options = kwargs["questions"]["item_class"].criteria
        answer = SimpleNamespace(choice=self.choice, confidence=1.0,
                                 probabilities={key: float(key == self.choice) for key in options})
        return SimpleNamespace(choices={"item_class": answer}, model="offline-fixed-sdk")

    def close(self):
        pass


def document(label="수업료"):
    bundle = json.loads((ROOT / "app/worker/mock_data/integrated_receipt.json").read_text())
    extraction, review = bundle["extraction"], bundle["review"]
    extraction["document_type"] = "tuition_payment_table"
    as_payment_table_scholarship(extraction, review)
    cell = copy.deepcopy(extraction["fields"]["paid_amount"])
    cell["evidence_refs"] = ["demo-amount"]
    for part in (extraction, review):
        part["fields"]["gross_education_amount"] = copy.deepcopy(cell)
    extraction["tables"] = [{"id": "detail-1", "kind": "detail", "raw_label": label,
        "evidence_refs": ["demo-label"], "cells": {
            "gross_education_amount": copy.deepcopy(cell), "paid_amount": copy.deepcopy(cell)}}]
    extraction["evidence"].extend([
        {"id": "demo-label", "document_id": extraction["document_id"], "text": label},
        {"id": "demo-amount", "document_id": extraction["document_id"], "text": "3,000,000"},
    ])
    return bundle


def request_for(loaded, label="수업료"):
    bundle = document(label)
    keys = policy_input_keys(loaded.definition)
    fixture = load_fixture(ROOT / "app/worker/review_fixtures/tuition_integration_demo.json", input_keys=keys)
    fixture = replace(fixture, money={**fixture.money, "requested_amount": 3_000_000})
    inputs = build_inputs(bundle["extraction"], bundle["review"], input_keys=keys, fixture=fixture)
    initial = CheckRequest(request_id="check-demo", submission_id="submission-demo", policy=loaded.ref,
                           documents=[inputs.document], facts=inputs.facts)
    from app.worker.school_review import SCHOOL_FACT, SchoolReview
    if SCHOOL_FACT in inputs.facts:
        value, _ = SchoolReview().prepare(initial.facts, conditions=loaded.definition.conditions,
            school_field=bundle["review"]["fields"]["school_name"],
            evidence_ids={e["id"] for e in bundle["extraction"]["evidence"]})
        inputs.facts[SCHOOL_FACT] = value.model_dump(mode="json")
        initial.facts[SCHOOL_FACT] = value
    checked = check(initial, resolver=PolicyResolver([loaded]))
    request = {"schema_version": "decision-common-request-v1-draft", "request_id": "decision-demo",
        "condition_id": "item_class", "target": {"kind": "row", **inputs.document.model_dump(), "item_id": "detail-1"},
        "documents": [bundle], "policy_version": loaded.ref.policy_version,
        "rule_results": [row.to_decision_rule() for row in checked.results], "context": {}}
    return request, inputs, initial, checked


def client_for(monkeypatch, choice):
    sdk = FixedSDK(choice)
    monkeypatch.setattr(decision_ai.JevClient, "from_env", lambda: decision_ai.JevClient(sdk))
    monkeypatch.setattr("app.worker.decision._installed_version", lambda: "offline-source")
    return DecisionAiClient(), sdk


def test_real_decide_reaches_sdk_and_calculate_with_be_policy(loaded, plan, monkeypatch):
    request, inputs, initial, checked = request_for(loaded)
    client, sdk = client_for(monkeypatch, "수업료")
    before = copy.deepcopy(request)
    response = client.decide(request, policy=loaded, plan=plan)
    assert response["execution_status"] == "completed"
    assert response["judgment"] == {"value": "수업료", "treatment": "support"}
    assert response["policy_version"] == loaded.ref.policy_version
    assert request == before
    assert len(sdk.calls) == 1
    basis = json.loads(sdk.calls[0]["state"]["policy_clauses"][0]["text"])
    assert basis["policy"] == loaded.ref.model_dump(mode="json")
    assert basis["support_labels"] == list(plan.support_labels)
    classification = adapt_item_classification(response, request_id=request["request_id"], condition_id="item_class",
        policy=loaded.ref, target=request["target"], rule_results=request["rule_results"])
    calc = CalculationRequestV2.model_validate({"request_id": "calculate-demo", "submission_id": initial.submission_id,
        "policy": loaded.ref.model_dump(), "initial_check": initial.model_dump(), "checks": checked.model_dump(),
        "items": [{**inputs.items[0], "classification": classification.model_dump()}],
        "items_complete": inputs.items_complete, "facts": {}, **inputs.money, "decisions": []})
    result = calculate(calc, resolver=PolicyResolver([loaded]))
    assert result.status == "calculated"
    assert result.amount == 3_000_000
    assert not result.pending_condition_ids


def test_be_policy_change_changes_decision_treatment(loaded, monkeypatch):
    raw = loaded.definition.model_dump(mode="json")
    raw["policy_version"] = "BE-TEST-v2"
    for clause in raw["clauses"]:
        clause["policy_version"] = raw["policy_version"]
    plan_data = raw["calculation_cases"][0]["plan"]
    plan_data["support_labels"].remove("학생회비")
    plan_data["exclude_labels"].append("학생회비")
    changed = load_policy_bytes(json.dumps(raw, ensure_ascii=False).encode())
    for policy, expected in [(loaded, "support"), (changed, "exclude")]:
        request, *_ = request_for(policy, "학생회비")
        client, sdk = client_for(monkeypatch, "학생회비")
        result = client.decide(request, policy=policy, plan=policy.definition.calculation_cases[0].plan)
        assert result["judgment"]["treatment"] == expected
        assert result["policy_version"] == policy.ref.policy_version
        assert len(sdk.calls) == 1


@pytest.mark.parametrize("change", ["version", "condition", "missing_policy", "foreign_plan"])
def test_mismatched_context_never_reaches_sdk(loaded, plan, monkeypatch, change):
    request, *_ = request_for(loaded)
    client, sdk = client_for(monkeypatch, "수업료")
    if change == "version":
        request["policy_version"] = "OTHER"
    if change == "condition":
        request["condition_id"] = "school_official"
    if change == "foreign_plan":
        plan = plan.model_copy(update={"support_labels": ("다른 기준",)})
    with pytest.raises(PolicyValidationError):
        client.decide(request, policy=None if change == "missing_policy" else loaded, plan=plan)
    assert sdk.calls == []


def test_existing_failure_and_uncertain_mapping_are_preserved(loaded, plan, monkeypatch):
    request, *_ = request_for(loaded)
    client, sdk = client_for(monkeypatch, "기숙사비")
    # 모델이 지원 항목 원문을 다른 제외 항목으로 분류해도 그대로 확정하지 않는다.
    result = client.decide(request, policy=loaded, plan=plan)
    assert result["condition_status"] == "needs_review"
    assert result["judgment"]["treatment"] is None
    request["rule_results"][0]["status"] = "fail"
    result = client.decide(request, policy=loaded, plan=plan)
    assert result["execution_status"] == "skipped"
    assert len(sdk.calls) == 1


def test_provider_keeps_version_and_uses_only_policy_options(loaded, plan):
    provider = RuntimePolicyProvider(loaded, plan)
    question = provider.build({"raw_name": "수업료", "amount": 100, "amount_semantics": "gross_education_amount"}, loaded.ref.policy_version)
    assert set(question.options) == set((*plan.support_labels, *plan.exclude_labels, "판단 불가"))
    with pytest.raises(PolicyValidationError):
        provider.build({"raw_name": "수업료"}, "OTHER")


@pytest.mark.parametrize("application,fixture_requested", [(None, 3_000_000), ({"requested_amount": 3_000_000}, 4_000_000)])
def test_worker_passes_its_selected_policy_to_real_decision(loaded, monkeypatch, application, fixture_requested):
    # 엔진 생성까지만 하며 DB 세션·큐·네트워크는 사용하지 않는다.
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://test@localhost/test")
    from app.worker.review import ReviewSetup, _review

    keys = policy_input_keys(loaded.definition)
    fixture = load_fixture(ROOT / "app/worker/review_fixtures/tuition_integration_demo.json", input_keys=keys)
    fixture = replace(fixture, money={**fixture.money, "requested_amount": fixture_requested})
    from app.worker.school_review import SchoolReview
    setup = ReviewSetup(loaded, PolicyResolver([loaded]), keys, fixture, school_registry=SchoolReview())
    bundle = document()
    data = SimpleNamespace(**bundle, result_id=1, application=application)
    job = SimpleNamespace(document_id=1, run_id="demo-run", attempt_count=1, max_attempts=3)
    client, sdk = client_for(monkeypatch, "수업료")
    outcome = _review(job, data, setup, client)
    assert outcome.calculation_result["amount"] == 3_000_000
    assert outcome.calculation_request["requested_amount"]["value"] == 3_000_000
    assert outcome.inputs.record["money"]["requested_amount"]["source"] == ("application" if application else "fixture")
    assert outcome.decision_responses[0]["policy_version"] == loaded.ref.policy_version
    assert outcome.decision_requests[0]["policy_version"] == loaded.ref.policy_version
    assert len(sdk.calls) == 1
