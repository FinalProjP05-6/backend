"""Reject uploads that document-ai would refuse anyway (contract input limits).

Error codes mirror document-ai ExtractionError codes so FE sees one vocabulary.
"""

import io
from pathlib import Path

from PIL import Image
from pypdf import PdfReader

from app.config import settings


class UploadRejected(Exception):
    def __init__(self, code: str, message: str, http_status: int) -> None:
        super().__init__(message)
        self.code = code
        self.http_status = http_status


def file_kind(head: bytes) -> str | None:
    if head.startswith(b"%PDF-"):
        return "pdf"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    return None


def check_document(path: Path) -> int:
    """Return the page count, or raise UploadRejected."""
    with path.open("rb") as f:
        kind = file_kind(f.read(8))
    if kind is None:
        raise UploadRejected("UNSUPPORTED_FILE", "PDF, PNG, JPEG 파일만 지원합니다.", 415)
    if kind != "pdf":
        _check_image(path.read_bytes())  # OSError here is ours (saved file unreadable): server error
        return 1
    try:
        reader = PdfReader(path)
        encrypted = reader.is_encrypted
        pages = 0 if encrypted else len(reader.pages)
    except OSError:
        raise  # reading our own saved file failed: a system error, not the user's file
    except Exception:
        # Malformed input can raise more than PdfReadError (LimitReachedError, KeyError,
        # RecursionError, ...). Any parse failure is a bad upload, not a server error.
        raise UploadRejected("INVALID_DOCUMENT", "손상되었거나 해석할 수 없는 파일입니다.", 422) from None
    if encrypted:
        raise UploadRejected("ENCRYPTED_DOCUMENT", "암호화된 문서는 지원하지 않습니다.", 422)
    if not 1 <= pages <= settings.max_upload_pages:
        raise UploadRejected(
            "PAGE_LIMIT_EXCEEDED", f"1~{settings.max_upload_pages}페이지 문서만 받습니다.", 422
        )
    return pages


def _check_image(data: bytes) -> None:
    """Reject a PNG/JPEG that does not decode, e.g. a truncated upload. Without this, document-ai
    reports it as EXTRACTION_FAILED (a retried system error) instead of a bad file.

    PNG: verify() reads every chunk and checks CRCs without decoding pixels.
    JPEG: verify() does not read the compressed data, so decode it instead, at 1/8 scale
    (draft) to keep memory small; a truncated stream still fails."""
    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.format == "JPEG":
                im.draft("RGB", (max(1, im.width // 8), max(1, im.height // 8)))
                im.load()
            else:
                im.verify()
    except Exception:
        # Pillow raises OSError, SyntaxError, UnidentifiedImageError, DecompressionBombError, ...
        # for bad input. The bytes are already in memory, so none of these is a server I/O error.
        raise UploadRejected("INVALID_DOCUMENT", "손상되었거나 해석할 수 없는 파일입니다.", 422) from None
