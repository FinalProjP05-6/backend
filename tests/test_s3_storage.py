"""Upload storage on S3 (moto, no AWS account, no key) and the start-up checks of STORAGE_BACKEND.
The local disk path keeps its own tests (test_upload.py, test_worker.py)."""

import base64
import io
import logging
import re
import tempfile

import boto3
import pytest
from botocore import exceptions as bce
from botocore.exceptions import ClientError
from botocore.httpchecksum import Crc32Checksum, StreamingChecksumBody
from botocore.response import StreamingBody
from botocore.retries.standard import ExponentialBackoff
from botocore.stub import Stubber
from moto import mock_aws
from urllib3.exceptions import ProtocolError
from urllib3.exceptions import ReadTimeoutError as URLLib3ReadTimeoutError
from sqlalchemy import func, select

from app import storage
from app.config import settings
from app.db import SessionLocal
from app.deps import get_job_queue
from app.jobs.postgres import PostgresJobQueue
from app.main import app
from app.models import Document, Job
from app.worker import extract
from app.worker.extract_mock import MockExtractor
from tests.conftest import make_pdf
from tests.test_upload import BrokenQueue

BUCKET = "test-bucket"
REGION = "ap-northeast-2"
mock = MockExtractor(sleep=lambda _: None)


@pytest.fixture(autouse=True)
def temp_dir(tmp_path, monkeypatch):
    """Every temporary file (upload body, S3 download) goes here, so tests can see none is left."""
    d = tmp_path / "tmp"
    d.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(d))
    return d


@pytest.fixture(autouse=True)
def no_retry_wait(monkeypatch):
    """botocore's standard retry still runs (3 attempts); only the backoff sleep is skipped."""
    monkeypatch.setattr(ExponentialBackoff, "delay_amount", lambda self, context: 0)


@pytest.fixture
def s3(monkeypatch, tmp_path):
    # moto's documented placeholders, not a key: requests never leave the process. Also keeps the
    # developer's own ~/.aws profile out of the tests.
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    for name in ("AWS_SESSION_TOKEN", "AWS_PROFILE", "AWS_MAX_ATTEMPTS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "no-credentials"))
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "no-config"))
    with mock_aws():
        client = boto3.client("s3", region_name=REGION)
        client.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION})
        yield client


@pytest.fixture
def store(s3, client):
    # Built like in production (its own boto3 client and retry config), inside moto.
    s = storage.S3Storage(bucket=BUCKET, prefix="uploads/", region=REGION)
    app.dependency_overrides[storage.get_storage] = lambda: s
    return s


def _objects(s3) -> list[str]:
    return [o["Key"] for o in s3.list_objects_v2(Bucket=BUCKET).get("Contents", [])]


def _post(client, content, name="a.pdf"):
    claim_id = client.post("/claims").json()["id"]
    return client.post(f"/claims/{claim_id}/documents", files={"file": (name, content, "application/pdf")})


def _doc(document_id) -> Document:
    with SessionLocal() as s:
        return s.get(Document, document_id)


def _job(job_id) -> Job:
    with SessionLocal() as s:
        return s.get(Job, job_id)


# --- upload (api) -------------------------------------------------------------------------------

def test_upload_puts_object_under_prefix_and_stores_relative_key(client, store, s3, temp_dir, tmp_upload_dir):
    pdf = make_pdf()
    r = _post(client, pdf)
    assert r.status_code == 202
    doc = _doc(r.json()["document_id"])
    assert _objects(s3) == ["uploads/" + doc.storage_path]
    assert not doc.storage_path.startswith("uploads/") and doc.storage_path.startswith(f"{doc.claim_id}/")
    assert s3.get_object(Bucket=BUCKET, Key="uploads/" + doc.storage_path)["Body"].read() == pdf
    assert list(temp_dir.iterdir()) == []
    assert not any(p.is_file() for p in tmp_upload_dir.rglob("*"))  # nothing on local disk


