"""자동차등록증 인정 기준별 판정(#127): 정책 YAML → 실제 decision_ai.decide(C1~C6) → calculate.

모델 호출만 고정 응답(FixedJev)이고 decision-ai 판단 경로·BE 어댑터·Rule Engine은 실제 코드다.
입력은 decision-ai 가상 차량 추출(synthetic_cases.json)이며 HR 정보도 가상 값이다.
기준(프로젝트 설계, 사규 미확인, decision-ai #97): 본인 단독·본인+HR 배우자 공동명의 인정, 다른 공동명의·
리스·렌트·법인 불인정, 상품용 표기·등록증 아님·판독 불가 재제출, 이름 차이·보류는 HR 확인.
"""

import json

import pytest

pytest.importorskip("decision_ai")

from app.worker.bundle import bundle_sha256
from tests.vehicle_review_support import (
    SERVICE_EVAL, compiled_policy, hr_file, jev_client, results, review, set_field, setup, synthetic,
)

HR = {"T-1": {"name": "가상소유자", "birth_yymmdd": "800101", "spouse_registered": True,
              "spouse_name": "가상둘", "spouse_birth_yymmdd": "820202"}}
CLEAR = {1: 0.0, 2: 0.0, 3: 0.05, 4: 0.3, 5: 0.65}      # C6 true (4점 이상 확률 0.95)
BLURRED = {1: 0.7, 2: 0.25, 3: 0.05, 4: 0.0, 5: 0.0}    # C6 false
MIDDLE = {1: 0.0, 2: 0.1, 3: 0.8, 4: 0.1, 5: 0.0}       # C6 보류


def _readability_context(bundle):
    """decision-ai service_eval c6-clear의 가상 크롭(readable.png, 세 칸)을 이 문서에 연결한다."""
    case = next(c for c in json.loads(SERVICE_EVAL.read_text())["cases"] if c["id"] == "c6-clear")
    context = case["request"]["context"]
    identity = {k: bundle["extraction"][k] for k in ("document_id", "extraction_run_id")}
    return {**context, "evidence_refs": [{**ref, **identity} for ref in context["evidence_refs"]]}


def _contexts(tmp_path, bundle, *, image=True, text=True):
    """검토된 문맥 파일(be-decision-context-v2): 가상 문서의 문구 전송 승인과 C6 크롭."""
    policy = compiled_policy().ref.model_dump(mode="json")
    identity = {k: bundle["extraction"][k] for k in ("document_id", "extraction_run_id")}
    digest = bundle_sha256(bundle["extraction"], bundle["review"])
    approvals = [{"target": identity, "policy": policy, "bundle_sha256": digest, "submission_id": "document-1",
                  "text": {"evidence_ids": [e["id"] for e in bundle["extraction"]["evidence"]],
                           "text_origin": "synthetic", "external_text_reviewed": True, "readability": "readable"}}
                 ] if text else []
    records = [{"condition_id": "readability", "target": {"kind": "document", **identity}, "policy": policy,
                "bundle_sha256": digest, "submission_id": "document-1", "context": _readability_context(bundle)}
               ] if image else []
    path = tmp_path / "contexts.json"
    path.write_text(json.dumps({"schema_version": "be-decision-context-v2", "records": records,
                                "document_approvals": approvals}, ensure_ascii=False))
    return path


def _run(tmp_path, monkeypatch, name, answers, *, birth="800101", hr=HR, change=None, **kwargs):
    bundle = synthetic(name)
    if birth is not None:
        set_field(bundle, "owner_birth_date", raw_value=birth, normalized_value=birth, status="extracted")
    if change:
        change(bundle)
    client, jev = jev_client(monkeypatch, {"readability": CLEAR, **answers})
    run_setup = setup(tmp_path, hr=hr_file(tmp_path, hr) if hr else None,
                      contexts_path=_contexts(tmp_path, bundle, **kwargs))
    outcome = review(bundle, run_setup, client)
    return outcome, jev, bundle


def _calls(jev):
    return [call["question_id"] for call in jev.calls]


