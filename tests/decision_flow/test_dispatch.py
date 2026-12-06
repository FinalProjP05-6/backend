import copy
import json

import pytest

from app.rule_engine import calculate
from app.rule_engine.execution_schemas import CalculationRequestV2
from app.rule_engine.policy_loader import PolicyResolver
from app.worker.decision import MockDecisionClient
from app.worker.decision_context import DecisionContexts, DecisionContextError
from app.worker.decision_flow import execute_decisions, DecisionRetry
from app.worker.bundle import bundle_sha256


def execute(policy, data, client, **kwargs):
    bundle, inputs, initial, checked, _ = data
    return execute_decisions(initial=initial, checked=checked, policy=policy, inputs=inputs, bundle=bundle,
        client=client, run_id="test-run", result_id=1, attempt_count=1, max_attempts=2, **kwargs)


def finish(policy, data, result):
    _, inputs, initial, checked, _ = data
    request = CalculationRequestV2.model_validate({"request_id":"calc-test", "submission_id":initial.submission_id,
        "policy":policy.ref.model_dump(), "initial_check":initial.model_dump(), "checks":checked.model_dump(),
        "items":result.items, "items_complete":inputs.items_complete, "facts":{}, **inputs.money,
        "decisions":result.conditions})
    return calculate(request, resolver=PolicyResolver([policy]))


class Classified(MockDecisionClient):
    def __init__(self): self.calls = []
    def decide(self, request, **kwargs):
        self.calls.append(copy.deepcopy(request))
        if request["condition_id"] == "item_class": return super().decide(request, **kwargs)
        value = {"term_regular":"regular", "payment_status":"paid", "scholarship_class":"tuition_discount"}[request["condition_id"]]
        return {"schema_version":"decision-common-result-v1-draft", "request_id":request["request_id"],
            "condition_id":request["condition_id"], "target":request["target"], "policy_version":request["policy_version"],
            "rule_results":request["rule_results"], "execution_status":"completed", "condition_status":"classified",
            "judgment":{"value":value, "treatment":None}, "document_evidence_refs":[{
                "document_id":request["target"]["document_id"],
                "extraction_run_id":request["target"]["extraction_run_id"],
                "evidence_id":{"term_regular":"term", "payment_status":"paid",
                               "scholarship_class":"scholarship_reduction"}[request["condition_id"]]}]}


def test_all_pending_ai_conditions_reach_calculate(policy, data):
    client = Classified()
    result = execute(policy, data, client)
    assert {r["condition_id"] for r in client.calls} == {"item_class","term_regular","payment_status","scholarship_class"}
    assert len({r["request_id"] for r in client.calls}) == 4
    assert all(r["rule_results"] == [v.to_decision_rule() for v in data[3].results] for r in client.calls)
    assert len(result.conditions) == 3 and len(result.items) == 1
    assert all(r["target"]["kind"] == "document" for r in client.calls[1:])
    final = finish(policy, data, result)
    assert final.amount == 3_000_000 and final.pending_condition_ids == []


def test_mock_general_conditions_remain_pending(policy, data):
    result = execute(policy, data, MockDecisionClient())
    final = finish(policy, data, result)
    assert final.amount is None
    assert {"term_regular","payment_status","scholarship_class"} <= set(final.pending_condition_ids)


def test_unresolved_plan_does_not_call_any_model(policy, data):
    from app.rule_engine import check
    initial = data[2].model_copy(deep=True)
    initial.facts["integration.benefit_type"].state = "unavailable"
    initial.facts["integration.benefit_type"].value = None
    checked = check(initial, resolver=PolicyResolver([policy]))
    changed = (data[0], data[1], initial, checked, data[4])
    consumer = Classified()
    result = execute(policy, changed, consumer)
    assert consumer.calls == []
    assert finish(policy, changed, result).amount is None


def test_duplicate_rows_are_rejected_before_calling_models(policy, data):
    from app.rule_engine.errors import PolicyValidationError
    changed = copy.deepcopy(data)
    changed[1].items.append(copy.deepcopy(changed[1].items[0]))
    consumer = Classified()
    with pytest.raises(PolicyValidationError): execute(policy, changed, consumer)
    assert consumer.calls == []