def test_too_large_upload_leaves_no_object(client, store, s3, temp_dir, monkeypatch):
    monkeypatch.setattr(settings, "max_upload_bytes", 100)
    r = _post(client, make_pdf() + b"x" * 200)
    assert r.status_code == 413
    assert _objects(s3) == [] and list(temp_dir.iterdir()) == []


def test_rejected_format_leaves_no_object(client, store, s3, temp_dir):
    r = _post(client, b"not a pdf at all")
    assert (r.status_code, r.json()["detail"]["code"]) == (415, "UNSUPPORTED_FILE")
    assert _objects(s3) == [] and list(temp_dir.iterdir()) == []


def test_db_failure_deletes_the_uploaded_object(client, store, s3, temp_dir):
    claim_id = client.post("/claims").json()["id"]
    with SessionLocal() as s:
        before = s.scalar(select(func.count()).select_from(Document))
    app.dependency_overrides[get_job_queue] = lambda: BrokenQueue()
    raw = client.__class__(app, raise_server_exceptions=False)
    r = raw.post(f"/claims/{claim_id}/documents", files={"file": ("a.pdf", make_pdf(), "application/pdf")})
    assert r.status_code == 500
    with SessionLocal() as s:
        assert s.scalar(select(func.count()).select_from(Document)) == before
    assert _objects(s3) == [] and list(temp_dir.iterdir()) == []


# --- failures: original botocore errors from put_object/get_object --------------------------------
# Error responses come from botocore's Stubber (a ClientError with the S3 code and HTTP status, as the
# parser builds it). Connection and timeout errors are raised in before-send, so they go through
# botocore's standard retry first. Body read errors come from a StreamingBody over a broken stream.

def _stub_error(store, op, code, status) -> Stubber:
    stub = Stubber(store._s3)
    stub.add_client_error(op, service_error_code=code, service_message="secret detail", http_status_code=status)
    stub.activate()
    return stub


def _raise_on_send(store, op, error) -> list[int]:
    """Every attempt botocore makes fails with `error`; returns the attempt counter."""
    attempts = []

    def fail(**_):
        attempts.append(1)
        raise error
    store._s3.meta.events.register_first(f"before-send.s3.{op}", fail)  # before moto answers
    return attempts


def _stub_body(store, body, length) -> None:
    stub = Stubber(store._s3)
    stub.add_response("get_object", {"Body": body, "ContentLength": length})
    stub.activate()


class BrokenStream(io.BytesIO):
    """Gives some bytes, then fails the way urllib3 does mid-body."""

    def __init__(self, error):
        super().__init__(b"%PDF-1.4 partial")
        self._error = error

    def read(self, amt=-1):
        if self.tell():
            raise self._error
        return super().read(4)


TRANSIENT_CODES = [("SlowDown", 503), ("Throttling", 400), ("RequestTimeout", 400), ("InternalError", 500),
                   ("ServiceUnavailable", 503)]
CONFIG_CODES = [("AccessDenied", 403), ("NoSuchBucket", 404), ("InvalidAccessKeyId", 403)]
CONNECTION_ERRORS = [
    bce.EndpointConnectionError(endpoint_url="https://s3.example"),
    bce.ConnectTimeoutError(endpoint_url="https://s3.example"),
    bce.ReadTimeoutError(endpoint_url="https://s3.example"),
    bce.ConnectionClosedError(endpoint_url="https://s3.example"),
]
_BAD_CRC32 = base64.b64encode(b"\0\0\0\0").decode()
STREAM_FAILURES = {  # (body, Content-Length): what botocore hands back for a broken download
    "ResponseStreamingError": lambda: (StreamingBody(BrokenStream(ProtocolError("connection broken")), 1000), 1000),
    "ReadTimeoutError": lambda: (StreamingBody(BrokenStream(URLLib3ReadTimeoutError(None, None, "read timed out")), 1000), 1000),
    "IncompleteReadError": lambda: (StreamingBody(io.BytesIO(b"%PDF-1.4 short"), 1000), 1000),  # shorter than Content-Length
    # Full length, but the bytes do not match the checksum S3 sent (damaged in transit).
    "FlexibleChecksumError": lambda: (StreamingChecksumBody(io.BytesIO(make_pdf()), len(make_pdf()), Crc32Checksum(), _BAD_CRC32), len(make_pdf())),
}


