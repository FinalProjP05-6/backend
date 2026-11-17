import logging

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
log = logging.getLogger("upload")


class DocumentAccepted(BaseModel):
    document_id: int
    job_id: int
    sha256: str
    size_bytes: int


def _discard(store: storage.Storage, key: str) -> None:
    """Best-effort removal of an object no Document points to. A failure is only logged (key only):
    the error the caller sees is the original one."""
    try:
        store.delete(key)
    except storage.StorageError:
        log.warning("upload cleanup failed, object may be left key=%s", key)


def _storage_failed(e: storage.StorageError) -> HTTPException:
    # Not the applicant's fault. Transient (retry the upload later) vs configuration (operators).
    if isinstance(e, storage.StorageUnavailable):
        return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                             {"code": e.code, "message": "파일 저장소에 일시적으로 연결할 수 없습니다. 잠시 후 다시 올려 주세요."})
    return HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR,
                         {"code": e.code, "message": "파일 저장소 설정을 확인해야 합니다."})


@router.post("", status_code=status.HTTP_202_ACCEPTED, response_model=DocumentAccepted)
def upload_document(
    claim_id: int,
    file: UploadFile,
    session: Session = Depends(get_session),
    queue: JobQueue = Depends(get_job_queue),
    store: storage.Storage = Depends(storage.get_storage),
) -> DocumentAccepted:
    if session.get(Claim, claim_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "claim not found")
    # get() opened a transaction; end it so no transaction is held during file I/O (temp file, S3).
    session.rollback()

    # Temporary file -> size limit and sha256 -> content check -> storage -> DB. The temporary file
    # is removed whatever happens; the stored object if the put or the DB step fails (S3 can store
    # the object and then lose the response, so a failed put may still have left it).
    try:
        received = storage.receive_upload(file.file, max_bytes=settings.max_upload_bytes)
    except storage.FileTooLarge:
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE,
            {"code": "FILE_TOO_LARGE", "message": "파일 크기 제한(12MiB)을 초과했습니다."},
        )
    key = storage.new_key(claim_id)
    try:
        try:
            check_document(received.path)
        except UploadRejected as e:
            raise HTTPException(e.http_status, {"code": e.code, "message": str(e)}) from None
        try:
            store.put(received.path, key)
        except storage.StorageError as e:
            _discard(store, key)
            raise _storage_failed(e) from None
    finally:
        received.path.unlink(missing_ok=True)

    try:
        doc = Document(
            claim_id=claim_id,
            original_filename=file.filename or "",
            content_type=file.content_type or "application/octet-stream",
            size_bytes=received.size,
            sha256=received.sha256,
            storage_path=key,
        )
        session.add(doc)
        session.flush()
        job_id = queue.enqueue(session, kind=kinds.EXTRACT, document_id=doc.id, input_sha256=received.sha256)
        session.commit()
    except BaseException:
        session.rollback()
        _discard(store, key)
        raise

    return DocumentAccepted(document_id=doc.id, job_id=job_id, sha256=received.sha256, size_bytes=received.size)
