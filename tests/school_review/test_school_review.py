import copy
import json
import shutil

import pytest

from app.rule_engine.schemas import EvidenceRef, Value
from app.worker.review_inputs import FixtureError, load_fixture
from app.worker.school_review import SchoolRegistryError, SchoolReview, SNAPSHOT, SCHOOL_FACT


def school_value(name, state="available"):
    return Value(state=state, value=name, reason="합성 문서", method="synthetic", evidence_refs=[
        EvidenceRef(document_id="demo", extraction_run_id="run", evidence_id="school-name")])


def prepare(schools, loaded, name, state="available", raw=None):
    return schools.prepare({"document.school_name": school_value(name, state)},
        conditions=loaded.definition.conditions, school_field={"raw_value": raw or name})


def test_exact_real_university_is_a_policy_candidate(schools, loaded):
    value, record = prepare(schools, loaded, "서울대학교")
    assert value.state == "available" and value.value == "대학교"
    assert record["status"] == "verified_candidate"
    assert record["j3_request"] is None
    assert record["lookup"]["candidates"][0]["registry_version"]
    assert record["provenance"]["revision"] == "8825faed512a7f7805530d45fef80cb1f912446e"


@pytest.mark.parametrize("name", ["가람대학교", "가상대학교", "존재하지않는검증용기관"])
def test_demo_or_missing_school_is_never_available(schools, loaded, name):
    value, record = prepare(schools, loaded, name)
    assert value.state != "available"
    assert not any(c["is_synthetic"] for c in record["lookup"]["candidates"])


@pytest.mark.parametrize("state", ["unavailable", "needs_review", "conflict", "unreadable"])
def test_uncertain_school_is_not_looked_up(schools, loaded, state):
    name = None if state == "unavailable" else "서울대학교"
    value, record = prepare(schools, loaded, name, state)
    assert value.state == "unavailable"
    assert record["lookup"] is None and record["j3_request"] is None


def test_subunit_uses_original_j3_choice_without_be_policy_alias(schools, loaded):
    value, record = prepare(schools, loaded, "서울대학교 평생교육원")
    assert value.state == "unavailable"
    question = record["j3_request"]
    assert question["kind"] == "Choice"
    assert "부설기관(평생교육원 등)" in question["options"]
    assert question["criteria_policy_version"] == "TU-REG-v0.3"
    assert question["state"]["sub_unit_flags"] == ["평생교육원"]


def test_original_subunit_marker_is_preserved_after_normalization(schools, loaded):
    value, record = prepare(schools, loaded, "서울대학교", raw="서울대학교 평생교육원")
    assert value.state != "available" and record["j3_request"] is not None


def test_wrong_policy_scope_is_review_not_global_rejection(schools, loaded):
    value, record = prepare(schools, loaded, "대구보건대학교")
    assert record["lookup"]["candidates"][0]["school_type"] == "전문대학"
    assert value.state == "unavailable"
    assert record["j3_request"] is None
    assert value.reason == record["reason"]
    assert "학교명은 명부와 일치" in value.reason


def test_multiple_candidates_do_not_pass(schools, loaded, monkeypatch):
    _, original = prepare(schools, loaded, "서울대학교")
    ambiguous = copy.deepcopy(original["lookup"])
    second = copy.deepcopy(ambiguous["candidates"][0])
    second["school_id"] = "another-campus"
    second["school_name"] = "다른대학교"
    ambiguous["candidates"].append(second)
    monkeypatch.setattr(schools.registry, "lookup", lambda *a, **k: ambiguous)
    value, record = prepare(schools, loaded, "서울대학교")
    assert value.state == "unavailable"


def test_fuzzy_candidates_request_j3_but_do_not_resolve_identity(schools, loaded, monkeypatch):
    _, original = prepare(schools, loaded, "서울대학교")
    fuzzy = copy.deepcopy(original["lookup"])
    fuzzy.update(next="jev_J3")
    fuzzy["candidates"][0]["match_type"] = "fuzzy"
    monkeypatch.setattr(schools.registry, "lookup", lambda *a, **k: fuzzy)
    value, record = prepare(schools, loaded, "서울대학고")
    assert value.state == "unavailable" and record["j3_request"] is not None


def test_school_without_evidence_is_not_verified(schools, loaded):
    value = school_value("서울대학교").model_copy(update={"evidence_refs": []})
    result, record = schools.prepare({"document.school_name": value}, conditions=loaded.definition.conditions)
    assert result.state == "unavailable" and record["lookup"] is None


def test_foreign_evidence_is_not_used_for_lookup(schools, loaded):
    result, record = schools.prepare({"document.school_name": school_value("서울대학교")},
                                    conditions=loaded.definition.conditions, evidence_ids={"other-document-evidence"})
    assert result.state == "unavailable" and record["lookup"] is None


def test_snapshot_modification_fails_before_loading_code(tmp_path):
    directory = tmp_path / "snapshot"
    shutil.copytree(SNAPSHOT, directory)
    (directory / "school_registry.py").write_text("raise RuntimeError('must not execute')")
    with pytest.raises(SchoolRegistryError):
        SchoolReview(directory)


def test_fixture_cannot_override_registry(tmp_path):
    path = tmp_path / "fixture.json"
    path.write_text(json.dumps({"schema_version": "review-fixture-v1-draft", "fixture_id": "unsafe-demo",
                               "facts": {SCHOOL_FACT: "대학교"}}))
    with pytest.raises(FixtureError):
        load_fixture(path, input_keys=(SCHOOL_FACT,))
