from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from app import corrections, error_codes, hr_registry
from app.api.demo_actor import DemoActor, allow, scope_claims, visible_claim
from app.api.review_codes import attention_fields, review_codes
from app.application import Application, ProgramCode, stored
from app.claim_status import (
    FINAL_DECISIONS,
    DecisionKind,
    PolicyCheckStatus,
    ProcessingStatus,
    ScreenStatus,
    claim_policy_check_status,
    claim_screen_status,
    decided_screen_status,
    document_screen_status,
    policy_check_status,
    processing_status,
)
from app.db import get_session
from app.deps import get_job_queue
from app.jobs import kinds
from app.jobs.base import JobQueue
from app.models import (
    Claim,
    ClaimDecision,
    ClaimVerification,
    Document,
    ExtractionResult,
    Job,
    ReadingCorrection,
    ReviewResult,
)
from app.worker.scenarios import DEFAULT_PROGRAM, pays_out, policy_review
from app.worker.vehicle_context import CALLER_ONLY_FIELDS

router = APIRouter(prefix="/claims", tags=["claims"])
# Company dates (today for the registry check) are counted in KST.
_KST = ZoneInfo("Asia/Seoul")


class ClaimCreated(BaseModel):
    id: int
    status: str


class StageStatus(BaseModel):
    """A stage without data. pending: not done yet. not_available: will not run because an
    earlier stage failed. Authenticity uses document-ai's authenticity_status as-is (not_checked)."""

    status: str


class ProcessingError(BaseModel):
    code: str
    # input: the file could not be processed (a re-upload would likely help).
    # system: deployment, dependency or worker problem. Neither is an applicant rejection.
    category: Literal["input", "system"]


class Processing(BaseModel):
    """시스템 처리 상태: the latest extract job of the document."""

    status: ProcessingStatus
    job_id: int
    attempt_count: int
    max_attempts: int
    updated_at: datetime
    # Last error, also while waiting for a retry. null when the last attempt succeeded.
    error: ProcessingError | None


class Reading(BaseModel):
    """판독 결과. Values come from document-ai unchanged: field statuses, followup and
    document_type are document-ai contract names (document-result-v1-draft / document-review-v2-draft)."""

    status: Literal["completed"]
    result_id: int
    document_ai_version: str
    extraction_schema_version: str
    review_schema_version: str
    # True when the JSON was copied from an earlier run on the same file and document-ai version.
    reused: bool
    document_type: str
    quality_status: str
    # review.followup: action ready_for_policy_check / hr_review / reject_and_request_reupload
    # (medical: hr_review / none; app/worker/scenarios.py).
    followup: dict[str, Any]
    # review.fields (normalized). status: extracted, not_found, needs_review, conflict,
    # unreadable, not_present, not_in_template.
    fields: dict[str, Any]
    derived_fields: dict[str, Any]
    # Original detail/total rows and their cell evidence, including paid_amount.
    tables: list[dict[str, Any]]
    issues: list[dict[str, Any]]
    # Source lines with bbox (rendered_image_px at 144 DPI) for highlighting.
    evidence: list[dict[str, Any]]
    pages: list[dict[str, Any]]
    timing: dict[str, Any]


class PolicyCheckProgress(BaseModel):
    """규정 검사 진행: the latest review job of the document, not finished yet or failed."""

    status: Literal["pending", "running", "failed"]
    job_id: int
    attempt_count: int
    max_attempts: int
    updated_at: datetime
    # Last error, also while waiting for a retry (e.g. DECISION_UNAVAILABLE). Never an applicant rejection.
    error: ProcessingError | None


class PolicyCheck(BaseModel):
    """규정 검사 결과 (review-worker). Rule Engine contract names as returned by calculate()
    (rule-calculate-result-v2-draft): BE does not recompute or reword them.

    `amount` is null unless calculation_status is calculated; `reasons` and `pending_condition_ids`
    say why. Every path ends in hr_review: this is a basis for HR, not an approval."""

    status: Literal["completed"]
    job_id: int
    result_id: int
    reused: bool
    # PolicyRef fixed at review time: {program_code, policy_version, policy_sha256}.
    policy: dict[str, Any]
    decision_client_version: str
    # calculated / confirmed (no-amount policy, #127) / undetermined / policy_violation
    calculation_status: str
    result_code: str
    # amount: the benefit pays an amount (null only when not calculated). none: nothing is paid (VEHICLE,
    # #122), so a calculated result has amount null. Results stored before #122 have no key: amount.
    payout: Literal["amount", "none"] = "amount"
    amount: int | None
    eligible_amount: int | None
    # #202: the candidate the engine calculated while another required condition still needs a look.
    # A reference for HR, not the amount an approval is compared with (that stays `amount`). Equal to
    # `amount` when calculated; null when the money could not be worked out, on a violation, for a
    # no-amount policy, and for results stored before #202.
    candidate_amount: int | None = None
    reasons: list[str]
    required_condition_ids: list[str]
    pending_condition_ids: list[str]
    # A condition result may carry action=resubmit: the violation asks for a new document (#127).
    condition_results: list[dict[str, Any]]
    # No-amount policies only (#127, 자동차등록증): recognized / not_recognized / resubmit / hr_review.
    # A recommendation for HR, never a decision. Null for paying policies (학자금).
    outcome: str | None = None
    # Conditions an earlier result made not applicable (e.g. spouse check when not jointly owned).
    not_applicable_condition_ids: list[str] = []
    # Per detail row: amount and the classification used (label/treatment from Decision AI).
    items: list[dict[str, Any]]
    # Every input with its source: document (extraction result), fixture (synthetic fixed value)
    # or none (no source, sent as unavailable).
    inputs: dict[str, Any]
    # Decision AI calls kept as not run, e.g. [{"item_id", "code"}]. Empty when none failed.
    decision_errors: list[dict[str, Any]]
    timing: dict[str, int]
    # Same codes as the HR list (#108, app/api/review_codes.py). Set by _document_view from the reading.
    review_codes: list[str] = []


