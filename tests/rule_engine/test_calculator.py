"""실제 검사·계산을 실행하여 금액과 필수 조건 보존을 확인한다."""

from copy import deepcopy
import traceback
import pytest
from pydantic import ValidationError

from app.rule_engine.calculator import CalculationInputError, calculate
from app.rule_engine.engine import check
from app.rule_engine.execution_schemas import CalculationRequestV2
from app.rule_engine.errors import PolicyNotExecutableError, PolicyValidationError
from tests.rule_engine.execution_fixtures import calculation, load, runtime_data, value


def test_check_decisions_calculation_complete_flow_has_policy_and_every_required_condition():
    loaded, resolver = load()
    request = calculation(loaded, resolver)
    result = calculate(request, resolver=resolver)
    assert (
        result.status == "calculated" and result.amount == result.eligible_amount == 120
    )
    assert result.candidate_amount == result.amount  # #202
    assert result.policy == loaded.ref and result.pending_condition_ids == []
    assert result.required_condition_ids == [c.id for c in loaded.definition.conditions]
    assert all(row.status == "pass" and row.clauses for row in result.condition_results)
    assert result.route == "hr_review"


@pytest.mark.parametrize(
    "state",
    [
        "not_present",
        "unreadable",
        "unavailable",
        "not_in_template",
        "needs_review",
        "conflict",
    ],
)
@pytest.mark.parametrize(
    "field", ["requested_amount", "paid_amount", "deductible_amount"]
)
def test_unknown_money_is_never_replaced_by_zero(state, field):
    loaded, resolver = load()
    request = calculation(loaded, resolver)
    getattr(request, field).state = state
    getattr(request, field).value = None
    result = calculate(request, resolver=resolver)
    assert result.status == "undetermined" and result.amount is None
    assert result.candidate_amount is None  # #202: 금액 전제가 미확정이면 후보도 없다


@pytest.mark.parametrize(
    "mutation",
    [
        "unknown_items",
        "failed_class",
        "missing_decision",
        "failed_decision",
        "wrong_class_label",
        "gross",
        "paid_mismatch",
        "too_large_deduction",
    ],
)
def test_incomplete_or_inconsistent_inputs_remain_unconfirmed(mutation):
    loaded, resolver = load()
    request = calculation(loaded, resolver)
    if mutation == "unknown_items":
        request.items_complete = "unknown"
    elif mutation == "failed_class":
        c = request.items[0].classification
        c.execution_status = "failed"
        c.condition_status = "error"
        c.treatment = None
        c.label = None
    elif mutation == "missing_decision":
        request.decisions = []
    elif mutation == "failed_decision":
        d = request.decisions[0]
        d.execution_status = "failed"
        d.condition_status = "error"
        d.value = None
    elif mutation == "wrong_class_label":
        request.items[0].classification.label = "dorm"
    elif mutation == "gross":
        request.items[0].amount_basis = "gross_education_amount"
    elif mutation == "paid_mismatch":
        request.paid_amount.value = 139
    else:
        request.deductible_amount.value = 121
    result = calculate(request, resolver=resolver)
    assert result.status == "undetermined" and result.amount is None
    if mutation in {"missing_decision", "failed_decision"}:
        assert "school_official" in result.pending_condition_ids
    if mutation in {"failed_class", "wrong_class_label", "unknown_items"}:
        assert "item_class" in result.pending_condition_ids


@pytest.mark.parametrize(
    "mode,requested,expected",
    [("additional", 110, 110), ("already_reflected", 120, 120)],
)
def test_explicit_deduction_semantics_prevent_double_subtraction(
    mode, requested, expected
):
    data = runtime_data()
    data["calculation"]["deduction_mode"] = mode
    loaded, resolver = load(data)
    request = calculation(loaded, resolver)
    request.deductible_amount.value = 10
    request.requested_amount.value = requested
    assert calculate(request, resolver=resolver).amount == expected


@pytest.mark.parametrize(
    "exceed,requested,status,amount",
    [("reduce", 100, "calculated", 100), ("violate", 120, "policy_violation", None)],
)
def test_limit_behavior_comes_from_policy(exceed, requested, status, amount):
    data = runtime_data()
    data["calculation"].update(limit_kind="fixed", maximum_krw=100, exceed=exceed)
    loaded, resolver = load(data)
    request = calculation(loaded, resolver)
    request.requested_amount.value = requested
    result = calculate(request, resolver=resolver)
    assert (result.status, result.amount) == (status, amount)
    assert result.eligible_amount == 120


