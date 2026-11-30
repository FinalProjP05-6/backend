"""Where uploaded files live: local disk or S3, chosen by STORAGE_BACKEND (never by guessing).

Business code (app/api/documents.py, app/worker/extract.py) uses only the Storage interface and the
helpers here; no boto3 call or path joining appears there. Keys are relative, `<claim_id>/<uuid>`, and
are what Document.storage_path stores. S3Storage puts S3_PREFIX in front; LocalStorage resolves them
under UPLOAD_DIR.

Credentials: S3Storage uses boto3's default credential chain. On the cluster that is IRSA (the
ServiceAccount injects them); no access key is read from settings, code or examples.
Logs carry the object key and size only: no file name, URL or credential.
"""

import hashlib
import logging
import os
import shutil
import tempfile
import time
import uuid
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Protocol

from app import error_codes
from app.config import settings

log = logging.getLogger("storage")

CHUNK = 1024 * 1024


class FileTooLarge(Exception):
    pass


class StorageError(Exception):
    """A storage operation failed. `code` is an app.error_codes code; the message is ours, never a
    provider message (it can contain the bucket, key or request details)."""

    code = error_codes.STORAGE_CONFIG_ERROR


class StorageObjectMissing(StorageError):
    code = error_codes.INPUT_FILE_MISSING


class StorageUnavailable(StorageError):
    """Connection, timeout, 5xx or throttling: worth retrying later."""

    code = error_codes.STORAGE_UNAVAILABLE


class StorageConfigError(StorageError):
    """Wrong settings or no access (no bucket, denied, no credentials). Retrying does not help."""

    code = error_codes.STORAGE_CONFIG_ERROR


class Storage(Protocol):
    name: str

    def put(self, src: Path, key: str) -> None:
        """Store the file at `src` under `key`. `src` may be moved or left; the caller deletes it."""
        ...

    def local_copy(self, key: str) -> AbstractContextManager[Path]:
        """A local path with the object's bytes for the duration of the block. Raises
        StorageObjectMissing if there is no such object. Any temporary file is removed afterwards."""
        ...

    def delete(self, key: str) -> None:
        """Remove the object; no error if it is already gone."""
        ...


def _check_key(key: str) -> PurePosixPath:
    p = PurePosixPath(key)
    if not key or p.is_absolute() or any(part in ("", ".", "..") for part in key.split("/")):
        raise StorageConfigError("invalid storage key")
    return p


def _log_put(backend: str, key: str, size: int, started: float) -> None:
    """One INFO line per stored file: the object key, size and how long the store took, nothing else
    (no file name, no URL, no credential). `started` is a time.perf_counter() value."""
    log.info("storage put backend=%s key=%s size=%d ms=%d", backend, key, size, (time.perf_counter() - started) * 1000)


def new_key(claim_id: int) -> str:
    return f"{claim_id}/{uuid.uuid4().hex}"


@dataclass(frozen=True)
class ReceivedFile:
    path: Path
    size: int
    sha256: str


def receive_upload(src: BinaryIO, *, max_bytes: int) -> ReceivedFile:
    """Stream the request body into a temporary file, with the size limit and sha256.
    The caller deletes `path` (also on success). Raises FileTooLarge; nothing is left behind then."""
    fd, name = tempfile.mkstemp(prefix="upload-")
    path = Path(name)
    digest = hashlib.sha256()
    size = 0
    try:
        with os.fdopen(fd, "wb") as out:
            while chunk := src.read(CHUNK):
                size += len(chunk)
                if size > max_bytes:
                    raise FileTooLarge
                digest.update(chunk)
                out.write(chunk)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return ReceivedFile(path, size, digest.hexdigest())


class LocalStorage:
    """Files under UPLOAD_DIR (read at call time, so tests can point it elsewhere). Local and CI default."""

    name = "local"

    def _path(self, key: str) -> Path:
        return settings.upload_dir / _check_key(key)

    def put(self, src: Path, key: str) -> None:
        dest = self._path(key)
        size, started = src.stat().st_size, time.perf_counter()
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(src, dest)
        _log_put(self.name, key, size, started)

    @contextmanager
    def local_copy(self, key: str) -> Iterator[Path]:
        path = self._path(key)
        if not path.is_file():
            raise StorageObjectMissing("object not found")
        yield path  # the stored file itself: nothing to clean up

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)


# S3 error codes (botocore ClientError Error.Code) that mean "try again later".
_S3_TRANSIENT_CODES = frozenset({
    "Throttling", "ThrottlingException", "SlowDown", "RequestLimitExceeded", "RequestThrottled",
    "TooManyRequestsException", "ProvisionedThroughputExceededException", "RequestTimeout",
    "RequestTimeTooSkewed", "InternalError", "ServiceUnavailable",
})
_S3_MISSING_CODES = frozenset({"NoSuchKey"})