class CorrectionView(BaseModel):
    """HR가 고친 판독 값 (#138). The reading itself (documents[].reading) stays as extracted; the policy
    check shown is the one computed with these values once it finishes."""

    id: int
    # Every corrected field of this reading, {field: value}, typed like reading.fields[*].normalized_value.
    fields: dict[str, Any]
    # What the latest edit changed: [{field, before, after, action: corrected / confirmed / reverted}].
    changes: list[dict[str, Any]]
    created_by: str | None
    created_at: datetime
    review_job_id: int


class DocumentView(BaseModel):
    id: int
    original_filename: str
    size_bytes: int
    created_at: datetime
    screen_status: ScreenStatus
    processing: Processing | StageStatus
    reading: Reading | StageStatus
    authenticity: StageStatus
    policy_check: PolicyCheck | PolicyCheckProgress | StageStatus
    # Replaced by a document uploaded after a supplement request (#60). Kept for the record; the claim's
    # screen_status, policy_check, policy amount and decision basis leave it out.
    superseded: bool
    # The latest HR correction of this reading (#138), null when none or every correction was taken back.
    correction: CorrectionView | None = None


class DecisionView(BaseModel):
    """One HR decision as saved. basis: what it was made on (see app/models.py ClaimDecision)."""

    id: int
    claim_id: int
    decision: DecisionKind
    approved_amount: int | None
    reason: str | None
    decided_by: str | None
    basis: dict[str, Any]
    created_at: datetime


class DecisionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    decision: DecisionKind
    # Required for approved, refused otherwise (KRW). A program that pays nothing (VEHICLE,
    # app/worker/scenarios.pays_out) is approved without it and refuses it.
    approved_amount: int | None = Field(None, ge=0, le=100_000_000)
    # Required for rejected / supplement_requested / policy_inquiry, and for an approval that differs
    # from the policy check amount. Shown to the applicant for rejected and supplement_requested.
    reason: str | None = Field(None, max_length=2000)
    # Who decided, as the HR screen labels it (#54). Not checked: with demo roles on and this left out,
    # X-Demo-User is used (#60).
    decided_by: str | None = Field(None, max_length=64)
    # Tuition (#140): the registered child the payment is for, when the claim's student did not match one
    # at application (needs_review). The term count (사규 제16조) counts the payment against this child.
    beneficiary_id: int | None = None


class PolicyCheckSummary(BaseModel):
    """The part of a finished 규정 검사 the HR list needs to sort claims (#70). Full result in
    GET /claims/{id} documents[].policy_check."""

    status: Literal["completed"]
    calculation_status: str
    result_code: str
    payout: Literal["amount", "none"] = "amount"
    amount: int | None
    eligible_amount: int | None
    candidate_amount: int | None = None  # see PolicyCheck (#202)
    reasons: list[str]
    # Why HR has to look, as fixed codes in a fixed order (app/api/review_codes.py, #108): DOC_TYPE_UNKNOWN,
    # APPLICATION_MISMATCH, AMOUNT_MISMATCH, AMOUNT_UNREADABLE, FIELD_UNREADABLE, AI_PENDING,
    # POLICY_VIOLATION, OTHER_REVIEW. Empty when nothing needs a look. A summary, never a decision.
    review_codes: list[str]
    # No-amount policies (#127): recognized / not_recognized / resubmit / hr_review. Null otherwise.
    outcome: str | None = None


class DocumentSummary(BaseModel):
    id: int
    original_filename: str
    screen_status: ScreenStatus
    superseded: bool  # see DocumentView
    # document-ai document_type of the finished reading ("unknown" when not recognized); null before.
    document_type: str | None
    # Fields the reading did not confirm: [{field, status}], status needs_review / conflict /
    # unreadable / not_found. Empty before the reading finishes. Values are in GET /claims/{id}.
    attention_fields: list[dict[str, str]]
    policy_check: PolicyCheckSummary | PolicyCheckProgress | StageStatus


class ClaimSummary(BaseModel):
    """One row of the HR list: what was entered and where each document stands. Details (reading,
    policy check) are in GET /claims/{id}."""

    id: int
    created_at: datetime
    # Demo user who made the claim (X-Demo-User, #60). Null for claims made before #60 or with the
    # role check off. A demo ID, not a person's employee number.
    applicant_id: str | None
    program_code: str | None
    application: dict[str, Any] | None
    screen_status: ScreenStatus
    policy_check: StageStatus
    # Same value the decision API compares an approval with (_policy_amount): the one effective
    # document's calculated amount, else null.
    policy_amount: int | None
    # Latest HR decision, or {"status": "pending"}.
    hr_decision: DecisionView | StageStatus
    documents: list[DocumentSummary]


class ClaimList(BaseModel):
    items: list[ClaimSummary]
    # Pass as before_id for the next page. null when there are no older claims.
    next_before_id: int | None


class ClaimView(BaseModel):
    id: int
    created_at: datetime
    applicant_id: str | None  # see ClaimSummary
    # What the applicant entered (app/application.py), as submitted. Null when created without a body.
    program_code: str | None
    application: dict[str, Any] | None
    # no_documents / processing / hr_review / reupload_candidate / system_failed, then
    # approved / rejected / supplement_requested once HR decided (app/claim_status.py)
    screen_status: ScreenStatus
    documents: list[DocumentView]
    # 규정 검사, over all documents: pending / running / completed / failed / not_available.
    # Details are per document (documents[].policy_check).
    policy_check: StageStatus
    policy_amount: int | None  # see ClaimSummary
    # HR 결정: the latest decision, or {"status": "pending"}. Full history (oldest first) in decisions.
    hr_decision: DecisionView | StageStatus
    decisions: list[DecisionView]


PENDING = StageStatus(status="pending")
NOT_AVAILABLE = StageStatus(status="not_available")


