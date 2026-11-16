"""현업 원문과 정책표의 핵심 값·구분·미확정 상태 및 작성 오류를 검증한다."""

from copy import deepcopy
from pathlib import Path
import traceback

import pytest

from app.rule_engine.errors import PolicyValidationError
from app.rule_engine.policy_authoring import validate_authoring_policy
from app.rule_engine.policy_loader import load_policy_bytes, parse_policy_yaml


ROOT = Path(__file__).resolve().parents[2]
PATH = ROOT / "policies/drafts/tuition_v1.yaml"
CONTENT = PATH.read_bytes()
DATA = parse_policy_yaml(CONTENT)
OLD = parse_policy_yaml((ROOT / "policies/references/tuition_rag_v0_2.yaml").read_bytes())


def section(name, data=None):
    return next(item for item in (DATA if data is None else data)["sections"] if item["name"] == name)


def settings(name):
    return {item["name"]: item["value"] for item in section(name)["settings"]}


def test_authoring_preserves_source_identity_without_assigning_rag_version_to_new_source():
    policy = validate_authoring_policy(DATA, allowed_condition_ids={item["id"] for item in OLD["conditions"]})
    assert policy.source.sha256 == "7d7cd7e69f65568eb942069a72a7b02d97b5b6d2bd8f4cf459f6c7a81d3b8eda"
    assert policy.source.filename == "사규.html"
    assert policy.policy_version is None
    assert policy.source.revision_date is None and policy.source.effective_date is None
    assert policy.execution_enabled is False
    assert policy.previous_reference.version == "TU-REG-v0.2"
    assert policy.model_dump() == DATA


@pytest.mark.parametrize("mutation", ["korean_keys", "old_version"])
def test_authoring_requires_english_keys_and_the_new_draft_version(mutation):
    data = deepcopy(DATA)
    if mutation == "korean_keys":
        data["기준"] = data.pop("sections")
    else:
        data["schema_version"] = "rule-policy-authoring-v1-draft"
    with pytest.raises(PolicyValidationError):
        validate_authoring_policy(data)


@pytest.mark.parametrize("name,amount,years,start,end", [
    ("유치원", 200000, 2, 6, 7), ("초등학생", 100000, 6, 8, 13),
    ("중학생", 150000, 3, 14, 16), ("고등학생(일반고)", 200000, 3, 17, 19),
])
def test_fixed_support_uses_half_year_amounts_and_original_age_ranges(name, amount, years, start, end):
    assert settings("정액 지원: " + name) == {
        "반기 지급액": amount, "지원 기간": years, "표시 시작 나이": start, "표시 종료 나이": end,
    }
    assert settings("정액 지원 공통")["지급 주기"] == "반기별"


def test_reimbursement_and_foreign_school_caps_are_not_the_old_five_million_assumption():
    high = settings("실비 지원: 고등학생")
    university = settings("실비 지원: 대학생")
    limits = settings("국외·국내 외국인학교 한도")
    assert high["대상"] == "고등학생(일반고 제외)"
    assert high["지급 주기"] == "분기별" and high["연간 지급 횟수"] == 4
    assert university["지급 주기"] == "학기별" and university["연간 지급 횟수"] == 2
    assert limits["고등학교 한도 금액"] == 460000
    assert limits["대학교 한도 기준"] == "국내 사립대학 평균금액"
    for key in ["대학교 평균금액", "대학교 평균금액 기준 연도", "대학교 한도 집계 주기", "고등학교 한도 집계 주기", "외화 환산 기준"]:
        assert limits[key] is None
    assert len(limits["한도 적용 교육기관"]) == 3
    assert all(item["value"] != 5000000 for group in DATA["sections"] for item in group["settings"])


def test_actual_support_items_and_explicit_exclusions_come_from_source():
    amounts = settings("지원 항목과 실납입 기준")
    assert amounts["지원 학비 항목"] == ["입학금", "수업료", "학교운영지원비", "학생회비"]
    assert amounts["명시된 제외 비용"] == [
        "교과서대", "앨범대", "개인저축", "수학여행비", "과외활동비", "건강공제비", "기숙사비", "급식비", "특별과정(계절학기)",
    ]
    assert "회사 이외" in amounts["제외할 장학금 범위"]
    assert "실납입" in amounts["실비 지원 금액 기준"]


def test_source_payment_day_eligibility_child_count_terms_and_stop_timing_are_preserved():
    assert settings("지급 대상")["재직 확인 시점"] == "지급일"
    assert settings("지급 대상")["지원 대상 직군"] == ["임원", "정사원"]
    assert settings("지급 대상")["사내부부 동일 자녀 중복 지원 허용"] is False
    assert settings("자녀 수와 경과조치")["지원 자녀 수 제한 존재"] is False
    assert settings("자녀 수와 경과조치")["자녀 수 기준 적용 시작"] == "2015-08"
    university = settings("실비 지원: 대학생")
    assert [university[key] for key in ["전문대학 2년제 최대 지원", "대학교 3년제 최대 지원", "대학교 지원 학기 상한"]] == [4, 6, 8]
    assert settings("입학금 지원")["입학금 지원 횟수"] == 1
    assert settings("지원 중단")["지원 중단 시작"] == "사유 발생일을 기준한 다음 학기"
    assert settings("지원 중단")["계속 휴학 기준"] == 90
    assert settings("별도 승인")["별도 승인 필요"] is True


