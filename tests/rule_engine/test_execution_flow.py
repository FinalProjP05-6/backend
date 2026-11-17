"""외부 호출 없이 정책→최초 검사→판단 결과 인계→계산→승인 재검증을 검증한다."""

from pathlib import Path

import pytest

from app.rule_engine.calculator import calculate
from app.rule_engine.decision_adapter import (
    adapt_condition_decision,
    adapt_item_classification,
)
from app.rule_engine.limits import revalidate_limit
from app.rule_engine.policy_compiler import compile_authoring_bytes
from app.rule_engine.policy_loader import parse_policy_yaml
from tests.rule_engine.execution_fixtures import (
    approval,
    calculation,
    load,
    runtime_data,
)


@pytest.mark.parametrize("failed", [False, True])
@pytest.mark.parametrize("classification_id", ["item_class", "tuition_items"])
def test_common_decision_handoff_calculation_and_latest_limit(
    failed, classification_id
):
    policy = runtime_data()
    policy["conditions"][2]["id"] = classification_id
    policy["calculation"]["classification_condition_id"] = classification_id
    loaded, resolver = load(policy)
    request = calculation(loaded, resolver)
    context = [row.to_decision_rule() for row in request.checks.results]

    def response(request_id, condition_id, target, value, treatment=None):
        return dict(
            schema_version="decision-common-result-v1-draft",
            request_id=request_id,
            policy_version=loaded.ref.policy_version,
            condition_id=condition_id,
            target=target,
            rule_results=context,
            execution_status="completed",
            condition_status="classified",
            judgment=dict(value=value, treatment=treatment),
            document_evidence_refs=[],
        )

    for item in request.items:
        target = dict(
            kind="row", document_id="d", extraction_run_id="r", item_id=item.item_id
        )
        original = response(
            item.classification.request_id,
            classification_id,
            target,
            item.classification.label,
            item.classification.treatment,
        )
        if failed and item.item_id == "one":
            original.update(
                execution_status="failed",
                condition_status="error",
                judgment=dict(value=None, treatment=None),
            )
        item.classification = adapt_item_classification(
            original,
            request_id=item.classification.request_id,
            condition_id=classification_id,
            policy=loaded.ref,
            target=target,
            rule_results=context,
        )
    target = dict(kind="document", document_id="d", extraction_run_id="r")
    original = response("school-1", "school_official", target, "official")
    request.decisions = [
        adapt_condition_decision(
            original,
            request_id="school-1",
            condition_id="school_official",
            submission_id=request.submission_id,
            policy=loaded.ref,
            target=target,
            rule_results=context,
        )
    ]
    result = calculate(request, resolver=resolver)
    if failed:
        assert result.status == "undetermined" and result.amount is None
        assert classification_id in result.pending_condition_ids
    else:
        assert result.status == "calculated" and result.amount == 120
        assert result.pending_condition_ids == []
        assert (
            revalidate_limit(
                approval(loaded, candidate=result.amount, used=800), resolver=resolver
            ).status
            == "within_limit"
        )
        # 승인 직전 다른 지급이 추가된 이력을 BE가 다시 전달한 상황이다.
        changed = revalidate_limit(
            approval(loaded, candidate=result.amount, used=900), resolver=resolver
        )
        assert changed.status == "exceeded" and changed.amount is None


def test_checked_in_example_compiles_without_modifying_real_policy():
    root = Path(__file__).resolve().parents[2]
    author = (root / "policies/examples/execution_authoring.yaml").read_bytes()
    bindings = parse_policy_yaml(
        (root / "policies/examples/execution_bindings.yaml").read_bytes()
    )
    compiled = compile_authoring_bytes(author, bindings)
    assert compiled.definition.program_code == "DEMO"
    assert compiled.definition.calculation_cases[0].plan.fixed_amount_krw == 200