@router.post("", status_code=status.HTTP_201_CREATED, response_model=ClaimCreated)
def create_claim(
    body: Application | None = None,
    session: Session = Depends(get_session),
    actor: DemoActor | None = Depends(allow("employee")),
) -> ClaimCreated:
    # Without a body the claim has no application (kept for existing callers and tests).
    claim = Claim() if body is None else Claim(program_code=body.program_code, application=stored(body))
    claim.applicant_id = actor.user if actor is not None else None
    session.add(claim)
    session.flush()
    # ① 신청 단계 인사 정보 확인 (#140): recorded, never refused here; HR sees needs_review.
    verification = hr_registry.verify_application(session, claim, today=datetime.now(_KST).date())
    if verification is not None:
        session.add(verification)
    session.commit()
    return ClaimCreated(id=claim.id, status=claim.status)


def _processing(job: Job) -> Processing:
    return Processing(
        status=processing_status(job.status, job.attempt_count),
        job_id=job.id,
        attempt_count=job.attempt_count,
        max_attempts=job.max_attempts,
        updated_at=job.updated_at,
        error=_error(job),
    )


def _reading(r: ExtractionResult) -> Reading:
    return Reading(
        status="completed",
        result_id=r.id,
        document_ai_version=r.document_ai_version,
        extraction_schema_version=r.extraction_schema_version,
        review_schema_version=r.review_schema_version,
        reused=r.reused_from_id is not None,
        document_type=r.extraction["document_type"],
        quality_status=r.extraction["quality_status"],
        followup=r.review["followup"],
        fields=r.review["fields"],
        derived_fields=r.review.get("derived_fields", {}),
        tables=r.extraction.get("tables", []),
        issues=r.extraction["issues"],
        evidence=r.extraction["evidence"],
        pages=r.extraction["pages"],
        timing=r.timing,
    )


def _error(job: Job) -> ProcessingError | None:
    if job.last_error_code is None:
        return None
    return ProcessingError(
        code=job.last_error_code,
        category="input" if error_codes.category(job.last_error_code) == "input" else "system",
    )


def _policy_check(status: PolicyCheckStatus, job: Job | None, r: ReviewResult | None
                  ) -> PolicyCheck | PolicyCheckProgress | StageStatus:
    if status == "completed" and r is not None:
        calc, request = r.calculation_result, r.calculation_request
        return PolicyCheck(
            status="completed",
            job_id=r.job_id,
            result_id=r.id,
            reused=r.reused_from_id is not None,
            policy=r.policy_ref,
            decision_client_version=r.decision_client_version,
            calculation_status=calc["status"],
            result_code=calc["result_code"],
            payout=calc.get("payout", "amount"),
            amount=calc["amount"],
            eligible_amount=calc["eligible_amount"],
            candidate_amount=calc.get("candidate_amount"),
            reasons=calc["reasons"],
            required_condition_ids=calc["required_condition_ids"],
            pending_condition_ids=calc["pending_condition_ids"],
            condition_results=calc["condition_results"],
            outcome=calc.get("outcome"),
            not_applicable_condition_ids=calc.get("not_applicable_condition_ids", []),
            items=[{"item_id": i["item_id"], "amount": i["amount"], "amount_basis": i["amount_basis"],
                    "classification": i["classification"]} for i in request["items"]],
            inputs=r.inputs,
            decision_errors=r.error or [],
            timing={"rule_ms": r.rule_ms, "decision_ms": r.decision_ms},
        )
    if status in ("pending", "running", "failed") and job is not None:
        return PolicyCheckProgress(status=status, job_id=job.id, attempt_count=job.attempt_count,
                                   max_attempts=job.max_attempts, updated_at=job.updated_at, error=_error(job))
    return StageStatus(status=status)


def _document(d: Document, job: Job | None, result: ExtractionResult | None,
              review_job: Job | None, review: ReviewResult | None, *, superseded: bool,
              policy_review: bool = True, correction: ReadingCorrection | None = None) -> DocumentView:
    if job is None:  # cannot happen today: upload creates the job in the same transaction
        processing: Processing | StageStatus = PENDING
        proc_status: ProcessingStatus = "queued"
    else:
        processing = _processing(job)
        proc_status = processing.status
    if result is not None:
        reading: Reading | StageStatus = _reading(result)
        authenticity = StageStatus(status=result.review["authenticity_status"])
    else:
        # succeeded without a row: only a job from before extraction_results existed (the spike
        # kept a v0 mock result in jobs.result, which is not migrated). complete() writes the row
        # and the job status in one transaction, so a new job never ends up like this.
        reading = NOT_AVAILABLE if proc_status in ("failed", "succeeded") else PENDING
        authenticity = reading
    # A program without a policy (scenarios.Scenario.policy_review) never gets a review job: its check
    # is not_available, not pending, so a finished reading shows hr_review instead of processing.
    policy = (policy_check_status(proc_status, review_job.status if review_job else None, review is not None)
              if policy_review else "not_available")
    return DocumentView(
        id=d.id,
        original_filename=d.original_filename,
        size_bytes=d.size_bytes,
        created_at=d.created_at,
        screen_status=document_screen_status(
            proc_status, result.review["followup"]["action"] if result is not None else None, policy
        ),
        processing=processing,
        reading=reading,
        authenticity=authenticity,
        policy_check=_with_review_codes(_policy_check(policy, review_job, review), reading),
        superseded=superseded,
        correction=CorrectionView.model_validate(correction, from_attributes=True)
        if correction is not None and correction.fields else None,
    )


LIST_LIMIT_MAX = 100


