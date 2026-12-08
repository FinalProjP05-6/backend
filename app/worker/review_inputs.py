"""Builds the Rule Engine inputs for one saved extraction result, and records where each value came
from. Pure: no DB, no file reads (the fixture is loaded once at worker start).

Sources (docs/rule-engine/execution.md, "사규 기반 학자금 연동 예제" input table):
- document: Document AI's saved result. facts["document.<id>"] <- review.fields[<id>],
  paid_amount <- review.fields.paid_amount, items <- extraction.tables rows of kind=detail with their
  cells.paid_amount. Each value goes through the Rule Engine's to_rule_value(), so not_found stays
  unavailable and is never turned into 0 or "미기재".
- application: what the applicant entered with the claim (claims.application). requested_amount, which
  wins over the fixture, and application.<id> facts from app.application.rule_facts (academic_year,
  semester) for policies that compare them with the document.
- document type: document-ai's extraction.document_type as the fact extraction.document_type.
- deductible_amount: the scholarship the document shows (사규 제13조 장학금등), never the fixture.
  tuition_receipt -> review.fields.scholarship_amount; education_tax_certificate and
  tuition_payment_table -> scholarship_reduction + scholarship_direct (both must be extracted to add
  them). A field that is not extracted keeps its state (not_found stays unavailable, not 0). Whether
  the paid amount already reflects it is the Rule Engine's check (calculator._money).
- fixture: a synthetic fixed value from REVIEW_FIXTURE_PATH, for an input BE has no source for yet
  (HR records, application history, requested amount). A fixture paid_amount or deductible_amount
  is refused (FixtureError), never ignored.
- none: no source and no fixture value. Sent as unavailable, so the engine keeps the amount undetermined.

items_complete (is the list of detail rows complete?) is decided by the document first. The fixture's
value is used only when the document gave rows in a layout document-ai supports; otherwise it is
"unknown" whatever the fixture says, and the saved record says why (see _items_complete).

No value is guessed. A missing input is never filled with a default.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Literal

from app.application import APPLICATION_PREFIX, rule_facts
from app.rule_engine.document_values import to_rule_value
from app.rule_engine.engine import referenced_fact_keys
from app.rule_engine.policy_schemas import PolicyDefinition
from app.rule_engine.schemas import DocumentRef, Money
from app.worker.tuition_condition_evidence import document_type_evidence, scoped_tax_term

FIXTURE_SCHEMA_VERSION = "review-fixture-v1-draft"
# How inputs are derived from the saved results. Part of the review reuse key (app/worker/review.py):
# change it whenever this module starts producing different inputs for the same extraction, so results
# computed with the old rule are not copied.
INPUT_RULES_VERSION = "review-inputs-v6"  # v6: document kind evidence and period-scoped term
# document-ai document-result-v1-draft (docs/contract.md): the document types it recognizes. `unknown`
# is the unsupported layout; it always comes with the issue code below (document_ai/contracts.py).
SUPPORTED_DOCUMENT_TYPES = frozenset({"education_tax_certificate", "tuition_payment_table", "tuition_receipt"})
UNSUPPORTED_LAYOUT_ISSUE = "unsupported_document_layout"
DOCUMENT_PREFIX = "document."
DOCUMENT_TYPE_FACT = "extraction.document_type"
# age_days.document.<field>: 문서 날짜 필드에서 그 문서의 제출일(documents.created_at, KST)까지 지난 일수
# (#127 발급일 기한, #135: 보완 재제출 문서는 다시 올린 날 기준).
AGE_PREFIX = "age_days.document."
# The document type only once document-ai settled the classification (classification.status
# extracted). Mixed or multiple pages (MIXED_DOCUMENT_PAGES, MULTIPLE_VEHICLE_DOCUMENTS) stay
# needs_review, so a policy that checks this fact does not pass the kind (#128 review).
CLASSIFIED_TYPE_FACT = "extraction.classified_document_type"
# Document AI's classification reason code as given (e.g. VEHICLE_DOCUMENT_IDENTIFIED, MIXED_DOCUMENT_PAGES,
# MULTIPLE_VEHICLE_DOCUMENTS). A policy can send mixed or multiple documents to HR whatever a model
# later says about the kind (#135).
CLASSIFICATION_REASON_FACT = "extraction.classification_reason"
MONEY_FIELDS = ("requested_amount",)  # paid_amount and deductible_amount come from the document only
DOCUMENT_MONEY_FIELDS = ("paid_amount", "deductible_amount")  # refused in a fixture, never ignored
# 사규 제13조 장학금등: the scholarship fields of each document type (document-ai schemas/*.yaml).
SCHOLARSHIP_FIELDS = {
    "tuition_receipt": ("scholarship_amount",),
    "education_tax_certificate": ("scholarship_reduction", "scholarship_direct"),
    "tuition_payment_table": ("scholarship_reduction", "scholarship_direct"),
}
_BE = "be_review_worker"


class FixtureError(Exception):
    """The fixture file is unusable. Start-up error: the worker does not claim jobs."""


@dataclass(frozen=True)
class Fixture:
    fixture_id: str
    sha256: str
    facts: dict[str, Any]
    money: dict[str, int]
    items_complete: Literal["complete", "unknown"] | None


@dataclass(frozen=True)
class ReviewInputs:
    document: DocumentRef
    facts: dict[str, dict[str, Any]]
    items: list[dict[str, Any]]  # CalculationItemV2 without classification
    rows: dict[str, dict[str, Any]]  # item_id -> extraction table row, for the Decision request
    money: dict[str, dict[str, Any]]  # requested_amount / paid_amount / deductible_amount
    items_complete: Literal["complete", "unknown"]
    # What is saved as review_results.inputs: every value with its source.
    record: dict[str, Any]


def policy_input_keys(policy: PolicyDefinition) -> tuple[str, ...]:
    """Fact keys the policy reads from the caller: check fields, calculation selectors and approval
    limit selectors (select_approval_limit reads them from facts), without the values the engine
    produces itself (eligible_fact / candidate_fact).

    TODO(rule-engine): replace with the Rule Engine's own external-input lookup once P3 provides one
    (referenced_fact_keys() covers check fields only)."""
    plans = [c.plan for c in policy.calculation_cases] + ([policy.calculation] if policy.calculation else [])
    produced = {key for plan in plans for key in plan.produced_facts}
    selectors = [c.selector_field for c in policy.calculation_cases]
    selectors += [row.selector_field for c in policy.calculation_cases for row in c.approval_limit_cases]
    return tuple(k for k in dict.fromkeys([*referenced_fact_keys(policy), *selectors]) if k not in produced)


def load_fixture(path: Path, *, input_keys: tuple[str, ...]) -> Fixture:
    try:
        raw = path.read_bytes()
        data = json.loads(raw)
    except (OSError, ValueError) as e:
        raise FixtureError(f"fixture not readable ({type(e).__name__})") from None
    if not isinstance(data, dict) or data.get("schema_version") != FIXTURE_SCHEMA_VERSION:
        raise FixtureError(f"fixture schema_version must be {FIXTURE_SCHEMA_VERSION}")
    fixture_id = data.get("fixture_id")
    facts, money = data.get("facts", {}), {k: data[k] for k in MONEY_FIELDS if k in data}
    items_complete = data.get("items_complete")
    if not isinstance(fixture_id, str) or not fixture_id.strip():
        raise FixtureError("fixture_id is required")
    # A document-only amount in the fixture is refused, not silently dropped: the demo would otherwise
    # look as if the fixture decided the deductible (사규 제13조) or the paid amount.
    document_money = sorted(k for k in DOCUMENT_MONEY_FIELDS if k in data)
    if document_money:
        raise FixtureError(f"fixture amounts read from the document only: {document_money}")
    if not isinstance(facts, dict):
        raise FixtureError("facts must be an object")
    unknown = sorted(set(facts) - set(input_keys))
    if unknown:
        raise FixtureError(f"fixture facts not read by the policy: {unknown}")
    if any(k.startswith((DOCUMENT_PREFIX, "registry.", "employee.", APPLICATION_PREFIX))
           or k in (DOCUMENT_TYPE_FACT, CLASSIFIED_TYPE_FACT, CLASSIFICATION_REASON_FACT) for k in facts):
        raise FixtureError("document.*, registry.*, employee.*, application.* and extraction.document_type values come from "
                           "verified sources, not the fixture")
    if any(not isinstance(v, (str, int, bool)) for v in facts.values()):
        raise FixtureError("fixture facts must be strings, integers or booleans")
    if any(type(v) is not int or v < 0 for v in money.values()):
        raise FixtureError("fixture amounts must be non-negative integers (KRW)")
    if items_complete not in (None, "complete", "unknown"):
        raise FixtureError("items_complete must be complete or unknown")
    return Fixture(fixture_id, hashlib.sha256(raw).hexdigest(), facts, money, items_complete)


def _fixture_value(fixture: Fixture, value: Any) -> dict[str, Any]:
    return {"state": "available", "value": value, "reason": f"시연용 가상 고정 입력입니다 ({fixture.fixture_id}).",
            "method": "review_fixture", "evidence_refs": []}


def _unavailable(reason: str) -> dict[str, Any]:
    return {"state": "unavailable", "value": None, "reason": reason, "method": _BE, "evidence_refs": []}


def _document_value(field: Any, document: DocumentRef, missing: str) -> dict[str, Any]:
    if field is None:
        return _unavailable(missing)
    return to_rule_value(field, document=document).model_dump(mode="json")


def _deductible(fields: dict[str, Any], document: DocumentRef,
                document_type: str | None) -> tuple[dict[str, Any], dict[str, Any]]:
    """The document's scholarship as the deductible amount (사규 제13조), with its source record.

    One field: its value as read. Two fields (감면 + 직접지급): their sum only when both are extracted;
    otherwise the first one that is not, so an unread column is never counted as 0."""
    names = SCHOLARSHIP_FIELDS.get(document_type or "")
    if names is None:
        return (_money(_unavailable("이 문서 종류에는 장학금 칸이 없어 차감액을 확인할 수 없습니다.")),
                {"source": "none"})
    source = {"source": "document", "field": " + ".join(f"review.fields.{n}" for n in names)}
    values = [_money(_document_value(fields.get(n), document, f"문서 결과에 {n} 필드가 없습니다."))
              for n in names]
    if len(values) == 1:
        return values[0], source
    missing = [v for v in values if v["state"] != "available"]
    if missing:
        return missing[0], source
    return _money({"state": "available", "value": sum(v["value"] for v in values),
                   "reason": "문서의 장학금 감면액과 직접지급액의 합계입니다.", "method": _BE,
                   "evidence_refs": [r for v in values for r in v["evidence_refs"]]}), source


def _money(value: dict[str, Any]) -> dict[str, Any]:
    return Money.model_validate(value).model_dump(mode="json")


def _items_add_up(items: list[dict[str, Any]], paid: dict[str, Any]) -> bool:
    """True only when every item amount and the paid amount are available and the items sum to it."""
    amounts = [i["amount"] for i in items]
    return (bool(amounts) and paid.get("state") == "available"
            and all(a.get("state") == "available" for a in amounts)
            and sum(a["value"] for a in amounts) == paid["value"])


def _application_value(amount: int) -> dict[str, Any]:
    return {"state": "available", "value": amount, "reason": "신청자가 입력한 금액입니다.",
            "method": "claim_application", "evidence_refs": []}


def _entered(value: int) -> dict[str, Any]:
    return {"state": "available", "value": value, "reason": "신청자가 입력한 값입니다.",
            "method": "claim_application", "evidence_refs": []}


def _document_type(extraction: dict[str, Any], document: DocumentRef) -> dict[str, Any]:
    # `unknown` is a value (document-ai did not recognize the layout), not a missing one; the policy's
    # allowed values decide what it means.
    value = extraction.get("document_type")
    if not isinstance(value, str) or not value.strip():
        return _unavailable("문서 결과에 문서 종류가 없습니다.")
    evidence_refs = [
        {**document.model_dump(), "evidence_id": evidence_id}
        for evidence_id in dict.fromkeys(document_type_evidence(extraction))
    ] if value in SUPPORTED_DOCUMENT_TYPES else []
    return {"state": "available", "value": value, "reason": "Document AI가 판정한 문서 종류입니다.",
            "method": "document_ai_document_type", "evidence_refs": evidence_refs}


def _classified_document_type(extraction: dict[str, Any], document: DocumentRef) -> dict[str, Any]:
    classification = extraction.get("classification")
    if not isinstance(classification, dict) or not classification.get("status"):
        return _unavailable("문서 결과에 문서 분류 결과가 없습니다.")
    refs = [{**document.model_dump(), "evidence_id": evidence_id}
            for evidence_id in dict.fromkeys(classification.get("evidence_refs") or [])]
    value = extraction.get("document_type")
    if classification["status"] == "extracted" and isinstance(value, str) and value.strip():
        return {"state": "available", "value": value, "reason": "Document AI가 분류를 확정한 문서 종류입니다.",
                "method": "document_ai_classification", "evidence_refs": refs}
    code = classification.get("reason_code") or classification["status"]
    return {"state": "needs_review", "value": None,
            "reason": f"Document AI가 문서 분류를 확정하지 못했습니다({code}).",
            "method": "document_ai_classification", "evidence_refs": refs}


def _classification_reason(extraction: dict[str, Any], document: DocumentRef) -> dict[str, Any]:
    classification = extraction.get("classification")
    code = classification.get("reason_code") if isinstance(classification, dict) else None
    if not isinstance(code, str) or not code.strip():
        return _unavailable("문서 결과에 문서 분류 사유가 없습니다.")
    refs = [{**document.model_dump(), "evidence_id": evidence_id}
            for evidence_id in dict.fromkeys(classification.get("evidence_refs") or [])]
    return {"state": "available", "value": code, "reason": "Document AI의 문서 분류 사유 코드입니다.",
            "method": "document_ai_classification", "evidence_refs": refs}


def _unsupported_layout(extraction: dict[str, Any]) -> bool:
    """True unless document-ai recognized the layout. Either signal is enough: document_type is not one
    of the recognized types (`unknown`, or anything the contract does not list), or the result carries
    the unsupported_document_layout issue."""
    if extraction.get("document_type") not in SUPPORTED_DOCUMENT_TYPES:
        return True
    return any(isinstance(i, dict) and i.get("code") == UNSUPPORTED_LAYOUT_ISSUE for i in extraction.get("issues") or [])


def _items_complete(extraction: dict[str, Any], fixture: Fixture | None, items: list[dict[str, Any]],
                    paid: dict[str, Any]) -> tuple[Literal["complete", "unknown"], dict[str, Any]]:
    """Whether the detail rows are the whole list, and where that answer came from.

    The document decides before the fixture does. Rows that were never read cannot be "complete":
    - layout not recognized by document-ai  -> unknown, reason unsupported_layout
    - recognized, but 0 detail rows         -> unknown, reason no_rows
    - recognized with 1+ detail rows        -> the fixture's value when it has one
    - no fixture value, and every per-item paid amount and the total paid amount are available and
      the items add up to the total exactly -> complete, basis items_sum_equals_paid_amount
    - otherwise                             -> unknown with source none
    When the document made it unknown, the record keeps the fixture's value as `fixture_value`, so it
    shows that the fixture said something else and was overruled.
    """
    fixture_value = fixture.items_complete if fixture is not None else None
    reason = "unsupported_layout" if _unsupported_layout(extraction) else "no_rows" if not items else None
    if reason is not None:
        source = {"source": "document", "reason": reason}
        if fixture_value is not None:
            source["fixture_value"] = fixture_value
        return "unknown", source
    if fixture_value is not None:
        return fixture_value, {"source": "fixture"}
    if _items_add_up(items, paid):
        # Per-item paid amounts that add up exactly to the document's total paid amount leave no paid
        # item off the list. Anything less (a missing, unconfirmed or extra amount) stays unknown.
        return "complete", {"source": "document", "basis": "items_sum_equals_paid_amount"}
    return "unknown", {"source": "none"}


def _age_days(field: dict[str, Any] | None, document: DocumentRef, submitted_on: date | None) -> dict[str, Any]:
    """문서 날짜에서 문서 제출일까지의 일수. 날짜가 확정(extracted)이 아니면 그 상태를 그대로 둔다(추정 없음)."""
    value = _document_value(field, document, "문서 결과에 날짜 필드가 없습니다.")
    if value["state"] != "available":
        return value
    if submitted_on is None:
        return _unavailable("문서 제출일을 확인할 수 없습니다.")
    try:
        issued = date.fromisoformat(value["value"]) if isinstance(value["value"], str) else None
    except ValueError:
        issued = None
    if issued is None:
        return {**_unavailable("문서 날짜를 날짜 형식으로 확인할 수 없습니다."), "evidence_refs": value["evidence_refs"]}
    days = (submitted_on - issued).days
    if days < 0:
        return {**_unavailable("문서 날짜가 제출일보다 늦어 확인이 필요합니다."), "evidence_refs": value["evidence_refs"]}
    return {"state": "available", "value": days, "reason": "문서 날짜부터 제출일까지 지난 일수입니다.",
            "method": _BE, "evidence_refs": value["evidence_refs"]}


def build_inputs(extraction: dict[str, Any], review: dict[str, Any], *, input_keys: tuple[str, ...],
                 fixture: Fixture | None, application: dict[str, Any] | None = None,
                 submitted_on: date | None = None) -> ReviewInputs:
    # The ids inside the saved JSON. A reused extraction keeps the ids of the run that produced it,
    # and Decision AI checks targets and evidence against exactly these.
    document = DocumentRef(document_id=extraction["document_id"], extraction_run_id=extraction["extraction_run_id"])
    fields = review["fields"]
    entered = rule_facts(application)
    term = scoped_tax_term(extraction, fields, entered) if {
        "application.academic_year", "application.semester",
    } <= set(input_keys) else {}
    facts: dict[str, dict[str, Any]] = {}
    sources: dict[str, dict[str, Any]] = {}
    for key in input_keys:
        if key.startswith(DOCUMENT_PREFIX):
            field_id = key.removeprefix(DOCUMENT_PREFIX)
            scoped = field_id in term
            facts[key] = _document_value(term[field_id] if scoped else fields.get(field_id), document,
                                         "문서 결과에 해당 필드가 없습니다.")
            source_field = f"application_period_review.fields.{field_id}" if scoped else f"review.fields.{field_id}"
            sources[key] = {"source": "document", "field": source_field}
        elif key.startswith(APPLICATION_PREFIX):
            name = key.removeprefix(APPLICATION_PREFIX)
            if name in entered:
                facts[key] = _entered(entered[name])
                sources[key] = {"source": "application", "field": f"claims.application.{name}"}
            else:
                # Entered but not comparable (계절학기), or not entered at all.
                facts[key] = _unavailable("신청값을 증빙과 비교할 형식으로 확인할 수 없습니다."
                                          if application and name in application else "신청서에 이 값이 없습니다.")
                sources[key] = {"source": "application" if application and name in application else "none",
                                "field": f"claims.application.{name}"}
        elif key.startswith(AGE_PREFIX):
            field_id = key.removeprefix(AGE_PREFIX)
            facts[key] = _age_days(fields.get(field_id), document, submitted_on)
            sources[key] = {"source": "derived", "field": f"review.fields.{field_id}",
                            "submitted_on": submitted_on.isoformat() if submitted_on else None}
        elif key == DOCUMENT_TYPE_FACT:
            facts[key] = _document_type(extraction, document)
            sources[key] = {"source": "document", "field": "extraction.document_type"}
        elif key == CLASSIFICATION_REASON_FACT:
            facts[key] = _classification_reason(extraction, document)
            sources[key] = {"source": "document", "field": "extraction.classification.reason_code"}
        elif key == CLASSIFIED_TYPE_FACT:
            facts[key] = _classified_document_type(extraction, document)
            sources[key] = {"source": "document", "field": "extraction.document_type + extraction.classification"}
        elif key.startswith("registry."):
            facts[key] = _unavailable("학교 명부 조회 전입니다.")
            sources[key] = {"source": "none"}
        elif key.startswith("employee."):
            # 직원 정보와의 대조(#130)가 연결되기 전에는 값이 없다. fixture로 채우지 않는다.
            facts[key] = _unavailable("직원 정보와 대조하기 전입니다.")
            sources[key] = {"source": "none"}
        elif fixture is not None and key in fixture.facts:
            facts[key] = _fixture_value(fixture, fixture.facts[key])
            sources[key] = {"source": "fixture"}
        else:
            facts[key] = _unavailable("BE에 이 값의 출처가 없고 고정 입력도 없습니다.")
            sources[key] = {"source": "none"}

    money: dict[str, dict[str, Any]] = {
        "paid_amount": _money(_document_value(fields.get("paid_amount"), document, "문서 결과에 실납입액 필드가 없습니다."))
    }
    money_sources: dict[str, dict[str, Any]] = {"paid_amount": {"source": "document", "field": "review.fields.paid_amount"}}
    for name in MONEY_FIELDS:
        # requested_amount: what the applicant entered wins over the fixture (app/application.py).
        if name == "requested_amount" and application is not None and "requested_amount" in application:
            money[name] = _money(_application_value(application["requested_amount"]))
            money_sources[name] = {"source": "application", "field": "claims.application.requested_amount"}
        elif fixture is not None and name in fixture.money:
            money[name] = _money(_fixture_value(fixture, fixture.money[name]))
            money_sources[name] = {"source": "fixture"}
        else:
            money[name] = _money(_unavailable("BE에 이 금액의 출처가 없고 고정 입력도 없습니다."))
            money_sources[name] = {"source": "none"}

    money["deductible_amount"], money_sources["deductible_amount"] = _deductible(
        fields, document, extraction.get("document_type"))

    items, rows, item_records = [], {}, []
    for row in extraction.get("tables", []):
        if row.get("kind") != "detail":
            continue
        cell = row.get("cells", {}).get("paid_amount")
        amount = _money(_document_value(cell, document, "상세 행에 실납입액 셀이 없습니다."))
        items.append({**document.model_dump(), "item_id": row["id"], "amount": amount, "amount_basis": "paid_amount"})
        rows[row["id"]] = row
        item_records.append({"item_id": row["id"], "amount": amount, "amount_basis": "paid_amount",
                             "source": "document", "field": f"extraction.tables[{row['id']}].cells.paid_amount"})

    items_complete, complete_source = _items_complete(extraction, fixture, items, money["paid_amount"])

    record = {
        "document": document.model_dump(),
        "fixture": {"fixture_id": fixture.fixture_id, "sha256": fixture.sha256} if fixture else None,
        "facts": {k: {**sources[k], "value": facts[k]} for k in input_keys},
        "money": {k: {**money_sources[k], "value": money[k]} for k in money},
        "items": item_records,
        "items_complete": {**complete_source, "value": items_complete},
    }
    return ReviewInputs(document, facts, items, rows, money, items_complete, record)
