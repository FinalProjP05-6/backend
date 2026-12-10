"""check()의 미실행 조건을 실행하고 원본을 대조해 calculate() 입력으로 옮긴다."""

from dataclasses import dataclass, field
import copy
import hashlib
import json
import time

from pydantic import ValidationError

from app.rule_engine.checks import evaluate_block
from app.rule_engine.decision_adapter import DecisionInputError, adapt_condition_decision, adapt_item_classification
from app.rule_engine.decision_outcome import Outcome, applicability, decision_status
from app.rule_engine.errors import PolicyValidationError
from app.rule_engine.execution_schemas import ConditionDecision
from app.rule_engine.runtime import select_plan
from app.worker.jev_confidence import confidence_record


class DecisionRetry(Exception):
    pass


@dataclass
class Decisions:
    items: list = field(default_factory=list)
    conditions: list = field(default_factory=list)
    requests: list = field(default_factory=list)
    responses: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    execution: list = field(default_factory=list)
    seconds: float = 0.0


# HR 기준 표현(직원·배우자 이름). Decision AI 요청에는 필요하지만 검수 기록에는 남기지 않는다(#135).
PERSONAL_CONTEXT_KEYS = ("applicant_reference", "spouse_reference")


def stored_request(request, result_id):
    """Persist references and material hashes, never image bytes or HR names (only whether one was given)."""
    context={k:v for k,v in request["context"].items() if k!="image_base64" and k not in PERSONAL_CONTEXT_KEYS}
    context |= {f"{k}_provided": True for k in PERSONAL_CONTEXT_KEYS if request["context"].get(k)}
    if "item_result" in context:
        from app.worker.bundle import canonical_sha256
        context = {k:v for k,v in context.items() if k != "item_result"} | {
            "item_projection_sha256": canonical_sha256(request["context"]["item_result"])}
    return {**request,"context":context,"documents":[{"extraction_result_id":result_id,
        "document_id":d["extraction"]["document_id"],"extraction_run_id":d["extraction"]["extraction_run_id"]}
        for d in request["documents"]]}


SCHOLARSHIP_AMOUNT_FIELDS = ("scholarship_amount", "scholarship_reduction", "scholarship_direct")


def _receipt_scholarship_open(layer) -> bool:
    """The receipt's scholarship_amount in this layer is not proven unread: missing, not in an unread
    status, or with a value or a candidate left to review. Same rule as decision-ai
    receipt_scholarship_absence (decision-ai #82): each layer must carry the field, unread, with none."""
    field = layer.get("fields", {}).get("scholarship_amount")
    return (not isinstance(field, dict)
            or field.get("status") not in {"not_found", "not_present", "not_in_template"}
            or field.get("normalized_value") is not None or field.get("candidates") not in (None, []))


