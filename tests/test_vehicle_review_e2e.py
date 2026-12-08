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

    detail = client.get(f"/claims/{up['claim_id']}").json()
    [doc] = detail["documents"]
    check = doc["policy_check"]
    assert (check["status"], check["calculation_status"], check["outcome"]) == ("completed", "confirmed", "recognized")
    assert check["not_applicable_condition_ids"] == ["co_owner_match", "current_owner"]
    assert {r["condition_id"]: r["status"] for r in check["condition_results"]} == {
        "document_kind": "pass", "issue_date_recent": "pass", "ownership_type": "pass", "owner_match": "pass",
        "readability": "pass"}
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
        "document_kind": "pass", "issue_date_recent": "pass"}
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


def test_vehicle_policy_edit_starts_from_its_files_and_a_renamed_version_is_not_run(client, tmp_path, monkeypatch,
                                                                                     caplog):
    """#120 규정 편집: VEHICLE 시작점은 차량 작성표. 게시본은 새 버전명이 필요한데, 차량 버전은 decision-ai
    프로필명이라 바꾸면 차량 질문을 고를 수 없다. 워커는 그 게시본을 쓰지 않고 이미지 정책을 쓴다."""
    import logging
    from app.config import settings
    from app.db import SessionLocal
    from tests.vehicle_review_support import EXAMPLES
    pytest.importorskip("decision_ai")
    authoring = EXAMPLES / "vehicle_registration_v1_authoring.yaml"
    monkeypatch.setattr(settings, "policy_extra_sources",
                        {"VEHICLE": (authoring, EXAMPLES / "vehicle_registration_v1_bindings.yaml")})
    monkeypatch.setattr(settings, "policy_edit_enabled", True)
    current = client.get("/policies/VEHICLE").json()
    assert current["policy_version"] == "VH-DESIGN-20261207-v1-draft"
    edited = authoring.read_text(encoding="utf-8").replace(
        "policy_version: VH-DESIGN-20261207-v1-draft", "policy_version: VH-HR-EDIT-1").replace(
        "maximum_days: 90", "maximum_days: 60")
    assert client.post("/policies/VEHICLE", json={"authoring_yaml": edited}).status_code == 201
    setup = review_worker.load_setup(write_policy(tmp_path), None)
    with caplog.at_level(logging.WARNING, logger="review-worker"):
        assert review_worker.with_active_policy(setup, SessionLocal) is setup
    assert "POLICY_VERSION_PINNED" in caplog.text
