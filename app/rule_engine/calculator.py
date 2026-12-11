"""선택 정책·검사·항목별 판단을 결합하는 순수 계산. 신청 승인과 I/O는 수행하지 않는다."""

from pydantic import ValidationError

from .checks import collect_evidence, evaluate_block, referenced_fields
from .engine import check
from .errors import PolicyNotExecutableError, PolicyValidationError, RuleEngineError
from .execution_schemas import CalculationRequestV2
from .decision_outcome import Outcome, applicability, decision_status
from .runtime import select_plan
from .schemas import CalculationResult, ClauseRef, RuleResult, Value


class CalculationInputError(RuleEngineError, ValueError):
    """계산 계약 위반이며 규정 위반·신청 반려와 구분한다."""


def _status(statuses):
    return (
        "fail" if "fail" in statuses else "review" if "review" in statuses else "pass"
    )


def _classified(item, plan):
    classification = item.classification
    labels = (
        plan.support_labels
        if classification.treatment == "support"
        else plan.exclude_labels
    )
    return (
        classification.execution_status == "completed"
        and classification.condition_status == "classified"
        and classification.label in labels
    )


def _money(request, plan, *, verified_scholarship_basis=False):
    """계산 전제와 금액을 반환한다. 불확실한 값을 0으로 보정하지 않는다.

    차감액(장학금등, 사규 제13조)은 문서에서 읽은 값이다(app/worker/review_inputs.py). already_reflected
    계획은 그 장학금이 실납입액에 이미 빠져 있다고 보고 다시 빼지 않는다. 반영 여부는 J6
    (scholarship_class) 통과값이 판단한다: 감면 방식(tuition_discount)·원문 검산 일치
    (scholarship_amount_reconciled)·항목 부재만 통과하고 직접지급 등은 확인 필요로 남는다.
    additional 계획은 이 값을 지원 항목 합계에서 뺀다."""
    if request.requested_amount.state != "available":
        return "review", None, None, "신청 금액을 확정할 수 없습니다."
    if plan.kind == "fixed":
        eligible = plan.fixed_amount_krw
    else:
        if not request.items:
            return "review", None, None, "항목 행이 없어 금액을 확정할 수 없습니다."
        if request.items_complete != "complete":
            return "review", None, None, "항목 목록의 완전성이 확인되지 않았습니다."
        if any(not _classified(i, plan) for i in request.items):
            return "review", None, None, "항목 분류가 완료되지 않았습니다."
        if any(
            i.amount.state != "available" or i.amount_basis != "paid_amount"
            for i in request.items
        ):
            return "review", None, None, "항목별 실납입 금액을 확정할 수 없습니다."
        if (
            request.paid_amount.state != "available"
            or (request.deductible_amount.state != "available" and not verified_scholarship_basis)
        ):
            return "review", None, None, "실납입액 또는 차감액을 확정할 수 없습니다."
        if sum(i.amount.value for i in request.items) != request.paid_amount.value:
            return (
                "review",
                None,
                None,
                "전체 항목 합계와 실납입액의 범위가 일치하지 않습니다.",
            )
        eligible = sum(
            i.amount.value
            for i in request.items
            if i.classification.treatment == "support"
        )
        if plan.deduction_mode == "additional":
            if request.deductible_amount.value > eligible:
                return (
                    "review",
                    None,
                    None,
                    "추가 차감액이 지원 항목 합계를 넘어 입력 의미 확인이 필요합니다.",
                )
            eligible -= request.deductible_amount.value
    entitlement = eligible
    if plan.limit_kind == "fixed" and entitlement > plan.maximum_krw:
        if plan.exceed == "violate":
            return "fail", eligible, None, "명시된 계산 한도를 초과했습니다."
        entitlement = plan.maximum_krw
    if plan.requested_mode == "exact" and request.requested_amount.value != entitlement:
        return (
            "fail",
            eligible,
            None,
            "신청 금액과 규정상 산정 금액이 일치하지 않습니다.",
        )
    if plan.requested_mode == "within_eligible" and request.requested_amount.value > entitlement:
        # 사규 제14조 ②: 신청 금액은 지원 가능 금액을 넘을 수 없고, 넘으면 금액 정정 보완을 요청한다.
        # 산정 금액으로 깎아 확정하지 않고(cap_to_eligible와 다름) 위반으로 닫지도 않는다(exact와 다름).
        return (
            "review",
            eligible,
            None,
            "신청 금액이 지원 가능 금액보다 커서 금액 정정 보완이 필요합니다.",
        )
    # 신청 금액이 지원 가능 금액 이하이면 신청 금액을 지원한다(사규 제14조 ③).
    candidate = min(request.requested_amount.value, entitlement)
    return (
        "pass",
        eligible,
        candidate,
        "명시된 지급·차감·한도 기준으로 지급 후보를 계산했습니다.",
    )