def _calc(outcome):
    calc = outcome.calculation_result
    return calc["status"], calc.get("outcome")


# --- 인정 ---------------------------------------------------------------------------------------

def test_sole_owner_recognized_by_rule_and_structured_fields(tmp_path, monkeypatch):
    outcome, jev, _ = _run(tmp_path, monkeypatch, "sole", {})
    assert _calc(outcome) == ("confirmed", "recognized")
    assert outcome.calculation_result["amount"] is None and outcome.calculation_result["eligible_amount"] is None
    rows = results(outcome)
    assert {k: rows[k]["status"] for k in rows} == {
        "document_kind": "pass", "single_document": "pass", "issue_date_recent": "pass", "ownership_type": "pass",
        "owner_match": "pass", "readability": "pass"}
    # C1은 Document AI 문서 종류로 확인(AI 미호출), C3·C2는 구조화 확정(모델 미호출). 모델은 C6 하나.
    assert _calls(jev) == ["readability"]
    assert outcome.calculation_result["not_applicable_condition_ids"] == ["co_owner_match", "current_owner"]
    execution = outcome.inputs.record["decision_execution"]
    assert {"condition_id": "document_kind", "reason": "RESOLVED_BY_RULE"} in execution
    assert {"condition_id": "co_owner_match", "reason": "PREREQUISITE_NOT_MET"} in execution
    assert {"condition_id": "current_owner", "reason": "PREREQUISITE_NOT_MET"} in execution


def _joint(bundle):
    # 신청 직원(0번)과 배우자(1번)의 생년월일 앞 6자리(가상).
    set_field(bundle, "co_owner_birth_date", raw_value="820202", normalized_value="820202", status="extracted")


def test_joint_with_registered_spouse_recognized_and_c3_result_reaches_c4(tmp_path, monkeypatch):
    hr = {"T-1": {**HR["T-1"], "name": "가상하나"}}
    outcome, jev, _ = _run(tmp_path, monkeypatch, "joint", {}, hr=hr, change=_joint)
    assert _calc(outcome) == ("confirmed", "recognized")
    requests = {r["condition_id"]: r for r in outcome.decision_requests}
    responses = {r["condition_id"]: r for r in outcome.decision_responses}
    c4 = requests["co_owner_match"]["context"]
    # C4 요청에는 같은 문서의 C3 원본 결과, 대상 위치, 배우자 생년월일 대조 결과(boolean)만 들어간다.
    assert c4["ownership_result"] == responses["ownership_type"]
    assert c4["co_owner_index"] == 1 and c4["spouse_registered"] is True
    assert c4["identity_corroboration_reviewed"] is True
    assert responses["co_owner_match"]["decision_method"] == "structured_fields"
    order = [r["condition_id"] for r in outcome.decision_requests]
    assert order.index("ownership_type") < order.index("co_owner_match")
    assert _calls(jev) == ["readability"]


# --- 불인정 ------------------------------------------------------------------------------------

def test_joint_with_someone_other_than_the_spouse_not_recognized(tmp_path, monkeypatch):
    # 공동소유자 표기가 HR 배우자와 다르다(정확 일치 아님) -> Noul false.
    hr = {"T-1": {**HR["T-1"], "name": "가상하나", "spouse_name": "가상형제"}}
    outcome, jev, _ = _run(tmp_path, monkeypatch, "joint", {"co_owner_match": 0.02}, hr=hr, change=_joint)
    assert _calc(outcome) == ("policy_violation", "not_recognized")
    row = results(outcome)["co_owner_match"]
    assert row["status"] == "fail" and "action" not in row
    assert "co_owner_match" in _calls(jev)


@pytest.mark.parametrize("ownership", ["financial_company", "rental", "corporate"])
def test_lease_rental_or_corporate_owner_not_recognized(tmp_path, monkeypatch, ownership):
    outcome, jev, _ = _run(tmp_path, monkeypatch, "corporate", {"ownership_type": ownership}, birth=None)
    assert _calc(outcome) == ("policy_violation", "not_recognized")
    assert results(outcome)["ownership_type"]["status"] == "fail"
    assert _calls(jev)[0] == "ownership_type"  # 법인 명의만 소유자 칸 발췌로 Jev


