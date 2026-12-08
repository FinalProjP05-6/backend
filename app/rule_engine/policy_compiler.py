"""현업 기준과 검토된 개발자 입력 연결을 실행 정책으로 변환한다. I/O·추측·eval은 없다."""

from hashlib import sha256
import json
from typing import Annotated, Literal

from pydantic import Field, ValidationError, model_validator

from .errors import PolicyNotExecutableError, PolicyValidationError, PolicyParseError
from .execution_schemas import CalculationPlan, DecisionRule
from .policy_authoring import (
    AuthoringModel,
    InputSelector,
    LocalId,
    validate_authoring_policy,
)
from .policy_loader import LoadedPolicy, load_policy_bytes, parse_policy_yaml
from .policy_schemas import MissReason, PolicyClause
from .schemas import Identifier


class CheckBinding(AuthoringModel):
    kind: Literal[
        "required", "equals", "allowed_values", "limit", "no_duplicate", "compare"
    ]
    fields: list[LocalId] | None = None
    left: LocalId | None = None
    right: LocalId | None = None
    field: LocalId | None = None
    flag_field: LocalId | None = None
    values_ref: Identifier | None = None
    maximum_ref: Identifier | None = None
    threshold_ref: Identifier | None = None
    operator: Literal["lt", "lte", "gt", "gte"] | None = None
    # Result when an equals/allowed_values check is not met. Omitted: fail.
    on_miss: Literal["fail", "review"] | None = None
    # Mismatch wording for an equals/allowed_values check. Omitted: the engine's generic sentence.
    miss_reason: MissReason | None = None


class ConditionBinding(AuthoringModel):
    id: Identifier
    stage: Annotated[int, Field(ge=0, le=2)]
    method: Literal["code", "jev", "code+jev"]
    clauses: list[Identifier] = Field(min_length=1)
    # 빈 목록은 모든 지급 표에 적용하는 공통 조건이다.
    benefit_ids: list[LocalId]
    checks: list[CheckBinding] = Field(default_factory=list)
    decision: DecisionRule | None = None
    # 위반이면 불인정이 아니라 재제출 요청(#127).
    fail_action: Literal["resubmit"] | None = None
    # 확인 필요면 다른 위반이 있어도 전체 결과를 확인 필요로 둔다(#135).
    hold_outcome_on_review: bool = False


class ApprovalBinding(AuthoringModel):
    kind: Literal["none", "fixed"]
    maximum_ref: Identifier | None = None
    scope_ref: Identifier | None = None
    period_ref: Identifier | None = None
    exceed: Literal["reduce", "violate"] | None = None

    @model_validator(mode="after")
    def validate_kind(self):
        values = (self.maximum_ref, self.scope_ref, self.period_ref, self.exceed)
        if (self.kind == "none" and any(v is not None for v in values)) or (
            self.kind == "fixed" and any(v is None for v in values)
        ):
            raise ValueError("승인 한도 없음과 확정 한도의 필드를 구분해야 합니다.")
        return self


class ApprovalCaseBinding(AuthoringModel):
    id: LocalId
    selector: InputSelector
    plan: ApprovalBinding


class CalculationBinding(AuthoringModel):
    benefit_id: LocalId
    # confirmation(#127): 지급액 없는 인정형. 아래 금액 필드를 모두 생략한다.
    kind: Literal["reimbursement", "fixed", "confirmation"]
    amount_condition_id: Identifier | None = None
    classification_condition_id: Identifier | None = None
    fixed_amount_ref: Identifier | None = None
    support_ref: Identifier | None = None
    exclude_ref: Identifier | None = None
    deduction_mode: Literal["additional", "already_reflected"] | None = None
    requested_mode: Literal["exact", "cap_to_eligible", "within_eligible"] | None = None
    limit_kind: Literal["none", "fixed"] | None = None
    maximum_ref: Identifier | None = None
    exceed: Literal["reduce", "violate"] | None = None
    eligible_fact: Identifier | None = None
    candidate_fact: Identifier | None = None
    approval_limit: ApprovalBinding | None = None
    approval_limit_cases: list[ApprovalCaseBinding] = Field(default_factory=list)