@router.get("", response_model=ClaimList)
def list_claims(
    screen_status: ScreenStatus | None = None,
    program_code: ProgramCode | None = None,
    limit: int = Query(50, ge=1, le=LIST_LIMIT_MAX),
    before_id: int | None = Query(None, ge=1),
    session: Session = Depends(get_session),
    actor: DemoActor | None = Depends(allow("employee", "hr")),
) -> ClaimList:
    """Newest first. A page looks at the `limit` newest claims below `before_id` and returns those
    whose screen status matches, so a filtered page can be shorter than `limit`: keep going with
    next_before_id. screen_status is computed from jobs and results (not stored), which is why the
    filter runs after building each view. Fine at the expected volume (about 120 claims a round).
    HR sees every claim, an applicant only their own (the 내 신청 내역 screen), demo roles (#60).
    program_code (#170) is a stored column, so it filters in the query and a page stays `limit` long.
    A claim made without an application has no program_code and is tuition (scenarios.DEFAULT_PROGRAM)."""
    def in_program(q):
        if program_code is None:
            return q
        if program_code == DEFAULT_PROGRAM:
            return q.where(or_(Claim.program_code == program_code, Claim.program_code.is_(None)))
        return q.where(Claim.program_code == program_code)

    query = in_program(scope_claims(select(Claim).order_by(Claim.id.desc()).limit(limit), actor))
    if before_id is not None:
        query = query.where(Claim.id < before_id)
    claims = session.scalars(query).all()
    items = []
    for claim in claims:
        view = _claim_view(session, claim)
        if screen_status is not None and view.screen_status != screen_status:
            continue
        items.append(ClaimSummary(
            id=view.id, created_at=view.created_at, applicant_id=view.applicant_id,
            program_code=view.program_code, application=view.application, screen_status=view.screen_status,
            policy_check=view.policy_check, policy_amount=view.policy_amount, hr_decision=view.hr_decision,
            documents=[_document_summary(d) for d in view.documents],
        ))
    # Same scope: next_before_id must not hint that someone else's older claim exists.
    more = len(claims) == limit and session.scalar(
        in_program(scope_claims(select(Claim.id).where(Claim.id < claims[-1].id).limit(1), actor))) is not None
    return ClaimList(items=items, next_before_id=claims[-1].id if more else None)


@router.get("/{claim_id}", response_model=ClaimView)
def get_claim(
    claim_id: int,
    session: Session = Depends(get_session),
    actor: DemoActor | None = Depends(allow("employee", "hr")),
) -> ClaimView:
    view = _claim_view(session, visible_claim(session, claim_id, actor))
    return _for_applicant(view) if actor is not None and actor.role == "employee" else view


def _for_applicant(view: ClaimView) -> ClaimView:
    """The applicant's own view without fields kept for the HR comparison only (#135): the owner's and
    co-owner's birth date (YYMMDD) read from a vehicle certificate. HR still sees them."""
    for document in view.documents:
        reading = document.reading
        if isinstance(reading, Reading) and any(name in reading.fields for name in CALLER_ONLY_FIELDS):
            document.reading = reading.model_copy(update={"fields": {
                name: field for name, field in reading.fields.items() if name not in CALLER_ONLY_FIELDS}})
        # HR corrections of those fields (#138) are HR's too: the value and the before/after of an edit.
        correction = document.correction
        if correction is not None:
            fields = {k: v for k, v in correction.fields.items() if k not in CALLER_ONLY_FIELDS}
            changes = [c for c in correction.changes if c.get("field") not in CALLER_ONLY_FIELDS]
            document.correction = (correction.model_copy(update={"fields": fields, "changes": changes})
                                   if fields or changes else None)
    return view


@router.get("/{claim_id}/documents/{document_id}/items")
def get_source_items(
    claim_id: int,
    document_id: int,
    session: Session = Depends(get_session),
    actor: DemoActor | None = Depends(allow("hr")),
) -> dict[str, Any]:
    """Opt-in saved source items for HR; original reading and J5 contracts stay unchanged."""
    from app.worker.source_items import hr_handoff
    claim = visible_claim(session, claim_id, actor)
    view = _claim_view(session, claim)
    document = next((d for d in view.documents if d.id == document_id), None)
    if document is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found")
    if not isinstance(document.reading, Reading):
        return {"schema_version":"be-source-items-v1-draft", "status":"not_available",
                "reason":"EXTRACTION_NOT_COMPLETED", "item_result":None}
    record = session.get(ExtractionResult, document.reading.result_id)
    result = hr_handoff(record)
    # Source-item IDs belong to the saved projection, never calculation table rows.
    # Use the same latest review selected by the claim view, bound to this extraction.
    result["source_item_decisions"] = {"status": "not_available", "results": [], "errors": []}
    if isinstance(document.policy_check, PolicyCheck):
        reviewed = session.get(ReviewResult, document.policy_check.result_id)
        if reviewed is not None and reviewed.extraction_result_id == record.id:
            item_ids = {i["item_id"] for i in (record.item_result or {}).get("items", [])}
            responses = [r for r in reviewed.decision_responses if isinstance(r, dict)
                and r.get("condition_id") == "item_class"
                and r.get("target", {}).get("kind") == "source_item"
                and r["target"].get("item_id") in item_ids
                and r["target"].get("document_id") == record.extraction["document_id"]
                and r["target"].get("extraction_run_id") == record.extraction["extraction_run_id"]]
            errors = [e for e in reviewed.error or []
                if e.get("target", {}).get("kind") == "source_item"
                or e.get("code", "").startswith("SOURCE_ITEM_")]
            result["source_item_decisions"] = {"status": "available" if responses or errors else "not_available",
                "review_result_id": reviewed.id, "results": responses, "errors": errors,
                "calculation_eligible": False}
    return result


def _with_review_codes(pc: PolicyCheck | PolicyCheckProgress | StageStatus, reading: Reading | StageStatus
                       ) -> PolicyCheck | PolicyCheckProgress | StageStatus:
    if isinstance(pc, PolicyCheck):
        pc.review_codes = review_codes(
            document_type=reading.document_type if isinstance(reading, Reading) else None,
            condition_results=pc.condition_results, pending_condition_ids=pc.pending_condition_ids,
            decision_errors=pc.decision_errors)
    return pc