def _no_document_saved():
    with SessionLocal() as s:
        return s.scalar(select(func.count()).select_from(Document)) == 0


# upload (api): transient -> 503, refused -> 500; nothing in the DB or the bucket, no temporary file.

@pytest.mark.parametrize(("code", "status"), TRANSIENT_CODES)
def test_put_transient_s3_code_is_503(client, store, s3, temp_dir, code, status, caplog):
    _stub_error(store, "put_object", code, status)
    with caplog.at_level(logging.WARNING):
        r = _post(client, make_pdf())
    assert (r.status_code, r.json()["detail"]["code"]) == (503, "STORAGE_UNAVAILABLE")
    assert _no_document_saved() and _objects(s3) == [] and list(temp_dir.iterdir()) == []
    assert "code=STORAGE_UNAVAILABLE" in caplog.text and "secret detail" not in caplog.text


@pytest.mark.parametrize(("code", "status"), CONFIG_CODES)
def test_put_refused_by_s3_is_500_config_error(client, store, s3, temp_dir, code, status):
    _stub_error(store, "put_object", code, status)
    r = _post(client, make_pdf())
    assert (r.status_code, r.json()["detail"]["code"]) == (500, "STORAGE_CONFIG_ERROR")
    assert _no_document_saved() and _objects(s3) == [] and list(temp_dir.iterdir()) == []


@pytest.mark.parametrize("error", CONNECTION_ERRORS, ids=lambda e: type(e).__name__)
def test_put_connection_error_is_retried_by_botocore_then_503(client, store, s3, temp_dir, error):
    attempts = _raise_on_send(store, "PutObject", error)
    r = _post(client, make_pdf())
    assert (r.status_code, r.json()["detail"]["code"]) == (503, "STORAGE_UNAVAILABLE")
    assert len(attempts) == 3  # botocore standard mode
    assert _no_document_saved() and _objects(s3) == [] and list(temp_dir.iterdir()) == []


class RecordingDelete:
    """Wraps a store; records delete() calls and whether the object was there at that moment."""

    def __init__(self, store, s3):
        self._store, self._s3, self.calls = store, s3, []

    def __getattr__(self, name):
        return getattr(self._store, name)

    def delete(self, key):
        self.calls.append((key, self._store.object_key(key) in _objects(self._s3)))
        self._store.delete(key)


def test_put_whose_response_is_lost_deletes_the_stored_object(client, store, s3, temp_dir):
    # moto stores the object, then the call fails (raised in after-call, once the response is in): S3
    # has the object but the api only sees a connection error.
    def lose_response(**_):
        raise bce.ConnectionClosedError(endpoint_url="https://s3.example")
    store._s3.meta.events.register("after-call.s3.PutObject", lose_response)
    recording = RecordingDelete(store, s3)
    app.dependency_overrides[storage.get_storage] = lambda: recording
    r = _post(client, make_pdf())
    assert (r.status_code, r.json()["detail"]["code"]) == (503, "STORAGE_UNAVAILABLE")
    assert [stored for _, stored in recording.calls] == [True]  # it was there, and was removed
    assert _objects(s3) == [] and _no_document_saved() and list(temp_dir.iterdir()) == []


