"""TUITION-AUTOMATIC-v2-draft: 문서 종류(J1)·학교(J3)·학기(J4)를 Jev 없이 규칙으로 대조한다(#92).

신청값·명부·문서 판독 결과로 확정하지 못하면 불합격이 아니라 HR 확인(review)으로 남는다.
"""
import copy
import json
from pathlib import Path

import pytest

from app.rule_engine import check
from app.rule_engine.policy_compiler import compile_authoring_bytes
from app.rule_engine.policy_loader import PolicyResolver, parse_policy_yaml
from app.rule_engine.schemas import CheckRequest
from app.worker.decision_flow import execute_decisions
from app.worker.review_inputs import build_inputs, load_fixture, policy_input_keys
from app.worker.school_review import SCHOOL_FACT, SchoolReview

ROOT = Path(__file__).resolve().parents[2]
RULE_CONDITIONS = ("document_kind", "school_official", "term_regular")
APPLICATION = {"beneficiary": "child", "student_name": "가상학생", "academic_year": 2026, "semester": "2",
               "requested_amount": 4_000_000}


@pytest.fixture(scope="module")
def policy():
    p = ROOT / "policies/examples"
    return compile_authoring_bytes((p / "tuition_automatic_v2_authoring.yaml").read_bytes(),
                                   parse_policy_yaml((p / "tuition_automatic_v2_bindings.yaml").read_bytes()))


def bundle():
    return json.loads((ROOT / "app/worker/mock_data/integrated_receipt.json").read_text())


def run(policy, data=None, application=APPLICATION):
    data = data or bundle()
    extraction, review = data["extraction"], data["review"]
    keys = policy_input_keys(policy.definition)
    fixture = load_fixture(ROOT / "app/worker/review_fixtures/tuition_integration_demo.json", input_keys=keys)
    inputs = build_inputs(extraction, review, input_keys=keys, fixture=fixture, application=application)
    initial = CheckRequest(request_id="check-test", submission_id="submission-test", policy=policy.ref,
                           documents=[inputs.document], facts=inputs.facts)
    value, _ = SchoolReview().prepare(initial.facts, conditions=policy.definition.conditions,
                                      school_field=review["fields"]["school_name"],
                                      evidence_ids={e["id"] for e in extraction["evidence"]})
    inputs.facts[SCHOOL_FACT] = value.model_dump(mode="json")
    initial.facts[SCHOOL_FACT] = value
    checked = check(initial, resolver=PolicyResolver([policy]))
    return inputs, initial, checked, {r.condition_id: r for r in checked.results}


def test_policy_decides_the_three_conditions_by_code_only(policy):
    conditions = {c.id: c for c in policy.definition.conditions}
    for cid in RULE_CONDITIONS:
        assert conditions[cid].method == "code" and conditions[cid].decision is None, cid
    # 해석이 필요한 조건은 v1과 같이 Jev로 남는다.
    assert {cid for cid, c in conditions.items() if c.decision is not None} == {"scholarship_class", "payment_status"}


def test_matching_application_and_document_pass_without_jev(policy):
    inputs, _, _, results = run(policy)
    assert results["document_kind"].status == "pass"
    assert results["term_regular"].status == "pass"
    assert results["school_official"].status == "pass"  # 명부의 단일 대학교 후보
    record = inputs.record["facts"]["application.semester"]
    assert (record["source"], record["field"]) == ("application", "claims.application.semester")
    assert inputs.facts["application.semester"]["value"] == 2  # 문서와 같은 정수 형식
    assert "student_name" not in json.dumps(
        {k: v for k, v in inputs.facts.items() if k.startswith("application.")})


@pytest.mark.parametrize(("change", "reason"), [
    ({"academic_year": 2025}, "신청 학년도와 문서 학년도가 달라 확인이 필요합니다."),
    ({"semester": "1"}, "신청 학기와 문서 학기가 달라 확인이 필요합니다."),
])
def test_application_mismatch_goes_to_review_not_fail(policy, change, reason):
    _, _, _, results = run(policy, application={**APPLICATION, **change})
    assert results["term_regular"].status == "review"
    # Only the check that made it review explains it, in the policy's words (#99). The matching
    # year/semester check is not appended ("일치합니다. 달라 확인…" read as a contradiction).
    assert results["term_regular"].reason == reason


def test_unknown_document_type_reason_names_the_supported_kinds(policy):
    data = bundle()
    data["extraction"]["document_type"] = "unknown"
    _, _, _, results = run(policy, data)
    assert results["document_kind"].reason.startswith("지원하는 증빙 종류")