def test_known_zero_paid_amount_with_rows_is_distinct_from_unknown():
    loaded, resolver = load()
    request = calculation(loaded, resolver)
    for item in request.items:
        item.amount.value = 0
    request.paid_amount.value = 0
    request.requested_amount.value = 0
    assert calculate(request, resolver=resolver).amount == 0
    request.items_complete = "unknown"
    assert calculate(request, resolver=resolver).amount is None


@pytest.mark.parametrize("items_complete", ["complete", "unknown"])
@pytest.mark.parametrize("paid", [0, 140])
def test_no_item_rows_never_pass_classification_or_amount(items_complete, paid):
    """행이 0개면 all([])로 분류 완료가 되지 않고, 0원 실납입액과도 맞춰지지 않는다."""
    loaded, resolver = load()
    request = calculation(loaded, resolver)
    request.items = []
    request.items_complete = items_complete
    request.paid_amount.value = paid
    request.requested_amount.value = 0
    result = calculate(request, resolver=resolver)
    rows = {row.condition_id: row for row in result.condition_results}
    assert result.status == "undetermined" and result.result_code == "REVIEW_REQUIRED"
    assert result.amount is None and result.eligible_amount is None
    assert rows["item_class"].status == "review"
    assert rows["item_class"].reason == "분류할 항목이 없습니다."
    assert rows["amount_match"].status == "review"
    assert result.reasons[0] == "항목 행이 없어 금액을 확정할 수 없습니다."
    assert "item_class" not in result.pending_condition_ids


@pytest.mark.parametrize("source", ["code", "ai", "mixed_code", "stage2"])
def test_known_violation_cannot_be_overridden_by_successful_classification(source):
    data = runtime_data()
    if source == "stage2":
        data["conditions"][-1]["checks"] = [
            dict(kind="limit", field="engine.eligible", maximum=100)
        ]
    loaded, resolver = load(data)
    request = calculation(loaded, resolver)
    if source == "code":
        request.initial_check.facts["role"].value = "other"
    elif source == "ai":
        request.decisions[0].value = "other"
    elif source == "mixed_code":
        request.initial_check.facts["registered"].value = False
        request.decisions = []
    request.checks = check(request.initial_check, resolver=resolver)
    assert calculate(request, resolver=resolver).status == "policy_violation"


@pytest.mark.parametrize(
    "mutation",
    [
        "tampered_check",
        "derived_override",
        "different_facts",
        "extra_decision",
        "mutated_money",
    ],
)
def test_call_boundary_revalidates_input_and_reproduces_check(mutation):
    loaded, resolver = load()
    request = calculation(loaded, resolver)
    if mutation == "tampered_check":
        request.checks.results[0].status = "fail"
    elif mutation == "derived_override":
        request.facts["engine.eligible"] = value(999)
    elif mutation == "different_facts":
        request.facts["role"] = value("other")
    elif mutation == "extra_decision":
        request.decisions[0].condition_id = "unknown"
    else:
        request.requested_amount.value = "private-value"
    with pytest.raises(CalculationInputError) as error:
        calculate(request, resolver=resolver)
    assert "private-value" not in "".join(traceback.format_exception(error.value))


def test_request_and_selected_policy_bytes_must_match():
    loaded, resolver = load()
    request = calculation(loaded, resolver)
    wrong = deepcopy(request.model_dump())
    wrong["policy"]["policy_sha256"] = "b" * 64
    wrong["initial_check"]["policy"] = wrong["policy"]
    wrong["checks"]["policy"] = wrong["policy"]
    for decision in wrong["decisions"]:
        decision["policy"] = wrong["policy"]
    with pytest.raises(PolicyValidationError):
        calculate(CalculationRequestV2.model_validate(wrong), resolver=resolver)


def test_calculation_requires_explicit_plan():
    data = runtime_data()
    data.pop("calculation")
    loaded, resolver = load(data)
    request = calculation(loaded, resolver)
    with pytest.raises(PolicyNotExecutableError):
        calculate(request, resolver=resolver)


@pytest.mark.parametrize(
    "mutation",
    [
        "item_doc",
        "decision_doc",
        "decision_submission",
        "duplicate_decision",
        "duplicate_request_id",
    ],
)
def test_handoff_rejects_cross_target_and_reused_decision_proofs(mutation):
    loaded, resolver = load()
    data = calculation(loaded, resolver).model_dump()
    if mutation == "item_doc":
        data["items"][0]["document_id"] = "other"
    elif mutation == "decision_doc":
        data["decisions"][0]["document_id"] = "other"
    elif mutation == "decision_submission":
        data["decisions"][0]["submission_id"] = "other"
    elif mutation == "duplicate_decision":
        data["decisions"] *= 2
    else:
        data["decisions"][0]["request_id"] = data["items"][0]["classification"][
            "request_id"
        ]
    with pytest.raises(ValidationError):
        CalculationRequestV2.model_validate(data)