def test_failed_cleanup_is_ignored_and_logs_only_the_key(client, store, s3, temp_dir, caplog):
    _raise_on_send(store, "PutObject", bce.EndpointConnectionError(endpoint_url="https://s3.example"))
    _raise_on_send(store, "DeleteObject", bce.EndpointConnectionError(endpoint_url="https://s3.example"))
    with caplog.at_level(logging.WARNING):
        r = _post(client, make_pdf(), name="홍길동_납입증명서.pdf")
    assert (r.status_code, r.json()["detail"]["code"]) == (503, "STORAGE_UNAVAILABLE")  # the put error, not the delete's
    line = next(rec.getMessage() for rec in caplog.records if rec.name == "upload")
    assert line.startswith("upload cleanup failed") and line.rsplit("key=", 1)[1].count("/") == 1
    assert "홍길동" not in caplog.text and "납입증명서" not in caplog.text
    assert _no_document_saved() and list(temp_dir.iterdir()) == []


def test_aws_max_attempts_in_the_environment_does_not_change_the_attempts(client, s3, monkeypatch):
    monkeypatch.setenv("AWS_MAX_ATTEMPTS", "1")
    pinned = storage.S3Storage(bucket=BUCKET, prefix="uploads/", region=REGION)
    attempts = _raise_on_send(pinned, "PutObject", bce.EndpointConnectionError(endpoint_url="https://s3.example"))
    app.dependency_overrides[storage.get_storage] = lambda: pinned
    assert _post(client, make_pdf()).status_code == 503
    assert len(attempts) == 3


def test_put_without_credentials_is_config_error(client, store, s3, temp_dir, monkeypatch, caplog):
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.delenv(name)
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")  # no IMDS lookup either
    monkeypatch.setattr(boto3, "DEFAULT_SESSION", None)  # the default session caches credentials
    no_creds = storage.S3Storage(bucket=BUCKET, prefix="uploads/", region=REGION)
    app.dependency_overrides[storage.get_storage] = lambda: no_creds
    with caplog.at_level(logging.WARNING, logger="storage"):
        r = _post(client, make_pdf())
    assert (r.status_code, r.json()["detail"]["code"]) == (500, "STORAGE_CONFIG_ERROR")
    assert "type=NoCredentialsError" in caplog.text
    assert _no_document_saved() and list(temp_dir.iterdir()) == []


def test_logs_have_key_size_and_time_but_no_file_name(client, store, s3, caplog):
    with caplog.at_level(logging.INFO):
        r = _post(client, make_pdf(), name="홍길동_납입증명서.pdf")
    doc = _doc(r.json()["document_id"])
    lines = [rec.getMessage() for rec in caplog.records if rec.name == "storage"]
    assert len(lines) == 1  # one line per stored file
    assert re.fullmatch(rf"storage put backend=s3 key=uploads/{re.escape(doc.storage_path)} size=\d+ ms=\d+", lines[0])
    assert "홍길동" not in caplog.text and "납입증명서" not in caplog.text and ".pdf" not in caplog.text


# --- read (extract-worker) ----------------------------------------------------------------------

def _uploaded(client, store) -> dict:
    r = _post(client, make_pdf())
    assert r.status_code == 202
    return r.json()


def _run_and_get_job(store, up) -> Job:
    assert extract.run_once(PostgresJobQueue(), mock, store=store)
    return _job(up["job_id"])


def test_extract_worker_reads_from_s3_and_removes_its_copy(client, store, s3, temp_dir):
    up = _uploaded(client, store)
    assert _run_and_get_job(store, up).status == "succeeded"
    assert list(temp_dir.iterdir()) == []


def test_missing_object_is_input_file_missing_not_retried(client, store, s3, temp_dir):
    up = _uploaded(client, store)
    s3.delete_object(Bucket=BUCKET, Key="uploads/" + _doc(up["document_id"]).storage_path)  # real NoSuchKey
    job = _run_and_get_job(store, up)
    assert (job.status, job.last_error_code) == ("failed", "INPUT_FILE_MISSING")
    assert list(temp_dir.iterdir()) == []