def _document_summary(d: DocumentView) -> DocumentSummary:
    reading = d.reading if isinstance(d.reading, Reading) else None
    return DocumentSummary(
        id=d.id, original_filename=d.original_filename, screen_status=d.screen_status, superseded=d.superseded,
        document_type=reading.document_type if reading else None,
        # HR이 고치거나 확인한 칸(정정 fields)은 목록의 문제 칸에서 뺀다. 상세 화면과 같은 기준이다.
        attention_fields=[f for f in attention_fields(reading.fields)
                          if not (d.correction and f["field"] in d.correction.fields)] if reading else [],
        policy_check=_policy_summary(d.policy_check, reading),
    )


def _policy_summary(pc: PolicyCheck | PolicyCheckProgress | StageStatus, reading: Reading | None
                    ) -> PolicyCheckSummary | PolicyCheckProgress | StageStatus:
    if not isinstance(pc, PolicyCheck):
        return pc
    return PolicyCheckSummary(status=pc.status, calculation_status=pc.calculation_status, result_code=pc.result_code,
                              payout=pc.payout, amount=pc.amount, eligible_amount=pc.eligible_amount,
                              candidate_amount=pc.candidate_amount, reasons=pc.reasons, review_codes=pc.review_codes, outcome=pc.outcome)


def _effective(documents: list[DocumentView]) -> list[DocumentView]:
    """The documents the claim stands on: all but the superseded ones (marked in _claim_view)."""
    return [d for d in documents if not d.superseded]


def _claim_view(session: Session, claim: Claim) -> ClaimView:
    claim_id = claim.id
    docs = session.scalars(
        select(Document).where(Document.claim_id == claim_id).order_by(Document.id)
    ).all()
    doc_ids = [d.id for d in docs]
    # Latest extract job per document; a document can be re-queued later.
    jobs = {
        j.document_id: j
        for j in session.scalars(
            select(Job)
            .where(Job.document_id.in_(doc_ids), Job.kind == kinds.EXTRACT)
            .ext(distinct_on(Job.document_id))
            .order_by(Job.document_id, Job.id.desc())
        )
    } if doc_ids else {}
    # Only the result of that latest job: an older result must not show while a re-run is pending.
    results = {
        r.job_id: r
        for r in session.scalars(
            select(ExtractionResult).where(ExtractionResult.job_id.in_([j.id for j in jobs.values()]))
        )
    } if jobs else {}

    # The review job of the latest extraction result: same bundle hash (the review job's input_sha256).
    # Job ids are not compared: an older extract that finishes after a newer one was queued gets a
    # review job with a larger id. No result for the latest extract job (still queued or running, or
    # failed) means no review is shown: the stage stays pending (not_available if it failed).
    wanted = {d_id: results[j.id].bundle_sha256 for d_id, j in jobs.items() if j.id in results}
    # HR corrections of that result (#138): its latest correction's job comes after the reading's own
    # review job, so the latest review job among them is the one shown.
    result_ids = {results[j.id].id: d_id for d_id, j in jobs.items() if j.id in results}
    latest_correction: dict[int, ReadingCorrection] = {}
    correction_jobs: dict[int, set[int]] = {}
    if result_ids:
        for c in session.scalars(select(ReadingCorrection)
                                 .where(ReadingCorrection.extraction_result_id.in_(result_ids))
                                 .order_by(ReadingCorrection.id)):
            latest_correction[c.document_id] = c
            correction_jobs.setdefault(c.document_id, set()).add(c.review_job_id)
    review_jobs: dict[int, Job] = {}
    if wanted:
        for j in session.scalars(
            select(Job)
            .where(Job.document_id.in_(wanted), Job.kind == kinds.REVIEW,
                   Job.input_sha256.in_(set(wanted.values())) | Job.id.in_(
                       {i for ids in correction_jobs.values() for i in ids}))
            .order_by(Job.id.desc())
        ):
            if j.input_sha256 == wanted[j.document_id] or j.id in correction_jobs.get(j.document_id, ()):
                review_jobs.setdefault(j.document_id, j)
    reviews = {
        r.job_id: r
        for r in session.scalars(
            select(ReviewResult).where(ReviewResult.job_id.in_([j.id for j in review_jobs.values()]))
        )
    } if review_jobs else {}

    decisions = [DecisionView.model_validate(d, from_attributes=True) for d in session.scalars(
        select(ClaimDecision).where(ClaimDecision.claim_id == claim_id).order_by(ClaimDecision.id))]
    latest = decisions[-1] if decisions else None

    # 유효 문서 (#60): a document uploaded after a supplement request replaces every document before
    # that request. The cut is the latest supplement request answered by an upload, so a later
    # policy_inquiry or a second, not yet answered request does not bring the replaced ones back.
    # created_at is the transaction start time, so "after" is strictly later. This is the only place
    # that decides it; everything computed for the claim below and in create_decision uses it.
    cut = next((dec.created_at for dec in reversed(decisions) if dec.decision == "supplement_requested"
                and any(d.created_at > dec.created_at for d in docs)), None)
    documents = []
    for d in docs:
        job, review_job = jobs.get(d.id), review_jobs.get(d.id)
        documents.append(_document(d, job, results.get(job.id) if job else None,
                                   review_job, reviews.get(review_job.id) if review_job else None,
                                   superseded=cut is not None and d.created_at <= cut,
                                   policy_review=policy_review(claim.program_code),
                                   correction=latest_correction.get(d.id)))
    effective = _effective(documents)
    # The latest decision is a supplement request and something was uploaded after it.
    answered = latest is not None and cut == latest.created_at
    screen = decided_screen_status(claim_screen_status([d.screen_status for d in effective]),
                                   latest.decision if latest else None, uploaded_after_decision=answered)
    return ClaimView(
        id=claim.id,
        created_at=claim.created_at,
        applicant_id=claim.applicant_id,
        program_code=claim.program_code,
        application=claim.application,
        screen_status=screen,
        documents=documents,
        policy_check=StageStatus(status=claim_policy_check_status([d.policy_check.status for d in effective])),
        policy_amount=_amount_of(documents),
        hr_decision=latest or PENDING,
        decisions=decisions,
    )


