"""사규 일부의 연동 예제를 가상 입력과 고정 AI 응답으로 검증한다."""

import json
from pathlib import Path

import pytest

from app.rule_engine.calculator import calculate
from app.rule_engine.decision_adapter import adapt_item_classification
from app.rule_engine.document_values import to_rule_value
from app.rule_engine.engine import check
from app.rule_engine.errors import PolicyValidationError
from app.rule_engine.execution_schemas import (
    CalculationRequestV2,
    LimitRevalidationRequest,
)
from app.rule_engine.limits import revalidate_limit, resolve_approval_limit
from app.rule_engine.policy_compiler import compile_authoring_bytes
from app.rule_engine.policy_loader import (
    PolicyResolver,
    load_policy_bytes,
    parse_policy_yaml,
)
from app.rule_engine.schemas import CheckRequest, DocumentRef
from tests.rule_engine.execution_fixtures import value


ROOT = Path(__file__).resolve().parents[2]


def compiled_example():
    author = (
        ROOT / "policies/examples/tuition_integration_authoring.yaml"
    ).read_bytes()
    bindings = parse_policy_yaml(
        (ROOT / "policies/examples/tuition_integration_bindings.yaml").read_bytes()
    )
    return compile_authoring_bytes(author, bindings)


def request_for(loaded, *, support_amount=120000, exclude_amount=20000):
    resolver = PolicyResolver([loaded])
    document = DocumentRef(
        document_id="synthetic-document", extraction_run_id="synthetic-run"
    )
    facts = {
        "integration.benefit_type": value("domestic_university"),
        "integration.review_status": value("연동 전제 확인"),
        "hr.employee_status": value("재직 정사원"),
        "history.couple_duplicate": value(False),
        "hr.school_scope": value("적격 국내 일반 4년제 대학"),
        "history.terms_including_current": value(8),
    }
    # Document AI의 정규화 필드 형식을 사용한다. 실제 OCR은 호출하지 않는다.
    for key, normalized in dict(
        school_name="가상대학교",
        student_name="가상학생",
        academic_year=2026,
        semester=2,
    ).items():
        facts["document." + key] = to_rule_value(
            dict(
                status="extracted",
                normalized_value=normalized,
                reason="",
                method="synthetic",
                evidence_refs=["synthetic-cell-" + key],
            ),
            document=document,
        ).model_dump()
    initial = CheckRequest(
        request_id="synthetic-check",
        submission_id="synthetic-submission",
        policy=loaded.ref,
        documents=[document],
        facts=facts,
    )
    checked = check(initial, resolver=resolver)
    rules = [row.to_decision_rule() for row in checked.results]
    items = []
    for item_id, amount, label, treatment in [
        ("tuition", support_amount, "수업료", "support"),
        ("dorm", exclude_amount, "기숙사비", "exclude"),
    ]:
        target = dict(kind="row", **document.model_dump(), item_id=item_id)
        request_id = "synthetic-" + item_id
        response = dict(
            schema_version="decision-common-result-v1-draft",
            request_id=request_id,
            condition_id="item_class",
            policy_version=loaded.ref.policy_version,
            target=target,
            rule_results=rules,
            execution_status="completed",
            condition_status="classified",
            judgment=dict(value=label, treatment=treatment),
            document_evidence_refs=[],
        )
        classification = adapt_item_classification(
            response,
            request_id=request_id,
            condition_id="item_class",
            policy=loaded.ref,
            target=target,
            rule_results=rules,
        )
        items.append(
            dict(
                **document.model_dump(),
                item_id=item_id,
                amount=value(amount),
                amount_basis="paid_amount",
                classification=classification,
            )
        )
    request = CalculationRequestV2(
        request_id="synthetic-calculate",
        submission_id=initial.submission_id,
        policy=loaded.ref,
        initial_check=initial,
        checks=checked,
        items=items,
        items_complete="complete",
        facts={},
        requested_amount=value(support_amount),
        paid_amount=value(support_amount + exclude_amount),
        # 이미 반영된 장학금을 다시 차감하지 않는지 확인하는 가상의 확보 금액이다.
        deductible_amount=value(30000),
        decisions=[],
    )
    return request, resolver