def test_changed_object_is_sha256_mismatch_not_retried(client, store, s3, temp_dir):
    up = _uploaded(client, store)
    s3.put_object(Bucket=BUCKET, Key="uploads/" + _doc(up["document_id"]).storage_path, Body=make_pdf(2))
    job = _run_and_get_job(store, up)
    assert (job.status, job.last_error_code) == ("failed", "INPUT_SHA256_MISMATCH")
    assert list(temp_dir.iterdir()) == []


@pytest.mark.parametrize(("code", "status"), TRANSIENT_CODES)
def test_get_transient_s3_code_goes_back_to_the_queue(client, store, s3, temp_dir, code, status, caplog):
    up = _uploaded(client, store)
    _stub_error(store, "get_object", code, status)
    with caplog.at_level(logging.WARNING):
        job = _run_and_get_job(store, up)
    assert (job.status, job.last_error_code) == ("queued", "STORAGE_UNAVAILABLE")
    assert list(temp_dir.iterdir()) == [] and "secret detail" not in caplog.text


@pytest.mark.parametrize(("code", "status"), [("NoSuchKey", 404)])
def test_get_no_such_key_is_input_file_missing(client, store, s3, temp_dir, code, status):
    up = _uploaded(client, store)
    _stub_error(store, "get_object", code, status)
    job = _run_and_get_job(store, up)
    assert (job.status, job.last_error_code) == ("failed", "INPUT_FILE_MISSING")
    assert list(temp_dir.iterdir()) == []


@pytest.mark.parametrize(("code", "status"), CONFIG_CODES)
def test_get_refused_by_s3_is_config_error_not_retried(client, store, s3, temp_dir, code, status):
    up = _uploaded(client, store)
    _stub_error(store, "get_object", code, status)
    job = _run_and_get_job(store, up)
    assert (job.status, job.last_error_code) == ("failed", "STORAGE_CONFIG_ERROR")
    assert list(temp_dir.iterdir()) == []


@pytest.mark.parametrize("error", CONNECTION_ERRORS, ids=lambda e: type(e).__name__)
def test_get_connection_error_is_retried_by_botocore_then_queued(client, store, s3, temp_dir, error):
    up = _uploaded(client, store)
    attempts = _raise_on_send(store, "GetObject", error)
    job = _run_and_get_job(store, up)
    assert len(attempts) == 3  # botocore standard mode
    assert (job.status, job.last_error_code) == ("queued", "STORAGE_UNAVAILABLE")
    assert list(temp_dir.iterdir()) == []


@pytest.mark.parametrize("name", STREAM_FAILURES)
def test_get_body_read_failure_goes_back_to_the_queue(client, store, s3, temp_dir, name, caplog):
    up = _uploaded(client, store)
    _stub_body(store, *STREAM_FAILURES[name]())
    with caplog.at_level(logging.WARNING, logger="storage"):
        job = _run_and_get_job(store, up)
    assert f"type={name}" in caplog.text  # the original botocore exception, not a wrapper
    assert (job.status, job.last_error_code) == ("queued", "STORAGE_UNAVAILABLE")
    assert list(temp_dir.iterdir()) == []  # the partial download is removed


def _client_error(code, status):
    return ClientError({"Error": {"Code": code, "Message": "secret detail"},
                        "ResponseMetadata": {"HTTPStatusCode": status}}, "op")


