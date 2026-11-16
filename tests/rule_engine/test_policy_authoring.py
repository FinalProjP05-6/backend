"""현업 정책표의 원문 기준과 선택지·금액 편집 경계를 검증한다."""

from copy import deepcopy
from pathlib import Path
import traceback

import pytest

from app.rule_engine.errors import PolicyValidationError
from app.rule_engine.policy_authoring import validate_authoring_policy
from app.rule_engine.policy_loader import load_policy_bytes, parse_policy_yaml


ROOT = Path(__file__).resolve().parents[2]
CONTENT = (ROOT / "policies/drafts/tuition_v1.yaml").read_bytes()
DATA = parse_policy_yaml(CONTENT)
OLD = parse_policy_yaml((ROOT / "policies/references/tuition_rag_v0_2.yaml").read_bytes())


def condition(key, data=None):
    return next(row for row in (DATA if data is None else data)["conditions"] if row["id"] == key)


def test_source_identity_and_registry_survive_simplification_without_inheriting_old_version():
    ids = {row["id"] for row in OLD["conditions"]}
    policy = validate_authoring_policy(DATA, allowed_condition_ids=ids)
    assert policy.source.sha256 == "7d7cd7e69f65568eb942069a72a7b02d97b5b6d2bd8f4cf459f6c7a81d3b8eda"
    assert policy.source.filename == "사규.html"
    assert policy.policy_version is None
    assert policy.source.revision_date is None and policy.source.effective_date is None
    assert policy.execution_enabled is False
    assert policy.previous_reference.version == "TU-REG-v0.2"
    assert policy.model_dump(exclude_unset=True) == DATA
    assert {row.id for row in [*policy.conditions, *policy.pending_conditions]} == ids
    assert len(policy.conditions) == 14 and len(policy.pending_conditions) == 5


@pytest.mark.parametrize("version", ["rule-policy-authoring-v1-draft", "rule-policy-authoring-v2-draft", "rule-policy-authoring-v3-draft"])
def test_previous_authoring_shapes_are_not_silently_accepted(version):
    data = deepcopy(DATA)
    data["schema_version"] = version
    with pytest.raises(PolicyValidationError):
        validate_authoring_policy(data)


@pytest.mark.parametrize("index,amount,years,start,end", [
    (0, 200000, 2, 6, 7), (1, 100000, 6, 8, 13),
    (2, 150000, 3, 14, 16), (3, 200000, 3, 17, 19),
])
def test_fixed_table_preserves_half_year_amount_years_and_source_age_ranges(index, amount, years, start, end):
    row = validate_authoring_policy(DATA).benefits[index]
    assert (row.amount_krw, row.years, row.age_min, row.age_max) == (amount, years, start, end)
    assert row.period == "반기별"


def test_reimbursement_table_preserves_payment_period_and_course_limits():
    high, university = validate_authoring_policy(DATA).benefits[4:]
    assert (high.label, high.period, high.years, high.payments_per_year) == ("고등학생(일반고 제외)", "분기별", 3, 4)
    assert (university.period, university.years, university.payments_per_year) == ("학기별", 4, 2)
    assert [row.max_terms for row in university.term_limits] == [4, 6, 8]
    assert high.amount_krw is None and university.amount_krw is None


def test_actual_items_are_choices_with_support_exclusion_and_unresolved_outcomes():
    row = condition("item_class")
    assert row["support"] == ["입학금", "수업료", "학교운영지원비", "학생회비"]
    assert row["exclude"] == [
        "교과서대", "앨범대", "개인저축", "수학여행비", "과외활동비", "건강공제비", "기숙사비", "급식비", "특별과정(계절학기)",
    ]
    assert row["review"] == ["기타", "판단 불가"]
    parsed = next(row for row in validate_authoring_policy(DATA).conditions if row.id == "item_class")
    assert parsed.options == row["support"] + row["exclude"] + row["review"]
    assert "options" not in parsed.model_dump()
    assert "회사 이외" in condition("scholarship_class")["criteria"][0]
    assert "실납입" in condition("payment_status")["criteria"][0]


def test_foreign_school_cap_remains_unknown_without_importing_demo_amount():
    high, university = condition("overseas_limit")["limits"]
    assert high["amount_krw"] == 460000 and high["period"] is None
    assert university["amount_krw"] is None and university["basis"] == "국내 사립대학 평균금액"
    assert university["reference_year"] is None and university["period"] is None
    assert all(row["status"] == "현업확인필요" for row in (high, university))
    assert "국내 소재" in condition("overseas_limit")["criteria"][1]
    assert "5000000" not in CONTENT.decode()


def test_narrative_rules_preserve_source_scope_timing_exceptions_and_transitional_terms():
    assert "지급일" in condition("employee_eligibility")["criteria"][0]
    assert "임원·정사원" in condition("employee_eligibility")["criteria"][0]
    assert "중복 지원은 불가" in condition("duplicate_couple")["criteria"][0]
    assert "1회" in condition("entrance_once")["criteria"][0]
    text = "\n".join(line for row in DATA["provisions"] for line in row["criteria"])
    for expected in ["2015-08", "2015년 2학기", "2015년 3분기", "2015년 하반기", "제한이 없습니다", "다음 학기", "90", "계속 휴학", "불구 폐질 등 사망으로 인하여 퇴직한 임직원의 자녀", "별도 승인이 필요"]:
        assert expected in text
    assert {row["id"] for row in DATA["pending_conditions"]} == {"doc_seal", "readability", "resubmit_fit", "doc_integrity", "claim_match"}
    assert condition("payment_year")["status"] == "부분확인"


