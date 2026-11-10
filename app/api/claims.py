from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from app.db import get_session
from app.models import Claim, Document, Job

router = APIRouter(prefix="/claims", tags=["claims"])


class ClaimCreated(BaseModel):
    id: int
    status: str


class JobView(BaseModel):
    id: int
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
    job: JobView | None


class ClaimView(BaseModel):
    id: int
    status: str
    created_at: datetime
    documents: list[DocumentView]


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
    # Latest job per document (a document can be re-queued later).
    latest = (
        session.scalars(
            select(Job)
            .where(Job.document_id.in_([d.id for d in docs]))
            .ext(distinct_on(Job.document_id))
            .order_by(Job.document_id, Job.id.desc())
        ).all()
        if docs
        else []
    )
    job_by_doc = {j.document_id: j for j in latest}

    return ClaimView(
        id=claim.id,
        status=claim.status,
        created_at=claim.created_at,
        documents=[
            DocumentView(
                id=d.id,
                original_filename=d.original_filename,
                size_bytes=d.size_bytes,
                created_at=d.created_at,
                job=JobView.model_validate(job_by_doc[d.id], from_attributes=True)
                if d.id in job_by_doc
                else None,
            )
            for d in docs
        ],
    )
