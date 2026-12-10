"""자동차등록증 정책·Rule Engine 확장·어댑터·문맥 준비 단위 검증(#127). DB·네트워크 없음."""

import copy
import hashlib
import json

import pytest
from pydantic import ValidationError

from app.rule_engine.decision_adapter import DecisionInputError, adapt_condition_decision
from app.rule_engine.errors import PolicyNotExecutableError, PolicyValidationError
from app.rule_engine.execution_schemas import CalculationPlan, DecisionRule
from app.rule_engine.policy_compiler import compile_authoring_bytes, compiled_policy_bytes
from app.rule_engine.policy_loader import load_policy_bytes, parse_policy_yaml
from app.worker.compile_tuition_jev_policy import compile_policy as compile_tuition_jev
from app.worker.hr_profiles import FixtureHrProfiles, HrProfileError
from app.worker.vehicle_context import readability_region
from tests.vehicle_review_support import EXAMPLES, SERVICE_EVAL, compiled_policy, set_field, synthetic

AUTHORING = EXAMPLES / "vehicle_registration_v1_authoring.yaml"
BINDINGS = EXAMPLES / "vehicle_registration_v1_bindings.yaml"


def _bindings():
    return parse_policy_yaml(BINDINGS.read_bytes())


# --- 정책 컴파일 --------------------------------------------------------------------------------

def test_vehicle_policy_compiles_as_a_no_amount_policy_with_design_clauses():
    loaded = compiled_policy()
    definition = loaded.definition
    assert loaded.ref.program_code == "VEHICLE"
    # decision-ai 차량 프로필과 같은 규정 버전이어야 decision-ai가 차량 질문·조항을 고른다.
    assert loaded.ref.policy_version == "VH-DESIGN-20261207-v1-draft"
    assert definition.calculation.kind == "confirmation" and not definition.calculation_cases
    assert definition.calculation.produced_facts == ()
    # 모든 조항은 프로젝트 설계(TEAM_ASSUMPTION), 사규(REAL_POLICY) 출처가 없다.
    assert {s for c in definition.clauses for s in c.sources} == {"TEAM_ASSUMPTION"}
    assert {c.chunk_id for c in definition.clauses} >= {
        "VH-D01-OWNER", "VH-D02-IDENTITY", "VH-D03-JOINT", "VH-D04-LEASE", "VH-D05-RENTAL",
        "VH-D06-CURRENT", "VH-D07-COMMERCIAL", "VH-D08-CORPORATE"}
    # 실행 순서 = 정책 순서: C1 → 한 장 확인 → 발급일 → C3 → C2 → C4 → C5 → C6.
    assert [c.id for c in definition.conditions] == [
        "document_kind", "single_document", "issue_date_recent", "ownership_type", "owner_match", "co_owner_match",
        "current_owner", "readability"]
    # 차종·용도는 현업 미확정: 실행 조건이 아니다.
    assert not any("vehicle_type" in c.id or "usage" in c.id for c in definition.conditions)


def test_vehicle_policy_round_trips_through_its_serialized_form():
    loaded = compiled_policy()
    assert load_policy_bytes(compiled_policy_bytes(loaded)).ref == loaded.ref


def test_authoring_hash_must_match_bindings():
    changed = AUTHORING.read_bytes().replace(b"maximum_days: 90", b"maximum_days: 91")
    with pytest.raises(PolicyValidationError):
        compile_authoring_bytes(changed, _bindings())


def test_confirmation_refuses_money_fields():
    bindings = _bindings()
    bindings["calculations"][0]["requested_mode"] = "exact"
    with pytest.raises(PolicyValidationError):
        compile_authoring_bytes(AUTHORING.read_bytes(), bindings)
    with pytest.raises(ValidationError):
        CalculationPlan(kind="confirmation", eligible_fact="x")
    with pytest.raises(ValidationError):  # 지급 계산은 여전히 금액 필드가 모두 필요
        CalculationPlan(kind="fixed", fixed_amount_krw=1, amount_condition_id="a")