def _decision_error(http_status: int, code: str, message: str) -> HTTPException:
    return HTTPException(http_status, {"code": code, "message": message})


def _basis(view: ClaimView) -> dict[str, Any]:
    """What the decision is made on, per document. Only ids, statuses, amounts and the policy ref:
    no extracted values or applicant data (those stay in their own rows)."""
    docs = []
    for d in _effective(view.documents):  # replaced documents are not what the decision is made on
        pc = d.policy_check
        entry: dict[str, Any] = {"document_id": d.id, "screen_status": d.screen_status,
                                 "policy_check_status": pc.status,
                                 "correction_id": d.correction.id if d.correction else None}
        if isinstance(pc, PolicyCheck):
            entry |= {"review_result_id": pc.result_id, "calculation_status": pc.calculation_status,
                      "payout": pc.payout, "amount": pc.amount, "eligible_amount": pc.eligible_amount, "policy": pc.policy}
        docs.append(entry)
    return {"screen_status": view.screen_status, "documents": docs}


def _policy_amount(view: ClaimView) -> int | None:
    return view.policy_amount


def _amount_of(documents: list[DocumentView]) -> int | None:
    """The amount the policy check calculated for the whole claim, only when the claim stands on
    exactly one effective document (not superseded, #60) and its check calculated an amount. None
    (undetermined) otherwise: undetermined, a violation, not checked yet, or two or more effective
    documents. Several documents are not added up: the certificate and the receipt of one payment are
    each calculated, and a sum would count it twice. An approval of such a claim then needs a reason;
    the basis keeps each document's amount. Stored on ClaimView.policy_amount (#70)."""
    effective = _effective(documents)
    if len(effective) != 1:
        return None
    pc = effective[0].policy_check
    if not (isinstance(pc, PolicyCheck) and pc.calculation_status == "calculated"):
        return None
    return pc.amount


@router.post("/{claim_id}/decisions", status_code=status.HTTP_201_CREATED, response_model=DecisionView)
def create_decision(
    claim_id: int,
    body: DecisionCreate,
    session: Session = Depends(get_session),
    actor: DemoActor | None = Depends(allow("hr")),
) -> DecisionView:
    """Append an HR decision. The claim row is locked (SELECT ... FOR UPDATE) for the whole check and
    insert, so two HR screens cannot both close the same claim. The lock is short: no file or model I/O."""
    claim = visible_claim(session, claim_id, actor, for_update=True)
    view = _claim_view(session, claim)
    latest = view.decisions[-1] if view.decisions else None
    if latest is not None and latest.decision in FINAL_DECISIONS:
        raise _decision_error(status.HTTP_409_CONFLICT, "CLAIM_CLOSED",
                              f"이미 최종 결정({latest.decision})된 신청입니다.")
    reason = (body.reason or "").strip() or None

    if body.decision == "approved":
        payout = pays_out(claim.program_code)
        if payout and body.approved_amount is None:
            raise _decision_error(422, "APPROVED_AMOUNT_REQUIRED", "승인 금액이 필요합니다.")
        if not payout and body.approved_amount is not None:
            raise _decision_error(422, "APPROVED_AMOUNT_NOT_ALLOWED",
                                  "지급 금액이 없는 지원 종류는 금액 없이 승인합니다.")
        if not view.documents:
            raise _decision_error(status.HTTP_409_CONFLICT, "NO_DOCUMENTS", "증빙이 없는 신청은 승인할 수 없습니다.")
        if any(d.screen_status == "processing" for d in _effective(view.documents)):
            raise _decision_error(status.HTTP_409_CONFLICT, "REVIEW_IN_PROGRESS",
                                  "판독·규정 검사가 끝나지 않은 증빙이 있습니다.")
        # HR corrected a value (or took every correction back) and the check with it has not finished
        # (#138): the result shown is not the one for the values now in force.
        corrected = set(session.scalars(select(ReadingCorrection.document_id).where(
            ReadingCorrection.extraction_result_id.in_(
                [d.reading.result_id for d in view.documents if isinstance(d.reading, Reading)] or [0]))))
        rechecks = [d.policy_check.status for d in _effective(view.documents) if d.id in corrected]
        if any(s_ in ("pending", "running") for s_ in rechecks):
            raise _decision_error(status.HTTP_409_CONFLICT, "REVIEW_IN_PROGRESS",
                                  "수정한 값으로 규정 검사를 다시 하는 중입니다.")
        # The check with the corrected values failed: there is no result for the values in force, so the
        # decision would record a correction nothing was computed with. Save the values again or take the
        # correction back (null) first.
        if "failed" in rechecks:
            raise _decision_error(status.HTTP_409_CONFLICT, "CORRECTION_REVIEW_FAILED",
                                  "수정한 값으로 한 규정 검사가 실패했습니다. 값을 다시 저장하거나 수정을 취소해 주세요.")
        # Without an amount (pays_out False) nothing else guards an early approval: an hr_review reading
        # shows before its policy check ends (claim_status), so wait for the check (#122, e.g. C3 ownership).
        if not payout and any(d.policy_check.status in ("pending", "running") for d in _effective(view.documents)):
            raise _decision_error(status.HTTP_409_CONFLICT, "REVIEW_IN_PROGRESS",
                                  "판독·규정 검사가 끝나지 않은 증빙이 있습니다.")
        # Without an amount there is no policy amount to differ from, so an approval without a policy
        # check result (failed, e.g. POLICY_PROGRAM_NOT_CONFIGURED, or never run) needs a reason (#128 review).
        if not payout and reason is None and any(
                d.policy_check.status in ("failed", "not_available") for d in _effective(view.documents)):
            raise _decision_error(422, "DECISION_REASON_REQUIRED",
                                  "규정 검사 결과 없이 승인할 때는 사유가 필요합니다.")
        # Nothing is paid without an amount (pays_out False): no request or policy amount to compare.
        requested = (claim.application or {}).get("requested_amount")
        if payout and requested is not None and body.approved_amount > requested:
            raise _decision_error(422, "APPROVED_AMOUNT_EXCEEDS_REQUEST", "승인 금액이 신청 금액보다 큽니다.")
        # Approving something other than what the policy check calculated is an HR exception: say why.
        if payout and body.approved_amount != _policy_amount(view) and reason is None:
            raise _decision_error(422, "DECISION_REASON_REQUIRED",
                                  "규정 검사 금액과 다르게 승인할 때는 사유가 필요합니다.")
    else:
        if body.approved_amount is not None:
            raise _decision_error(422, "APPROVED_AMOUNT_NOT_ALLOWED", "승인이 아닌 결정에는 금액을 넣지 않습니다.")
        if reason is None:
            raise _decision_error(422, "DECISION_REASON_REQUIRED", "반려·보완 요청·규정 문의에는 사유가 필요합니다.")

    if body.beneficiary_id is not None:
        try:
            hr_registry.assign_beneficiary(session, claim, body.beneficiary_id)
        except hr_registry.RegistryError as e:
            raise _decision_error(422, e.code, str(e)) from None
    if body.decision == "approved":
        try:
            hr_registry.record_tuition_payment(session, claim, body.approved_amount)
        except hr_registry.RegistryError as e:
            raise _decision_error(status.HTTP_409_CONFLICT, e.code, str(e)) from None
    decided_by = body.decided_by if body.decided_by is not None else (actor.user if actor is not None else None)
    row = ClaimDecision(claim_id=claim_id, decision=body.decision, approved_amount=body.approved_amount,
                        reason=reason, decided_by=decided_by, basis=_basis(view))
    session.add(row)
    session.commit()
    return DecisionView.model_validate(row, from_attributes=True)


