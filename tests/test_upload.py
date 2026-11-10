from sqlalchemy import func, select

from app.db import SessionLocal
from app.deps import get_job_queue
from app.main import app
from app.models import Document, Job


def _new_claim(client) -> int:
    return client.post("/claims").json()["id"]


def test_upload_creates_document_and_job(client, tmp_upload_dir):
    claim_id = _new_claim(client)
    r = client.post(f"/claims/{claim_id}/documents", files={"file": ("a.pdf", b"hello", "application/pdf")})
    assert r.status_code == 202
    body = r.json()
    with SessionLocal() as s:
        doc = s.get(Document, body["document_id"])
        job = s.get(Job, body["job_id"])
    assert (tmp_upload_dir / doc.storage_path).read_bytes() == b"hello"
    assert job.document_id == doc.id and job.status == "queued"
    assert job.input_sha256 == doc.sha256


class BrokenQueue:
    def enqueue(self, session, **kw):
        raise RuntimeError("enqueue failed")


def test_enqueue_failure_rolls_back_document_and_file(client, tmp_upload_dir):
    claim_id = _new_claim(client)
    with SessionLocal() as s:
        before = s.scalar(select(func.count()).select_from(Document))
    app.dependency_overrides[get_job_queue] = lambda: BrokenQueue()
    client_raise = client.__class__(app, raise_server_exceptions=False)
    r = client_raise.post(f"/claims/{claim_id}/documents", files={"file": ("a.pdf", b"x", "application/pdf")})
    assert r.status_code == 500
    with SessionLocal() as s:
        after = s.scalar(select(func.count()).select_from(Document))
    assert after == before
    assert not any(p.is_file() for p in tmp_upload_dir.rglob("*"))