def verify_condition_evidence(value, bundle):
    """Only source-bound classified decisions may enter calculation."""
    if value.execution_status != "completed" or value.condition_status != "classified":
        return
    extraction = bundle["extraction"]
    review = bundle["review"]
    identity = (extraction["document_id"], extraction["extraction_run_id"])
    if ((value.document_id, value.extraction_run_id) != identity
            or (review.get("document_id"), review.get("extraction_run_id")) != identity
            or review.get("source_sha256") != extraction.get("source_sha256")):
        raise DecisionInputError("확정 판단이 현재 원본 문서/추출 실행과 다릅니다.")
    if value.condition_id == "scholarship_class" and value.value == "scholarship_field_missing":
        # Each layer on its own: the original (extraction) and the reviewed result must both carry the
        # same scholarship fields, every one unread with no candidate. A field only in one layer (e.g.
        # extraction not_found, review without the key) is not proof that the review found nothing.
        layers = [{n: f for n in SCHOLARSHIP_AMOUNT_FIELDS if isinstance(f := layer.get("fields", {}).get(n), dict)}
                  for layer in (extraction, review)]
        if (value.evidence_refs or not layers[0] or layers[0].keys() != layers[1].keys()
                or extraction.get("document_type") not in {
                    "tuition_receipt", "tuition_payment_table", "education_tax_certificate"}
                or any(field.get("normalized_value") is not None
                       or field.get("status") not in {"not_found", "not_present", "not_in_template"}
                       or field.get("candidates") not in (None, [])
                       for layer in layers for field in layer.values())):
            raise DecisionInputError("장학금 금액 필드가 원본·검토 모두에서 미확보 상태인 경우만 검산을 생략합니다.")
        return
    evidence_ids = {e["id"] for e in extraction.get("evidence", [])
                    if e.get("document_id") == identity[0]}
    if not value.evidence_refs or any(
        (ref.document_id, ref.extraction_run_id) != identity
        or ref.evidence_id not in evidence_ids for ref in value.evidence_refs
    ):
        raise DecisionInputError("확정 판단에 현재 원본의 비어 있지 않은 근거가 필요합니다.")
    proofs = {
        "scholarship_row_absent": ("scholarship_row_absence", "closed_receipt_scholarship_rows"),
        "scholarship_amount_reconciled": ("scholarship_payment_balance", "printed_scholarship_payment_balance"),
    }
    if value.condition_id == "scholarship_class" and value.value in proofs:
        field_name, method = proofs[value.value]
        for layer in (extraction, review):
            presence = layer.get("fields", {}).get(field_name, {})
            if (presence.get("status") != "extracted" or presence.get("normalized_value") != value.value
                    or presence.get("method") != method
                    or set(presence.get("evidence_refs", [])) != {ref.evidence_id for ref in value.evidence_refs}):
                raise DecisionInputError("장학금 판단과 원본·검토 근거가 일치해야 합니다.")
        if value.value == "scholarship_row_absent" and any(_receipt_scholarship_open(l) for l in (extraction, review)):
            # No scholarship row is not proven while either layer still reads or offers an amount.
            raise DecisionInputError("장학금 금액 값이나 후보가 남아 있으면 장학금 행 부재로 확정하지 않습니다.")
        if value.value == "scholarship_amount_reconciled":
            observed = extraction["fields"][field_name].get("observed_amounts")
            if (not isinstance(observed, dict) or observed.keys() != {"gross", "scholarship", "paid"}
                    or any(type(n) is not int or n < 0 for n in observed.values())
                    or observed["gross"] <= 0 or observed["gross"] - observed["scholarship"] != observed["paid"]
                    or observed != review["fields"][field_name].get("observed_amounts")):
                raise DecisionInputError("장학금 검산 금액이 원본·검토에서 일치해야 합니다.")
            # The reviewed paid amount must be settled and equal: needs_review / conflict / missing hold.
            paid = review["fields"].get("paid_amount") or {}
            if paid.get("status") != "extracted" or paid.get("normalized_value") != observed["paid"]:
                raise DecisionInputError("장학금 검산의 실납입액은 확정된 검토 실납입액과 같아야 합니다.")


