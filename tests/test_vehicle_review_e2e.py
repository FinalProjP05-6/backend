"""자동차등록증 신청 종단 검수(#127): 업로드 → 추출 → review-worker(정책·Decision AI) → review_results → API.

가상 자료만 쓴다: 합성 PDF의 document-ai 출력(tests/fixtures/vehicle/vehicle_ok.json), 가상 HR 기준 정보,
고정 모델 응답(FixedJev). 실제 decision_ai.decide·Rule Engine·DB·API를 거친다.
"""

import json
from dataclasses import replace
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.jobs import kinds
from app.jobs.postgres import PostgresJobQueue
from app.models import Claim, ExtractionResult, Job, ReviewResult
from app.worker import review as review_worker
from app.worker.bundle import bundle_sha256
from app.worker.decision import MockDecisionClient
from app.worker.extract import run_once as extract_once
from app.worker.vehicle_context import readability_region
from tests.conftest import make_pdf
from tests.test_review_worker import policy_path  # noqa: F401  (session fixture: tuition policy)
from tests.test_vehicle_registration import VEHICLE, VehicleExtractor
from tests.vehicle_review_support import compiled_policy, hr_file, jev_client, set_field, write_policy

CLEAR = {1: 0.0, 2: 0.0, 3: 0.05, 4: 0.3, 5: 0.65}
HR = {"T-1": {"name": "홍길동", "birth_yymmdd": "800101", "spouse_registered": False}}  # 가상 값


def _today():
    return datetime.now(ZoneInfo("Asia/Seoul")).date()


def _extracted(client, upload, marker, *, applicant="T-1"):
    up = upload(make_pdf(marker=marker), application=VEHICLE)
    with SessionLocal() as s, s.begin():
        s.get(Claim, up["claim_id"]).applicant_id = applicant

    def change(result):
        issued = (_today() - timedelta(days=5)).isoformat()
        set_field(result, "issue_date", normalized_value=issued, status="extracted")
        set_field(result, "owner_birth_date", raw_value="800101", normalized_value="800101", status="extracted")

    assert extract_once(PostgresJobQueue(), VehicleExtractor("vehicle_ok", change)) is True
    with SessionLocal() as s:
        row = s.scalars(select(ExtractionResult).where(ExtractionResult.document_id == up["document_id"])).one()
        # VEHICLE은 이제 정책 검수 대상: 추출과 같은 트랜잭션에서 review 작업이 등록된다.
        assert s.scalars(select(Job).where(Job.document_id == up["document_id"], Job.kind == kinds.REVIEW)).one()
        return up, {"extraction": row.extraction, "review": row.review}


def _approvals(tmp_path, bundle, document_id):
    """검토된 문맥(가상 문서): 문구 전송 승인 + 세 칸 크롭 영역 확인."""
    policy = compiled_policy().ref.model_dump(mode="json")
    identity = {k: bundle["extraction"][k] for k in ("document_id", "extraction_run_id")}
    entry = next(e for e in bundle["extraction"]["evidence"] if e["id"] == "p1-l12")
    region = readability_region(bundle, (entry["image_width"], entry["image_height"]))
    approval = {"target": identity, "policy": policy, "submission_id": f"document-{document_id}",
                "bundle_sha256": bundle_sha256(bundle["extraction"], bundle["review"]),
                "text": {"evidence_ids": [e["id"] for e in bundle["extraction"]["evidence"]],
                         "text_origin": "synthetic", "external_text_reviewed": True, "readability": "readable"},
                "images": {"readability": {**region, "image_origin": "synthetic", "external_image_reviewed": True,
                                           "region_confirmed": True}}}
    path = tmp_path / "contexts.json"
    path.write_text(json.dumps({"schema_version": "be-decision-context-v2", "records": [],
                                "document_approvals": [approval]}, ensure_ascii=False))
    return path


