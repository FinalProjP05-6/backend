"""명시적으로 선택한 정책에 따라 계산 전 코드 조건만 실행하는 순수 진입점."""

from pydantic import ValidationError

from .checks import collect_evidence, evaluate_block, referenced_fields
from .errors import PolicyValidationError, RuleEngineError
from .policy_loader import PolicyResolver
from .policy_schemas import PolicyDefinition
from .runtime import select_plan
from .schemas import CheckRequest, CheckResult, ClauseRef, RuleResult


class CheckInputError(RuleEngineError, ValueError):
    """입력 계약 위반은 신청자의 규정 위반과 구분하고 기존 내부 오류 코드로 전달한다."""


def referenced_fact_keys(policy: PolicyDefinition) -> tuple[str, ...]:
    """작성자·BE가 확인할 전체 코드 검사 입력 키. 필수 여부나 DB 매핑을 추측하지 않는다."""
    return tuple(dict.fromkeys(
        key for condition in policy.conditions for block in condition.checks
        for key in referenced_fields(block)
    ))


def external_fact_keys(policy: PolicyDefinition) -> tuple[str, ...]:
    """검증된 정책의 검사·지급 선택·승인 한도 선택에 쓰는 외부 fact 키를 조회한다.

    모든 대상·단계의 합집합이며 반환 순서는 최초 참조 순서다. 가드 키도
    포함하고 모든 계산 계획의 eligible_fact/candidate_fact는 제외한다.
    키가 있다고 현재 단계에서 모두 필수인 것은 아니다. DB/문서 매핑이나
    값·상태의 기본값을 만들지 않으며 계산 요청의 별도 금액 필드도 반환하지 않는다.
    """
    cases = policy.calculation_cases
    plans = [case.plan for case in cases]
    if policy.calculation is not None:
        plans.append(policy.calculation)
    produced = {key for plan in plans for key in plan.produced_facts}
    keys = [*referenced_fact_keys(policy), *(case.selector_field for case in cases)]
    keys.extend(limit.selector_field for case in cases for limit in case.approval_limit_cases)
    return tuple(key for key in dict.fromkeys(keys) if key not in produced)


def check(request: CheckRequest, *, resolver: PolicyResolver) -> CheckResult:
    """stage 0·1의 code 조건을 실행한다. AI·혼합·stage 2 조건은 미실행으로 보존한다.

    혼합 조건은 코드 부분만으로 전체 pass를 만들 수 없어 이번 단계에서 실행하지 않는다.
    입력 모델은 가변이므로 호출 경계에서 중첩 값까지 재검증하고 복사한다.
    """
    if not isinstance(request, CheckRequest):
        raise CheckInputError("검증 가능한 CheckRequest가 필요합니다.")
    try:
        request = CheckRequest.model_validate(request.model_dump(warnings=False))
    except ValidationError:
        # Pydantic 원문에는 입력값이 포함되므로 표시되는 예외 체인에서도 제외한다.
        raise CheckInputError("검사 입력의 구조 또는 값 상태가 올바르지 않습니다.") from None
    loaded = resolver.resolve(
        request.policy.program_code, request.policy.policy_version, for_execution=True,
    )
    if loaded.ref != request.policy:
        raise PolicyValidationError("요청과 선택 정책의 원본 참조가 일치하지 않습니다.")
    policy = loaded.definition
    plan, conditions = select_plan(policy, request.facts)
    if policy.calculation_cases and plan is None:
        return CheckResult(request_id=request.request_id, submission_id=request.submission_id,
                           policy=request.policy, results=[], pending_condition_ids=[c.id for c in policy.conditions])
    clauses = {clause.chunk_id: clause for clause in policy.clauses}
    results = []
    pending = []
    for condition in conditions:
        if condition.stage == 2 or condition.method != "code":
            pending.append(condition.id)
            continue
        blocks = [evaluate_block(block, request.facts) for block in condition.checks]
        statuses = {block.status for block in blocks}
        status = "fail" if "fail" in statuses else "review" if "review" in statuses else "pass"
        keys = dict.fromkeys(key for block in condition.checks for key in referenced_fields(block))
        results.append(RuleResult(
            condition_id=condition.id,
            status=status,
            # Only the checks that produced the status explain it: a passing check next to a review one
            # would read as a contradiction ("일치합니다. 일치하지 않아…"). Evidence keeps every check's input.
            reason=" ".join(dict.fromkeys(block.reason for block in blocks if block.status == status)),
            clauses=[ClauseRef(**clauses[key].model_dump(mode="json")) for key in condition.clauses],
            evidence_refs=list(collect_evidence(tuple(request.facts.get(key) for key in keys))),
            action=condition.fail_action if status == "fail" else None,
        ))
    return CheckResult(
        request_id=request.request_id, submission_id=request.submission_id,
        policy=request.policy, results=results, pending_condition_ids=pending,
    )