def test_requirement_must_point_to_an_earlier_condition():
    bindings = _bindings()
    c1 = next(c for c in bindings["conditions"] if c["id"] == "document_kind")
    c1["decision"]["requires"] = [{"condition_id": "readability"}]
    with pytest.raises(PolicyValidationError):
        compile_authoring_bytes(AUTHORING.read_bytes(), bindings)


def test_rule_first_fallback_needs_code_checks():
    bindings = _bindings()
    c3 = next(c for c in bindings["conditions"] if c["id"] == "ownership_type")
    c3["decision"]["ai_fallback_only"] = True
    with pytest.raises(PolicyValidationError):
        compile_authoring_bytes(AUTHORING.read_bytes(), bindings)


def test_resubmit_reason_codes_are_fixed_codes():
    with pytest.raises(ValidationError):
        DecisionRule(scope="all_documents", pass_values=[True], resubmit_reason_codes=["상품용"])


def test_unconfirmed_day_limit_is_not_executable():
    content = AUTHORING.read_bytes().replace(b"maximum_days: 90", b"maximum_days: null")
    bindings = _bindings()
    bindings["authoring_sha256"] = hashlib.sha256(content).hexdigest()
    with pytest.raises((PolicyNotExecutableError, PolicyValidationError)):
        compile_authoring_bytes(content, bindings)


def test_tuition_compiled_policies_are_unchanged():
    """#127의 Rule Engine 확장 필드는 기본값이면 직렬화하지 않는다: 학자금 실행 정책 해시 고정.
    v3는 #157에서 J1·J4를 규칙 우선 + Jev 대체(code+jev)로, 이후 J5 제외 비용명 5개를 더해 해시가 바뀌었다."""
    expected = {
        "execution": "4e74348d486e2156", "tuition_automatic": "0b55231a9407226b",
        "tuition_automatic_v2": "b6f648b0d1b04265", "tuition_automatic_v3": "12b68b748cef7b73",
        "tuition_integration": "c3e8818d10c02a22",
    }
    for name, digest in expected.items():
        loaded = compile_authoring_bytes((EXAMPLES / f"{name}_authoring.yaml").read_bytes(),
                                         parse_policy_yaml((EXAMPLES / f"{name}_bindings.yaml").read_bytes()))
        assert hashlib.sha256(compiled_policy_bytes(loaded)).hexdigest()[:16] == digest, name
    assert hashlib.sha256(compiled_policy_bytes(compile_tuition_jev(EXAMPLES))).hexdigest()[:16] == "a4801f395a8b0a8f"


# --- 어댑터: decision-ai 차량 결과 수용 -------------------------------------------------------------

def _service_cases(relation=False):
    """C7(보완 적합성)은 이전·새 제출본 관계(relation) 대상이라 단일 문서 검수에 연결하지 않았다."""
    return [c for c in json.loads(SERVICE_EVAL.read_text())["cases"]
            if (c["request"]["target"]["kind"] == "relation") is relation]


class _Fixed:
    def __init__(self, answer):
        self.answer = answer

    def classify(self, *, options, **kwargs):
        from decision_ai.models import ChoiceResult
        label = self.answer["choice"]
        return ChoiceResult(choice=label, confidence=.99, probabilities={o: float(o == label) for o in options},
                            model="offline-fixed", elapsed_seconds=0.)

    def assess(self, **kwargs):
        from decision_ai.common_models import NoulModelResult
        return NoulModelResult(probability=self.answer["probability"], model="offline-fixed", elapsed_seconds=0.)

    def score(self, **kwargs):
        from decision_ai.common_models import ScoreModelResult
        p = {int(k): v for k, v in self.answer["probabilities"].items()}
        return ScoreModelResult(score=sum(k * v for k, v in p.items()), confidence=.99, probabilities=p,
                                model="offline-fixed", elapsed_seconds=0.)