def test_document_kind_keeps_split_title_evidence_and_ignores_footer(policy):
    data = bundle()
    extraction = data["extraction"]
    extraction["evidence"] = [
        {"id": key, "document_id": extraction["document_id"], "page": 1, "text": text,
         "bbox": [left, top, left + 15, top + 20], "image_height": 1000}
        for key, text, left, top in [
            ("title-1", "등록금", 30, 40),
            ("title-2", "납부", 50, 42),
            ("title-3", "확인서", 70, 40),
            ("footer", "교육비 납입증명서", 30, 900),
        ]
    ]
    _, _, _, results = run(policy, data)
    assert results["document_kind"].status == "pass"
    assert [ref.evidence_id for ref in results["document_kind"].evidence_refs] == [
        "title-1", "title-2", "title-3",
    ]


@pytest.mark.parametrize("selected_status,term_ref,expected", [
    ("extracted", "p1-l6", "pass"),
    ("needs_review", "p1-l6", "review"),
    ("extracted", "unrelated", "review"),
])
def test_tax_period_uses_only_verified_selected_row(policy, monkeypatch, selected_status, term_ref, expected):
    import sys
    from types import ModuleType

    data = bundle()
    extraction, review = data["extraction"], data["review"]
    extraction["document_type"] = "education_tax_certificate"
    review["fields"]["semester"].update(status="conflict", normalized_value=None,
                                        reason="서로 다른 학기가 관찰됐습니다.")
    returned = copy.deepcopy(review["fields"])
    returned["academic_year"].update(evidence_refs=[term_ref])
    returned["semester"].update(status="extracted", normalized_value=2, evidence_refs=[term_ref])
    returned["payment_month"] = {"status": selected_status, "method": "selected_application_period_row",
                                 "evidence_refs": ["p1-l6"]}

    def review_extraction(received, *, application_period):
        assert received is extraction
        assert application_period == {"academic_year": 2026, "semester": 2}
        return {"fields": returned}

    package = ModuleType("document_ai")
    review_module = ModuleType("document_ai.review")
    review_module.review_extraction = review_extraction
    monkeypatch.setitem(sys.modules, "document_ai", package)
    monkeypatch.setitem(sys.modules, "document_ai.review", review_module)
    inputs, _, _, results = run(policy, data)
    assert results["term_regular"].status == expected
    assert review["fields"]["semester"]["status"] == "conflict"
    if expected == "pass":
        assert inputs.record["facts"]["document.semester"]["field"] == "application_period_review.fields.semester"
        assert {ref.evidence_id for ref in results["term_regular"].evidence_refs} == {"p1-l6"}


def test_miss_reason_is_only_accepted_on_equals_and_allowed_values():
    from app.rule_engine.errors import PolicyValidationError
    p = ROOT / "policies/examples"
    authoring = (p / "tuition_automatic_v2_authoring.yaml").read_bytes()
    raw = (p / "tuition_automatic_v2_bindings.yaml").read_text().replace(
        "  - kind: required\n    fields:\n    - eligible\n",
        "  - kind: required\n    miss_reason: 문구\n    fields:\n    - eligible\n", 1)
    with pytest.raises(PolicyValidationError):
        compile_authoring_bytes(authoring, parse_policy_yaml(raw.encode()))


@pytest.mark.parametrize("application", [None, {**APPLICATION, "semester": "summer"}])
def test_missing_or_seasonal_application_goes_to_review(policy, application):
    inputs, _, _, results = run(policy, application=application)
    assert results["term_regular"].status == "review"
    assert inputs.facts["application.semester"]["state"] == "unavailable"


def test_unread_document_semester_goes_to_review(policy):
    data = bundle()
    data["review"]["fields"]["semester"].update(status="needs_review", reason="학기 표기를 확인해야 합니다.")
    _, _, _, results = run(policy, data)
    assert results["term_regular"].status == "review"


def test_unknown_document_type_goes_to_review_not_fail(policy):
    data = bundle()
    data["extraction"]["document_type"] = "unknown"
    inputs, _, _, results = run(policy, data)
    assert results["document_kind"].status == "review"
    record = inputs.record["facts"]["extraction.document_type"]
    assert (record["source"], record["field"]) == ("document", "extraction.document_type")


