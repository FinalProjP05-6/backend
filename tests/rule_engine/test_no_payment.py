"""지급 없음(kind none, #122): 조건으로만 판정하고 금액을 만들지 않는다. 0원과 구분된다."""
import pytest
from pydantic import ValidationError

from app.rule_engine.execution_schemas import CalculationPlan
from app.rule_engine.schemas import CalculationResult

PLAN = {"kind": "none", "amount_condition_id": "required_fields", "deduction_mode": "already_reflected",
        "requested_mode": "exact", "limit_kind": "none", "exceed": "violate",
        "eligible_fact": "engine.vehicle_eligible", "candidate_fact": "engine.vehicle_candidate"}
RESULT = {"request_id": "r1", "submission_id": "s1",
          "policy": {"program_code": "VEHICLE", "policy_version": "VH-DESIGN-20261207-v1-draft",
                     "policy_sha256": "a" * 64},
          "status": "calculated", "result_code": "NORMAL", "amount": None, "eligible_amount": None,
          "reasons": ["x"],
          "condition_results": [{"condition_id": "required_fields", "status": "pass", "reason": "ok",
                                 "clauses": [], "evidence_refs": []}],
          "required_condition_ids": ["required_fields"], "pending_condition_ids": [], "payout": "none"}


def test_plan_without_payment_takes_no_amount_classification_or_limit():
    CalculationPlan.model_validate(PLAN)
    for extra in ({"fixed_amount_krw": 0}, {"classification_condition_id": "item_class"},
                  {"limit_kind": "fixed", "maximum_krw": 100}):
        with pytest.raises(ValidationError):
            CalculationPlan.model_validate(PLAN | extra)


def test_calculated_without_payment_has_no_amount_not_zero():
    assert CalculationResult.model_validate(RESULT).amount is None
    with pytest.raises(ValidationError):
        CalculationResult.model_validate(RESULT | {"amount": 0, "eligible_amount": 0})
    # A paying benefit still needs its amounts when calculated.
    with pytest.raises(ValidationError):
        CalculationResult.model_validate(RESULT | {"payout": "amount"})