@pytest.mark.parametrize("case", _service_cases(), ids=lambda c: c["id"])
def test_adapter_accepts_every_vehicle_service_case(case):
    """decision-ai 차량 서비스 평가 30건(C1~C7, 가상)을 실제 decide로 만든 결과를 BE 어댑터가 받는다."""
    decision_ai = pytest.importorskip("decision_ai")
    request = case["request"]
    response = decision_ai.decide(decision_ai.CommonDecisionRequest.model_validate(request),
                                  client=_Fixed(case["fixed_answer"])).model_dump(mode="json")
    policy = compiled_policy().ref.model_copy(update={"policy_version": request["policy_version"]})
    value = adapt_condition_decision(response, request_id=request["request_id"], condition_id=request["condition_id"],
                                     submission_id="document-1", policy=policy, target=request["target"],
                                     rule_results=request["rule_results"])
    acceptable = case.get("acceptable_values", [case["expected_value"]])
    assert value.value in acceptable
    if response.get("decision_method") == "structured_fields":
        assert request["condition_id"] in {"ownership_type", "owner_match", "co_owner_match"}


@pytest.mark.parametrize("case", _service_cases(relation=True), ids=lambda c: c["id"])
def test_c7_relation_results_are_not_taken_into_the_single_document_review(case):
    decision_ai = pytest.importorskip("decision_ai")
    request = case["request"]
    response = decision_ai.decide(decision_ai.CommonDecisionRequest.model_validate(request),
                                  client=_Fixed(case["fixed_answer"])).model_dump(mode="json")
    policy = compiled_policy().ref.model_copy(update={"policy_version": request["policy_version"]})
    with pytest.raises(DecisionInputError):
        adapt_condition_decision(response, request_id=request["request_id"], condition_id=request["condition_id"],
                                 submission_id="document-1", policy=policy, target=request["target"],
                                 rule_results=request["rule_results"])


def _structured(condition_id, value, refs=True):
    target = {"kind": "document", "document_id": "D", "extraction_run_id": "R"}
    return target, {
        "schema_version": "decision-common-result-v2-draft", "request_id": "r", "condition_id": condition_id,
        "target": target, "policy_version": "VH-DESIGN-20261207-v1-draft", "rule_results": [],
        "execution_status": "completed", "condition_status": "classified", "decision_method": "structured_fields",
        "judgment": {"value": value, "treatment": None}, "model_result": None, "error": None,
        "reasons": ["C3_COMMERCIAL_ANNOTATION: 가상 사유"],
        "document_evidence_refs": [{"document_id": "D", "extraction_run_id": "R", "evidence_id": "owner"}] if refs else []}


@pytest.mark.parametrize(("condition_id", "value", "accepted"), [
    ("ownership_type", "sole_individual", True), ("ownership_type", "joint", True),
    ("ownership_type", "corporate", False),       # 법인은 모델 경로로만 나온다
    ("owner_match", True, True), ("co_owner_match", True, True),
    ("owner_match", False, False),                # 불일치는 구조화로 확정하지 않는다
    ("owner_match", 1, False),                    # True와 1을 같게 보지 않는다
    ("readability", True, False), ("scholarship_class", "no_scholarship", True),
])
def test_structured_fields_are_accepted_only_for_contract_values(condition_id, value, accepted):
    target, response = _structured(condition_id, value)
    policy = compiled_policy().ref
    call = lambda: adapt_condition_decision(response, request_id="r", condition_id=condition_id, submission_id="s",
                                            policy=policy, target=target, rule_results=[])
    if accepted:
        decision = call()
        assert decision.value == value and decision.reason_codes == ["C3_COMMERCIAL_ANNOTATION"]
    else:
        with pytest.raises(DecisionInputError):
            call()


def test_structured_vehicle_result_needs_evidence():
    target, response = _structured("ownership_type", "joint", refs=False)
    with pytest.raises(DecisionInputError):
        adapt_condition_decision(response, request_id="r", condition_id="ownership_type", submission_id="s",
                                 policy=compiled_policy().ref, target=target, rule_results=[])


def test_reason_codes_are_not_serialized_when_absent():
    target, response = _structured("owner_match", True)
    response["reasons"] = ["사유 문장"]
    decision = adapt_condition_decision(response, request_id="r", condition_id="owner_match", submission_id="s",
                                        policy=compiled_policy().ref, target=target, rule_results=[])
    assert "reason_codes" not in decision.model_dump(mode="json")


# --- C6 크롭 영역 -------------------------------------------------------------------------------

