from fastapi import APIRouter, Depends, HTTPException, UploadFile, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app import storage
from app.upload_rules import UploadRejected, check_document
from app.config import settings
from app.db import get_session
from app.deps import get_job_queue
from app.jobs import kinds
from app.jobs.base import JobQueue
from app.models import Claim, Document

router = APIRouter(prefix="/claims/{claim_id}/documents", tags=["documents"])


class DocumentAccepted(BaseModel):
    document_id: int
    job_id: int
    sha256: str
    size_bytes: int


@router.post("", status_code=status.HTTP_202_ACCEPTED, response_model=DocumentAccepted)
def upload_document(
    claim_id: int,
    file: UploadFile,
    session: Session = Depends(get_session),
    queue: JobQueue = Depends(get_job_queue),
) -> DocumentAccepted:
    if session.get(Claim, claim_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "claim not found")
    # get() opened a transaction; end it so no transaction is held during file I/O.
    session.rollback()

    try:
        rel, size, sha = storage.save_upload(file.file, claim_id)
    except storage.FileTooLarge:
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE,
            {"code": "FILE_TOO_LARGE", "message": "파일 크기 제한(12MiB)을 초과했습니다."},
        )
    try:
        check_document(settings.upload_dir / rel)
    except UploadRejected as e:
        storage.delete(rel)
        raise HTTPException(e.http_status, {"code": e.code, "message": str(e)}) from None
    except BaseException:
        storage.delete(rel)
        raise

    try:
        doc = Document(
            claim_id=claim_id,
            original_filename=file.filename or "",
            content_type=file.content_type or "application/octet-stream",
            size_bytes=size,
            sha256=sha,
            storage_path=rel,
        )
        session.add(doc)
        session.flush()
        job_id = queue.enqueue(session, kind=kinds.EXTRACT, document_id=doc.id, input_sha256=sha)
        session.commit()
    except BaseException:
        session.rollback()
        storage.delete(rel)
        raise

    return DocumentAccepted(document_id=doc.id, job_id=job_id, sha256=sha, size_bytes=size)
