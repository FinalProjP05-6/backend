import copy
import json
from dataclasses import replace
from pathlib import Path

import pytest

from app.rule_engine import check
from app.rule_engine.policy_compiler import compile_authoring_bytes
from app.rule_engine.policy_loader import PolicyResolver, load_policy_bytes, parse_policy_yaml
from app.rule_engine.schemas import CheckRequest
from app.worker.review_inputs import build_inputs, load_fixture, policy_input_keys


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def policy(request):
    loaded = compile_authoring_bytes((ROOT / "policies/examples/tuition_integration_authoring.yaml").read_bytes(),
        parse_policy_yaml((ROOT / "policies/examples/tuition_integration_bindings.yaml").read_bytes()))
    raw = loaded.definition.model_dump(mode="json")
    raw["policy_version"] = "BE-HANDOFF-TEST-v1"
    for clause in raw["clauses"]: clause["policy_version"] = raw["policy_version"]
    scholarship_values = (["scholarship_row_absent", "scholarship_amount_reconciled", "scholarship_field_missing"]
                          if getattr(request, "param", None) == "amount_only" else
                          ["tuition_discount", "no_scholarship", "scholarship_row_absent", "scholarship_amount_reconciled"])
    for name, passed, failed in [("term_regular", ["regular"], ["seasonal"]),
                                 ("payment_status", ["paid"], ["unpaid"]),
                                 ("scholarship_class", scholarship_values, [])]:
        raw["conditions"].append({"id":name, "stage":1, "method":"jev", "configuration_status":"confirmed",
            "sources":["SYNTHETIC"], "clauses":["INTEGRATION-ASSUMPTIONS"], "checks":[], "benefit_ids":[],
            "decision":{"scope":"all_documents", "pass_values":passed, "fail_values":failed}})
    raw["conditions"][-1]["decision"]["scholarship_mode"] = (
        "amount_only" if getattr(request, "param", None) == "amount_only" else "structured"
    )
    return load_policy_bytes(json.dumps(raw, ensure_ascii=False).encode())


@pytest.fixture
def data(policy):
    bundle = json.loads((ROOT / "app/worker/mock_data/integrated_receipt.json").read_text())
    extraction, review = bundle["extraction"], bundle["review"]
    extraction["document_type"] = "tuition_payment_table"
    cell = copy.deepcopy(extraction["fields"]["paid_amount"])
    cell["evidence_refs"] = ["row-amount"]
    for part in (extraction, review):
        part["fields"]["gross_education_amount"] = copy.deepcopy(cell)
        for name, amount in [("scholarship_reduction", 1_000_000), ("scholarship_direct", 0)]:
            part["fields"][name] = {**copy.deepcopy(cell), "normalized_value":amount,
                "raw_value":str(amount), "evidence_refs":[name]}
    extraction["tables"] = [{"id":"row-1", "kind":"detail", "raw_label":"수업료", "evidence_refs":["row-label"],
        "cells":{"paid_amount":copy.deepcopy(cell), "gross_education_amount":copy.deepcopy(cell)}}]
    for name, text in [("row-label","수업료"), ("row-amount","3,000,000"),
                       ("term","2026학년도 2학기는 정규 학기입니다"), ("paid","2026학년도 2학기 등록금 납부 완료"),
                       ("scholarship_reduction","학비 감면 1,000,000원"), ("scholarship_direct","직접 지급 0원")]:
        extraction["evidence"].append({"id":name, "document_id":extraction["document_id"], "text":text,
                                       "page":1, "bbox":[0,0,100,20]})
    keys = policy_input_keys(policy.definition)
    fixture = load_fixture(ROOT / "app/worker/review_fixtures/tuition_integration_demo.json", input_keys=keys)
    fixture = replace(fixture, money={**fixture.money, "requested_amount":3_000_000})
    inputs = build_inputs(extraction, review, input_keys=keys, fixture=fixture)
    initial = CheckRequest(request_id="check-test", submission_id="submission-test", policy=policy.ref,
        documents=[inputs.document], facts=inputs.facts)
    from app.worker.school_review import SCHOOL_FACT, SchoolReview
    if SCHOOL_FACT in inputs.facts:
        value, record = SchoolReview().prepare(initial.facts, conditions=policy.definition.conditions,
            school_field=review["fields"]["school_name"], evidence_ids={e["id"] for e in extraction["evidence"]})
        inputs.facts[SCHOOL_FACT] = value.model_dump(mode="json")
        initial.facts[SCHOOL_FACT] = value
        inputs.record["facts"][SCHOOL_FACT] = {"source":"rag_school_registry", "value":inputs.facts[SCHOOL_FACT]}
        inputs.record["school_review"] = record
    checked = check(initial, resolver=PolicyResolver([policy]))
    return bundle, inputs, initial, checked, fixture