def test_request_can_only_be_capped_to_eligible_when_policy_explicitly_allows_it():
    data = runtime_data()
    data["calculation"]["requested_mode"] = "cap_to_eligible"
    loaded, resolver = load(data)
    request = calculation(loaded, resolver)
    request.requested_amount.value = 200
    assert calculate(request, resolver=resolver).amount == 120


@pytest.mark.parametrize(("requested", "status", "amount", "money_status"), [
    (200, "undetermined", None, "review"),   # 신청 > 지원 가능: 정정 보완(제14조 ②), 깎지 않음
    (120, "calculated", 120, "pass"),         # 같으면 그대로
    (100, "calculated", 100, "pass"),         # 신청 < 지원 가능: 신청 금액 지원(제14조 ③)
])
def test_within_eligible_asks_to_correct_an_overstated_request(requested, status, amount, money_status):
    data = runtime_data()
    data["calculation"]["requested_mode"] = "within_eligible"
    loaded, resolver = load(data)
    request = calculation(loaded, resolver)
    request.requested_amount.value = requested
    result = calculate(request, resolver=resolver)
    assert (result.status, result.amount, result.eligible_amount) == (status, amount, 120)
    amount_row = next(r for r in result.condition_results if r.condition_id == "amount_match")
    assert amount_row.status == money_status
    if money_status == "review":
        assert "금액 정정 보완" in " ".join(result.reasons)
        assert result.result_code == "REVIEW_REQUIRED"  # 위반(POLICY_VIOLATION)이 아님


def test_item_and_amount_evidence_is_preserved_in_final_condition_results():
    from app.rule_engine.schemas import EvidenceRef

    loaded, resolver = load()
    request = calculation(loaded, resolver)
    ref = EvidenceRef(document_id="d", extraction_run_id="r", evidence_id="line-1")
    request.items[0].amount.evidence_refs = [ref]
    request.items[0].classification.evidence_refs = [ref]
    result = calculate(request, resolver=resolver)
    for id in ["item_class", "amount_match"]:
        assert next(
            row for row in result.condition_results if row.condition_id == id
        ).evidence_refs == [ref]


@pytest.mark.parametrize("pending", ["missing_decision", "failed_decision"])
def test_candidate_amount_survives_another_unresolved_condition(pending):
    """#202: 금액 전제는 통과했는데 다른 필수 조건이 미실행·확인 필요면 amount는 null로 두고
    계산된 지급 후보만 candidate_amount로 남긴다. 승인 비교 값(amount) 의미는 그대로다."""
    loaded, resolver = load()
    request = calculation(loaded, resolver)
    if pending == "missing_decision":
        request.decisions = []
    else:
        d = request.decisions[0]
        d.execution_status = "failed"
        d.condition_status = "error"
        d.value = None
    result = calculate(request, resolver=resolver)
    assert result.status == "undetermined" and result.result_code == "REVIEW_REQUIRED"
    assert result.amount is None
    assert result.candidate_amount == result.eligible_amount == 120
    assert result.model_dump(mode="json")["candidate_amount"] == 120


@pytest.mark.parametrize("mutation", ["unknown_items", "paid_mismatch", "no_rows"])
def test_candidate_amount_is_null_when_money_is_not_worked_out(mutation):
    loaded, resolver = load()
    request = calculation(loaded, resolver)
    if mutation == "unknown_items":
        request.items_complete = "unknown"
    elif mutation == "paid_mismatch":
        request.paid_amount.value = 139
    else:
        request.items = []
    result = calculate(request, resolver=resolver)
    assert result.status == "undetermined" and result.amount is None and result.candidate_amount is None
    assert "candidate_amount" not in result.model_dump(mode="json")  # null이면 직렬화하지 않는다


@pytest.mark.parametrize("source", ["code", "ai"])
def test_candidate_amount_is_null_on_a_violation(source):
    loaded, resolver = load()
    request = calculation(loaded, resolver)
    if source == "code":
        request.initial_check.facts["role"].value = "other"
    else:
        request.decisions[0].value = "other"
    request.checks = check(request.initial_check, resolver=resolver)
    result = calculate(request, resolver=resolver)
    assert result.status == "policy_violation" and result.candidate_amount is None
