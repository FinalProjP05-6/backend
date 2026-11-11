from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from app.claim_status import claim_status
from app.db import get_session
from app.models import Claim, Document, Job

router = APIRouter(prefix="/claims", tags=["claims"])


class ClaimCreated(BaseModel):
    id: int
    status: str


class JobView(BaseModel):
    id: int
    kind: str
    status: str
    attempt_count: int
    max_attempts: int
    last_error: str | None
    result: dict[str, Any] | None
    updated_at: datetime


class DocumentView(BaseModel):
    id: int
    original_filename: str
    size_bytes: int
    created_at: datetime
    # Latest job per kind, e.g. {"extract": ..., "review": ...}.
    jobs: dict[str, JobView]


class ClaimDetail(BaseModel):
    documents: list[DocumentView]


class ClaimView(BaseModel):
    id: int
    # submitted / analyzing / hr_review / failed. Clients should rely on this, not on detail.
    status: str
    created_at: datetime
    # Per-document job information for debugging and admin screens; shape may change.
    detail: ClaimDetail


@router.post("", status_code=status.HTTP_201_CREATED, response_model=ClaimCreated)
def create_claim(session: Session = Depends(get_session)) -> ClaimCreated:
    claim = Claim()
    session.add(claim)
    session.commit()
    return ClaimCreated(id=claim.id, status=claim.status)


@router.get("/{claim_id}", response_model=ClaimView)
def get_claim(claim_id: int, session: Session = Depends(get_session)) -> ClaimView:
    claim = session.get(Claim, claim_id)
    if claim is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "claim not found")

    docs = session.scalars(
        select(Document).where(Document.claim_id == claim_id).order_by(Document.id)
    ).all()
    # Latest job per (document, kind); a document can be re-queued later.
    latest = (
        session.scalars(
            select(Job)
            .where(Job.document_id.in_([d.id for d in docs]))
            .ext(distinct_on(Job.document_id, Job.kind))
            .order_by(Job.document_id, Job.kind, Job.id.desc())
        ).all()
        if docs
        else []
    )
    jobs_by_doc: dict[int, dict[str, JobView]] = {}
    for j in latest:
        jobs_by_doc.setdefault(j.document_id, {})[j.kind] = JobView.model_validate(j, from_attributes=True)

    documents = [
        DocumentView(
            id=d.id,
            original_filename=d.original_filename,
            size_bytes=d.size_bytes,
            created_at=d.created_at,
            jobs=jobs_by_doc.get(d.id, {}),
        )
        for d in docs
    ]
    return ClaimView(
        id=claim.id,
        status=claim_status([{k: j.status for k, j in d.jobs.items()} for d in documents]),
        created_at=claim.created_at,
        detail=ClaimDetail(documents=documents),
    )
