"""의료비 검수(#153): Document AI 의료비 결과만으로 판단한다. 가상 자료, 실제 Jev 호출 없음.

- M1 문서 종류: Document AI medical_receipt면 규칙 통과, 아니면 HR 확인
- 환자명·진료일 확정 판독
- M2 환자 동일인: HR 가구에서 정확히 한 명 일치면 decision-ai 구조화 true(모델 미호출)
- M5 수납: 명시 실제 납부액이면 구조화 paid, 아니면 어휘·금액만 Jev(auto_masked)
"""
import copy
import json
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.config import settings
from app.rule_engine.policy_compiler import compile_authoring_bytes, compiled_policy_bytes
from app.rule_engine.policy_loader import parse_policy_yaml
from tests.vehicle_review_support import jev_client

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "policies" / "examples"
FIXTURES = ROOT / "tests" / "fixtures" / "medical"
HOUSEHOLD = ("가상직원", "가상환자", "가상배우자")


def bundle(name="medical_ok"):
    data = json.loads((FIXTURES / f"{name}.json").read_text())
    for entry in data["extraction"]["evidence"]:
        entry.setdefault("document_id", data["extraction"]["document_id"])
    return {"extraction": data["extraction"], "review": data["review"], "timing": data.get("timing", {})}


def medical_setup(tmp_path, *, automatic=False):
    from app.worker.review import load_setup
    authoring = (EXAMPLES / "medical_receipt_v1_authoring.yaml").read_bytes()
    bindings = parse_policy_yaml((EXAMPLES / "medical_receipt_v1_bindings.yaml").read_bytes())
    path = tmp_path / "medical_receipt_v1.json"
    path.write_bytes(compiled_policy_bytes(compile_authoring_bytes(authoring, bindings)))
    return load_setup(path, None)


def run(b, review_setup, client, household=HOUSEHOLD):
    from app.worker.review import _Loaded, _review
    job = SimpleNamespace(run_id=uuid.UUID(int=1), document_id=1, attempt_count=1, max_attempts=3)
    data = _Loaded(1, b["extraction"]["extraction_run_id"], b["extraction"], b["review"], b["timing"],
                   {"requested_amount": 70_000}, "reuse", None, None, None, None, None, household=household)
    return _review(job, data, review_setup, client)


def results(outcome):
    return {row["condition_id"]: row for row in outcome.calculation_result["condition_results"]}


def test_policy_compiles_with_the_decision_ai_medical_version(tmp_path):
    setup = medical_setup(tmp_path)
    assert setup.policy.ref.program_code == "MEDICAL"
    assert setup.policy.ref.policy_version == "MED-DESIGN-20261209-v1-draft"
    assert [c.id for c in setup.policy.definition.conditions] == [
        "document_kind", "receipt_fields", "patient_match", "payment_status"]


def test_household_match_and_printed_paid_amount_confirm_without_any_model_call(tmp_path, monkeypatch):
    pytest.importorskip("decision_ai")
    client, jev = jev_client(monkeypatch, {})
    outcome = run(bundle(), medical_setup(tmp_path), client)
    assert jev.calls == []
    rows = results(outcome)
    assert {k: v["status"] for k, v in rows.items()} == {
        "document_kind": "pass", "receipt_fields": "pass", "patient_match": "pass", "payment_status": "pass"}
    calc = outcome.calculation_result
    assert (calc["status"], calc["outcome"], calc["amount"]) == ("confirmed", "recognized", None)
    responses = {r["condition_id"]: r for r in outcome.decision_responses}
    assert responses["patient_match"]["decision_method"] == "structured_fields"
    assert responses["payment_status"]["judgment"]["value"] == "paid"
    # 검수 입력 기록에는 HR 가구 이름 없이 대조 결과만 남는다(환자명 판독값은 다른 판독 필드처럼 문서 사실로 남음).
    assert outcome.inputs.record["identity"] == {"household_size": 3, "patient_name_read": True,
                                                  "household_matches": 1}
    record = json.dumps(outcome.inputs.record, ensure_ascii=False)
    assert "가상직원" not in record and "가상배우자" not in record


@pytest.mark.parametrize("household", [(), ("가상직원",), ("가상환자", "가상 환자")])
def test_no_unique_household_match_goes_to_hr(tmp_path, monkeypatch, household):
    pytest.importorskip("decision_ai")
    client, jev = jev_client(monkeypatch, {})
    outcome = run(bundle(), medical_setup(tmp_path), client, household=household)
    assert jev.calls == []
    assert results(outcome).get("patient_match", {}).get("status") != "pass"
    assert "patient_match" in outcome.calculation_result["pending_condition_ids"]
    assert outcome.calculation_result["outcome"] == "hr_review"


def test_unknown_document_type_goes_to_hr_not_resubmit(tmp_path, monkeypatch):
    pytest.importorskip("decision_ai")
    b = bundle()
    b["extraction"]["document_type"] = "unknown"
    client, jev = jev_client(monkeypatch, {})
    outcome = run(b, medical_setup(tmp_path), client)
    assert results(outcome)["document_kind"]["status"] == "review"
    assert outcome.calculation_result["outcome"] == "hr_review"


def test_amount_due_only_asks_jev_with_vocabulary_and_amount_then_resubmit(tmp_path, monkeypatch):
    """업로드 자동 준비(auto_masked)면 납부할 금액만 있는 영수증의 수납 여부를 Jev에 묻는다."""
    pytest.importorskip("decision_ai")
    monkeypatch.setattr(settings, "review_automatic_context", True)
    monkeypatch.setattr(settings, "review_auto_masked_text", True)
    b = bundle()
    for layer in ("extraction", "review"):
        paid = b[layer]["fields"]["paid_amount"]
        paid.update(raw_label="납부할 금액", amount_role="amount_due", status="needs_review", role_status="extracted")
    client, jev = jev_client(monkeypatch, {"payment_status": "scheduled"})
    outcome = run(b, medical_setup(tmp_path), client)
    [call] = [c for c in jev.calls if c["question_id"] == "payment_status"]
    assert call["state"]["payment_items"] == [{"label": "납부할금액", "amount": 70000}]
    sent = json.dumps(call["state"], ensure_ascii=False)
    for private in ("가상환자", "가상안심병원", "2026-12-01"):
        assert private not in sent
    assert results(outcome)["payment_status"]["status"] == "fail"
    assert outcome.calculation_result["outcome"] == "resubmit"