def test_policy_item_scope_uses_existing_row_targets(policy, data):
    from app.rule_engine import check
    from app.rule_engine.policy_loader import load_policy_bytes
    raw = policy.definition.model_dump(mode="json")
    next(c for c in raw["conditions"] if c["id"] == "term_regular")["decision"]["scope"] = "all_items"
    changed = load_policy_bytes(json.dumps(raw, ensure_ascii=False).encode())
    initial = data[2].model_copy(update={"policy":changed.ref})
    checked = check(initial, resolver=PolicyResolver([changed]))
    revised = (data[0], data[1], initial, checked, data[4])
    consumer = Classified()
    result = execute(changed, revised, consumer)
    term = next(d for d in result.conditions if d["condition_id"] == "term_regular")
    assert term["target_kind"] == "row" and term["item_id"] == "row-1"
    assert finish(changed, revised, result).amount == 3_000_000


def test_mixed_condition_code_failure_is_not_overridden_by_model(policy, data):
    from app.rule_engine import check
    from app.rule_engine.policy_loader import load_policy_bytes
    raw = policy.definition.model_dump(mode="json")
    mixed = next(c for c in raw["conditions"] if c["id"] == "payment_status")
    mixed.update(method="code+jev", checks=[{"kind":"allowed_values", "field":"hr.employee_status", "values":["다른 재직 구분"]}])
    changed = load_policy_bytes(json.dumps(raw, ensure_ascii=False).encode())
    initial = data[2].model_copy(update={"policy":changed.ref})
    checked = check(initial, resolver=PolicyResolver([changed]))
    revised = (data[0], data[1], initial, checked, data[4])
    result = execute(changed, revised, Classified())
    assert next(d for d in result.conditions if d["condition_id"] == "payment_status")["value"] == "paid"
    assert finish(changed, revised, result).status == "policy_violation"


@pytest.mark.parametrize("change", ["version", "target", "condition", "rule_results", "request_id"])
def test_wrong_response_context_cannot_confirm_payment(policy, data, change):
    class Bad(Classified):
        def decide(self, request, **kwargs):
            response = super().decide(request, **kwargs)
            if request["condition_id"] == "payment_status":
                if change == "target": response["target"] = {**request["target"], "document_id":"OTHER"}
                elif change == "rule_results": response["rule_results"] = []
                else: response["policy_version" if change == "version" else "condition_id" if change == "condition" else change] = "OTHER"
            return response
    result = execute(policy, data, Bad())
    assert result.errors[0]["code"] == "DECISION_RESPONSE_MISMATCH"
    assert finish(policy, data, result).amount is None


def test_initial_fail_does_not_call_models(policy, data):
    from app.rule_engine import check
    initial = data[2].model_copy(deep=True)
    initial.facts["history.couple_duplicate"].value = True
    checked = check(initial, resolver=PolicyResolver([policy]))
    changed = (data[0], data[1], initial, checked, data[4])
    client = Classified()
    result = execute(policy, changed, client)
    assert client.calls == []
    assert finish(policy, changed, result).status == "policy_violation"


def test_validated_transient_failure_requests_retry(policy, data):
    class Timeout(Classified):
        def decide(self, request, **kwargs):
            response = super().decide(request, **kwargs)
            if request["condition_id"] == "payment_status":
                response.update(execution_status="failed", condition_status="error", judgment={"value":None},
                                error={"code":"timeout","retryable":True})
            return response
    with pytest.raises(DecisionRetry): execute(policy, data, Timeout())


def test_context_is_bound_to_policy_bundle_and_target(policy, data, tmp_path):
    bundle, inputs, *_ = data
    target = {"kind":"document", **inputs.document.model_dump()}
    row = {"condition_id":"payment_status", "target":target, "policy":policy.ref.model_dump(), "submission_id":"submission-test",
           "bundle_sha256":bundle_sha256(bundle["extraction"],bundle["review"]),
           "context":{"external_text_reviewed":True}}
    path = tmp_path / "contexts.json"
    path.write_text(json.dumps({"schema_version":"be-decision-context-v1","records":[row]}))
    contexts = DecisionContexts(path)
    assert contexts.resolve("payment_status", target, policy.ref, bundle, "submission-test")["external_text_reviewed"] is True
    assert contexts.resolve("payment_status", target, policy.ref, bundle, "other-submission") == {}
    assert contexts.resolve("term_regular", target, policy.ref, bundle, "submission-test") == {}
    changed = copy.deepcopy(bundle); changed["review"]["fields"]["semester"]["normalized_value"] = 1
    assert contexts.resolve("payment_status", target, policy.ref, changed, "submission-test") == {}
    other = policy.ref.model_copy(update={"policy_sha256":"0"*64})
    assert contexts.resolve("payment_status",target,other,bundle, "submission-test") == {}
    path.write_text(json.dumps({"schema_version":"be-decision-context-v1","records":[row,row]}))
    with pytest.raises(DecisionContextError): DecisionContexts(path)


