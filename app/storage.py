import hashlib
import uuid
from pathlib import Path
from typing import BinaryIO

from app.config import settings

CHUNK = 1024 * 1024


class FileTooLarge(Exception):
    pass


def save_upload(src: BinaryIO, claim_id: int) -> tuple[str, int, str]:
    """Stream to disk. Returns (relative path, size, sha256)."""
    rel = Path(str(claim_id)) / uuid.uuid4().hex
    dest = settings.upload_dir / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    size = 0
    try:
        with dest.open("wb") as out:
            while chunk := src.read(CHUNK):
                size += len(chunk)
                if size > settings.max_upload_bytes:
                    raise FileTooLarge
                digest.update(chunk)
                out.write(chunk)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    return str(rel), size, digest.hexdigest()


def delete(rel: str) -> None:
    (settings.upload_dir / rel).unlink(missing_ok=True)
