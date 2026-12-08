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
from tests.vehicle_review_support import EXAMPLES, SERVICE_EVAL, compiled_policy, synthetic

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
    # 실행 순서 = 정책 순서: C1 → 발급일 → C3 → C2 → C4 → C5 → C6.
    assert [c.id for c in definition.conditions] == [
        "document_kind", "issue_date_recent", "ownership_type", "owner_match", "co_owner_match",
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
    """#127의 Rule Engine 확장 필드는 기본값이면 직렬화하지 않는다: 학자금 실행 정책 해시 고정."""
    expected = {
        "execution": "4e74348d486e2156", "tuition_automatic": "0b55231a9407226b",
        "tuition_automatic_v2": "b6f648b0d1b04265", "tuition_automatic_v3": "0c214b750510d42d",
        "tuition_integration": "c3e8818d10c02a22",
    }
    for name, digest in expected.items():
        loaded = compile_authoring_bytes((EXAMPLES / f"{name}_authoring.yaml").read_bytes(),
                                         parse_policy_yaml((EXAMPLES / f"{name}_bindings.yaml").read_bytes()))
        assert hashlib.sha256(compiled_policy_bytes(loaded)).hexdigest()[:16] == digest, name
    assert hashlib.sha256(compiled_policy_bytes(compile_tuition_jev(EXAMPLES))).hexdigest()[:16] == "13b9af390d82d773"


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


def test_readability_region_is_none_when_a_field_is_not_located():
    bundle = _positioned(synthetic("sole"))
    bundle["extraction"]["fields"]["issue_date"]["value_evidence_refs"] = []
    bundle["extraction"]["fields"]["issue_date"]["evidence_refs"] = []
    assert readability_region(bundle, (1000, 1200)) is None
    unlocated = _positioned(synthetic("sole"))
    next(e for e in unlocated["extraction"]["evidence"] if e["id"] == "plate").pop("bbox")
    assert readability_region(unlocated, (1000, 1200)) is None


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
