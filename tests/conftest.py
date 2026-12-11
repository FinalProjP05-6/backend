# Point the app at a separate <db>_test database before app.db builds its engine,
# so tests never touch dev data and the queue tests see only their own jobs.
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.config import settings

_dev_url = make_url(settings.database_url)
_test_url = _dev_url.set(database=f"{_dev_url.database}_test")
settings.database_url = _test_url.render_as_string(hide_password=False)

_admin = create_engine(_dev_url, isolation_level="AUTOCOMMIT")
with _admin.connect() as conn:
    if not conn.scalar(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": _test_url.database}):
        conn.execute(text(f'CREATE DATABASE "{_test_url.database}"'))
_admin.dispose()

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402

command.upgrade(Config("alembic.ini"), "head")

import io  # noqa: E402

import pytest  # noqa: E402
from pypdf import PdfWriter  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.db import engine  # noqa: E402
from tests.hr_seed import seed  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture(autouse=True)
def clean_db():
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE admin_actions, calendar_events, schedule_dates, policy_versions, claim_verifications, benefit_history, claim_decisions, reading_corrections, review_results, extraction_results, jobs, documents, claims RESTART IDENTITY CASCADE"))
        # The synthetic HR registry (#140) stays; its legacy payments go with the claims truncate (FK).
        seed(conn)


@pytest.fixture(autouse=True)
def demo_roles_off(monkeypatch):
    """Tests call the API without demo role headers (DEMO_ROLE_CHECK=false). tests/test_demo_roles.py
    turns the check on and pins the role table."""
    monkeypatch.setattr(settings, "demo_role_check", False)


@pytest.fixture(autouse=True)
def tmp_upload_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "upload_dir", tmp_path)
    return tmp_path


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def make_image(fmt: str = "PNG") -> bytes:
    """A small valid PNG/JPEG (Pillow is a default dependency for the upload check)."""
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (64, 48), "white").save(buf, fmt)
    return buf.getvalue()


def make_pdf(pages: int = 1, marker: str | None = None) -> bytes:
    """marker (e.g. MOCK-UNREADABLE, see app/worker/extract_mock.py) is appended as a PDF comment.
    Metadata strings would not work: pypdf escapes '-' and ':' there."""
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=595, height=842)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue() + (f"%{marker}\n".encode() if marker else b"")


@pytest.fixture
def upload(client):
    """Create a claim and upload one file. Returns the upload response body."""

    def _upload(content: bytes | None = None, application: dict | None = None) -> dict:
        content = make_pdf() if content is None else content
        created = client.post("/claims", json=application) if application else client.post("/claims")
        claim_id = created.json()["id"]
        r = client.post(f"/claims/{claim_id}/documents", files={"file": ("a.pdf", content, "application/pdf")})
        assert r.status_code == 202
        return r.json() | {"claim_id": claim_id}

    return _upload