def _positioned(bundle, size=(1000, 1200)):
    for entry in bundle["extraction"]["evidence"]:
        entry.update(coordinate_space="rendered_image_px", image_width=size[0], image_height=size[1])
    return bundle


def test_readability_region_covers_the_three_fields_and_masks_identifiers():
    bundle = _positioned(synthetic("sole"))
    region = readability_region(bundle, (1000, 1200))
    assert region["evidence_ids"] == ["plate", "owner", "issued"]
    assert region["page"] == 1 and region["render_size"] == [1000, 1200]
    x0, y0, x1, y1 = region["region"]
    assert (x0, y0) == (22, 72) and y1 == 373  # 차량번호(80)~발급일(365) + 여백 8
    # 차대번호 값 줄은 영역 안에 있어 가린다. 소유자 이름은 판독 대상이라 가리지 않는다.
    assert [235, 130, 388, 155] in region["redactions"]
    assert all(box != [235, 180, 325, 205] for box in region["redactions"])


def test_readability_region_masks_every_other_line_such_as_an_address():
    """#135: 대상 칸 사이의 주소(사용본거지) 같은 줄도 가린다. 대상 라벨은 남기고, 대상 칸과 겹치는 다른
    판독(같은 칸의 재판독)은 대상 값을 덮지 않게 가리지 않는다."""
    bundle = _positioned(synthetic("sole"))
    evidence = bundle["extraction"]["evidence"]
    owner = next(e for e in evidence if e["id"] == "owner")
    evidence += [{**owner, "id": "address", "text": "가상시 가상구 가상로 1", "bbox": [235, 215, 420, 235]},
                 {**owner, "id": "owner-reread", "text": "가상소유자", "bbox": [236, 181, 324, 204]}]
    region = readability_region(bundle, (1000, 1200))
    assert [235, 215, 420, 235] in region["redactions"]                       # 주소
    assert [30, 130, 120, 155] in region["redactions"]                        # 차대번호 라벨도 대상 밖
    assert all(box not in region["redactions"] for box in (
        [30, 80, 120, 105], [30, 180, 120, 205],                              # 대상 라벨(차량번호·소유자)
        [236, 181, 324, 204]))                                                # 대상 칸과 겹치는 재판독


def test_identifier_lines_are_masked_even_when_they_overlap_the_owner_cell():
    """#136 리뷰(형민님 P1): 소유자 성명과 생년월일이 같은 줄이라 상자가 겹쳐도 생년월일 줄은 가린다."""
    bundle = _positioned(synthetic("sole"))
    owner = next(e for e in bundle["extraction"]["evidence"] if e["id"] == "owner")
    bundle["extraction"]["evidence"].append({**owner, "id": "birth", "text": "[IDENTIFIER_REDACTED]",
                                             "bbox": [300, 182, 420, 204], "privacy_redacted": True})
    set_field(bundle, "owner_birth_date", status="extracted", normalized_value="800101",
              evidence_refs=["birth"], value_evidence_refs=["birth"])
    assert [300, 182, 420, 204] in readability_region(bundle, (1000, 1200))["redactions"]


def test_unlocated_identifier_line_stops_the_crop_but_other_lines_do_not():
    """식별정보 줄은 위치를 모르면 이미지를 만들지 않는다. 그 밖의 줄은 위치를 몰라도 크롭을 막지 않는다."""
    bundle = _positioned(synthetic("sole"))
    next(e for e in bundle["extraction"]["evidence"] if e["id"] == "vin").pop("bbox")  # 차대번호 값
    assert readability_region(bundle, (1000, 1200)) is None
    other = _positioned(synthetic("sole"))
    next(e for e in other["extraction"]["evidence"] if e["id"] == "registered").pop("bbox")
    assert readability_region(other, (1000, 1200)) is not None


def test_readability_region_is_none_when_a_field_is_not_located():
    bundle = _positioned(synthetic("sole"))
    bundle["extraction"]["fields"]["issue_date"]["value_evidence_refs"] = []
    bundle["extraction"]["fields"]["issue_date"]["evidence_refs"] = []
    assert readability_region(bundle, (1000, 1200)) is None
    unlocated = _positioned(synthetic("sole"))
    next(e for e in unlocated["extraction"]["evidence"] if e["id"] == "plate").pop("bbox")
    assert readability_region(unlocated, (1000, 1200)) is None