def test_vehicle_claim_is_reviewed_saved_and_shown(client, upload, tmp_path, monkeypatch):
    pytest.importorskip("decision_ai")
    up, bundle = _extracted(client, upload, "e2e")
    # 추출 직후: 규정 검사 대기(ready_for_policy_check는 검사가 끝날 때까지 처리 중).
    assert client.get(f"/claims/{up['claim_id']}").json()["documents"][0]["policy_check"]["status"] == "pending"

    setup = replace(review_worker.load_setup(write_policy(tmp_path), None, _approvals(tmp_path, bundle, up["document_id"])),
                    hr_profiles=hr_file(tmp_path, HR))
    client_jev, jev = jev_client(monkeypatch, {"readability": CLEAR})
    assert review_worker.run_once(PostgresJobQueue(), {"VEHICLE": setup}, client_jev) is True

    with SessionLocal() as s:
        saved = s.scalars(select(ReviewResult).where(ReviewResult.document_id == up["document_id"])).one()
    assert saved.policy_ref["program_code"] == "VEHICLE"
    assert saved.policy_ref["policy_version"] == "VH-DESIGN-20261207-v1-draft"
    assert saved.status == "confirmed" and saved.error is None
    calc = saved.calculation_result
    assert calc["outcome"] == "recognized" and calc["amount"] is None
    assert calc["not_applicable_condition_ids"] == ["co_owner_match", "current_owner"]
    # 규칙 결과(C1·발급일)와 Decision AI 결과(C3·C2 구조화, C6 Score)가 함께 저장된다.
    responses = {r["condition_id"]: r for r in saved.decision_responses}
    assert set(responses) == {"ownership_type", "owner_match", "readability"}
    assert responses["ownership_type"]["decision_method"] == "structured_fields"
    assert responses["owner_match"]["decision_method"] == "structured_fields"
    assert responses["readability"]["model_result"]["kind"] == "score"
    c6 = next(r for r in saved.decision_requests if r["condition_id"] == "readability")
    # 크롭은 세 칸의 근거 ID만, 이미지 바이트는 저장하지 않는다(해시만).
    assert [ref["evidence_id"] for ref in c6["context"]["evidence_refs"]] == ["p1-l3", "p1-l12", "p1-l17"]
    assert "image_base64" not in c6["context"] and len(c6["context"]["image_sha256"]) == 64
    assert [call["question_id"] for call in jev.calls] == ["readability"]
    sent = jev.calls[0]["state"]
    assert "800101" not in json.dumps(sent, ensure_ascii=False, default=str)
    assert saved.inputs["identity"]["applicant_corroborated"] is True
    assert "800101" not in json.dumps(saved.inputs, ensure_ascii=False)
    # HR 이름은 Decision AI 요청에는 갔지만 검수 기록에는 남지 않는다(#135). 제공 여부만 남는다.
    stored = json.dumps(saved.decision_requests, ensure_ascii=False)
    assert "홍길동" not in stored and "applicant_reference" not in stored.replace("applicant_reference_provided", "")
    c2 = next(r for r in saved.decision_requests if r["condition_id"] == "owner_match")
    assert c2["context"]["applicant_reference_provided"] is True

    detail = client.get(f"/claims/{up['claim_id']}").json()
    [doc] = detail["documents"]
    check = doc["policy_check"]
    assert (check["status"], check["calculation_status"], check["outcome"]) == ("completed", "confirmed", "recognized")
    assert check["not_applicable_condition_ids"] == ["co_owner_match", "current_owner"]
    assert {r["condition_id"]: r["status"] for r in check["condition_results"]} == {
        "document_kind": "pass", "single_document": "pass", "issue_date_recent": "pass", "ownership_type": "pass",
        "owner_match": "pass", "readability": "pass"}
    assert check["amount"] is None and detail["policy_amount"] is None
    assert doc["screen_status"] == "hr_review" and detail["screen_status"] == "hr_review"
    row = next(c for c in client.get("/claims").json()["items"] if c["id"] == up["claim_id"])
    assert row["documents"][0]["policy_check"]["outcome"] == "recognized"

    # 인정 권고여도 결정은 HR: 금액 없이 승인한다.
    r = client.post(f"/claims/{up['claim_id']}/decisions", json={"decision": "approved"})
    assert r.status_code == 201 and r.json()["approved_amount"] is None


def test_vehicle_review_without_ai_access_goes_to_hr(client, upload, tmp_path):
    """mock 클라이언트·승인 없음·HR 정보 없음(현재 배포 기본과 같은 상태): 실패가 아니라 HR 확인."""
    up, _ = _extracted(client, upload, "mock", applicant=None)
    setup = review_worker.load_setup(write_policy(tmp_path), None)
    assert review_worker.run_once(PostgresJobQueue(), {"VEHICLE": setup}, MockDecisionClient()) is True
    check = client.get(f"/claims/{up['claim_id']}").json()["documents"][0]["policy_check"]
    assert (check["calculation_status"], check["outcome"]) == ("undetermined", "hr_review")
    assert {r["condition_id"]: r["status"] for r in check["condition_results"]} == {
        "document_kind": "pass", "single_document": "pass", "issue_date_recent": "pass"}
    # C3 결과가 없으면 C4 적용 여부도 모른다(보류). C1이 등록증으로 확인돼 C5는 적용 대상이 아니다.
    assert set(check["pending_condition_ids"]) == {"ownership_type", "owner_match", "co_owner_match", "readability"}
    assert check["not_applicable_condition_ids"] == ["current_owner"]