# --- 재제출 ------------------------------------------------------------------------------------

def test_commercial_annotation_asks_for_resubmission(tmp_path, monkeypatch):
    outcome, _, _ = _run(tmp_path, monkeypatch, "annotated", {})
    assert _calc(outcome) == ("policy_violation", "resubmit")
    row = results(outcome)["ownership_type"]
    assert row["status"] == "fail" and row["action"] == "resubmit"
    c3 = next(r for r in outcome.decision_responses if r["condition_id"] == "ownership_type")
    # C3는 사실(단독 명의)만 확정하고, 재제출은 정책이 사유 코드로 정한다.
    assert c3["judgment"]["value"] == "sole_individual"
    assert any(reason.startswith("C3_COMMERCIAL_ANNOTATION:") for reason in c3["reasons"])


@pytest.mark.parametrize(("name", "choice", "c5_called"), [
    ("ledger", "vehicle_registration_ledger", True),   # 원부: C1 위반 + C5만 C1 결과와 함께 요청
])
def test_not_a_registration_certificate_asks_for_resubmission(tmp_path, monkeypatch, name, choice, c5_called):
    outcome, jev, _ = _run(tmp_path, monkeypatch, name, {"document_kind": choice, "current_owner": "current_owner"},
                           birth=None, image=False)
    assert _calc(outcome) == ("policy_violation", "resubmit")
    row = results(outcome)["document_kind"]
    assert row["status"] == "fail" and row["action"] == "resubmit"
    # C1이 등록증이 아니면 C3·C2·C6은 요청하지 않는다(적용 대상 아님).
    # C3에 딸린 C4도 적용 대상이 아니다(대기로 남지 않음, #135).
    assert {"ownership_type", "owner_match", "co_owner_match", "readability"} <= set(
        outcome.calculation_result["not_applicable_condition_ids"])
    assert "co_owner_match" not in outcome.calculation_result["pending_condition_ids"]
    # C5는 C1이 원부일 때만 요청한다(모델 호출 여부는 HR 대조 상태에 따라 decision-ai가 정함).
    requested = [r["condition_id"] for r in outcome.decision_requests]
    assert ("current_owner" in requested) is c5_called
    if c5_called:
        c5 = next(r for r in outcome.decision_requests if r["condition_id"] == "current_owner")
        c1 = next(r for r in outcome.decision_responses if r["condition_id"] == "document_kind")
        assert c5["context"]["document_kind_result"] == c1


@pytest.mark.parametrize("choice", ["other", "unknown"])
def test_c1_model_hold_goes_to_hr_not_resubmit(tmp_path, monkeypatch, choice):
    """#155: 모델이 종류를 확정하지 못하면(other·unknown은 decision-ai 보류) 재제출이 아니라 HR 확인."""
    outcome, jev, _ = _run(tmp_path, monkeypatch, "license", {"document_kind": choice}, birth=None, image=False)
    assert "document_kind" in [c["question_id"] for c in jev.calls]
    assert outcome.calculation_result["outcome"] == "hr_review"
    row = results(outcome)["document_kind"]
    assert row["status"] == "review" and row.get("action") != "resubmit"


def test_unreadable_certificate_asks_for_resubmission(tmp_path, monkeypatch):
    outcome, _, _ = _run(tmp_path, monkeypatch, "sole", {"readability": BLURRED})
    assert _calc(outcome) == ("policy_violation", "resubmit")
    assert results(outcome)["readability"]["action"] == "resubmit"


def test_issue_date_past_90_days_asks_for_resubmission_without_model_calls(tmp_path, monkeypatch):
    def old(bundle):
        set_field(bundle, "issue_date", raw_value="2026.08.01", normalized_value="2026-08-01", status="extracted",
                  evidence_refs=["issued"], value_type="date")
    outcome, jev, _ = _run(tmp_path, monkeypatch, "sole", {}, change=old)
    assert _calc(outcome) == ("policy_violation", "resubmit")
    assert results(outcome)["issue_date_recent"] == {**results(outcome)["issue_date_recent"],
                                                     "status": "fail", "action": "resubmit"}
    assert jev.calls == []  # 규칙 위반이면 Decision AI는 호출하지 않는다(INITIAL_CHECK_FAILED)