# --- #135 보완 -----------------------------------------------------------------------------------

def test_single_confirmation_policy_with_a_guarded_limit_compiles_instead_of_crashing():
    """선택 기준 없는 단일 인정형 정책에서 selector가 있는 한도를 검사가 참조해도 AttributeError가 아니라
    정상 컴파일된다. 다른 구분 값이면 확인 필요로 남는 보조 검사가 붙는다."""
    import yaml
    authoring = yaml.safe_load(AUTHORING.read_text())
    authoring["inputs"] += [
        {"id": "x_amount", "label": "가상 금액", "fact_key": "document.x_amount", "data_type": "integer", "unit": "KRW"},
        {"id": "x_kind", "label": "가상 구분", "fact_key": "document.x_kind", "data_type": "string"}]
    condition = next(c for c in authoring["conditions"] if c["id"] == "issue_date_recent")
    condition["limits"] = [{"id": "cap", "selector": {"input_id": "x_kind", "equals": "a"}, "label": "가상 한도",
                            "amount_krw": 100, "basis": "가상", "period": "연간", "reference_year": 2026,
                            "status": "원문확인"}]
    content = yaml.safe_dump(authoring, allow_unicode=True, sort_keys=False).encode()
    bindings = _bindings()
    bindings["authoring_sha256"] = hashlib.sha256(content).hexdigest()
    next(c for c in bindings["conditions"] if c["id"] == "issue_date_recent")["checks"].append(
        {"kind": "limit", "field": "x_amount", "maximum_ref": "conditions.issue_date_recent.limits.cap.amount_krw"})
    checks = next(c for c in compile_authoring_bytes(content, bindings).definition.conditions
                  if c.id == "issue_date_recent").checks
    guarded = [b for b in checks if b.kind == "limit" and b.when]
    assert [(g.field, g.equals) for g in guarded[0].when] == [("document.x_kind", "a")]
    assert any(b.kind == "allowed_values" and b.field == "document.x_kind" and b.on_miss == "review" for b in checks)


def test_empty_hr_profiles_setting_turns_it_off(monkeypatch):
    from app.config import Settings
    monkeypatch.setenv("REVIEW_HR_PROFILES_PATH", "")
    assert Settings(database_url="x").review_hr_profiles_path is None
    monkeypatch.setenv("REVIEW_HR_PROFILES_PATH", "/srv/hr.json")
    assert str(Settings(database_url="x").review_hr_profiles_path) == "/srv/hr.json"


def test_current_owner_on_a_ledger_uses_only_owner_history_lines():
    """#136 리뷰: 원부 C5는 승인 범위의 소유자·이력 줄만 보낸다. 차량번호·차대번호·생년월일 줄은 빼고,
    고를 줄이 없으면 비워 decision-ai가 보류한다."""
    from app.worker.automatic_context import TextApproval
    from app.worker.vehicle_context import text_context
    bundle = synthetic("ledger")
    evidence = bundle["extraction"]["evidence"]
    evidence.append({**evidence[0], "id": "birth", "text": "소유자 생년월일 800101-1******"})
    every = [e["id"] for e in evidence]
    approval = TextApproval(evidence_ids=every, text_origin="synthetic", external_text_reviewed=True,
                            readability="readable")
    refs = [r["evidence_id"] for r in text_context("current_owner", bundle, approval)["evidence_refs"]]
    assert refs == ["owner-final", "history-1", "history-2"]
    titles_only = TextApproval(evidence_ids=["title", "plate"], text_origin="synthetic", external_text_reviewed=True,
                               readability="readable")
    assert text_context("current_owner", bundle, titles_only)["evidence_refs"] == []
    # 등록증의 소유자 조건은 계속 소유자 칸 줄만 쓴다.
    sole = synthetic("sole")
    approval = TextApproval(evidence_ids=[e["id"] for e in sole["extraction"]["evidence"]], text_origin="synthetic",
                            external_text_reviewed=True, readability="readable")
    assert [r["evidence_id"] for r in text_context("owner_match", sole, approval)["evidence_refs"]] == ["owner"]