# --- HR 판독 수정과 재검사 (#138) ------------------------------------------------------------------

class CorrectionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # {field: value} over reading.fields. A value sets the field (typed by its value_type: money and year
    # are integers, date is YYYY-MM-DD, text a short string); null takes an earlier correction back.
    fields: dict[str, Any]
    # Who corrected, as the HR screen labels it. Not checked: with demo roles on and this left out,
    # X-Demo-User is used (like decided_by).
    corrected_by: str | None = Field(None, max_length=64)


def _document_of(view: ClaimView, document_id: int) -> DocumentView:
    doc = next((d for d in view.documents if d.id == document_id), None)
    if doc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, {"code": "DOCUMENT_NOT_FOUND",
                                                        "message": "이 신청의 증빙이 아닙니다."})
    return doc


@router.post("/{claim_id}/documents/{document_id}/corrections", status_code=status.HTTP_201_CREATED,
             response_model=CorrectionView)
def create_correction(
    claim_id: int,
    document_id: int,
    body: CorrectionCreate,
    session: Session = Depends(get_session),
    queue: JobQueue = Depends(get_job_queue),
    actor: DemoActor | None = Depends(allow("hr")),
) -> CorrectionView:
    """Save HR's values for a reading and queue its policy check again, in one transaction (jobs =
    outbox). The reading is never edited; the review-worker lays the values over it. The claim row is
    locked like POST /decisions, so a correction and a final decision cannot cross."""
    claim = visible_claim(session, claim_id, actor, for_update=True)
    view = _claim_view(session, claim)
    latest = view.decisions[-1] if view.decisions else None
    if latest is not None and latest.decision in FINAL_DECISIONS:
        raise _decision_error(status.HTTP_409_CONFLICT, "CLAIM_CLOSED",
                              f"이미 최종 결정({latest.decision})된 신청입니다.")
    doc = _document_of(view, document_id)
    if doc.superseded:
        raise _decision_error(status.HTTP_409_CONFLICT, "DOCUMENT_SUPERSEDED", "새로 올린 증빙으로 대체된 서류입니다.")
    if not policy_review(claim.program_code):
        raise _decision_error(status.HTTP_409_CONFLICT, "POLICY_CHECK_NOT_AVAILABLE",
                              "이 지원 종류는 규정 검사를 하지 않아 수정 값을 다시 검사할 수 없습니다.")
    if not isinstance(doc.reading, Reading):
        raise _decision_error(status.HTTP_409_CONFLICT, "READING_NOT_READY", "판독이 끝난 뒤에 고칠 수 있습니다.")
    # A document the reading says to upload again: Jev conditions are skipped for it whatever the values
    # (DOCUMENT_REUPLOAD_REQUIRED), so a correction would not be judged again. Ask for the file instead.
    if doc.reading.followup.get("action") == "reject_and_request_reupload":
        raise _decision_error(status.HTTP_409_CONFLICT, "DOCUMENT_REUPLOAD_REQUIRED",
                              "다시 올려야 하는 서류는 값을 고쳐도 AI 판단을 다시 받지 않습니다. 보완 요청을 해 주세요.")
    result = session.get(ExtractionResult, doc.reading.result_id)
    previous = session.scalars(select(ReadingCorrection)
                               .where(ReadingCorrection.extraction_result_id == result.id)
                               .order_by(ReadingCorrection.id.desc()).limit(1)).first()
    try:
        fields, changes = corrections.merge(result.review["fields"], previous.fields if previous else {}, body.fields)
    except corrections.CorrectionError as e:
        code = status.HTTP_409_CONFLICT if e.code == "CORRECTION_NO_CHANGE" else 422
        raise _decision_error(code, e.code, str(e)) from None
    input_sha256 = corrections.input_sha256(result.bundle_sha256, fields)
    job_id = queue.enqueue(session, kind=kinds.REVIEW, document_id=document_id, input_sha256=input_sha256)
    row = ReadingCorrection(
        claim_id=claim_id, document_id=document_id, extraction_result_id=result.id, fields=fields,
        changes=changes, input_sha256=input_sha256, review_job_id=job_id,
        created_by=body.corrected_by if body.corrected_by is not None else (actor.user if actor else None))
    session.add(row)
    session.commit()
    return CorrectionView.model_validate(row, from_attributes=True)