def execute_decisions(*, initial, checked, policy, inputs, bundle, client, run_id,
                      result_id, attempt_count, max_attempts, contexts=None, enrich=None, request_bundle=None):
    """정책 순서대로 미실행 AI 조건을 요청한다.

    #127: 선행 조건(decision.requires)이 미충족이면 요청하지 않고(적용 대상 아님), 확인 전이면 보류한다.
    규칙 우선 조건(ai_fallback_only)은 코드 검사가 모두 통과하면 요청하지 않는다. inputs_from은 같은
    문서의 앞선 조건 원본 결과를 문맥에 넣는다. enrich(condition_id, context, prior=...)는 워커가 준
    추가 문맥(예: HR 표현)이다. request_bundle은 Decision AI에 보낼 문서 묶음(대조 전용 값을 비운 것, #135)이고,
    근거 확인·문맥 준비는 원본 bundle로 한다."""
    sent_bundle = bundle if request_bundle is None else request_bundle
    if (initial.policy != policy.ref or checked.policy != initial.policy
            or checked.request_id != initial.request_id or checked.submission_id != initial.submission_id):
        raise PolicyValidationError("검사·정책·판단 인계의 문맥이 다릅니다.")
    documents = [(d.document_id, d.extraction_run_id) for d in initial.documents]
    rows = [(i["document_id"], i["extraction_run_id"], i["item_id"]) for i in inputs.items]
    if len(documents) != len(set(documents)) or len(rows) != len(set(rows)):
        raise PolicyValidationError("판단 대상 문서·행이 중복되었습니다.")
    if any(row[:2] not in documents for row in rows):
        raise PolicyValidationError("판단 행이 최초 검사 문서에 속하지 않습니다.")
    plan, conditions = select_plan(policy.definition, initial.facts)
    out = Decisions()
    rules = [r.to_decision_rule() for r in checked.results]
    pending = set(checked.pending_condition_ids)
    def identifier(condition_id, target):
        text = json.dumps([str(run_id), condition_id, target], sort_keys=True)
        return "decision-" + hashlib.sha256(text.encode()).hexdigest()
    def local_result(request, code, *, failed=False):
        return {"schema_version": "decision-common-result-v1-draft", "origin": "be_input_gate",
                "request_id": request["request_id"], "condition_id": request["condition_id"],
                "target": request["target"], "policy_version": initial.policy.policy_version,
                "rule_results": rules, "execution_status": "failed" if failed else "skipped",
                "condition_status": "error" if failed else "needs_review", "model_result": None,
                "judgment": {"value": None, "treatment": None},
                "error": {"code": code, "retryable": False} if failed else None, "reasons": [code]}
    def invoke(condition_id, target, context, *, classification=False):
        request = {"schema_version": "decision-common-request-v1-draft" if classification else "decision-common-request-v2-draft",
                   "request_id": identifier(condition_id, target),
                   "condition_id": condition_id, "target": target, "documents": [sent_bundle],
                   "policy_version": initial.policy.policy_version, "rule_results": rules, "context": context}
        before = time.perf_counter()
        if any(r.status == "fail" for r in checked.results):
            response = local_result(request, "INITIAL_CHECK_FAILED")
        elif bundle["review"].get("followup", {}).get("action") == "reject_and_request_reupload":
            response = local_result(request, "DOCUMENT_REUPLOAD_REQUIRED")
        else:
            try:
                response = client.decide(copy.deepcopy(request), policy=policy, plan=plan)
            except ValidationError:
                response = None
        out.seconds += time.perf_counter() - before
        out.requests.append(stored_request(request, result_id))
        out.responses.append(response)
        error_context = ({"item_id": target.get("item_id")} if classification
                         else {"condition_id": condition_id, "target": target})
        try:
            args = dict(request_id=request["request_id"], condition_id=condition_id,
                        policy=initial.policy, target=target, rule_results=rules)
            value = (adapt_item_classification(response, **args) if classification
                     else adapt_condition_decision(response, submission_id=initial.submission_id, **args))
            if not classification:
                verify_condition_evidence(value, bundle)
        except DecisionInputError:
            code = "DECISION_REQUEST_INVALID" if response is None else "DECISION_RESPONSE_MISMATCH"
            out.errors.append({**error_context, "code": code})
            fallback = local_result(request, code, failed=True)
            value = (adapt_item_classification(fallback, **args) if classification
                     else adapt_condition_decision(fallback, submission_id=initial.submission_id, **args))
        else:
            if response.get("execution_status") == "failed":
                if client.is_retryable(response) and attempt_count < max_attempts:
                    raise DecisionRetry()
                error = response.get("error") or {}
                out.errors.append({**error_context, "retryable": bool(error.get("retryable")),
                                   "code": error.get("code", "DECISION_FAILED")})
        # Jev 확신 값 · 기준선 (#195): 판정은 그대로, 화면 막대용 값만 덧붙인다
        out.execution.append({"condition_id": condition_id, "target": target,
                              "execution_status": value.execution_status,
                              **confidence_record(response, condition_id=condition_id,
                                                  policy_version=initial.policy.policy_version,
                                                  execution_status=value.execution_status)})
        return value

    for item in inputs.items:
        target = {"kind": "row", **inputs.document.model_dump(), "item_id": item["item_id"]}
        classification_id = plan.classification_condition_id if plan is not None else None
        if classification_id is not None and classification_id in pending:
            classification = invoke(classification_id, target, {}, classification=True).model_dump(mode="json")
        else:
            classification = {"request_id": identifier("not-requested", target),
                "policy_version": initial.policy.policy_version, "execution_status": "skipped",
                "condition_status": "needs_review", "treatment": None, "label": None, "evidence_refs": []}
        out.items.append({**item, "classification": classification})
    if plan is None:
        out.execution.append({"reason": "CALCULATION_PLAN_UNRESOLVED", "pending_condition_ids": list(checked.pending_condition_ids)})
        return out
    checked_status = {row.condition_id: row.status for row in checked.results}
    outcomes: dict[str, Outcome] = {}
    # (condition_id, target) -> 공급자 원본 응답. BE 미실행 기록(origin)은 선행 결과로 넘기지 않는다.
    provider_results: dict[tuple[str, str], dict] = {}
    for condition in conditions:
        rule = condition.decision
        pass_values = rule.pass_values if rule else ()
        if condition.id in checked_status:
            outcomes[condition.id] = Outcome(checked_status[condition.id], pass_values=pass_values)
        if condition.id not in pending or condition.id == plan.classification_condition_id:
            continue
        if condition.stage == 2 or condition.method == "code" or rule is None:
            out.execution.append({"condition_id": condition.id, "reason": "POST_CALCULATION_OR_NO_AI_PLAN"})
            continue
        state = applicability(rule, outcomes)
        if state != "applicable":
            out.execution.append({"condition_id": condition.id, "reason": "PREREQUISITE_NOT_MET"
                                  if state == "not_applicable" else "PREREQUISITE_UNRESOLVED"})
            outcomes[condition.id] = Outcome(None, pass_values=pass_values,
                                             not_applicable=state == "not_applicable")
            continue
        code = [evaluate_block(block, initial.facts).status for block in condition.checks]
        if rule.ai_fallback_only and code and all(status == "pass" for status in code):
            out.execution.append({"condition_id": condition.id, "reason": "RESOLVED_BY_RULE"})
            outcomes[condition.id] = Outcome("pass", pass_values=pass_values)
            continue
        targets = ([{"kind": "document", **d.model_dump()} for d in initial.documents]
                   if rule.scope == "all_documents" else
                   [{"kind": "row", "document_id": i["document_id"], "extraction_run_id": i["extraction_run_id"],
                     "item_id": i["item_id"]} for i in inputs.items])
        if not targets:
            out.execution.append({"condition_id": condition.id, "reason": "NO_TARGETS"})
        values = []
        for target in targets:
            context = (contexts.resolve(condition.id, target, initial.policy, bundle, initial.submission_id,
                                        method=condition.method) if contexts else {})
            if condition.id == "scholarship_class" and rule.scholarship_mode is not None:
                context = {**context, "use_structured_fields": True,
                           "amount_only": rule.scholarship_mode == "amount_only"}
            key = json.dumps(target, sort_keys=True)
            prior = {name: copy.deepcopy(provider_results[(source, key)])
                     for name, source in rule.inputs_from.items() if (source, key) in provider_results}
            if enrich is not None:
                context = enrich(condition.id, context, prior=prior)
            elif prior:
                context = {**context, **prior}
            before = len(out.responses)
            value = invoke(condition.id, target, context)
            response = out.responses[before] if len(out.responses) > before else None
            if isinstance(response, dict) and "origin" not in response and value.execution_status == "completed":
                provider_results[(condition.id, key)] = response
            out.conditions.append(value.model_dump(mode="json"))
            values.append(value)
        outcomes[condition.id] = _outcome(rule, values, code)
    return out


def _outcome(rule, values: list[ConditionDecision], code: list[str]) -> Outcome:
    """요청 직후의 조건 결과. 계산기(calculate)의 결합 규칙과 같은 순서로 판단한다."""
    interpreted = [decision_status(rule, value)[0] for value in values]
    if "fail" in code or "fail" in interpreted:
        status = "fail"
    elif not values or any(status is None for status in interpreted):
        status = None
    elif "review" in interpreted:
        status = "review"
    else:
        status = "pass"
    classified = tuple(v.value for v in values if v.condition_status == "classified" and v.value is not None)
    return Outcome(status, values=classified, pass_values=rule.pass_values)
