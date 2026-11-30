import hashlib
import logging
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Response, UploadFile, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app import storage
from app.api.demo_actor import DemoActor, allow, visible_claim
from app.upload_rules import UploadRejected, check_document, file_kind
from app.config import settings
from app.db import get_session
from app.deps import get_job_queue
from app.jobs import kinds
from app.jobs.base import JobQueue
from app.models import Document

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
    actor: DemoActor | None = Depends(allow("applicant")),
) -> DocumentAccepted:
    visible_claim(session, claim_id, actor)  # 404 for an unknown claim or another applicant's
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


_MEDIA_TYPES = {"pdf": "application/pdf", "png": "image/png", "jpeg": "image/jpeg"}


@router.get("/{document_id}/file", response_class=Response,
            responses={200: {"content": {t: {} for t in _MEDIA_TYPES.values()}}})
def download_document(
    claim_id: int,
    document_id: int,
    session: Session = Depends(get_session),
    store: storage.Storage = Depends(storage.get_storage),
    actor: DemoActor | None = Depends(allow("applicant", "hr")),
) -> Response:
    """The uploaded file exactly as stored, for HR to open next to the reading result (an applicant
    only for their own claim, demo roles #60). The media type comes from the file's own bytes
    (PDF/PNG/JPEG, the only kinds upload accepts), not from the client's content_type at upload."""
    visible_claim(session, claim_id, actor)
    doc = session.get(Document, document_id)
    if doc is None or doc.claim_id != claim_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found")
    key, sha256, filename = doc.storage_path, doc.sha256, doc.original_filename
    # End the read transaction before the storage I/O (S3 download).
    session.rollback()

    try:
        with store.local_copy(key) as path:
            data = path.read_bytes()  # at most MAX_UPLOAD_BYTES (12 MiB)
    except storage.StorageObjectMissing:
        log.warning("stored file missing document_id=%s", document_id)
        raise HTTPException(status.HTTP_404_NOT_FOUND, {"code": "STORED_FILE_MISSING", "message": "저장된 원본을 찾을 수 없습니다."})
    except storage.StorageError as e:
        raise _storage_failed(e) from None
    if hashlib.sha256(data).hexdigest() != sha256:
        # The submitted file is never replaced; a different object means the store was changed outside BE.
        log.error("stored file hash mismatch document_id=%s", document_id)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR,
                            {"code": "STORED_FILE_MISMATCH", "message": "저장된 원본이 제출 당시와 다릅니다."})
    media_type = _MEDIA_TYPES.get(file_kind(data[:8]) or "", "application/octet-stream")
    return Response(data, media_type=media_type, headers={
        # inline: the browser shows PDF/images; filename* keeps Korean names (RFC 5987).
        "Content-Disposition": f"inline; filename*=UTF-8''{quote(filename or f'document-{document_id}', safe='')}",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store",
    })