# --- HR 확인 -----------------------------------------------------------------------------------

def test_one_character_name_difference_goes_to_hr(tmp_path, monkeypatch):
    hr = {"T-1": {**HR["T-1"], "name": "가상소요자"}}
    outcome, jev, _ = _run(tmp_path, monkeypatch, "sole", {"owner_match": 0.03}, hr=hr)
    assert _calc(outcome) == ("undetermined", "hr_review")
    assert results(outcome)["owner_match"]["status"] == "review"  # false도 불인정으로 닫지 않는다(VH-D02)
    assert "owner_match" in _calls(jev)


def test_without_birth_date_corroboration_owner_check_is_held_for_hr(tmp_path, monkeypatch):
    outcome, jev, _ = _run(tmp_path, monkeypatch, "sole", {}, birth="111111")
    assert _calc(outcome) == ("undetermined", "hr_review")
    c2 = next(r for r in outcome.decision_requests if r["condition_id"] == "owner_match")
    assert c2["context"]["identity_corroboration_reviewed"] is False
    assert "owner_match" in outcome.calculation_result["pending_condition_ids"]
    assert "owner_match" not in _calls(jev)


def test_real_text_origin_never_reaches_the_model_and_goes_to_hr(tmp_path, monkeypatch):
    # 승인 없는 실제 문서(자동 준비 포함): 정확 일치는 구조화로 확정되지만 이름 차이는 Jev 없이 보류.
    hr = {"T-1": {**HR["T-1"], "name": "가상소요자"}}
    outcome, jev, _ = _run(tmp_path, monkeypatch, "sole", {}, hr=hr, text=False)
    assert _calc(outcome) == ("undetermined", "hr_review")
    assert "owner_match" not in _calls(jev)


def test_c1_needing_the_model_without_transmission_approval_goes_to_hr_not_resubmit(tmp_path, monkeypatch):
    outcome, jev, _ = _run(tmp_path, monkeypatch, "license", {}, birth=None, image=False, text=False)
    assert _calc(outcome) == ("undetermined", "hr_review")
    assert results(outcome)["document_kind"]["status"] == "review"
    assert jev.calls == []


def test_middle_readability_score_goes_to_hr(tmp_path, monkeypatch):
    outcome, _, _ = _run(tmp_path, monkeypatch, "sole", {"readability": MIDDLE})
    assert _calc(outcome) == ("undetermined", "hr_review")


def test_unconfirmed_issue_date_goes_to_hr(tmp_path, monkeypatch):
    def implicit(bundle):  # document-ai #198 이전: 발급일 확인 필요(IMPLICIT_ISSUE_DATE_CONTEXT)
        set_field(bundle, "issue_date", normalized_value=None, status="needs_review",
                  reason_codes=["IMPLICIT_ISSUE_DATE_CONTEXT"])
    outcome, _, _ = _run(tmp_path, monkeypatch, "sole", {}, change=implicit)
    assert _calc(outcome) == ("undetermined", "hr_review")
    assert results(outcome)["issue_date_recent"]["status"] == "review"


def test_no_hr_profile_holds_owner_check(tmp_path, monkeypatch):
    outcome, _, _ = _run(tmp_path, monkeypatch, "sole", {}, hr=None)
    assert _calc(outcome) == ("undetermined", "hr_review")
    assert outcome.inputs.record["identity"]["hr_profile"] == "not_found"


# --- 개인정보 경계 -----------------------------------------------------------------------------