def classify_s3_error(e: Exception) -> StorageError:
    """botocore exception -> StorageError. Only the class is kept, not the provider's message.

    S3Storage calls put_object/get_object directly (no s3transfer), so these are the original botocore
    exceptions, raised after botocore's own retries."""
    from botocore import exceptions as bce

    if isinstance(e, bce.ClientError):
        code = str(e.response.get("Error", {}).get("Code", ""))
        status = e.response.get("ResponseMetadata", {}).get("HTTPStatusCode") or 0
        if code in _S3_MISSING_CODES:
            return StorageObjectMissing("object not found")
        if code in _S3_TRANSIENT_CODES or status >= 500 or status == 429:
            return StorageUnavailable(f"s3 temporarily unavailable ({code or status})")
        return StorageConfigError(f"s3 request refused ({code or status})")
    # ConnectionError: endpoint, connect timeout, proxy, TLS. HTTPClientError: read timeout, connection
    # closed, and ResponseStreamingError while reading the body. IncompleteReadError: body shorter
    # than Content-Length. FlexibleChecksumError: the bytes received do not match the checksum S3 sent
    # for them, i.e. damaged in transit (a changed stored object has a matching new checksum and is
    # caught later as INPUT_SHA256_MISMATCH).
    if isinstance(e, (bce.ConnectionError, bce.HTTPClientError, bce.IncompleteReadError,
                      bce.FlexibleChecksumError)):
        return StorageUnavailable(f"s3 not reachable ({type(e).__name__})")
    if isinstance(e, bce.NoCredentialsError):
        return StorageConfigError("no AWS credentials (IRSA ServiceAccount missing?)")
    return StorageConfigError(f"s3 error ({type(e).__name__})")


class S3Storage:
    name = "s3"

    def __init__(self, *, bucket: str, prefix: str = "", region: str | None = None, client=None) -> None:
        if not bucket:
            raise StorageConfigError("S3_BUCKET is not set")
        self.bucket = bucket
        self.prefix = prefix.strip("/") + "/" if prefix.strip("/") else ""
        if client is None:
            import boto3
            from botocore.config import Config

            # Default credential chain only (IRSA on the cluster). botocore's standard retry mode
            # retries transient errors itself; what still fails goes to the job queue's retry. The 3
            # attempts are fixed here so an AWS_MAX_ATTEMPTS in the environment does not change them.
            client = boto3.client("s3", region_name=region, config=Config(
                retries={"mode": "standard", "total_max_attempts": 3}, connect_timeout=5, read_timeout=30))
        self._s3 = client

    def object_key(self, key: str) -> str:
        return self.prefix + str(_check_key(key))

    # Files are at most MAX_UPLOAD_BYTES (12 MiB), so one put_object/get_object is enough. s3transfer
    # (upload_file/download_file) would wrap the botocore error (S3UploadFailedError,
    # RetriesExceededError) and hide what kind of failure it was.

    def put(self, src: Path, key: str) -> None:
        obj = self.object_key(key)
        size, started = src.stat().st_size, time.perf_counter()
        try:
            with src.open("rb") as body:
                self._s3.put_object(Bucket=self.bucket, Key=obj, Body=body, ContentLength=size)
        except Exception as e:
            raise _classified(e, "put", obj) from None
        _log_put(self.name, obj, size, started)

    @contextmanager
    def local_copy(self, key: str) -> Iterator[Path]:
        obj = self.object_key(key)
        fd, name = tempfile.mkstemp(prefix="input-")
        os.close(fd)
        path = Path(name)
        try:
            try:
                self._download(obj, path)
            except Exception as e:
                raise _classified(e, "get", obj) from None
            yield path
        finally:
            path.unlink(missing_ok=True)

    def _download(self, obj: str, path: Path) -> None:
        # botocore retries the request; an error while reading the body (after the response arrived)
        # is not retried here and goes to the job queue's retry.
        body = self._s3.get_object(Bucket=self.bucket, Key=obj)["Body"]
        try:
            with path.open("wb") as out:
                while chunk := body.read(CHUNK):
                    out.write(chunk)
        finally:
            body.close()

    def delete(self, key: str) -> None:
        obj = self.object_key(key)
        try:
            self._s3.delete_object(Bucket=self.bucket, Key=obj)
        except Exception as e:
            raise _classified(e, "delete", obj) from None


def _classified(e: Exception, op: str, obj: str) -> StorageError:
    if isinstance(e, StorageError):
        return e
    err = classify_s3_error(e)
    log.warning("storage %s failed backend=s3 key=%s code=%s type=%s", op, obj, err.code, type(e).__name__)
    return err


def check_settings() -> None:
    """Refuse a wrong combination at start (api startup, extract-worker before its first claim)."""
    if settings.storage_backend == "s3" and not settings.s3_bucket:
        raise StorageConfigError("STORAGE_BACKEND=s3 needs S3_BUCKET")
    if (settings.storage_backend == "local" and os.environ.get("KUBERNETES_SERVICE_HOST")
            and not settings.allow_local_storage_in_cluster):
        # Pod disks are not shared between Pods and vanish on restart: uploads would be lost silently.
        raise StorageConfigError(
            "STORAGE_BACKEND=local inside Kubernetes; set STORAGE_BACKEND=s3 (or "
            "ALLOW_LOCAL_STORAGE_IN_CLUSTER=true to allow it on purpose)")


@lru_cache(maxsize=1)
def _build(backend: str, bucket: str | None, prefix: str, region: str | None) -> Storage:
    if backend == "s3":
        return S3Storage(bucket=bucket or "", prefix=prefix, region=region)
    return LocalStorage()


def get_storage() -> Storage:
    """The configured storage (FastAPI dependency and worker default). Validates the settings first."""
    check_settings()
    return _build(settings.storage_backend, settings.s3_bucket, settings.s3_prefix, settings.aws_region)