class ExecutionBindings(AuthoringModel):
    schema_version: Literal["rule-execution-bindings-v3-draft"]
    program_code: Identifier
    policy_version: Identifier
    authoring_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    reviewed: bool
    clauses: list[PolicyClause] = Field(min_length=1)
    conditions: list[ConditionBinding] = Field(min_length=1)
    # 설명형 부칙도 실행 조건에 연결하여 조용히 생략하지 않는다.
    provision_bindings: dict[str, list[Identifier]] = Field(default_factory=dict)
    calculations: list[CalculationBinding] = Field(min_length=1)
    approval_limit: ApprovalBinding | None = None
    # 규정 버전명이 바깥 기준(예: decision-ai 차량 프로필명)과 묶여 서비스에서 새 버전으로 게시할 수 없다(#135).
    # 실행 정책에는 넣지 않는 편집 설정이다.
    version_pinned: bool = False


def _reference(data, path):
    """정책 데이터의 고정 ID 경로만 읽는다. Python 속성·표현식은 해석하지 않는다."""
    parts = path.split(".")
    if (
        parts[0] not in {"benefits", "conditions", "provisions"}
        or "notes" in parts
        or "criteria" in parts
    ):
        raise PolicyValidationError("실행 기준 참조는 구조화한 정책 값이어야 합니다.")
    current = data
    for part in parts:
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list):
            matches = [
                row
                for row in current
                if isinstance(row, dict) and row.get("id") == part
            ]
            if len(matches) != 1:
                raise PolicyValidationError("정책 기준의 고정 ID 참조를 확인하세요.")
            current = matches[0]
        else:
            raise PolicyValidationError("정책 기준 경로가 존재하지 않습니다.")
    if current is None:
        raise PolicyNotExecutableError(
            "미확정 기준은 실행 정책으로 변환할 수 없습니다."
        )
    return current