def test_stored_requests_keep_only_whether_an_hr_name_was_given():
    from app.worker.decision_flow import stored_request
    request = {"context": {"applicant_reference": "가상직원", "spouse_reference": "가상배우자",
                           "identity_corroboration_reviewed": True, "image_base64": "x"},
               "documents": [{"extraction": {"document_id": "D", "extraction_run_id": "R"}}]}
    context = stored_request(request, 1)["context"]
    assert context == {"identity_corroboration_reviewed": True, "applicant_reference_provided": True,
                       "spouse_reference_provided": True}
    assert "applicant_reference_provided" not in stored_request({**request, "context": {}}, 1)["context"]


def test_decision_ai_bundle_has_no_birth_date_values_but_keeps_their_lines():
    from app.worker.vehicle_context import provider_bundle
    from tests.vehicle_review_support import set_field
    bundle = synthetic("sole")
    set_field(bundle, "owner_birth_date", raw_value="800101", normalized_value="800101", status="extracted",
              evidence_refs=["first"], value_evidence_refs=["first"], candidates=[{"value": "800101"}],
              normalization={"raw_value": "800101", "normalized_value": "800101", "status": "extracted",
                             "version": "test"})
    sent = provider_bundle(bundle)
    assert "800101" not in json.dumps(sent, ensure_ascii=False)
    for layer in ("extraction", "review"):
        field = sent[layer]["fields"]["owner_birth_date"]
        assert (field["raw_value"], field["normalized_value"], "candidates" in field) == (None, None, False)
        assert field["normalization"] == {"status": "extracted", "version": "test"}
        assert field["value_evidence_refs"] == ["first"]
        assert bundle[layer]["fields"]["owner_birth_date"]["normalized_value"] == "800101"  # 원본은 그대로
    tuition = {"extraction": {"scenario_id": "tuition", "fields": {}}, "review": {"fields": {}}}
    assert provider_bundle(tuition) is tuition


# --- HR 기준 정보 파일 ----------------------------------------------------------------------------

def _hr(tmp_path, data):
    path = tmp_path / "hr.json"
    path.write_text(json.dumps(data, ensure_ascii=False))
    return path


def test_hr_profiles_are_read_by_applicant(tmp_path):
    source = FixtureHrProfiles(_hr(tmp_path, {"schema_version": "review-hr-profiles-v1-draft", "profiles": {
        "T-1": {"name": "가상직원", "birth_yymmdd": "900101", "spouse_registered": False}}}))
    profile = source.lookup("T-1")
    assert (profile.name, profile.birth_yymmdd, profile.spouse_registered, profile.source) == (
        "가상직원", "900101", False, "fixture")
    assert source.lookup("T-2") is None and source.lookup(None) is None
    assert source.version.startswith("fixture-")


@pytest.mark.parametrize("row", [
    {"name": "가상", "birth_yymmdd": "9001011"},            # 앞 6자리만
    {"name": "가상", "birth_yymmdd": "900101-1"},           # 뒷자리 금지
    {"name": "가상", "spouse_registered": "yes"},
    {"name": "가상", "resident_number": "x"},               # 정의하지 않은 칸
])
def test_hr_profile_file_is_strict(tmp_path, row):
    with pytest.raises(HrProfileError):
        FixtureHrProfiles(_hr(tmp_path, {"schema_version": "review-hr-profiles-v1-draft", "profiles": {"T": row}}))


def test_demo_hr_profiles_file_is_valid():
    from tests.vehicle_review_support import ROOT
    source = FixtureHrProfiles(ROOT / "app/worker/review_fixtures/hr_profiles_demo.json")
    assert source.lookup("1001") is not None and source.lookup("9001") is None


def test_synthetic_inputs_are_marked_synthetic():
    data = json.loads(SERVICE_EVAL.read_text())
    assert data["documents_are_synthetic"] is True
    assert copy.deepcopy(synthetic("sole"))["extraction"]["fields"]["owner_name"]["normalized_value"] == "가상소유자"
