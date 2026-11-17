"""실제 사규·인사 자료와 무관한 실행 회귀용 가상 정책과 요청."""

from hashlib import sha256
import json
import yaml

from app.rule_engine.engine import check
from app.rule_engine.execution_schemas import (
    CalculationRequestV2,
    LimitRevalidationRequest,
)
from app.rule_engine.policy_loader import PolicyResolver, load_policy_bytes
from app.rule_engine.schemas import CheckRequest


def value(amount):
    return dict(state="available", value=amount, reason="가상 입력", method="synthetic")


def runtime_data():
    clause = dict(
        chunk_id="DEMO-A01-P1",
        clause_label="가상 조항",
        policy_version="SYNTHETIC-v1",
        sources=["SYNTHETIC"],
    )

    def condition(id, stage, method, checks, decision=None):
        return dict(
            id=id,
            stage=stage,
            method=method,
            configuration_status="confirmed",
            sources=["SYNTHETIC"],
            clauses=["DEMO-A01-P1"],
            checks=checks,
            decision=decision,
        )

    return dict(
        schema_version="rule-policy-v2-draft",
        program_code="DEMO",
        policy_version="SYNTHETIC-v1",
        approval_status="confirmed",
        execution_enabled=True,
        clauses=[clause],
        conditions=[
            condition(
                "employee_eligibility",
                0,
                "code",
                [dict(kind="allowed_values", field="role", values=["employee"])],
            ),
            condition(
                "school_official",
                1,
                "code+jev",
                [dict(kind="allowed_values", field="registered", values=[True])],
                dict(
                    scope="all_documents",
                    pass_values=["official"],
                    fail_values=["other"],
                ),
            ),
            condition("item_class", 1, "jev", []),
            condition(
                "amount_match",
                2,
                "code",
                [dict(kind="required", fields=["engine.eligible", "engine.candidate"])],
            ),
        ],
        calculation=dict(
            kind="reimbursement",
            amount_condition_id="amount_match",
            classification_condition_id="item_class",
            deduction_mode="additional",
            requested_mode="exact",
            limit_kind="none",
            exceed="violate",
            support_labels=["tuition"],
            exclude_labels=["dorm"],
            eligible_fact="engine.eligible",
            candidate_fact="engine.candidate",
        ),
        approval_limit=dict(
            maximum_krw=1000, scope="child", period="semester", exceed="violate"
        ),
    )


def load(data=None):
    loaded = load_policy_bytes(json.dumps(data or runtime_data()).encode())
    return loaded, PolicyResolver([loaded])


def calculation(loaded, resolver):
    initial = CheckRequest(
        request_id="check-1",
        submission_id="sub-1",
        policy=loaded.ref,
        documents=[dict(document_id="d", extraction_run_id="r")],
        facts={"role": value("employee"), "registered": value(True)},
    )

    def item(id, amount, treatment, label):
        return dict(
            document_id="d",
            extraction_run_id="r",
            item_id=id,
            amount=value(amount),
            amount_basis="paid_amount",
            classification=dict(
                request_id="class-" + id,
                policy_version=loaded.ref.policy_version,
                execution_status="completed",
                condition_status="classified",
                treatment=treatment,
                label=label,
            ),
        )

    return CalculationRequestV2(
        request_id="calc-1",
        submission_id="sub-1",
        policy=loaded.ref,
        initial_check=initial,
        checks=check(initial, resolver=resolver),
        items=[
            item("one", 120, "support", "tuition"),
            item("two", 20, "exclude", "dorm"),
        ],
        requested_amount=value(120),
        paid_amount=value(140),
        deductible_amount=value(0),
        items_complete="complete",
        facts={},
        decisions=[
            dict(
                request_id="school-1",
                submission_id="sub-1",
                policy=loaded.ref.model_dump(),
                condition_id="school_official",
                target_kind="document",
                document_id="d",
                extraction_run_id="r",
                execution_status="completed",
                condition_status="classified",
                value="official",
            )
        ],
    )


def approval(loaded, candidate=300, used=600):
    usage = dict(
        policy=loaded.ref,
        scope_key="synthetic-child",
        scope_type="child",
        period_key="synthetic-semester",
        period_type="semester",
        used_amount=value(used),
        complete=True,
    )
    return LimitRevalidationRequest(
        request_id="approval-1",
        policy=loaded.ref,
        candidate_amount=value(candidate),
        scope_key="synthetic-child",
        scope_type="child",
        period_key="synthetic-semester",
        period_type="semester",
        usage=usage,
    )


def authoring_and_bindings():
    author = dict(
        schema_version="rule-policy-authoring-v6-draft",
        name="가상 지원",
        program_code="DEMO",
        policy_version="SYNTHETIC-v1",
        review_status="검토완료",
        execution_enabled=False,
        source=dict(
            filename="synthetic",
            sha256="f" * 64,
            section="가상 자료",
            revision_date=None,
            effective_date=None,
        ),
        benefits=[
            dict(
                id="fixed_demo",
                label="가상 정액",
                kind="fixed",
                clause="가상 조항",
                period="일회",
                amount_krw=200,
                selector=dict(input_id="benefit", equals="fixed"),
            )
        ],
        inputs=[
            dict(id=id, label=id, fact_key=key, data_type=type)
            for id, key, type in [
                ("benefit", "kind", "string"),
                ("role", "role", "string"),
                ("eligible", "engine.eligible", "integer"),
                ("candidate", "engine.candidate", "integer"),
            ]
        ],
        conditions=[
            dict(
                id="employee_eligibility",
                label="가상 자격",
                clauses=["가상 조항"],
                status="원문확인",
                criteria=["가상 기준"],
                support=["employee"],
            ),
            dict(
                id="amount_match",
                label="가상 금액",
                clauses=["가상 조항"],
                status="원문확인",
                criteria=["가상 금액 기준"],
            ),
        ],
        pending_conditions=[],
        provisions=[],
        open_questions=[],
    )
    for row in author["inputs"]:
        if row["data_type"] == "integer":
            row["unit"] = "KRW"
    content = yaml.safe_dump(author, allow_unicode=True, sort_keys=False).encode()
    bindings = dict(
        schema_version="rule-execution-bindings-v3-draft",
        program_code="DEMO",
        policy_version="SYNTHETIC-v1",
        authoring_sha256=sha256(content).hexdigest(),
        reviewed=True,
        clauses=runtime_data()["clauses"],
        conditions=[
            dict(
                id="employee_eligibility",
                stage=0,
                method="code",
                clauses=["DEMO-A01-P1"],
                benefit_ids=["fixed_demo"],
                checks=[
                    dict(
                        kind="allowed_values",
                        field="role",
                        values_ref="conditions.employee_eligibility.support",
                    )
                ],
            ),
            dict(
                id="amount_match",
                stage=2,
                method="code",
                clauses=["DEMO-A01-P1"],
                benefit_ids=["fixed_demo"],
                checks=[dict(kind="required", fields=["eligible", "candidate"])],
            ),
        ],
        calculations=[
            dict(
                benefit_id="fixed_demo",
                kind="fixed",
                amount_condition_id="amount_match",
                fixed_amount_ref="benefits.fixed_demo.amount_krw",
                deduction_mode="already_reflected",
                requested_mode="exact",
                limit_kind="none",
                exceed="violate",
                eligible_fact="engine.eligible",
                candidate_fact="engine.candidate",
            )
        ],
    )
    return author, content, bindings