class ReviewRun(BaseModel):
    """One policy check of a document's reading: as extracted (correction null) or with an HR correction."""

    correction: CorrectionView | None
    job_id: int | None
    # pending / running / completed / failed (the job), not_available if the reading's own check never ran.
    status: str
    result_id: int | None = None
    reused: bool | None = None
    calculation_status: str | None = None
    result_code: str | None = None
    payout: Literal["amount", "none"] | None = None
    amount: int | None = None
    outcome: str | None = None
    # [{condition_id, status}] in policy order. Details of the shown run are in GET /claims/{id}.
    conditions: list[dict[str, Any]] = []
    created_at: datetime | None = None


class ReviewHistory(BaseModel):
    document_id: int
    # The reading these runs are on (the latest extraction result). Null before the reading finishes.
    reading_result_id: int | None
    # Oldest first: the reading as extracted, then one run per correction.
    runs: list[ReviewRun]


def _run(job: Job | None, r: ReviewResult | None, correction: ReadingCorrection | None) -> ReviewRun:
    corr = CorrectionView.model_validate(correction, from_attributes=True) if correction is not None else None
    if r is None:
        status_ = ("not_available" if job is None
                   else policy_check_status("succeeded", job.status, False))
        return ReviewRun(correction=corr, job_id=job.id if job else None, status=status_)
    calc = r.calculation_result
    return ReviewRun(
        correction=corr, job_id=r.job_id, status="completed", result_id=r.id, reused=r.reused_from_id is not None,
        calculation_status=calc["status"], result_code=calc["result_code"], payout=calc.get("payout", "amount"),
        amount=calc["amount"], outcome=calc.get("outcome"),
        conditions=[{"condition_id": c.get("condition_id"), "status": c.get("status")}
                    for c in calc.get("condition_results", [])],
        created_at=r.created_at)


@router.get("/{claim_id}/documents/{document_id}/review-history", response_model=ReviewHistory)
def get_review_history(
    claim_id: int,
    document_id: int,
    session: Session = Depends(get_session),
    actor: DemoActor | None = Depends(allow("hr")),
) -> ReviewHistory:
    """검수 이력 of one document (#138): the policy check of the reading as extracted, then each HR
    correction with the check it queued. Every run is kept; GET /claims/{id} shows the latest one."""
    view = _claim_view(session, visible_claim(session, claim_id, actor))
    doc = _document_of(view, document_id)
    if not isinstance(doc.reading, Reading):
        return ReviewHistory(document_id=document_id, reading_result_id=None, runs=[])
    result = session.get(ExtractionResult, doc.reading.result_id)
    corrections_ = session.scalars(select(ReadingCorrection)
                                   .where(ReadingCorrection.extraction_result_id == result.id)
                                   .order_by(ReadingCorrection.id)).all()
    own = session.scalars(select(Job).where(Job.document_id == document_id, Job.kind == kinds.REVIEW,
                                            Job.input_sha256 == result.bundle_sha256,
                                            Job.id.not_in([c.review_job_id for c in corrections_] or [0]))
                          .order_by(Job.id.desc()).limit(1)).first()
    job_ids = [c.review_job_id for c in corrections_] + ([own.id] if own else [])
    jobs_ = {j.id: j for j in session.scalars(select(Job).where(Job.id.in_(job_ids)))} if job_ids else {}
    reviews_ = {r.job_id: r for r in session.scalars(
        select(ReviewResult).where(ReviewResult.job_id.in_(job_ids)))} if job_ids else {}
    runs = [_run(own, reviews_.get(own.id) if own else None, None)]
    runs += [_run(jobs_.get(c.review_job_id), reviews_.get(c.review_job_id), c) for c in corrections_]
    return ReviewHistory(document_id=document_id, reading_result_id=result.id, runs=runs)


# --- 인사 정보 확인 결과 (#140) --------------------------------------------------------------------

class VerificationRecord(BaseModel):
    id: int
    stage: str
    status: str
    # [{check, status, reason}]: employee_registered, employee_eligible, beneficiary_registered,
    # applied_by_deadline (#171, only when HR set the program's 신청 마감일).
    checks: list[dict[str, Any]]
    created_at: datetime


class ClaimVerificationView(BaseModel):
    claim_id: int
    # passed / needs_review over the latest record of each stage; not_available when nothing was checked
    # (a claim made without a demo login or before #140).
    status: str
    employee_registered: bool
    beneficiary_registered: bool
    verifications: list[VerificationRecord]


@router.get("/{claim_id}/verification", response_model=ClaimVerificationView)
def get_claim_verification(
    claim_id: int,
    session: Session = Depends(get_session),
    actor: DemoActor | None = Depends(allow("employee", "hr")),
) -> ClaimVerificationView:
    """인사 정보 확인 결과 (#140). Codes and statuses only: the same for the applicant and HR."""
    claim = visible_claim(session, claim_id, actor)
    rows = session.scalars(select(ClaimVerification).where(ClaimVerification.claim_id == claim_id)
                           .order_by(ClaimVerification.id)).all()
    latest = {r.stage: r for r in rows}
    status_ = ("not_available" if not latest
               else "passed" if all(r.status == "passed" for r in latest.values()) else "needs_review")
    return ClaimVerificationView(
        claim_id=claim_id, status=status_, employee_registered=claim.employee_id is not None,
        beneficiary_registered=claim.beneficiary_id is not None,
        verifications=[VerificationRecord.model_validate(r, from_attributes=True) for r in rows])