def test_existing_condition_ids_are_preserved_but_unsupported_rag_requirements_are_not_confirmed():
    conditions = {item["id"]: item for item in DATA["conditions"]}
    assert set(conditions) == {item["id"] for item in OLD["conditions"]}
    for key in ["doc_seal", "readability", "resubmit_fit", "doc_integrity", "claim_match"]:
        assert conditions[key]["status"] == "원문근거없음"
        assert conditions[key]["source_sections"] == []
    assert conditions["payment_year"]["status"] == "부분확인"
    assert conditions["overseas_limit"]["status"] == "부분확인"


@pytest.mark.parametrize("raw", ["200000", "20만원", True, -1, 20.5])
def test_money_edit_rejects_strings_booleans_negative_values_and_fractions(raw):
    data = deepcopy(DATA)
    section("정액 지원: 유치원", data)["settings"][0]["value"] = raw
    with pytest.raises(PolicyValidationError):
        validate_authoring_policy(data)


def test_zero_is_a_real_authored_amount_but_unknown_requires_explicit_review_status():
    data = deepcopy(DATA)
    setting = section("정액 지원: 유치원", data)["settings"][0]
    setting["value"] = 0
    validated = validate_authoring_policy(data)
    actual = next(item for group in validated.sections if group.name == "정액 지원: 유치원" for item in group.settings if item.name == "반기 지급액")
    assert actual.value == 0
    setting["value"] = None
    with pytest.raises(PolicyValidationError):
        validate_authoring_policy(data)
    setting["confirmation"] = "현업확인필요"
    policy = validate_authoring_policy(data)
    actual = next(item for group in policy.sections if group.name == "정액 지원: 유치원" for item in group.settings if item.name == "반기 지급액")
    assert actual.value is None


@pytest.mark.parametrize("mutation", [
    "auto", "number_unit", "duplicate_section", "duplicate_setting", "duplicate_id",
    "unknown_section", "unknown_field", "bool_string", "empty_list", "list_type", "blank_text", "source_hash",
])
def test_authoring_rejects_unsafe_or_ambiguous_edits(mutation):
    data = deepcopy(DATA)
    if mutation == "auto":
        data["execution_enabled"] = True
    elif mutation == "number_unit":
        section("정액 지원: 유치원", data)["settings"][0]["unit"] = None
    elif mutation == "duplicate_section":
        data["sections"].append(deepcopy(data["sections"][0]))
    elif mutation == "duplicate_setting":
        data["sections"][0]["settings"] *= 2
    elif mutation == "duplicate_id":
        data["conditions"].append(deepcopy(data["conditions"][0]))
    elif mutation == "unknown_section":
        data["conditions"][0]["source_sections"] = ["없는 구분"]
    elif mutation == "unknown_field":
        data["자동_승인"] = True
    elif mutation == "bool_string":
        section("지급 대상", data)["settings"][3]["value"] = "false"
    elif mutation == "empty_list":
        section("지급 대상", data)["settings"][1]["value"] = []
    elif mutation == "list_type":
        section("지급 대상", data)["settings"][1]["value"] = [1]
    elif mutation == "blank_text":
        section("지급 대상", data)["settings"][0]["value"] = " "
    elif mutation == "source_hash":
        data["source"]["sha256"] = "invalid"
    with pytest.raises(PolicyValidationError):
        validate_authoring_policy(data)


def test_authoring_never_becomes_runtime_policy_and_archived_snapshot_remains_separate():
    with pytest.raises(PolicyValidationError):
        load_policy_bytes(CONTENT)
    assert OLD["policy_version"] == "TU-REG-v0.2"
    assert OLD["provenance"]["repository"] == "FinalProjP05-6/rag"
    assert OLD["execution_enabled"] is False


def test_condition_registry_and_pure_validation_without_io(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("작성용 정책표 검증 중 파일에 접근했습니다.")
    monkeypatch.setattr(Path, "open", forbidden)
    allowed = {item["id"] for item in OLD["conditions"]}
    assert len(validate_authoring_policy(DATA, allowed_condition_ids=allowed).conditions) == 19
    with pytest.raises(PolicyValidationError):
        validate_authoring_policy(DATA, allowed_condition_ids=allowed - {"item_class"})


def test_authoring_is_reusable_for_other_programs_without_tuition_branches():
    data = deepcopy(DATA)
    data.update(name="다른 지원 작성 예시", program_code="OTHER_SUPPORT", previous_reference=None)
    assert validate_authoring_policy(data).program_code == "OTHER_SUPPORT"


def test_validation_failure_has_safe_message_and_suppressed_input_traceback():
    data = deepcopy(DATA)
    private_value = "private-source-value"
    section("정액 지원: 유치원", data)["settings"][0]["value"] = {"private": private_value}
    with pytest.raises(PolicyValidationError) as caught:
        validate_authoring_policy(data)
    assert private_value not in "".join(traceback.format_exception(caught.value))