def test_tuition_and_vehicle_jobs_share_one_worker_without_mixing(client, upload, tmp_path, policy_path):  # noqa: F811
    vehicle_up, _ = _extracted(client, upload, "mixed")
    tuition_up = upload(make_pdf(marker="tuition"))
    from app.worker.extract_mock import MockExtractor
    assert extract_once(PostgresJobQueue(), MockExtractor(sleep=lambda _: None)) is True
    setups = {"TUITION": review_worker.load_setup(policy_path, None),
              "VEHICLE": review_worker.load_setup(write_policy(tmp_path), None)}
    client_mock = MockDecisionClient()
    while review_worker.run_once(PostgresJobQueue(), setups, client_mock):
        pass
    with SessionLocal() as s:
        rows = {r.document_id: r for r in s.scalars(select(ReviewResult))}
    vehicle, tuition = rows[vehicle_up["document_id"]], rows[tuition_up["document_id"]]
    assert vehicle.policy_ref["program_code"] == "VEHICLE" and tuition.policy_ref["program_code"] == "TUITION"
    # 학자금 결과에는 인정형 필드가 없다(직렬화 생략): 기존 결과 모양 그대로.
    assert "outcome" not in tuition.calculation_result
    assert "not_applicable_condition_ids" not in tuition.calculation_result
    assert all("action" not in r for r in tuition.calculation_result["condition_results"])


def test_vehicle_policy_edit_shows_its_files_but_refuses_publishing(client, monkeypatch):
    """#120 규정 편집: VEHICLE 시작점은 차량 작성표. 차량 규정 버전은 decision-ai 프로필명이라 새 버전명이
    필요한 게시를 막는다(bindings version_pinned, #135). 검증 응답도 같은 오류를 보여 준다."""
    from app.config import settings
    from tests.vehicle_review_support import EXAMPLES
    authoring = EXAMPLES / "vehicle_registration_v1_authoring.yaml"
    monkeypatch.setattr(settings, "policy_extra_sources",
                        {"VEHICLE": (authoring, EXAMPLES / "vehicle_registration_v1_bindings.yaml")})
    monkeypatch.setattr(settings, "policy_edit_enabled", True)
    assert client.get("/policies/VEHICLE").json()["policy_version"] == "VH-DESIGN-20261207-v1-draft"
    edited = authoring.read_text(encoding="utf-8").replace(
        "policy_version: VH-DESIGN-20261207-v1-draft", "policy_version: VH-HR-EDIT-1").replace(
        "maximum_days: 90", "maximum_days: 60")
    checked = client.post("/policies/VEHICLE/validate", json={"authoring_yaml": edited}).json()
    assert checked["valid"] is False and [e["code"] for e in checked["errors"]] == ["POLICY_VERSION_PINNED"]
    r = client.post("/policies/VEHICLE", json={"authoring_yaml": edited})
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "POLICY_REFUSED"
    assert [e["code"] for e in r.json()["detail"]["errors"]] == ["POLICY_VERSION_PINNED"]


def test_published_vehicle_version_is_still_not_run_by_the_worker(tmp_path, caplog):
    """워커 쪽 방어(#129): 다른 경로로 게시본이 생겨도 이름이 다른 차량 정책은 쓰지 않는다."""
    import logging
    from app import policy_store
    pytest.importorskip("decision_ai")
    setup = review_worker.load_setup(write_policy(tmp_path), None)
    renamed = setup.policy.ref.model_copy(update={"policy_version": "VH-HR-EDIT-1"})

    class Active:
        policy_sha256, image_policy_sha256 = "f" * 64, setup.policy.ref.policy_sha256
    content = compiled_policy_bytes_renamed(setup, "VH-HR-EDIT-1")
    with pytest.MonkeyPatch.context() as m:
        m.setattr(policy_store, "active_ref", lambda session, program: Active)
        m.setattr(policy_store, "runtime_policy", lambda session, program, sha: content)
        with caplog.at_level(logging.WARNING, logger="review-worker"):
            assert review_worker.with_active_policy(setup, SessionLocal) is setup
    assert "POLICY_VERSION_PINNED" in caplog.text and renamed.policy_version == "VH-HR-EDIT-1"


