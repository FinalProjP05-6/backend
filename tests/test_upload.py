import pytest
from pypdf.errors import LimitReachedError
from sqlalchemy import func, select

from app import upload_rules
from app.api import documents as documents_api

from app.config import settings
from app.db import SessionLocal
from app.deps import get_job_queue
from app.main import app
from app.models import Document, Job
from tests.conftest import make_image, make_pdf

PNG = make_image("PNG")
JPEG = make_image("JPEG")


def _new_claim(client) -> int:
    return client.post("/claims").json()["id"]


def _post(client, claim_id, content, name="a.pdf"):
    return client.post(f"/claims/{claim_id}/documents", files={"file": (name, content, "application/octet-stream")})


def test_upload_creates_document_and_job(client, tmp_upload_dir):
    pdf = make_pdf()
    r = _post(client, _new_claim(client), pdf)
    assert r.status_code == 202
    body = r.json()
    with SessionLocal() as s:
        doc = s.get(Document, body["document_id"])
        job = s.get(Job, body["job_id"])
    assert (tmp_upload_dir / doc.storage_path).read_bytes() == pdf
    assert job.document_id == doc.id and job.status == "queued"
    assert job.input_sha256 == doc.sha256


@pytest.mark.parametrize(
    ("content", "status", "code"),
    [
        (make_pdf(4), 422, "PAGE_LIMIT_EXCEEDED"),
        (b"hello", 415, "UNSUPPORTED_FILE"),
        (b"%PDF-1.4 broken", 422, "INVALID_DOCUMENT"),
        # Images with a valid signature that do not decode: rejected here, never queued.
        (PNG[: len(PNG) // 2], 422, "INVALID_DOCUMENT"),
        (b"\x89PNG\r\n\x1a\n" + b"\x00" * 16, 422, "INVALID_DOCUMENT"),
        (JPEG[: len(JPEG) // 2], 422, "INVALID_DOCUMENT"),
    ],
)
def test_upload_rejects_input_outside_contract_limits(client, tmp_upload_dir, content, status, code):
    r = _post(client, _new_claim(client), content)
    assert r.status_code == status
    assert r.json()["detail"]["code"] == code
    assert not any(p.is_file() for p in tmp_upload_dir.rglob("*"))
    with SessionLocal() as s:  # rejected before any document row or job is created
        assert s.scalar(select(func.count()).select_from(Job)) == 0
        assert s.scalar(select(func.count()).select_from(Document)) == 0


def test_upload_accepts_three_pages_and_png(client):
    claim_id = _new_claim(client)
    assert _post(client, claim_id, make_pdf(3)).status_code == 202
    assert _post(client, claim_id, PNG, "a.png").status_code == 202
    assert _post(client, claim_id, JPEG, "a.jpg").status_code == 202


def test_upload_rejects_file_over_size_limit(client, monkeypatch, tmp_upload_dir):
    monkeypatch.setattr(settings, "max_upload_bytes", 100)
    r = _post(client, _new_claim(client), make_pdf())
    assert r.status_code == 413
    assert r.json()["detail"]["code"] == "FILE_TOO_LARGE"
    assert not any(p.is_file() for p in tmp_upload_dir.rglob("*"))


class BrokenQueue:
    def enqueue(self, session, **kw):
        raise RuntimeError("enqueue failed")


def test_enqueue_failure_rolls_back_document_and_file(client, tmp_upload_dir):
    claim_id = _new_claim(client)
    with SessionLocal() as s:
        before = s.scalar(select(func.count()).select_from(Document))
    app.dependency_overrides[get_job_queue] = lambda: BrokenQueue()
    client_raise = client.__class__(app, raise_server_exceptions=False)
    r = _post(client_raise, claim_id, make_pdf())
    assert r.status_code == 500
    with SessionLocal() as s:
        after = s.scalar(select(func.count()).select_from(Document))
    assert after == before
    assert not any(p.is_file() for p in tmp_upload_dir.rglob("*"))


@pytest.mark.parametrize("exc", [LimitReachedError("too deep"), KeyError("/Root"), RecursionError()])
def test_unexpected_pdf_parse_errors_are_invalid_document(client, monkeypatch, tmp_upload_dir, exc):
    def broken_reader(path):
        raise exc

    monkeypatch.setattr(upload_rules, "PdfReader", broken_reader)
    r = _post(client, _new_claim(client), make_pdf())
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "INVALID_DOCUMENT"
    assert not any(p.is_file() for p in tmp_upload_dir.rglob("*"))


def test_os_error_while_reading_pdf_is_server_error(client, monkeypatch, tmp_upload_dir):
    def unreadable(path):
        raise OSError("I/O error")

    monkeypatch.setattr(upload_rules, "PdfReader", unreadable)
    client_raise = client.__class__(app, raise_server_exceptions=False)
    r = _post(client_raise, _new_claim(client), make_pdf())
    assert r.status_code == 500
    assert not any(p.is_file() for p in tmp_upload_dir.rglob("*"))


def test_unexpected_check_error_still_removes_file(client, monkeypatch, tmp_upload_dir):
    def boom(path):
        raise RuntimeError("disk gone")

    monkeypatch.setattr(documents_api, "check_document", boom)
    client_raise = client.__class__(app, raise_server_exceptions=False)
    r = _post(client_raise, _new_claim(client), make_pdf())
    assert r.status_code == 500
    assert not any(p.is_file() for p in tmp_upload_dir.rglob("*"))