def test_source_lists_and_term_limit_are_preserved_and_policy_reloads():
    draft = parse_policy_yaml((ROOT / "policies/drafts/tuition_v1.yaml").read_bytes())
    author = parse_policy_yaml(
        (ROOT / "policies/examples/tuition_integration_authoring.yaml").read_bytes()
    )
    original = next(c for c in draft["conditions"] if c["id"] == "item_class")
    sample = next(c for c in author["conditions"] if c["id"] == "item_class")
    assert author["source"]["sha256"] == draft["source"]["sha256"]
    for key in ["support", "exclude", "review"]:
        assert sample[key] == original[key]
    loaded = compiled_example()
    assert loaded.ref.policy_version != "TU-REG-v0.2"
    content = json.dumps(loaded.definition.model_dump(mode="json")).encode()
    assert load_policy_bytes(content).definition == loaded.definition
    term = next(c for c in loaded.definition.conditions if c.id == "term_count")
    assert term.checks[0].maximum == 8


@pytest.mark.parametrize("amount", [0, 120000])
def test_normal_or_zero_paid_items_calculate_without_deducting_scholarship_twice(
    amount,
):
    request, resolver = request_for(compiled_example(), support_amount=amount)
    result = calculate(request, resolver=resolver)
    assert result.status == "calculated" and result.amount == amount
    assert result.pending_condition_ids == []
    assert result.route == "hr_review"


@pytest.mark.parametrize(
    "key",
    ["integration.review_status", "history.couple_duplicate", "document.semester"],
)
def test_missing_review_history_or_document_value_does_not_confirm_money(key):
    request, resolver = request_for(compiled_example())
    request.initial_check.facts.pop(key)
    request.checks = check(request.initial_check, resolver=resolver)
    result = calculate(request, resolver=resolver)
    assert result.status == "undetermined" and result.amount is None


@pytest.mark.parametrize(
    "key,invalid",
    [("history.terms_including_current", 9), ("history.couple_duplicate", True)],
)
def test_verified_term_excess_or_duplicate_is_a_policy_violation(key, invalid):
    request, resolver = request_for(compiled_example())
    request.initial_check.facts[key] = value(invalid)
    request.checks = check(request.initial_check, resolver=resolver)
    result = calculate(request, resolver=resolver)
    assert result.status == "policy_violation" and result.amount is None


def test_unknown_benefit_is_not_replaced_by_the_sample_plan():
    request, resolver = request_for(compiled_example())
    request.initial_check.facts["integration.benefit_type"] = value("overseas")
    request.checks = check(request.initial_check, resolver=resolver)
    assert calculate(request, resolver=resolver).amount is None


@pytest.mark.parametrize("problem", ["paid", "classification", "incomplete"])
def test_missing_paid_amount_or_classification_or_rows_keeps_amount_unknown(problem):
    request, resolver = request_for(compiled_example())
    if problem == "paid":
        request.paid_amount = dict(
            state="unavailable", value=None, reason="미확보", method="synthetic"
        )
    elif problem == "classification":
        request.items[0].classification = dict(
            request_id="synthetic-tuition",
            policy_version=request.policy.policy_version,
            execution_status="skipped",
            condition_status="needs_review",
            treatment=None,
            label=None,
        )
    else:
        request.items_complete = "unknown"
    result = calculate(request, resolver=resolver)
    assert result.status == "undetermined" and result.amount is None


def test_approval_limit_is_unconfirmed_instead_of_unlimited():
    loaded = compiled_example()
    request, resolver = request_for(loaded)
    limit = LimitRevalidationRequest(
        request_id="synthetic-approval",
        policy=loaded.ref,
        candidate_amount=value(120000),
        facts=request.initial_check.facts,
    )
    assert resolve_approval_limit(limit, resolver=resolver) is None
    result = revalidate_limit(limit, resolver=resolver)
    assert result.status == "undetermined" and result.amount is None


def test_authoring_change_requires_rebinding_its_hash():
    author = (
        ROOT / "policies/examples/tuition_integration_authoring.yaml"
    ).read_bytes()
    bindings = parse_policy_yaml(
        (ROOT / "policies/examples/tuition_integration_bindings.yaml").read_bytes()
    )
    with pytest.raises(PolicyValidationError, match="해시"):
        compile_authoring_bytes(author + b"\n", bindings)