@pytest.mark.parametrize(("error", "kind"), [
    (_client_error("NoSuchKey", 404), storage.StorageObjectMissing),
    (_client_error("SlowDown", 503), storage.StorageUnavailable),
    (_client_error("Throttling", 400), storage.StorageUnavailable),
    (_client_error("RequestTimeout", 400), storage.StorageUnavailable),
    (_client_error("TooManyRequestsException", 429), storage.StorageUnavailable),
    (_client_error("", 502), storage.StorageUnavailable),
    (_client_error("AccessDenied", 403), storage.StorageConfigError),
    (_client_error("NoSuchBucket", 404), storage.StorageConfigError),
    (_client_error("404", 404), storage.StorageConfigError),  # HEAD-style 404 is not used (get_object only)
    *[(e, storage.StorageUnavailable) for e in CONNECTION_ERRORS],
    (bce.SSLError(endpoint_url="x", error="x"), storage.StorageUnavailable),
    (bce.ResponseStreamingError(error="x"), storage.StorageUnavailable),
    (bce.IncompleteReadError(actual_bytes=1, expected_bytes=2), storage.StorageUnavailable),
    (bce.NoCredentialsError(), storage.StorageConfigError),
])
def test_s3_error_classification(error, kind):
    got = storage.classify_s3_error(error)
    assert type(got) is kind
    assert "secret detail" not in str(got)


# --- start-up settings --------------------------------------------------------------------------

def test_s3_without_bucket_refuses_to_start(monkeypatch):
    monkeypatch.setattr(settings, "storage_backend", "s3")
    monkeypatch.setattr(settings, "s3_bucket", None)
    with pytest.raises(storage.StorageConfigError, match="S3_BUCKET"):
        storage.get_storage()


def test_local_inside_kubernetes_refuses_to_start(monkeypatch):
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.0.0.1")
    with pytest.raises(storage.StorageConfigError, match="ALLOW_LOCAL_STORAGE_IN_CLUSTER"):
        storage.get_storage()
    monkeypatch.setattr(settings, "allow_local_storage_in_cluster", True)
    assert storage.get_storage().name == "local"


def test_s3_inside_kubernetes_is_fine(monkeypatch, s3):  # s3: moto and no ~/.aws while the client is built
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.0.0.1")
    monkeypatch.setattr(settings, "storage_backend", "s3")
    monkeypatch.setattr(settings, "s3_bucket", BUCKET)
    monkeypatch.setattr(settings, "aws_region", REGION)
    storage._build.cache_clear()
    try:
        s = storage.get_storage()
        assert (s.name, s.bucket, s.object_key("1/abc")) == ("s3", BUCKET, "uploads/1/abc")
    finally:
        storage._build.cache_clear()


def test_default_is_local_without_any_setting():
    assert type(settings).model_fields["storage_backend"].default == "local"
    assert storage.get_storage().name == "local"


def test_api_does_not_start_with_a_wrong_storage_setting(monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.0.0.1")
    with pytest.raises(storage.StorageConfigError):
        with TestClient(app):
            pass


def test_extract_worker_exits_before_claiming_with_a_wrong_storage_setting(monkeypatch, caplog):
    claimed = []
    monkeypatch.setattr(settings, "storage_backend", "s3")
    monkeypatch.setattr(settings, "s3_bucket", None)
    monkeypatch.setattr(extract, "get_job_queue", lambda: claimed.append(1))
    with caplog.at_level(logging.ERROR), pytest.raises(SystemExit) as e:
        extract.main()
    assert e.value.code == 2 and claimed == [] and "STORAGE_CONFIG_ERROR" in caplog.text


@pytest.mark.parametrize("key", ["", "/abs", "a/../b", "a//b", "./a"])
def test_bad_keys_are_refused(key):
    with pytest.raises(storage.StorageConfigError):
        storage.S3Storage(bucket=BUCKET, client=object()).object_key(key)


# --- local disk: same temporary-file guarantees -------------------------------------------------

def test_local_upload_and_rejection_leave_no_temporary_file(client, temp_dir, tmp_upload_dir):
    r = _post(client, make_pdf())
    assert r.status_code == 202
    assert (tmp_upload_dir / _doc(r.json()["document_id"]).storage_path).is_file()
    assert _post(client, b"not a pdf").status_code == 415
    assert list(temp_dir.iterdir()) == []
    assert extract.run_once(PostgresJobQueue(), mock)  # local read uses the stored file, no copy
    assert _job(r.json()["job_id"]).status == "succeeded" and list(temp_dir.iterdir()) == []