def compiled_policy_bytes_renamed(setup, version):
    raw = setup.policy.definition.model_dump(mode="json")
    raw["policy_version"] = version
    for clause in raw["clauses"]:
        clause["policy_version"] = version
    return json.dumps(raw, ensure_ascii=False).encode()


def test_issue_date_is_counted_from_the_documents_upload_not_the_claim(client, upload, tmp_path):
    """#135: 보완 요청 뒤 다시 올린 등록증은 다시 올린 날 기준. 신청은 200일 전에 만들었어도 오늘 올린
    5일 전 발급본은 기한 안이다(신청일 기준이면 발급일이 신청일보다 늦어 HR 확인이었다)."""
    up, _ = _extracted(client, upload, "reupload", applicant=None)
    with SessionLocal() as s, s.begin():
        s.get(Claim, up["claim_id"]).created_at = datetime.now(ZoneInfo("Asia/Seoul")) - timedelta(days=200)
    setup = review_worker.load_setup(write_policy(tmp_path), None)
    assert review_worker.run_once(PostgresJobQueue(), {"VEHICLE": setup}, MockDecisionClient()) is True
    with SessionLocal() as s:
        saved = s.scalars(select(ReviewResult).where(ReviewResult.document_id == up["document_id"])).one()
    fact = saved.inputs["facts"]["age_days.document.issue_date"]
    assert fact["submitted_on"] == _today().isoformat() and fact["value"]["value"] == 5
    assert next(r for r in saved.calculation_result["condition_results"]
                if r["condition_id"] == "issue_date_recent")["status"] == "pass"


def test_applicant_does_not_see_corrected_owner_birth_dates(client, upload, monkeypatch):
    """#138 + #135: HR이 생년월일 칸을 고쳐도(가상 값) 신청자 조회의 correction에는 그 칸이 없다. HR 조회에는 있다."""
    from app.api.demo_actor import ROLE_HEADER, USER_HEADER
    from app.config import settings
    up, _ = _extracted(client, upload, "birth-correction", applicant="emp-001")
    monkeypatch.setattr(settings, "demo_role_check", True)
    hr_h, mine_h = {ROLE_HEADER: "hr", USER_HEADER: "hr-001"}, {ROLE_HEADER: "employee", USER_HEADER: "emp-001"}
    url = f"/claims/{up['claim_id']}"
    r = client.post(f"{url}/documents/{up['document_id']}/corrections", headers=hr_h,
                    json={"fields": {"owner_birth_date": "800102"}})
    assert r.status_code == 201
    mine = client.get(url, headers=mine_h).json()
    assert mine["documents"][0]["correction"] is None
    assert "800102" not in json.dumps(mine, ensure_ascii=False) and "800101" not in json.dumps(mine, ensure_ascii=False)
    hr = client.get(url, headers=hr_h).json()
    assert hr["documents"][0]["correction"]["fields"] == {"owner_birth_date": "800102"}
    # Another corrected field stays visible to the applicant, without the birth date.
    client.post(f"{url}/documents/{up['document_id']}/corrections", headers=hr_h,
                json={"fields": {"vehicle_registration_number": "12가3456"}})
    mine = client.get(url, headers=mine_h).json()
    assert mine["documents"][0]["correction"]["fields"] == {"vehicle_registration_number": "12가3456"}
    assert "800102" not in json.dumps(mine, ensure_ascii=False)


def test_applicant_does_not_see_owner_birth_dates_but_hr_does(client, upload, monkeypatch):
    """#135: 생년월일 앞 6자리는 HR 대조 전용. 신청자 본인 조회에서는 빼고 HR 조회에는 남긴다."""
    from app.api.demo_actor import ROLE_HEADER, USER_HEADER
    from app.config import settings
    up, _ = _extracted(client, upload, "birth-view", applicant="emp-001")
    monkeypatch.setattr(settings, "demo_role_check", True)
    url = f"/claims/{up['claim_id']}"
    mine = client.get(url, headers={ROLE_HEADER: "employee", USER_HEADER: "emp-001"}).json()
    hr = client.get(url, headers={ROLE_HEADER: "hr", USER_HEADER: "hr-001"}).json()
    assert "owner_birth_date" not in mine["documents"][0]["reading"]["fields"]
    assert "800101" not in json.dumps(mine, ensure_ascii=False)
    assert hr["documents"][0]["reading"]["fields"]["owner_birth_date"]["normalized_value"] == "800101"