def test_school_not_in_registry_goes_to_review(policy):
    data = bundle()
    for part in ("extraction", "review"):
        data[part]["fields"]["school_name"].update(raw_value="가상명부없는대학교", normalized_value="가상명부없는대학교")
    _, _, _, results = run(policy, data)
    assert results["school_official"].status == "review"


class Recording:
    """Records which conditions reach the decision client; answers like the mock."""
    version = "recording"

    def __init__(self):
        from app.worker.decision import MockDecisionClient
        self.mock, self.calls = MockDecisionClient(), []

    def decide(self, request, **kwargs):
        self.calls.append(request["condition_id"])
        return self.mock.decide(copy.deepcopy(request), **kwargs)

    def is_retryable(self, result):
        return False


def test_rule_conditions_never_reach_the_decision_client(policy):
    data = bundle()
    inputs, initial, checked, _ = run(policy, data)
    client = Recording()
    execute_decisions(initial=initial, checked=checked, policy=policy, inputs=inputs,
                      bundle={**data, "timing": {}}, client=client, run_id="run", result_id=1,
                      attempt_count=1, max_attempts=2)
    assert client.calls and not set(client.calls) & set(RULE_CONDITIONS)


def test_fixture_cannot_supply_application_or_document_type(policy, tmp_path):
    from app.worker.review_inputs import FixtureError
    keys = policy_input_keys(policy.definition)
    for key in ("application.semester", "extraction.document_type"):
        path = tmp_path / "fixture.json"
        path.write_text(json.dumps({"schema_version": "review-fixture-v1-draft", "fixture_id": "x",
                                    "facts": {key: 2}}))
        with pytest.raises(FixtureError):
            load_fixture(path, input_keys=keys)


def test_on_miss_is_only_accepted_on_equals_and_allowed_values():
    from app.rule_engine.errors import PolicyValidationError
    p = ROOT / "policies/examples"
    authoring = (p / "tuition_automatic_v2_authoring.yaml").read_bytes()
    raw = (p / "tuition_automatic_v2_bindings.yaml").read_text().replace(
        "  - kind: required\n    fields:\n    - eligible\n",
        "  - kind: required\n    on_miss: review\n    fields:\n    - eligible\n", 1)
    with pytest.raises(PolicyValidationError):
        compile_authoring_bytes(authoring, parse_policy_yaml(raw.encode()))


@pytest.mark.parametrize("wording", ["   ", "\t"])
def test_blank_miss_reason_is_refused_when_the_policy_compiles(wording):
    # A blank wording would pass compilation and then fail RuleResult.reason at review time (#100 review).
    from app.rule_engine.errors import PolicyValidationError
    p = ROOT / "policies/examples"
    authoring = (p / "tuition_automatic_v2_authoring.yaml").read_bytes()
    raw = (p / "tuition_automatic_v2_bindings.yaml").read_text().replace(
        "miss_reason: 신청 학기와 문서 학기가 달라 확인이 필요합니다.", "miss_reason: " + json.dumps(wording), 1)
    assert "신청 학기와 문서 학기가" not in raw
    with pytest.raises(PolicyValidationError):
        compile_authoring_bytes(authoring, parse_policy_yaml(raw.encode()))


def test_blank_miss_reason_is_refused_in_a_runtime_policy():
    from pydantic import ValidationError
    from app.rule_engine.policy_schemas import AllowedValuesCheck, EqualsCheck
    with pytest.raises(ValidationError):
        EqualsCheck(kind="equals", left="x", right="y", miss_reason="   ")
    with pytest.raises(ValidationError):
        AllowedValuesCheck(kind="allowed_values", field="x", values=[1], miss_reason=" ")


def test_j6_v3_changes_only_the_new_policy(policy):
    p = ROOT / "policies/examples"
    v3 = compile_authoring_bytes((p / "tuition_automatic_v3_authoring.yaml").read_bytes(),
                                 parse_policy_yaml((p / "tuition_automatic_v3_bindings.yaml").read_bytes()))
    assert policy.ref.policy_version == "TUITION-AUTOMATIC-v2-draft"
    assert v3.ref.policy_version == "TUITION-AUTOMATIC-v3-draft"
    old = next(condition.decision for condition in policy.definition.conditions if condition.id == "scholarship_class")
    new = next(condition.decision for condition in v3.definition.conditions if condition.id == "scholarship_class")
    assert old.pass_values == ("tuition_discount", "no_scholarship")
    assert old.scholarship_mode is None
    assert new.pass_values == ("scholarship_row_absent", "scholarship_amount_reconciled", "scholarship_field_missing")
    assert new.scholarship_mode == "amount_only"
