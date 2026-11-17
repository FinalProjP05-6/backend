"""Upload storage on S3 (moto, no AWS account, no key) and the start-up checks of STORAGE_BACKEND.
The local disk path keeps its own tests (test_upload.py, test_worker.py)."""

import logging
import tempfile

import boto3
import pytest
from botocore.exceptions import ClientError, EndpointConnectionError, NoCredentialsError, ReadTimeoutError
from moto import mock_aws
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


@pytest.fixture
def s3(monkeypatch, tmp_path):
    # moto's documented placeholders, not a key: requests never leave the process. Also keeps the
    # developer's own ~/.aws profile out of the tests.
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    for name in ("AWS_SESSION_TOKEN", "AWS_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "no-credentials"))
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "no-config"))
    with mock_aws():
        client = boto3.client("s3", region_name=REGION)
        client.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION})
        yield client


@pytest.fixture
def store(s3, client):
    s = storage.S3Storage(bucket=BUCKET, prefix="uploads/", client=s3)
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


class FlakyS3:
    """Delegates to the moto client, failing the chosen operations with the given error."""

    def __init__(self, real, fail: dict[str, Exception]):
        self._real, self._fail = real, fail

    def __getattr__(self, name):
        if name in self._fail:
            def raise_(*a, **k):
                raise self._fail[name]
            return raise_
        return getattr(self._real, name)


def _client_error(code, status):
    return ClientError({"Error": {"Code": code, "Message": "secret detail"},
                        "ResponseMetadata": {"HTTPStatusCode": status}}, "op")


def test_transient_put_failure_is_503_and_saves_nothing(client, s3, temp_dir):
    flaky = storage.S3Storage(bucket=BUCKET, prefix="uploads/", client=FlakyS3(s3, {"upload_file": _client_error("SlowDown", 503)}))
    app.dependency_overrides[storage.get_storage] = lambda: flaky
    r = _post(client, make_pdf())
    assert (r.status_code, r.json()["detail"]["code"]) == (503, "STORAGE_UNAVAILABLE")
    with SessionLocal() as s:
        assert s.scalar(select(func.count()).select_from(Document)) == 0
    assert list(temp_dir.iterdir()) == []


def test_logs_have_key_and_size_but_no_file_name(client, store, s3, caplog):
    with caplog.at_level(logging.INFO, logger="storage"):
        r = _post(client, make_pdf(), name="홍길동_납입증명서.pdf")
    doc = _doc(r.json()["document_id"])
    assert f"key=uploads/{doc.storage_path}" in caplog.text and "size=" in caplog.text
    assert "홍길동" not in caplog.text and "납입증명서" not in caplog.text


# --- read (extract-worker) ----------------------------------------------------------------------

def _uploaded(client, store) -> dict:
    r = _post(client, make_pdf())
    assert r.status_code == 202
    return r.json()


def test_extract_worker_reads_from_s3_and_removes_its_copy(client, store, s3, temp_dir):
    up = _uploaded(client, store)
    assert extract.run_once(PostgresJobQueue(), mock, store=store)
    assert _job(up["job_id"]).status == "succeeded"
    assert list(temp_dir.iterdir()) == []


def test_missing_object_is_input_file_missing_not_retried(client, store, s3, temp_dir):
    up = _uploaded(client, store)
    s3.delete_object(Bucket=BUCKET, Key="uploads/" + _doc(up["document_id"]).storage_path)
    assert extract.run_once(PostgresJobQueue(), mock, store=store)
    job = _job(up["job_id"])
    assert (job.status, job.last_error_code) == ("failed", "INPUT_FILE_MISSING")
    assert list(temp_dir.iterdir()) == []


def test_changed_object_is_sha256_mismatch_not_retried(client, store, s3, temp_dir):
    up = _uploaded(client, store)
    s3.put_object(Bucket=BUCKET, Key="uploads/" + _doc(up["document_id"]).storage_path, Body=make_pdf(2))
    assert extract.run_once(PostgresJobQueue(), mock, store=store)
    job = _job(up["job_id"])
    assert (job.status, job.last_error_code) == ("failed", "INPUT_SHA256_MISMATCH")
    assert list(temp_dir.iterdir()) == []


@pytest.mark.parametrize("error", [
    EndpointConnectionError(endpoint_url="https://s3.example"),
    ReadTimeoutError(endpoint_url="https://s3.example"),
    _client_error("SlowDown", 503),
    _client_error("InternalError", 500),
    _client_error("Throttling", 400),
])
def test_transient_download_failure_is_retried(client, store, s3, temp_dir, error, caplog):
    up = _uploaded(client, store)
    flaky = storage.S3Storage(bucket=BUCKET, prefix="uploads/", client=FlakyS3(s3, {"download_file": error}))
    with caplog.at_level(logging.WARNING):
        assert extract.run_once(PostgresJobQueue(), mock, store=flaky)
    job = _job(up["job_id"])
    assert (job.status, job.last_error_code) == ("queued", "STORAGE_UNAVAILABLE")  # back in the queue
    assert list(temp_dir.iterdir()) == [] and "secret detail" not in caplog.text


def test_access_denied_is_a_config_error_not_retried(client, store, s3):
    up = _uploaded(client, store)
    flaky = storage.S3Storage(bucket=BUCKET, prefix="uploads/", client=FlakyS3(s3, {"download_file": _client_error("AccessDenied", 403)}))
    assert extract.run_once(PostgresJobQueue(), mock, store=flaky)
    job = _job(up["job_id"])
    assert (job.status, job.last_error_code) == ("failed", "STORAGE_CONFIG_ERROR")


@pytest.mark.parametrize(("error", "kind"), [
    (_client_error("NoSuchKey", 404), storage.StorageObjectMissing),
    (_client_error("404", 404), storage.StorageObjectMissing),
    (_client_error("SlowDown", 503), storage.StorageUnavailable),
    (_client_error("ServiceUnavailable", 503), storage.StorageUnavailable),
    (_client_error("RequestTimeout", 400), storage.StorageUnavailable),
    (_client_error("TooManyRequestsException", 429), storage.StorageUnavailable),
    (_client_error("AccessDenied", 403), storage.StorageConfigError),
    (_client_error("NoSuchBucket", 404), storage.StorageConfigError),
    (EndpointConnectionError(endpoint_url="x"), storage.StorageUnavailable),
    (NoCredentialsError(), storage.StorageConfigError),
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


def test_s3_inside_kubernetes_is_fine(monkeypatch):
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