@pytest.mark.parametrize("change", ["empty", "missing", "other_document", "other_run", "foreign_evidence"])
def test_unbound_classified_evidence_cannot_produce_amount(policy, data, change):
    class BadEvidence(Classified):
        def decide(self, request, **kwargs):
            response = super().decide(request, **kwargs)
            if request["condition_id"] == "payment_status":
                if change == "empty":
                    response["document_evidence_refs"] = []
                elif change == "missing":
                    response.pop("document_evidence_refs")
                else:
                    field = {"other_document":"document_id", "other_run":"extraction_run_id",
                             "foreign_evidence":"evidence_id"}[change]
                    response["document_evidence_refs"][0][field] = "OTHER"
            return response
    result = execute(policy, data, BadEvidence())
    payment = next(d for d in result.conditions if d["condition_id"] == "payment_status")
    assert payment["execution_status"] == "failed" and payment["condition_status"] == "error"
    assert result.errors[0]["code"] == "DECISION_RESPONSE_MISMATCH"
    assert finish(policy, data, result).amount is None


def test_structured_scholarship_requires_existing_source_evidence(policy, data):
    class Structured(Classified):
        def decide(self, request, **kwargs):
            response = super().decide(request, **kwargs)
            if request["condition_id"] == "scholarship_class":
                response.update(schema_version="decision-common-result-v2-draft",
                                decision_method="structured_fields", model_result=None)
            return response
    valid = execute(policy, data, Structured())
    assert finish(policy, data, valid).amount == 3_000_000
    changed = copy.deepcopy(data)
    changed[0]["extraction"]["evidence"] = [e for e in changed[0]["extraction"]["evidence"]
                                            if e["id"] != "scholarship_reduction"]
    invalid = execute(policy, changed, Structured())
    assert finish(policy, changed, invalid).amount is None
    assert invalid.errors[0]["code"] == "DECISION_RESPONSE_MISMATCH"


@pytest.mark.parametrize("candidate_layer", [None, "extraction", "review"])
def test_missing_scholarship_response_requires_a_field_without_candidates(policy, data, candidate_layer):
    class MissingScholarship(Classified):
        def decide(self, request, **kwargs):
            response = super().decide(request, **kwargs)
            if request["condition_id"] == "scholarship_class":
                response.update(schema_version="decision-common-result-v2-draft",
                                decision_method="structured_fields", model_result=None,
                                judgment={"value": "scholarship_field_missing", "treatment": None},
                                document_evidence_refs=[])
            return response

    for layer in ("extraction", "review"):
        fields = data[0][layer]["fields"]
        for name in ("scholarship_amount", "scholarship_reduction", "scholarship_direct"):
            fields.pop(name, None)
        if candidate_layer is not None:
            fields["scholarship_amount"] = {
                "status": "not_found", "normalized_value": None, "evidence_refs": [],
                "candidates": [{"normalized_value": 1_000_000, "status": "needs_review"}]
                if layer == candidate_layer else [],
            }
    result = execute(policy, data, MissingScholarship())
    assert any(error["condition_id"] == "scholarship_class" and error["code"] == "DECISION_RESPONSE_MISMATCH"
               for error in result.errors)
    assert finish(policy, data, result).amount is None


@pytest.mark.parametrize("policy", ["amount_only"], indirect=True)
@pytest.mark.parametrize("observed_paid", [3_000_000, 3_000_001])
def test_reconciled_scholarship_response_requires_matching_paid_amount(policy, data, observed_paid):
    class ReconciledScholarship(Classified):
        def decide(self, request, **kwargs):
            response = super().decide(request, **kwargs)
            if request["condition_id"] == "scholarship_class":
                response.update(
                    schema_version="decision-common-result-v2-draft",
                    decision_method="structured_fields", model_result=None,
                    judgment={"value": "scholarship_amount_reconciled", "treatment": None},
                )
            return response

    bundle = data[0]
    for layer in ("extraction", "review"):
        fields = bundle[layer]["fields"]
        fields["scholarship_payment_balance"] = {
            "status": "extracted", "normalized_value": "scholarship_amount_reconciled",
            "method": "printed_scholarship_payment_balance",
            "evidence_refs": ["scholarship_reduction"],
            "observed_amounts": {"gross": observed_paid + 500_000, "scholarship": 500_000, "paid": observed_paid},
        }
    result = execute(policy, data, ReconciledScholarship())
    if observed_paid == 3_000_000:
        assert result.errors == []
        assert finish(policy, data, result).amount == 3_000_000
    else:
        assert any(error["condition_id"] == "scholarship_class" and error["code"] == "DECISION_RESPONSE_MISMATCH"
                   for error in result.errors)
        assert finish(policy, data, result).amount is None