@pytest.mark.parametrize("raw", ["200000", "20만원", True, -1, 20.5, None])
def test_fixed_amount_rejects_invalid_types_and_unknown(raw):
    data = deepcopy(DATA)
    data["benefits"][0]["amount_krw"] = raw
    with pytest.raises(PolicyValidationError):
        validate_authoring_policy(data)


def test_zero_and_unknown_cap_remain_distinct_and_require_review():
    data = deepcopy(DATA)
    data["benefits"][0]["amount_krw"] = 0
    assert validate_authoring_policy(data).benefits[0].amount_krw == 0
    assert condition("overseas_limit", data)["limits"][1]["amount_krw"] is None
    condition("overseas_limit", data)["limits"][1]["status"] = "원문확인"
    with pytest.raises(PolicyValidationError):
        validate_authoring_policy(data)


@pytest.mark.parametrize("mutation", [
    "auto", "duplicate_benefit", "duplicate_course", "duplicate_id", "duplicate_pending",
    "unknown_field", "empty_criteria", "blank_clause", "source_hash", "age_range", "missing_age",
    "manual_options", "overlap", "duplicate_choice", "review_overlap", "string_count", "fixed_reimbursement", "missing_basis",
])
def test_unsafe_or_inconsistent_edits_are_rejected(mutation):
    data = deepcopy(DATA)
    if mutation == "auto": data["execution_enabled"] = True
    elif mutation == "duplicate_benefit": data["benefits"].append(deepcopy(data["benefits"][0]))
    elif mutation == "duplicate_course": data["benefits"][-1]["term_limits"] *= 2
    elif mutation == "duplicate_id": data["conditions"].append(deepcopy(data["conditions"][0]))
    elif mutation == "duplicate_pending": data["pending_conditions"][0]["id"] = "item_class"
    elif mutation == "unknown_field": data["자동_승인"] = True
    elif mutation == "empty_criteria": data["conditions"][0]["criteria"] = []
    elif mutation == "blank_clause": data["conditions"][0]["clauses"] = [" "]
    elif mutation == "source_hash": data["source"]["sha256"] = "invalid"
    elif mutation == "age_range": data["benefits"][0]["age_min"] = 20
    elif mutation == "missing_age": data["benefits"][0].pop("age_max")
    elif mutation == "manual_options": condition("item_class", data)["options"] = ["입학금"]
    elif mutation == "overlap": condition("item_class", data)["exclude"].append("입학금")
    elif mutation == "duplicate_choice": condition("item_class", data)["support"].append("입학금")
    elif mutation == "review_overlap": condition("item_class", data)["review"].append("입학금")
    elif mutation == "string_count": data["benefits"][-1]["term_limits"][0]["max_terms"] = "4"
    elif mutation == "fixed_reimbursement": data["benefits"][-1]["amount_krw"] = 100
    elif mutation == "missing_basis": data["benefits"][-1].pop("amount_basis")
    with pytest.raises(PolicyValidationError):
        validate_authoring_policy(data)


def test_document_is_not_executable_and_archive_remains_separate():
    with pytest.raises(PolicyValidationError):
        load_policy_bytes(CONTENT)
    assert OLD["policy_version"] == "TU-REG-v0.2"
    assert OLD["execution_enabled"] is False


def test_registry_includes_pending_ids_and_validation_does_not_read_files(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("검증 중 파일에 접근했습니다.")
    monkeypatch.setattr(Path, "open", forbidden)
    allowed = {row["id"] for row in OLD["conditions"]}
    validate_authoring_policy(DATA, allowed_condition_ids=allowed)
    with pytest.raises(PolicyValidationError):
        validate_authoring_policy(DATA, allowed_condition_ids=allowed - {"doc_seal"})


def test_common_authoring_model_accepts_other_programs():
    data = deepcopy(DATA)
    data.update(
        name="다른 지원 작성 예시", program_code="OTHER_SUPPORT", previous_reference=None,
        benefits=[{
            "label": "일회 지원", "kind": "reimbursement", "clause": "제공된 다른 제도 기준",
            "period": "일회", "amount_basis": "확인된 실납입 비용",
        }],
        conditions=[{
            "id": "example_condition", "label": "지원 항목", "status": "부분확인",
            "clauses": ["제공된 다른 제도 기준"], "criteria": ["현업 확인 후 확정합니다."],
            "support": ["지원"], "review": ["담당자 확인"],
        }],
        pending_conditions=[], provisions=[], open_questions=["실행 전 버전을 확정해야 합니다."],
    )
    policy = validate_authoring_policy(data)
    assert policy.program_code == "OTHER_SUPPORT"
    assert policy.benefits[0].years is None
    assert policy.conditions[0].support == ["지원"]


def test_error_hides_private_input_and_traceback_context():
    data = deepcopy(DATA)
    private_value = "private-source-value"
    data["benefits"][0]["amount_krw"] = {"private": private_value}
    with pytest.raises(PolicyValidationError) as caught:
        validate_authoring_policy(data)
    assert private_value not in "".join(traceback.format_exception(caught.value))


def test_choice_edits_update_derived_options_without_mutating_the_source_lists():
    data = deepcopy(DATA)
    row = condition("item_class", data)
    row["support"].remove("입학금")
    row["review"].append("입학금")
    parsed = next(row for row in validate_authoring_policy(data).conditions if row.id == "item_class")
    assert "입학금" not in parsed.support
    assert parsed.options[-1] == "입학금"
    choices = parsed.options
    choices.append("외부에서 변경한 값")
    assert "외부에서 변경한 값" not in parsed.options
    assert "options" not in row
