"""현업 검증 명령의 변경 비교·보류·안전한 오류 출력을 확인한다."""

from copy import deepcopy
import json
from pathlib import Path

import pytest

from app.rule_engine.errors import PolicyValidationError
from app.rule_engine.policy_loader import parse_policy_yaml
from app.rule_engine.policy_review import main, review_authoring_policy


PATH = Path(__file__).resolve().parents[2] / "policies/drafts/tuition_v1.yaml"
DATA = parse_policy_yaml(PATH.read_bytes())


def test_review_normalizes_thresholds_and_preserves_every_pending_condition_without_io(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("순수 미리보기 중 파일에 접근했습니다.")
    monkeypatch.setattr(Path, "open", forbidden)
    report = review_authoring_policy(DATA)
    assert report["validation_status"] == "valid" and report["execution_ready"] is False
    assert len(report["blocked_conditions"]) == 14
    assert len(report["pending_conditions"]) == 5
    assert any("집계 범위" in reason for reason in report["blockers"])
    assert any("BE fact 키" in reason for reason in report["blockers"])
    assert report["normalized_policy"]["provisions"][-1]["duration_limit"]["minimum_days"] == 90
    assert report["options"]["item_class"][-2:] == ["기타", "판단 불가"]
    assert report["comparison_performed"] is False


def test_diff_uses_ids_for_reordered_or_renamed_rows_and_reports_numeric_changes():
    data = deepcopy(DATA)
    data["benefits"][0]["label"] = "변경한 표시명"
    data["benefits"][0]["amount_krw"] = 210000
    data["benefits"].reverse()
    fields = review_authoring_policy(data, previous=DATA)["changed_fields"]
    assert fields == ["benefits.fixed_kindergarten.amount_krw", "benefits.fixed_kindergarten.label"]
    assert review_authoring_policy(DATA, previous=DATA)["changed_fields"] == []
    assert len(review_authoring_policy(data, previous=DATA)["conditions_to_recheck"]) == 14


def test_diff_rejects_other_programs():
    data = deepcopy(DATA)
    data["program_code"] = "OTHER"
    with pytest.raises(PolicyValidationError):
        review_authoring_policy(data, previous=DATA)


@pytest.mark.parametrize("number,boolean", [(1, True), (0, False)])
@pytest.mark.parametrize("reverse", [False, True])
def test_diff_preserves_selector_type_changes_between_integer_and_boolean(number, boolean, reverse):
    before = deepcopy(DATA)
    binding = next(row for row in before["inputs"] if row["id"] == "benefit_type")
    binding["data_type"] = "integer"
    if before["schema_version"] == "rule-policy-authoring-v6-draft":
        binding["unit"] = "count"
    before["benefits"][0]["selector"]["equals"] = number
    after = deepcopy(before)
    changed = next(row for row in after["inputs"] if row["id"] == "benefit_type")
    changed["data_type"] = "boolean"
    changed.pop("unit", None)
    after["benefits"][0]["selector"]["equals"] = boolean
    if reverse:
        before, after = after, before
    report = review_authoring_policy(after, previous=before)
    assert "inputs.benefit_type.data_type" in report["changed_fields"]
    assert "benefits.fixed_kindergarten.selector.equals" in report["changed_fields"]


def test_missing_implementation_is_never_reported_ready_after_setting_all_top_level_flags():
    data = deepcopy(DATA)
    data.update(policy_version="SYNTHETIC-v1", review_status="검토완료", open_questions=[], pending_conditions=[])
    for row in data["inputs"]:
        row["fact_key"] = "synthetic_" + row["id"]
    selectors = [row["selector"] for row in data["benefits"]]
    selectors += [row["selector"] for benefit in data["benefits"] for row in benefit.get("term_limits", [])]
    for row in data["conditions"]:
        if "count_limit" in row:
            row["count_limit"]["scope"] = "가상 집계 범위"
        for limit in row.get("limits", []):
            limit.update(amount_krw=100, period="학기별", reference_year=2026, status="원문확인")
            selectors.append(limit["selector"])
    for selector in selectors:
        selector["equals"] = "synthetic_value"
    report = review_authoring_policy(data)
    assert report["execution_ready"] is False
    assert "변환" in report["blockers"][0]
    assert len(report["blocked_conditions"]) == 14


def test_cli_human_and_json_modes_do_not_confuse_valid_draft_with_executable(capsys):
    assert main([str(PATH)]) == 0
    assert "실제 실행: 보류" in capsys.readouterr().out
    assert main([str(PATH), "--json", "--require-executable"]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["execution_ready"] is False
    assert main([str(PATH), "--previous", str(PATH)]) == 0
    assert "변경된 항목: 0개" in capsys.readouterr().out


def test_cli_reports_invalid_amount_in_korean_without_echoing_value(tmp_path, capsys):
    text = PATH.read_text().replace("amount_krw: 200000", "amount_krw: private-source-value", 1)
    path = tmp_path / "invalid.yaml"
    path.write_text(text)
    assert main([str(path)]) == 1
    output = capsys.readouterr().out
    assert "원 단위 비음수 정수" in output
    assert "private-source-value" not in output
    assert str(path) not in output


def test_cli_missing_file_and_invalid_yaml_hide_path_and_parser_contents(tmp_path, capsys):
    private_path = tmp_path / "private-file.yaml"
    assert main([str(private_path), "--json"]) == 1
    output = capsys.readouterr().out
    assert str(private_path) not in output
    assert json.loads(output)["error"]["code"] == "POLICY_SOURCE_NOT_FOUND"
    private_path.write_text("secret-field: [broken")
    assert main([str(private_path)]) == 1
    output = capsys.readouterr().out
    assert "secret-field" not in output and str(private_path) not in output