def compile_authoring_bytes(content: bytes, bindings_data) -> LoadedPolicy:
    """원본 해시가 맞는 검토 완료 자료만 컴파일하며, 결과 원본의 해시를 별도로 고정한다."""
    try:
        data = parse_policy_yaml(content)
    except PolicyParseError:
        raise PolicyParseError("실행 변환할 작성용 YAML 형식을 확인하세요.") from None
    author = validate_authoring_policy(data)
    if author.schema_version != "rule-policy-authoring-v6-draft":
        raise PolicyNotExecutableError("입력 단위를 선언한 작성용 v6가 필요합니다.")
    try:
        if isinstance(bindings_data, ExecutionBindings):
            bindings_data = bindings_data.model_dump(warnings=False)
        bindings = ExecutionBindings.model_validate(bindings_data)
    except ValidationError:
        raise PolicyValidationError(
            "실행 연결의 필드·타입·참조를 확인하세요."
        ) from None
    if bindings.authoring_sha256 != sha256(content).hexdigest():
        raise PolicyValidationError(
            "검토한 현업 정책 원본과 실행 연결의 해시가 다릅니다."
        )
    if (
        author.program_code != bindings.program_code
        or author.policy_version != bindings.policy_version
    ):
        raise PolicyValidationError(
            "현업 정책과 실행 연결의 지원 종류·규정 버전이 다릅니다."
        )
    if (
        not bindings.reviewed
        or author.review_status != "검토완료"
        or author.open_questions
        or author.pending_conditions
    ):
        raise PolicyNotExecutableError(
            "현업·입력 연결 검토와 보류 조건 확인이 완료되지 않았습니다."
        )
    if any(row.status != "원문확인" for row in author.conditions):
        raise PolicyNotExecutableError(
            "부분 확인 조건을 실행 가능한 조건으로 처리할 수 없습니다."
        )
    source_ids = {row.id for row in author.conditions}
    ids = [row.id for row in bindings.conditions]
    if len(ids) != len(set(ids)) or set(ids) != source_ids:
        raise PolicyValidationError(
            "실행 조건은 현업 정책 조건 전체와 정확히 일치해야 합니다."
        )
    if set(bindings.provision_bindings) != {row.id for row in author.provisions}:
        raise PolicyNotExecutableError(
            "모든 추가 기준을 명시적 실행 조건에 연결해야 합니다."
        )
    if any(
        not values or not set(values) <= source_ids
        for values in bindings.provision_bindings.values()
    ):
        raise PolicyValidationError("추가 기준이 존재하는 실행 조건을 참조해야 합니다.")
    inputs = {row.id: row for row in author.inputs}
    if any(row.fact_key is None for row in author.inputs):
        raise PolicyNotExecutableError("BE 입력 키 연결이 미확정입니다.")
    # 지급 표가 인정형 하나뿐이면 고를 대상이 없어 선택 기준 없이 단일 계획으로 실행한다(#127).
    single_confirmation = (
        len(author.benefits) == 1 and author.benefits[0].kind == "confirmation"
        and author.benefits[0].selector is None
    )
    selectors = [row.selector for row in author.benefits if not single_confirmation]
    selectors += [
        row.selector for benefit in author.benefits for row in benefit.term_limits
    ]
    selectors += [
        row.selector for condition in author.conditions for row in condition.limits
    ]
    if any(selector is None or selector.equals is None for selector in selectors):
        raise PolicyNotExecutableError("정책 대상 선택 기준이 미확정입니다.")
    if any(
        row.count_limit is not None and row.count_limit.scope is None
        for row in author.conditions
    ):
        raise PolicyNotExecutableError("횟수 집계 범위가 미확정입니다.")
    if any(
        limit.status != "원문확인" for row in author.conditions for limit in row.limits
    ):
        raise PolicyNotExecutableError(
            "미확정 한도는 실행 정책으로 변환할 수 없습니다."
        )

    benefit_map = {row.id: row for row in author.benefits}
    all_benefits = set(benefit_map)
    case_ids = [row.benefit_id for row in bindings.calculations]
    if len(case_ids) != len(set(case_ids)) or set(case_ids) != all_benefits:
        raise PolicyValidationError(
            "모든 지급 표를 중복 없이 계산 구분에 연결해야 합니다."
        )
    if any(
        len(row.benefit_ids) != len(set(row.benefit_ids))
        or not set(row.benefit_ids) <= all_benefits
        for row in bindings.conditions
    ):
        raise PolicyValidationError(
            "조건의 적용 지급 표가 중복되거나 존재하지 않습니다."
        )
    condition_scopes = {
        row.id: set(row.benefit_ids) or all_benefits for row in bindings.conditions
    }
    engine_fact_keys = {
        key
        for row in bindings.calculations
        for key in (row.eligible_fact, row.candidate_fact)
        if key is not None
    }
    calculation_by_benefit = {row.benefit_id: row for row in bindings.calculations}
    # 같은 기준을 다른 지급 표에서 읽은 것만으로 연결 완료 처리하지 않는다.
    used_refs: dict[str, set[str]] = {}

    def fact(key):
        if key not in inputs or inputs[key].fact_key is None:
            raise PolicyValidationError(
                "검사 블록이 선언·연결되지 않은 입력을 참조합니다."
            )
        return inputs[key].fact_key

    def selector_fact(key):
        field = fact(key)
        if field in engine_fact_keys:
            raise PolicyValidationError(
                "대상 선택 기준은 엔진 산출값을 참조할 수 없습니다."
            )
        return field

    for selector in selectors:
        selector_fact(selector.input_id)

    def reference_guards(path):
        current = data
        matches = []
        for part in path.split("."):
            if isinstance(current, dict):
                current = current.get(part)
            elif isinstance(current, list):
                current = next(
                    (
                        row
                        for row in current
                        if isinstance(row, dict) and row.get("id") == part
                    ),
                    None,
                )
            if isinstance(current, dict) and current.get("selector"):
                selector = current["selector"]
                matches.append(
                    dict(
                        field=selector_fact(selector["input_id"]),
                        equals=selector["equals"],
                    )
                )
        return matches

    def applicable_consumers(path, consumers):
        """원본 가드와 지급 표 선택이 확정적으로 모순되는 대상은 제외한다."""
        guards = reference_guards(path)
        # 선택 기준이 없는 단일 인정형 지급 표(#127)는 어떤 가드와도 모순되지 않는다(#135).
        return {
            benefit_id
            for benefit_id in consumers
            if benefit_map[benefit_id].selector is None
            or not any(
                guard["field"]
                == selector_fact(benefit_map[benefit_id].selector.input_id)
                and (
                    type(guard["equals"])
                    is not type(benefit_map[benefit_id].selector.equals)
                    or guard["equals"] != benefit_map[benefit_id].selector.equals
                )
                for guard in guards
            )
        }

    def reference(path, consumers):
        result = _reference(data, path)
        used_refs.setdefault(path, set()).update(applicable_consumers(path, consumers))
        return result

    def validate_block_inputs(raw, condition):
        """단위뿐 아니라 선언된 입력의 정체성과 산출값의 소유 대상을 확인한다."""
        unit_by_field = {
            "amount_krw": "KRW",
            "years": "years",
            "age_min": "age",
            "age_max": "age",
            "payments_per_year": "count_per_year",
            "max_terms": "count",
            "maximum": "count",
            "minimum_days": "days",
            "maximum_days": "days",
        }
        for source_field in ("maximum_ref", "threshold_ref"):
            if source_field not in raw:
                continue
            path = raw[source_field]
            binding = inputs.get(raw.get("field"))
            if (
                binding is None
                or binding.data_type != "integer"
                or binding.unit != unit_by_field.get(path.split(".")[-1])
            ):
                raise PolicyValidationError(
                    "수치 검사 입력과 정책 기준의 단위가 다릅니다."
                )
            parent_path = path.rsplit(".", 1)[0]
            if parent_path.split(".")[-1] in {"count_limit", "duration_limit", "day_limit"}:
                declared = _reference(data, parent_path)
                if raw.get("field") != declared["input_id"]:
                    raise PolicyValidationError(
                        "수치 기준에 선언된 입력과 검사 입력이 다릅니다."
                    )
        aliases = [*raw.get("fields", [])] + [
            raw[key] for key in ("field", "left", "right", "flag_field") if key in raw
        ]
        derived = {fact(alias) for alias in aliases} & engine_fact_keys
        if not derived:
            return
        if condition.stage != 2:
            raise PolicyValidationError(
                "계산 산출값은 stage 2에서만 참조할 수 있습니다."
            )
        consumers = condition_scopes[condition.id]
        for key, path in raw.items():
            if key.endswith("_ref"):
                consumers = applicable_consumers(path, consumers)
        for benefit_id in consumers:
            plan = calculation_by_benefit[benefit_id]
            if not derived <= {plan.eligible_fact, plan.candidate_fact}:
                raise PolicyValidationError(
                    "계산 후 검사가 다른 지급 표의 산출값을 참조합니다."
                )

    conditions = []
    requirements = {
        "required": {"fields"},
        "equals": {"left", "right"},
        "allowed_values": {"field", "values_ref"},
        "limit": {"field", "maximum_ref"},
        "no_duplicate": {"flag_field"},
        "compare": {"field", "operator", "threshold_ref"},
    }
    for row in bindings.conditions:
        checks = []
        for block in row.checks:
            raw = block.model_dump(exclude_none=True)
            on_miss = raw.pop("on_miss", None)
            miss_reason = raw.pop("miss_reason", None)
            if set(raw) - {"kind"} != requirements[block.kind]:
                raise PolicyValidationError(
                    "검사 종류와 입력·기준 참조 필드가 일치하지 않습니다."
                )
            if (on_miss is not None or miss_reason is not None) and block.kind not in {"equals", "allowed_values"}:
                raise PolicyValidationError(
                    "불일치 결과(on_miss)와 문구(miss_reason)는 일치·허용값 검사에만 지정합니다."
                )
            validate_block_inputs(raw, row)
            output = {"kind": block.kind}
            if on_miss is not None:
                output["on_miss"] = on_miss
            if miss_reason is not None:
                output["miss_reason"] = miss_reason
            for field in requirements[block.kind]:
                value = raw[field]
                if field == "fields":
                    output[field] = [fact(key) for key in value]
                elif field.endswith("_ref"):
                    output[field.removesuffix("_ref")] = reference(
                        value, condition_scopes[row.id]
                    )
                elif field == "operator":
                    output[field] = value
                else:
                    output[field] = fact(value)
            if block.kind == "allowed_values":
                expected = {"string": str, "integer": int, "boolean": bool}[
                    inputs[raw["field"]].data_type
                ]
                if not isinstance(output["values"], list) or any(
                    type(v) is not expected for v in output["values"]
                ):
                    raise PolicyValidationError(
                        "허용값 목록과 입력 선언의 타입이 다릅니다."
                    )
            if block.kind == "equals":
                left, right = inputs[raw["left"]], inputs[raw["right"]]
                if left.data_type != right.data_type or left.unit != right.unit:
                    raise PolicyValidationError(
                        "일치 검사 입력의 타입·단위가 다릅니다."
                    )
            if (
                block.kind == "no_duplicate"
                and inputs[raw["flag_field"]].data_type != "boolean"
            ):
                raise PolicyValidationError("중복 검사는 불리언 입력이어야 합니다.")
            guards = [
                guard
                for field, ref in raw.items()
                if field.endswith("_ref")
                for guard in reference_guards(ref)
            ]
            if guards:
                unique = {
                    (g["field"], type(g["equals"]), g["equals"]): g for g in guards
                }
                output["when"] = list(unique.values())
            checks.append(output)
        coverage = {}
        for block in checks:
            guards = block.get("when", [])
            for index, guard in enumerate(guards):
                parent = guards[:index]
                key = (
                    guard["field"],
                    tuple(
                        (g["field"], type(g["equals"]).__name__, g["equals"])
                        for g in parent
                    ),
                )
                group = coverage.setdefault(
                    key,
                    dict(
                        field=guard["field"],
                        values=[],
                        when=parent,
                        kind="allowed_values",
                        on_miss="review",
                    ),
                )
                choices = [guard["equals"]]
                # 공통 조건의 특정 지급 표 기준은 다른 확정 지급 표에는 적용하지 않는다.
                # 선택 불명은 review로 유지하되, 알려진 다른 표까지 막지 않는다.
                for benefit_id in sorted(condition_scopes[row.id]):
                    selector = benefit_map[benefit_id].selector
                    if selector is None:  # 단일 인정형: 고를 지급 표가 없다(#135)
                        continue
                    field = selector_fact(selector.input_id)
                    if field == guard["field"] and not any(
                        g["field"] == field
                        and (
                            type(g["equals"]) is not type(selector.equals)
                            or g["equals"] != selector.equals
                        )
                        for g in parent
                    ):
                        choices.append(selector.equals)
                for choice in choices:
                    if not any(
                        type(v) is type(choice) and v == choice for v in group["values"]
                    ):
                        group["values"].append(choice)
        checks = list(coverage.values()) + checks
        conditions.append(
            dict(
                id=row.id,
                stage=row.stage,
                method=row.method,
                configuration_status="confirmed",
                sources=list(
                    dict.fromkeys(
                        s
                        for c in bindings.clauses
                        if c.chunk_id in row.clauses
                        for s in c.sources
                    )
                ),
                clauses=row.clauses,
                checks=checks,
                benefit_ids=row.benefit_ids,
                decision=row.decision.model_dump(mode="json") if row.decision else None,
                **({"fail_action": row.fail_action} if row.fail_action else {}),
                **({"hold_outcome_on_review": True} if row.hold_outcome_on_review else {}),
            )
        )
    if any(
        row.method != "code"
        and row.decision is None
        and any(
            row.method != "jev"
            or calculation_by_benefit[benefit_id].classification_condition_id != row.id
            for benefit_id in condition_scopes[row.id]
        )
        for row in bindings.conditions
    ):
        raise PolicyNotExecutableError(
            "AI·혼합 조건은 적용 지급 표마다 분류 조건 또는 명시적 판단값 해석이 필요합니다."
        )

    def compile_approval(limit, selectors, consumers):
        if limit is None:
            return None
        if limit.kind == "none":
            return dict(kind="none")
        if not limit.maximum_ref.endswith(".amount_krw"):
            raise PolicyValidationError(
                "승인 한도는 원 단위 금액 기준을 참조해야 합니다."
            )
        guards = [
            guard
            for path in (limit.maximum_ref, limit.scope_ref, limit.period_ref)
            for guard in reference_guards(path)
        ]
        if any(
            not any(
                g["field"] == s["field"]
                and type(g["equals"]) is type(s["equals"])
                and g["equals"] == s["equals"]
                for s in selectors
            )
            for g in guards
        ):
            raise PolicyValidationError(
                "승인 한도의 원본 적용 대상과 실행 선택 기준이 다릅니다."
            )
        return dict(
            kind="fixed",
            maximum_krw=reference(limit.maximum_ref, consumers),
            scope=reference(limit.scope_ref, consumers),
            period=reference(limit.period_ref, consumers),
            exceed=limit.exceed,
        )

    cases = []
    for binding in bindings.calculations:
        raw = binding.model_dump(exclude_none=True)
        raw.pop("approval_limit", None)
        raw.pop("approval_limit_cases", None)
        benefit_id = raw.pop("benefit_id")
        benefit = benefit_map[benefit_id]
        if raw["kind"] != benefit.kind:
            raise PolicyValidationError("현업 지급 표와 실행 계산 방식이 다릅니다.")
        if benefit.kind == "confirmation":
            # 인정형(#127): 금액·분류·한도·승인 한도를 연결하지 않는다.
            if set(raw) != {"kind"} or binding.approval_limit is not None or binding.approval_limit_cases:
                raise PolicyValidationError("인정형 계산에는 금액·분류·한도를 연결하지 않습니다.")
            plan = CalculationPlan.model_validate(raw)
            if benefit.selector is None:
                cases.append(dict(single=True, plan=plan.model_dump(mode="json")))
                continue
            cases.append(dict(id=benefit_id, selector_field=selector_fact(benefit.selector.input_id),
                              selector_value=benefit.selector.equals, plan=plan.model_dump(mode="json"),
                              approval_limit=None, approval_limit_cases=[]))
            continue
        if any(raw.get(key) is None for key in (
            "amount_condition_id", "deduction_mode", "requested_mode", "limit_kind", "exceed",
            "eligible_fact", "candidate_fact",
        )):
            raise PolicyValidationError("지급 계산에는 금액 조건·처리 방식·산출 입력이 필요합니다.")
        fixed_ref, maximum_ref = (
            raw.pop("fixed_amount_ref", None),
            raw.pop("maximum_ref", None),
        )
        support_ref, exclude_ref = (
            raw.pop("support_ref", None),
            raw.pop("exclude_ref", None),
        )
        if benefit.kind == "fixed" and fixed_ref != f"benefits.{benefit_id}.amount_krw":
            raise PolicyValidationError(
                "정액 지급액은 해당 지급 표의 금액을 참조해야 합니다."
            )
        if benefit.kind == "reimbursement" and (
            support_ref != f"conditions.{binding.classification_condition_id}.support"
            or exclude_ref
            != f"conditions.{binding.classification_condition_id}.exclude"
        ):
            raise PolicyValidationError(
                "실비 계산은 현업 지원·제외 분류 목록을 참조해야 합니다."
            )
        if maximum_ref is not None and not maximum_ref.endswith(".amount_krw"):
            raise PolicyValidationError(
                "금액 한도는 원 단위 금액 기준을 참조해야 합니다."
            )
        if (
            maximum_ref is not None
            and maximum_ref.startswith("benefits.")
            and maximum_ref != f"benefits.{benefit_id}.amount_krw"
        ):
            raise PolicyValidationError(
                "계산 한도는 해당 지급 표의 금액을 참조해야 합니다."
            )
        base_selector = dict(
            field=selector_fact(benefit.selector.input_id),
            equals=benefit.selector.equals,
        )
        if maximum_ref is not None and any(
            guard["field"] != base_selector["field"]
            or type(guard["equals"]) is not type(base_selector["equals"])
            or guard["equals"] != base_selector["equals"]
            for guard in reference_guards(maximum_ref)
        ):
            raise PolicyValidationError(
                "계산 한도의 원본 적용 대상과 지급 표의 선택 기준이 다릅니다."
            )
        for ref, field in [
            (fixed_ref, "fixed_amount_krw"),
            (maximum_ref, "maximum_krw"),
            (support_ref, "support_labels"),
            (exclude_ref, "exclude_labels"),
        ]:
            if ref is not None:
                raw[field] = reference(ref, {benefit_id})
        try:
            plan = CalculationPlan.model_validate(raw)
        except ValidationError:
            raise PolicyValidationError(
                "계산 계획의 기준 참조와 처리 방식이 일치하지 않습니다."
            ) from None
        for key in plan.produced_facts:
            matching_inputs = [row for row in author.inputs if row.fact_key == key]
            if (
                len(matching_inputs) != 1
                or matching_inputs[0].data_type != "integer"
                or matching_inputs[0].unit != "KRW"
            ):
                raise PolicyValidationError(
                    "엔진 산출 입력은 원 단위 정수로 선언해야 합니다."
                )
        approval_cases = []
        for row in binding.approval_limit_cases:
            declaration = inputs.get(row.selector.input_id)
            expected = (
                {"string": str, "integer": int, "boolean": bool}.get(
                    declaration.data_type
                )
                if declaration
                else None
            )
            if row.selector.equals is None or type(row.selector.equals) is not expected:
                raise PolicyValidationError(
                    "승인 한도 대상 입력의 선언·타입·확정값을 확인하세요."
                )
            selector = dict(
                field=selector_fact(row.selector.input_id), equals=row.selector.equals
            )
            approval_cases.append(
                dict(
                    id=row.id,
                    selector_field=selector["field"],
                    selector_value=selector["equals"],
                    plan=compile_approval(
                        row.plan, [base_selector, selector], {benefit_id}
                    ),
                )
            )
        cases.append(
            dict(
                id=benefit_id,
                selector_field=base_selector["field"],
                selector_value=benefit.selector.equals,
                plan=plan.model_dump(mode="json"),
                approval_limit=compile_approval(
                    binding.approval_limit, [base_selector], {benefit_id}
                ),
                approval_limit_cases=approval_cases,
            )
        )
    approval = compile_approval(bindings.approval_limit, [], all_benefits)
    # 숫자를 구조화만 하고 실행 연결에서 빠뜨리는 것을 막는다.
    numeric_fields = {
        "amount_krw",
        "years",
        "age_min",
        "age_max",
        "payments_per_year",
        "max_terms",
        "maximum",
        "minimum_days",
        "maximum_days",
    }

    def parameters(value, path=""):
        paths = set()
        if isinstance(value, dict):
            for key, child in value.items():
                child_path = f"{path}.{key}" if path else key
                if key in numeric_fields and type(child) is int:
                    paths.add(child_path)
                else:
                    paths.update(parameters(child, child_path))
        elif isinstance(value, list):
            for row in value:
                if isinstance(row, dict) and "id" in row:
                    paths.update(parameters(row, f"{path}.{row['id']}"))
        return paths

    required_refs = set().union(
        *(
            parameters(data[key], key)
            for key in ("benefits", "conditions", "provisions")
        )
    )

    def required_consumers(path):
        section, owner, *_ = path.split(".")
        if section == "benefits":
            consumers = {owner}
        elif section == "conditions":
            consumers = condition_scopes[owner]
        else:
            consumers = set().union(
                *(condition_scopes[key] for key in bindings.provision_bindings[owner])
            )
        return applicable_consumers(path, consumers)

    if any(
        not required_consumers(path)
        or not required_consumers(path) <= used_refs.get(path, set())
        for path in required_refs
    ):
        raise PolicyNotExecutableError(
            "구조화한 금액·기간·횟수가 적용될 지급 표 전체에 연결되지 않았습니다."
        )
    payload = dict(
        schema_version="rule-policy-v3-draft",
        program_code=author.program_code,
        policy_version=author.policy_version,
        approval_status="confirmed",
        execution_enabled=True,
        clauses=[c.model_dump(mode="json") for c in bindings.clauses],
        conditions=conditions,
        **({"calculation": cases[0]["plan"]} if cases and cases[0].get("single")
           else {"calculation_cases": cases}),
        approval_limit=approval,
        authoring_sha256=bindings.authoring_sha256,
    )
    compiled = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    try:
        validated = load_policy_bytes(compiled, allowed_condition_ids=source_ids)
    except PolicyValidationError:
        raise PolicyValidationError(
            "변환한 실행 정책의 타입·조건·조항 참조를 확인하세요."
        ) from None
    canonical = json.dumps(
        validated.definition.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return load_policy_bytes(canonical, allowed_condition_ids=source_ids)


def compiled_policy_bytes(loaded: LoadedPolicy) -> bytes:
    """컴파일 결과와 같은 원본 바이트를 반환하며 참조 해시가 다른 직렬화는 거부한다."""
    content = json.dumps(
        loaded.definition.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    if (
        loaded.definition.authoring_sha256 is None
        or sha256(content).hexdigest() != loaded.source_sha256
    ):
        raise PolicyValidationError(
            "컴파일 결과와 직렬화할 실행 정책의 원본 해시가 다릅니다."
        )
    return content
