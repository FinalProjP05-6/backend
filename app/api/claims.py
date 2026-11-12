from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from app import error_codes
from app.claim_status import (
    ProcessingStatus,
    ScreenStatus,
    claim_screen_status,
    document_screen_status,
    processing_status,
)
from app.db import get_session
from app.jobs import kinds
from app.models import Claim, Document, ExtractionResult, Job

router = APIRouter(prefix="/claims", tags=["claims"])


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
    # review.followup: action ready_for_policy_check / hr_review / reject_and_request_reupload.
    followup: dict[str, Any]
    # review.fields (normalized). status: extracted, not_found, needs_review, conflict,
    # unreadable, not_present, not_in_template.
    fields: dict[str, Any]
    derived_fields: dict[str, Any]
    issues: list[dict[str, Any]]
    # Source lines with bbox (rendered_image_px at 144 DPI) for highlighting.
    evidence: list[dict[str, Any]]
    pages: list[dict[str, Any]]
    timing: dict[str, Any]


class DocumentView(BaseModel):
    id: int
    original_filename: str
    size_bytes: int
    created_at: datetime
    screen_status: ScreenStatus
    processing: Processing | StageStatus
    reading: Reading | StageStatus
    authenticity: StageStatus


class ClaimView(BaseModel):
    id: int
    created_at: datetime
    # no_documents / processing / hr_review / reupload_candidate / system_failed (app/claim_status.py)
    screen_status: ScreenStatus
    documents: list[DocumentView]
    # 규정 검사: review-worker is not built yet.
    policy_check: StageStatus
    # HR 결정: not built yet.
    hr_decision: StageStatus


PENDING = StageStatus(status="pending")
NOT_AVAILABLE = StageStatus(status="not_available")


@router.post("", status_code=status.HTTP_201_CREATED, response_model=ClaimCreated)
def create_claim(session: Session = Depends(get_session)) -> ClaimCreated:
    claim = Claim()
    session.add(claim)
    session.commit()
    return ClaimCreated(id=claim.id, status=claim.status)


def _processing(job: Job) -> Processing:
    error = None
    if job.last_error_code is not None:
        error = ProcessingError(
            code=job.last_error_code,
            category="input" if error_codes.category(job.last_error_code) == "input" else "system",
        )
    return Processing(
        status=processing_status(job.status, job.attempt_count),
        job_id=job.id,
        attempt_count=job.attempt_count,
        max_attempts=job.max_attempts,
        updated_at=job.updated_at,
        error=error,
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
        issues=r.extraction["issues"],
        evidence=r.extraction["evidence"],
        pages=r.extraction["pages"],
        timing=r.timing,
    )


def _document(d: Document, job: Job | None, result: ExtractionResult | None) -> DocumentView:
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
    return DocumentView(
        id=d.id,
        original_filename=d.original_filename,
        size_bytes=d.size_bytes,
        created_at=d.created_at,
        screen_status=document_screen_status(
            proc_status, result.review["followup"]["action"] if result is not None else None
        ),
        processing=processing,
        reading=reading,
        authenticity=authenticity,
    )


@router.get("/{claim_id}", response_model=ClaimView)
def get_claim(claim_id: int, session: Session = Depends(get_session)) -> ClaimView:
    claim = session.get(Claim, claim_id)
    if claim is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "claim not found")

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

    documents = []
    for d in docs:
        job = jobs.get(d.id)
        documents.append(_document(d, job, results.get(job.id) if job else None))
    screen = claim_screen_status([d.screen_status for d in documents])
    return ClaimView(
        id=claim.id,
        created_at=claim.created_at,
        screen_status=screen,
        documents=documents,
        policy_check=NOT_AVAILABLE if screen == "system_failed" else PENDING,
        hr_decision=PENDING,
    )