def test_birth_dates_are_compared_in_be_and_never_sent_or_recorded(tmp_path, monkeypatch):
    outcome, jev, bundle = _run(tmp_path, monkeypatch, "joint", {"co_owner_match": 0.99},
                                hr={"T-1": {**HR["T-1"], "name": "가상하나", "spouse_name": "가상 둘"}},
                                change=_joint)
    for request in outcome.decision_requests:
        assert "800101" not in json.dumps(request["context"]) and "820202" not in json.dumps(request["context"])
    assert "800101" not in json.dumps([c["state"] for c in jev.calls], ensure_ascii=False, default=str)
    assert outcome.inputs.record["identity"] == {
        "hr_profile": "fixture", "applicant_index": 0, "co_owner_index": 1,
        "applicant_corroborated": True, "spouse_corroborated": True}
    record = json.dumps(outcome.inputs.record, ensure_ascii=False)
    assert "800101" not in record and "820202" not in record and "가상둘" not in record
    # 크롭 이미지 바이트는 저장하지 않는다(해시만).
    assert all("image_base64" not in r["context"] for r in outcome.decision_requests)


def test_decision_ai_receives_the_bundle_without_birth_date_values(tmp_path, monkeypatch):
    """#135: BE가 대조한 생년월일 앞 6자리는 decision-ai로 넘기는 문서 묶음에서 값을 비운다."""
    from app.worker.decision import DecisionAiClient
    sent = []
    original = DecisionAiClient.decide

    def capture(self, request, **kwargs):
        sent.append(request["documents"][0])
        return original(self, request, **kwargs)
    monkeypatch.setattr(DecisionAiClient, "decide", capture)
    outcome, _, _ = _run(tmp_path, monkeypatch, "sole", {})
    assert _calc(outcome) == ("confirmed", "recognized")  # 대조는 BE에서 했으므로 판단은 그대로
    assert sent and all(json.dumps(doc, ensure_ascii=False).count("800101") == 0 for doc in sent)
    assert all(doc["extraction"]["fields"]["owner_birth_date"]["status"] == "extracted" for doc in sent)


@pytest.mark.parametrize("reason", ["MIXED_DOCUMENT_PAGES", "MULTIPLE_VEHICLE_DOCUMENTS"])
def test_mixed_or_multiple_documents_go_to_hr_even_when_c1_says_certificate(tmp_path, monkeypatch, reason):
    """#135(형민님 #129 질문): 분류가 확정되지 않은 혼합·복수 문서는 규칙을 통과하지 못해 C1 Jev로 간다.
    Jev가 제목만 보고 등록증이라 해도 '한 장 확인' 조건이 확인 필요라 인정되지 않고 HR이 본다."""
    def mixed(bundle):
        bundle["extraction"]["classification"].update(status="needs_review", reason_code=reason)
    outcome, jev, _ = _run(tmp_path, monkeypatch, "sole", {"document_kind": "vehicle_registration_certificate"},
                           change=mixed)
    rows = results(outcome)
    assert rows["document_kind"]["status"] == "pass"           # C1 Jev는 등록증으로 판단
    assert "document_kind" in _calls(jev)
    assert rows["single_document"]["status"] == "review"
    assert rows["single_document"]["reason"] == "다른 페이지가 섞였거나 등록증이 여러 장이라 HR 확인이 필요합니다."
    assert _calc(outcome) == ("undetermined", "hr_review")


def test_mixed_document_stays_with_hr_even_when_another_condition_fails(tmp_path, monkeypatch):
    """#136 리뷰: 섞인 제출본에서 읽은 발급일이 90일을 넘어도 재제출로 확정하지 않고 HR이 본다."""
    def mixed_and_old(bundle):
        bundle["extraction"]["classification"].update(status="needs_review", reason_code="MIXED_DOCUMENT_PAGES")
        set_field(bundle, "issue_date", raw_value="2026.08.01", normalized_value="2026-08-01", status="extracted",
                  evidence_refs=["issued"], value_type="date")
    outcome, _, _ = _run(tmp_path, monkeypatch, "sole", {"document_kind": "vehicle_registration_certificate"},
                         change=mixed_and_old)
    rows = results(outcome)
    assert rows["issue_date_recent"]["status"] == "fail" and rows["single_document"]["status"] == "review"
    assert _calc(outcome) == ("undetermined", "hr_review")
    assert "먼저 확인이 필요한 조건이 있어 위반 판정을 확정하지 않았습니다." in outcome.calculation_result["reasons"]
