"""Jev 판단별 확신 값 · 기준선 기록 (#195)."""
import pytest

from app.worker.jev_confidence import confidence_record, thresholds

TUITION = "TUITION-AUTOMATIC-JEV-v1-draft"
VEHICLE = "VH-DESIGN-20261207-v1-draft"
MEDICAL = "MED-DESIGN-20261209-v1-draft"


def choice(confidence=0.93, choice="수업료"):
    return {"execution_status": "completed", "model_result": {
        "kind": "choice", "choice": choice, "confidence": confidence,
        "probabilities": {choice: confidence, "그 외": round(1 - confidence, 2)}, "model": "m", "elapsed_seconds": 0.1}}


def test_choice_keeps_confidence_and_tuition_question_threshold():
    out = confidence_record(choice(), condition_id="item_class", policy_version=TUITION, execution_status="completed")
    # 확률 분포 · 모델명 · 시간은 남기지 않는다
    assert out == {"model": {"kind": "choice", "choice": "수업료", "confidence": 0.93}, "threshold": 0.9}


def test_document_kind_uses_its_own_threshold():
    out = confidence_record(choice(0.85, "approved"), condition_id="document_kind", policy_version=TUITION,
                            execution_status="completed")
    assert out["threshold"] == 0.8


def test_decision_ai_criterion_threshold_when_be_has_no_question():
    pytest.importorskip("decision_ai")
    out = confidence_record(choice(0.7, "paid"), condition_id="payment_status", policy_version=TUITION,
                            execution_status="completed")
    assert out["threshold"] == 0.85


def test_noul_keeps_probability_and_both_thresholds():
    pytest.importorskip("decision_ai")
    response = {"execution_status": "completed",
                "model_result": {"kind": "noul", "probability": 0.97, "model": "m", "elapsed_seconds": 0.1}}
    out = confidence_record(response, condition_id="owner_match", policy_version=VEHICLE, execution_status="completed")
    assert out == {"model": {"kind": "noul", "probability": 0.97}, "threshold": 0.9, "negative_threshold": 0.1}


def test_packaged_scenario_uses_that_policy_profile():
    pytest.importorskip("decision_ai")
    assert thresholds("payment_status", MEDICAL, "choice") == {"threshold": 0.9}
    assert thresholds("document_kind", VEHICLE, "choice") == {"threshold": 0.8}


def test_unknown_condition_threshold_is_none_not_invented():
    assert thresholds("not_a_condition", TUITION, "choice") == {"threshold": None}


def test_nothing_for_skipped_failed_or_rule_results():
    for status in ("skipped", "failed"):
        assert confidence_record(choice(), condition_id="item_class", policy_version=TUITION, execution_status=status) == {}
    no_model = {"execution_status": "completed", "model_result": None}
    assert confidence_record(no_model, condition_id="scholarship_class", policy_version=TUITION,
                             execution_status="completed") == {}
    assert confidence_record(None, condition_id="item_class", policy_version=TUITION, execution_status="completed") == {}


def test_invalid_numbers_are_dropped():
    bad = choice()
    bad["model_result"]["confidence"] = float("nan")
    assert confidence_record(bad, condition_id="item_class", policy_version=TUITION, execution_status="completed") == {}


def test_vehicle_review_run_records_readability_confidence(tmp_path, monkeypatch):
    """실제 검수 흐름(정책 → decision-ai → BE 어댑터)에서 Jev가 답한 판단의 실행 기록에 값이 남는다."""
    pytest.importorskip("decision_ai")
    from decision_ai.criteria import get_criterion
    from tests.test_vehicle_decisions import _run

    outcome, _, _ = _run(tmp_path, monkeypatch, "sole", {})
    rows = [e for e in outcome.inputs.record["decision_execution"] if e.get("condition_id") == "readability"
            and e.get("execution_status") == "completed"]
    assert len(rows) == 1
    record = rows[0]
    assert record["model"]["kind"] == "score" and 0 <= record["model"]["confidence"] <= 1
    assert record["threshold"] == get_criterion("readability", policy_version=VEHICLE).confidence_threshold
    # 규칙으로 정한 조건 기록은 그대로 (값 없음)
    assert {"condition_id": "document_kind", "reason": "RESOLVED_BY_RULE"} in outcome.inputs.record["decision_execution"]