def calculate(request: CalculationRequestV2, *, resolver) -> CalculationResult:
    """최초 검사 재현 → 판단 범위 확인 → stage 2 검사 → 금액/필수 조건 결합."""
    if not isinstance(request, CalculationRequestV2):
        raise CalculationInputError(
            "최초 검사 요청을 포함한 CalculationRequestV2가 필요합니다."
        )
    try:
        request = CalculationRequestV2.model_validate(
            request.model_dump(warnings=False)
        )
    except ValidationError:
        raise CalculationInputError(
            "계산 입력의 구조·상태·대상 참조가 올바르지 않습니다."
        ) from None
    loaded = resolver.resolve(
        request.policy.program_code, request.policy.policy_version, for_execution=True
    )
    if loaded.ref != request.policy:
        raise PolicyValidationError("계산 요청과 선택 정책의 원본 참조가 다릅니다.")
    policy = loaded.definition
    plan, conditions = select_plan(policy, request.initial_check.facts)
    if plan is None and not policy.calculation_cases:
        raise PolicyNotExecutableError("명시적인 계산 계획이 필요합니다.")
    actual_check = check(request.initial_check, resolver=resolver)
    if actual_check != request.checks:
        raise CalculationInputError(
            "전달된 검사 결과가 최초 검사 입력·선택 정책의 실행 결과와 다릅니다."
        )
    if plan is None:
        return CalculationResult(
            request_id=request.request_id,
            submission_id=request.submission_id,
            policy=request.policy,
            status="undetermined",
            result_code="REVIEW_REQUIRED",
            amount=None,
            eligible_amount=None,
            reasons=["지급 대상 구분이 미확정이거나 미지원 값입니다."],
            condition_results=[],
            required_condition_ids=[c.id for c in conditions],
            pending_condition_ids=[c.id for c in conditions],
        )
    known = {condition.id: condition for condition in conditions}
    if any(
        d.condition_id not in known or known[d.condition_id].method == "code"
        for d in request.decisions
    ):
        raise CalculationInputError(
            "정책에 없거나 코드 전용인 조건의 AI 판단이 전달되었습니다."
        )
    if any(
        d.condition_id == plan.classification_condition_id for d in request.decisions
    ):
        raise CalculationInputError(
            "항목 분류 결과는 항목별 classification으로만 전달하세요."
        )
    facts = dict(request.initial_check.facts)
    for key, value in request.facts.items():
        if key in facts and facts[key] != value:
            raise CalculationInputError(
                "최초 검사와 계산의 동일 입력 키 값이 다릅니다."
            )
        facts[key] = value
    if any(key in facts for key in plan.produced_facts):
        raise CalculationInputError("엔진 산출 입력 키를 호출자가 덮어쓸 수 없습니다.")
    scholarship = known.get("scholarship_class")
    scholarship_decisions = [d for d in request.decisions if d.condition_id == "scholarship_class"]
    reconciled_values = {"scholarship_row_absent", "scholarship_amount_reconciled", "scholarship_field_missing"}
    verified_scholarship_basis = (
        plan.deduction_mode == "already_reflected"
        and request.deductible_amount.state in {"unavailable", "not_present", "not_in_template"}
        and scholarship is not None and scholarship.decision is not None
        and scholarship.decision.scope == "all_documents"
        and bool(scholarship_decisions)
        and len(scholarship_decisions) == len(request.initial_check.documents)
        and {(d.document_id, d.extraction_run_id) for d in scholarship_decisions}
        == {(d.document_id, d.extraction_run_id) for d in request.initial_check.documents}
        and all(d.target_kind == "document" and d.execution_status == "completed"
                and d.condition_status == "classified" and d.value in reconciled_values
                and d.value in scholarship.decision.pass_values
                and (d.evidence_refs or d.value == "scholarship_field_missing") for d in scholarship_decisions)
    )
    if plan.kind == "confirmation":
        # 인정형(#127)은 지급액이 없다. 금액 전제를 검사하지 않고 조건 결과만 결합한다.
        money_status, eligible, candidate, money_reason = (
            "pass", None, None, "지급액이 없는 인정형 정책입니다. 금액을 계산하지 않습니다.")
    else:
        money_status, eligible, candidate, money_reason = _money(
            request, plan, verified_scholarship_basis=verified_scholarship_basis)
    money_evidence = list(
        collect_evidence(
            tuple(
                [
                    request.requested_amount,
                    request.paid_amount,
                    request.deductible_amount,
                ]
                + [item.amount for item in request.items]
            )
        )
    )
    money_evidence += [
        ref for item in request.items for ref in item.classification.evidence_refs
    ]
    if verified_scholarship_basis:
        money_evidence += [ref for decision in scholarship_decisions for ref in decision.evidence_refs]
    money_evidence = list(
        {
            (ref.document_id, ref.extraction_run_id, ref.evidence_id): ref
            for ref in money_evidence
        }.values()
    )
    for key, amount in (
        (plan.eligible_fact, eligible),
        (plan.candidate_fact, candidate),
    ):
        if key is None:  # 인정형에는 산출 입력이 없다.
            continue
        facts[key] = Value(
            state="available" if amount is not None else "unavailable",
            value=amount,
            reason="엔진의 명시적 계산 산출값",
            method="rule_engine",
            evidence_refs=money_evidence,
        )
    clause_map = {c.chunk_id: c for c in policy.clauses}
    results = {row.condition_id: row for row in actual_check.results}
    pending = set(actual_check.pending_condition_ids)

    def result_for(condition, statuses, reasons, evidence=(), resubmit=False):
        status = _status(statuses)
        return RuleResult(
            condition_id=condition.id,
            status=status,
            reason=" ".join(dict.fromkeys(reasons)),
            clauses=[
                ClauseRef(**clause_map[key].model_dump(mode="json"))
                for key in condition.clauses
            ],
            evidence_refs=list(evidence),
            action="resubmit" if status == "fail" and (resubmit or condition.fail_action == "resubmit") else None,
        )

    def ai_outcome(condition):
        """(상태, 사유, 근거, 재제출 여부, 확정값). 상태 None은 대상 전체의 완료 판단이 없음."""
        rule = condition.decision
        if rule is None:
            return None, [], [], False, ()
        expected = (
            {
                (d.document_id, d.extraction_run_id, None)
                for d in request.initial_check.documents
            }
            if rule.scope == "all_documents"
            else {
                (i.document_id, i.extraction_run_id, i.item_id) for i in request.items
            }
        )
        decisions = [d for d in request.decisions if d.condition_id == condition.id]
        expected_kind = "document" if rule.scope == "all_documents" else "row"
        if any(d.target_kind != expected_kind for d in decisions):
            raise CalculationInputError("정책과 AI 판단의 대상 범위가 다릅니다.")
        completed = [d for d in decisions if d.execution_status == "completed"]
        interpreted = [decision_status(rule, decision) for decision in completed]
        statuses = [status for status, _ in interpreted]
        resubmit = any(action == "resubmit" for _, action in interpreted)
        values = tuple(d.value for d in completed if d.condition_status == "classified" and d.value is not None)
        complete_targets = {
            (d.document_id, d.extraction_run_id, d.item_id) for d in completed
        }
        refs = [ref for d in decisions for ref in d.evidence_refs]
        if "fail" in statuses:
            reason = ("AI 판단 결과 새 문서 제출이 필요합니다." if resubmit
                      else "필수 AI 판단에서 위반이 확인되었습니다.")
            return "fail", [reason], refs, resubmit, values
        if not expected or complete_targets != expected:
            return None, [], refs, False, values
        if condition.id == "scholarship_class":
            values = {d.value for d in completed}
            reasons = [
                reason for value, reason in (
                    ("scholarship_amount_reconciled", "원문 등록금 합계에서 장학금을 뺀 금액과 실납입액이 일치하는 문서가 있습니다."),
                    ("scholarship_row_absent", "확인된 납부내역에 장학금 항목이 없는 문서가 있습니다."),
                    ("scholarship_field_missing", "장학금 금액 필드가 미확보된 문서의 검산을 생략했습니다."),
                ) if value in values
            ]
            if reasons:
                return _status(statuses), reasons, refs, False, values
        return _status(statuses), ["정책이 지정한 전체 대상의 AI 판단을 결합했습니다."], refs, False, values

    outcomes: dict[str, Outcome] = {}
    not_applicable: list[str] = []

    def remember(condition, values=()):
        result = results.get(condition.id)
        outcomes[condition.id] = Outcome(
            status=result.status if result is not None else None, values=tuple(values),
            pass_values=condition.decision.pass_values if condition.decision else ())

    for condition in conditions:
        if condition.id in results:
            remember(condition)
            continue
        state = applicability(condition.decision, outcomes)
        if state == "not_applicable":
            # 앞선 조건 결과로 적용 대상이 아니다(예: 공동명의가 아니면 배우자 조건 없음).
            if any(d.condition_id == condition.id for d in request.decisions if d.execution_status == "completed"):
                raise CalculationInputError("적용 대상이 아닌 조건의 판단이 전달되었습니다.")
            not_applicable.append(condition.id)
            pending.discard(condition.id)
            outcomes[condition.id] = Outcome(None, not_applicable=True)
            continue
        if state == "unresolved":
            remember(condition)
            continue
        if condition.id == plan.classification_condition_id:
            if not request.items:
                # all([])로 "전체 분류 완료"가 되지 않게, 완전성 신호와 무관하게 보류한다.
                results[condition.id] = result_for(
                    condition, ["review"], ["분류할 항목이 없습니다."], money_evidence
                )
                pending.discard(condition.id)
                continue
            complete = request.items_complete == "complete" and all(
                _classified(i, plan) for i in request.items
            )
            if complete:
                results[condition.id] = result_for(
                    condition,
                    ["pass"],
                    ["전체 항목의 인정·제외 분류가 완료되었습니다."],
                    money_evidence,
                )
                pending.discard(condition.id)
            continue
        statuses, reasons = [], []
        keys = tuple(
            dict.fromkeys(
                key for block in condition.checks for key in referenced_fields(block)
            )
        )
        refs = list(collect_evidence(tuple(facts.get(key) for key in keys)))
        if condition.method != "jev":
            blocks = [evaluate_block(block, facts) for block in condition.checks]
            statuses.extend(row.status for row in blocks)
            reasons.extend(row.reason for row in blocks)
        ai_missing = False
        resubmit = False
        values = ()
        fallback = condition.decision is not None and condition.decision.ai_fallback_only
        if fallback and statuses and all(status == "pass" for status in statuses):
            # 규칙 우선(#127): 코드 검사가 모두 통과하면 AI 판단 없이 통과한다.
            if any(d.condition_id == condition.id and d.execution_status == "completed" for d in request.decisions):
                raise CalculationInputError("규칙으로 확정된 조건의 AI 판단이 전달되었습니다.")
        elif condition.method != "code":
            ai_status, ai_reasons, ai_refs, resubmit, values = ai_outcome(condition)
            ai_missing = ai_status is None
            if fallback and ai_status is not None:
                # 코드가 확정하지 못한 부분(확인 필요)을 AI 판단이 대신한다. 코드 위반은 유지한다.
                statuses = [status for status in statuses if status == "fail"]
                reasons = [r for r, b in zip(reasons, blocks) if b.status == "fail"]
            if ai_status is not None:
                statuses.append(ai_status)
            reasons.extend(ai_reasons)
            refs.extend(ai_refs)
            if fallback and ai_missing:
                # AI가 실행되지 않았으면 코드 결과(확인 필요)로 남긴다. 미실행으로 비워 두지 않는다.
                ai_missing = False
                reasons.append("규칙으로 확정하지 못했고 AI 판단도 실행되지 않았습니다.")
        if condition.id == plan.amount_condition_id:
            statuses.append(money_status)
            reasons.append(money_reason)
        if ai_missing and "fail" not in statuses:
            remember(condition, values)
            continue
        if statuses:
            unique_refs = {
                (r.document_id, r.extraction_run_id, r.evidence_id): r for r in refs
            }
            results[condition.id] = result_for(
                condition, statuses, reasons, unique_refs.values(), resubmit
            )
            pending.discard(condition.id)
        remember(condition, values)
    ordered_results = [results[c.id] for c in conditions if c.id in results]
    pending = [c.id for c in conditions if c.id not in results and c.id not in not_applicable]
    statuses = {row.status for row in ordered_results}
    outcome = None
    holds = {c.id for c in conditions if c.hold_outcome_on_review}
    held = any(row.status == "review" and row.condition_id in holds for row in ordered_results)
    if held:
        # 이 조건의 확인이 먼저다: 다른 조건의 위반도 확정하지 않는다(#135).
        status, code = "undetermined", "REVIEW_REQUIRED"
    elif "fail" in statuses or money_status == "fail":
        status, code = "policy_violation", "POLICY_VIOLATION"
    elif pending or "review" in statuses or money_status != "pass":
        status, code = "undetermined", "REVIEW_REQUIRED"
    else:
        status, code = ("confirmed" if plan.kind == "confirmation" else "calculated"), "NORMAL"
    if plan.kind == "confirmation":
        # 재제출 요청 위반이 하나라도 있으면 재제출이 먼저다: 문서를 믿을 수 없으면 다른 판단도 다시 본다.
        outcome = {"policy_violation": "resubmit" if any(r.action == "resubmit" for r in ordered_results)
                   else "not_recognized", "undetermined": "hr_review", "confirmed": "recognized"}[status]
    reasons = [money_reason]
    if held:
        reasons.append("먼저 확인이 필요한 조건이 있어 위반 판정을 확정하지 않았습니다.")
    if pending:
        reasons.append("필수 미실행 조건이 남아 있습니다.")
    if "review" in statuses:
        reasons.append("필수 조건에 확인 필요 결과가 있습니다.")
    if "fail" in statuses:
        reasons.append("필수 조건의 규정 위반이 확인되었습니다.")
    return CalculationResult(
        request_id=request.request_id,
        submission_id=request.submission_id,
        policy=request.policy,
        status=status,
        result_code=code,
        amount=candidate if status == "calculated" else None,
        # 금액 전제는 통과했고 위반이 없는데 다른 조건이 확인 필요·미실행이면 후보를 참고로 남긴다(#202).
        candidate_amount=(candidate if status in ("calculated", "undetermined") and money_status == "pass"
                          and "fail" not in statuses else None),
        # 인정형(confirmation, 자동차등록증)은 금액 개념이 없다. 화면이 금액 누락과 구분하도록 남긴다(#128).
        payout="none" if plan.kind == "confirmation" else "amount",
        eligible_amount=eligible,
        reasons=reasons,
        condition_results=ordered_results,
        required_condition_ids=[c.id for c in conditions],
        pending_condition_ids=pending,
        outcome=outcome,
        not_applicable_condition_ids=not_applicable,
    )
