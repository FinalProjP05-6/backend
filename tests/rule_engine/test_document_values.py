"""상태·후보·근거의 보존과 잘못된 추출 입력의 명시적 거부를 검증한다."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest
from pydantic import ValidationError

from app.rule_engine.be_adapter import to_be_failure
from app.rule_engine.document_values import DocumentValueError, to_rule_value
from app.rule_engine.schemas import DocumentRef, Money, Scalar, Value

DOCUMENT = DocumentRef(document_id="synthetic-doc", extraction_run_id="synthetic-run")


def field_for(status="extracted", value=0):
    return {
        "status": status, "normalized_value": value,
        "reason": "가상 추출 근거", "method": "synthetic_fixture",
        "evidence_refs": ["L1", "L2"], "raw_value": "가상 원문",
    }


@pytest.mark.parametrize("status,value,state", [
    ("extracted", 0, "available"),
    ("extracted", 1200, "available"),
    ("extracted", -1200, "available"),
    ("extracted", "가상 학교", "available"),
    ("extracted", False, "available"),
    ("not_found", None, "unavailable"),
    ("not_present", None, "not_present"),
    ("unreadable", None, "unreadable"),
    ("unreadable", 1200, "unreadable"),
    ("not_in_template", None, "not_in_template"),
    ("needs_review", None, "needs_review"),
    ("needs_review", 0, "needs_review"),
    ("needs_review", 1200, "needs_review"),
    ("conflict", None, "conflict"),
    ("conflict", 0, "conflict"),
    ("conflict", 1200, "conflict"),
])
def test_document_states_preserve_values_and_evidence(status, value, state):
    source = field_for(status, value)
    result = to_rule_value(source, document=DOCUMENT)
    assert result.state == state
    assert result.value == value and type(result.value) is type(value)
    assert result.reason == source["reason"] and result.method == source["method"]
    assert [r.model_dump() for r in result.evidence_refs] == [
        {**DOCUMENT.model_dump(), "evidence_id": "L1"},
        {**DOCUMENT.model_dump(), "evidence_id": "L2"},
    ]
    assert Value[Scalar].model_validate_json(result.model_dump_json()) == result


def test_zero_absence_and_uncertainty_remain_distinct():
    states = [to_rule_value(field_for(s, v), document=DOCUMENT) for s, v in [
        ("extracted", 0), ("not_found", None), ("not_present", None),
        ("unreadable", None), ("needs_review", 0), ("conflict", 0),
    ]]
    assert len({x.state for x in states}) == 6
    assert states[0].value == 0
    assert all(x.value is None for x in states[1:4])
    assert all(x.state != "available" for x in states[1:])


@pytest.mark.parametrize("status,value", [
    ("extracted", None), ("not_found", 0), ("not_found", 1200),
    ("not_present", 0), ("not_present", "후보"), ("not_in_template", 0),
    ("available", 0), ("unavailable", None), ("unknown", None), (None, None),
])
def test_invalid_state_or_value_combination_is_not_silently_repaired(status, value):
    with pytest.raises(DocumentValueError):
        to_rule_value(field_for(status, value), document=DOCUMENT)


@pytest.mark.parametrize("key", ["status", "normalized_value", "reason", "method", "evidence_refs"])
def test_missing_contract_fields_are_not_implicitly_filled(key):
    source = field_for()
    del source[key]
    with pytest.raises(DocumentValueError):
        to_rule_value(source, document=DOCUMENT)


@pytest.mark.parametrize("key,value", [
    ("normalized_value", 1.5), ("normalized_value", float("nan")),
    ("normalized_value", float("inf")), ("normalized_value", [1]),
    ("normalized_value", {"candidate": 1}),
    ("reason", " "), ("reason", None),
    ("method", ""), ("method", 1),
    ("evidence_refs", None), ("evidence_refs", "L1"),
    ("evidence_refs", [1]), ("evidence_refs", [""]),
])
def test_invalid_types_are_rejected_without_coercion(key, value):
    source = field_for()
    source[key] = value
    with pytest.raises(DocumentValueError):
        to_rule_value(source, document=DOCUMENT)


@pytest.mark.parametrize("value", [0, 1200, "가상 값"])
def test_extracted_empty_reason_gets_explicit_adapter_description(value):
    source = field_for(value=value)
    source["reason"] = ""
    before = deepcopy(source)
    result = to_rule_value(source, document=DOCUMENT)
    assert result.reason == "Document AI 추출 후보입니다. 원본 필드의 reason은 비어 있습니다."
    assert result.state == "available" and result.value == value
    assert result.method == source["method"]
    assert source == before


@pytest.mark.parametrize("status", [
    "not_found", "not_present", "not_in_template", "needs_review", "conflict", "unreadable",
])
def test_uncertain_or_absent_state_does_not_invent_a_missing_reason(status):
    source = field_for(status, None)
    source["reason"] = ""
    with pytest.raises(DocumentValueError):
        to_rule_value(source, document=DOCUMENT)


@pytest.mark.parametrize("section", ["extraction", "review"])
def test_pinned_document_ai_example_field_shapes_are_compatible(section):
    path = Path(__file__).parent / "fixtures/document_ai_field_shapes.json"
    fields = json.loads(path.read_text())[section]["fields"]
    assert len(fields) == 9
    for source in fields.values():
        assert source["status"] == "extracted" and source["reason"] == ""
        result = to_rule_value(source, document=DOCUMENT)
        assert result.state == "available"
        assert result.value == source["normalized_value"]
        assert result.method == source["method"]


def test_existing_backend_actual_ocr_example_fields_convert_without_repairing_values():
    root = Path(__file__).resolve().parents[2]
    payload = json.loads((root / "docs/api-examples/claim-hr-review.json").read_text())
    fields = payload["documents"][0]["reading"]["fields"]
    before = deepcopy(fields)
    converted = [to_rule_value(source, document=DOCUMENT) for source in fields.values()]
    assert len(converted) == 13
    assert sum(value.state == "available" for value in converted) == 10
    assert sum(value.state == "unavailable" for value in converted) == 3
    for source, result in zip(fields.values(), converted):
        assert result.value == source["normalized_value"]
        assert result.method == source["method"]
        if source["reason"]:
            assert result.reason == source["reason"]
    assert fields == before


@pytest.mark.parametrize("value", ["0", "1,200", "2026-11-13"])
def test_normalized_strings_are_not_parsed_again(value):
    result = to_rule_value(field_for(value=value), document=DOCUMENT)
    assert result.value == value and type(result.value) is str


def test_raw_and_image_candidates_do_not_replace_the_normalized_missing_value():
    source = field_for("not_found", None)
    source.update(raw_value="1,200", image_candidate={"value": 1200}, candidates=[1200])
    before = deepcopy(source)
    result = to_rule_value(source, document=DOCUMENT)
    assert result.state == "unavailable" and result.value is None
    assert source == before
    assert "raw_value" not in result.model_dump()
    source["evidence_refs"].append("L3")
    assert len(result.evidence_refs) == 2


def test_different_document_runs_keep_distinct_evidence_identity():
    source = field_for()
    other = DocumentRef(document_id="other-doc", extraction_run_id="other-run")
    first = to_rule_value(source, document=DOCUMENT)
    second = to_rule_value(source, document=other)
    assert first.evidence_refs[0].evidence_id == second.evidence_refs[0].evidence_id
    assert first.evidence_refs[0] != second.evidence_refs[0]


def test_empty_evidence_list_is_preserved_without_inventing_a_reference():
    source = field_for("not_found", None)
    source["evidence_refs"] = []
    assert to_rule_value(source, document=DOCUMENT).evidence_refs == []


@pytest.mark.parametrize("field,document", [
    (None, DOCUMENT), ([], DOCUMENT), ({}, None),
    (field_for(), {"document_id": 1, "extraction_run_id": 2}),
])
def test_invalid_input_boundary_is_rejected(field, document):
    with pytest.raises(DocumentValueError):
        to_rule_value(field, document=document)


def test_adapter_contract_error_does_not_expose_inputs_or_become_business_rejection():
    source = field_for(value={"private-value": "private-candidate"})
    with pytest.raises(DocumentValueError) as caught:
        to_rule_value(source, document=DOCUMENT)
    assert "private" not in str(caught.value)
    failure = to_be_failure(caught.value)
    response = json.dumps(failure.info.to_result())
    assert "private" not in response and "amount" not in response
    assert failure.info.code == "RULE_ENGINE_ERROR"
    assert failure.info.category == "internal" and failure.info.retryable is False


def test_signed_original_is_preserved_but_not_implicitly_a_non_negative_payout():
    result = to_rule_value(field_for(value=-1200), document=DOCUMENT)
    assert result.value == -1200
    with pytest.raises(ValidationError):
        Money.model_validate(result.model_dump())


def test_import_does_not_load_database_workers_or_document_ai():
    code = '''
import sys
import app.rule_engine.document_values
for prefix in ("app.db", "app.config", "app.jobs", "app.worker", "app.api", "app.error_codes", "document_ai", "decision_ai"):
    assert not any(name == prefix or name.startswith(prefix + ".") for name in sys.modules), prefix
'''
    root = Path(__file__).resolve().parents[2]
    subprocess.run([sys.executable, "-c", code], cwd=root, check=True, capture_output=True, text=True)
