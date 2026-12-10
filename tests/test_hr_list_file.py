"""GET /claims (HR list) and GET /claims/{id}/documents/{doc_id}/file (original file). Synthetic files only."""
import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models import Document
from tests.conftest import make_image, make_pdf

APPLICATION = {"program_code": "TUITION", "beneficiary": "child", "student_name": "김하늘",
               "academic_year": 2026, "semester": "2", "requested_amount": 2_630_750}


def _storage_path(document_id: int) -> str:
    with SessionLocal() as s:
        return s.scalar(select(Document.storage_path).where(Document.id == document_id))


def test_list_is_newest_first_with_application_and_documents(client, upload):
    first = client.post("/claims").json()["id"]
    up = upload(application=APPLICATION)
    body = client.get("/claims").json()
    assert [c["id"] for c in body["items"]] == [up["claim_id"], first]
    newest = body["items"][0]
    assert newest["application"]["student_name"] == "김하늘" and newest["program_code"] == "TUITION"
    assert newest["screen_status"] == "processing"
    assert newest["documents"] == [{"id": up["document_id"], "original_filename": "a.pdf", "screen_status": "processing",
                                   "superseded": False, "document_type": None, "attention_fields": [],
                                   "policy_check": {"status": "pending"}}]
    assert newest["policy_check"] == {"status": "pending"}
    assert newest["applicant_id"] is None and newest["policy_amount"] is None
    assert body["next_before_id"] is None


def test_list_pages_with_before_id(client):
    ids = [client.post("/claims").json()["id"] for _ in range(3)]
    page1 = client.get("/claims", params={"limit": 2}).json()
    assert [c["id"] for c in page1["items"]] == [ids[2], ids[1]] and page1["next_before_id"] == ids[1]
    page2 = client.get("/claims", params={"limit": 2, "before_id": page1["next_before_id"]}).json()
    assert [c["id"] for c in page2["items"]] == [ids[0]] and page2["next_before_id"] is None


def test_list_filters_by_screen_status(client, upload):
    empty = client.post("/claims").json()["id"]
    up = upload()
    only_empty = client.get("/claims", params={"screen_status": "no_documents"}).json()["items"]
    assert [c["id"] for c in only_empty] == [empty]
    only_processing = client.get("/claims", params={"screen_status": "processing"}).json()["items"]
    assert [c["id"] for c in only_processing] == [up["claim_id"]]


def test_list_filters_by_program_code_in_the_query(client):
    bare = client.post("/claims").json()["id"]  # no application: tuition
    tuition = client.post("/claims", json=APPLICATION).json()["id"]
    medical = [client.post("/claims", json={"program_code": "MEDICAL", "requested_amount": 10_000}).json()["id"]
               for _ in range(2)]
    vehicle = client.post("/claims", json={"program_code": "VEHICLE"}).json()["id"]

    def ids(**params):
        return [c["id"] for c in client.get("/claims", params=params).json()["items"]]

    assert ids(program_code="TUITION") == [tuition, bare]
    assert ids(program_code="VEHICLE") == [vehicle]
    assert ids() == [vehicle, *reversed(medical), tuition, bare]
    # The filter is in the query: a page is full of medical claims and stops where they end.
    page1 = client.get("/claims", params={"program_code": "MEDICAL", "limit": 1}).json()
    assert [c["id"] for c in page1["items"]] == [medical[1]] and page1["next_before_id"] == medical[1]
    page2 = client.get("/claims", params={"program_code": "MEDICAL", "limit": 1,
                                          "before_id": page1["next_before_id"]}).json()
    assert [c["id"] for c in page2["items"]] == [medical[0]] and page2["next_before_id"] is None
    assert ids(program_code="MEDICAL", screen_status="no_documents") == list(reversed(medical))


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 101}, {"before_id": 0}, {"screen_status": "paid"},
                                    {"program_code": "LOAN"}, {"program_code": "medical"}])
def test_list_rejects_bad_parameters(client, params):
    assert client.get("/claims", params=params).status_code == 422


def test_original_pdf_is_returned_as_uploaded(client):
    content = make_pdf(pages=2)
    claim_id = client.post("/claims").json()["id"]
    doc_id = client.post(f"/claims/{claim_id}/documents",
                         files={"file": ("납입증명서.pdf", content, "application/pdf")}).json()["document_id"]
    r = client.get(f"/claims/{claim_id}/documents/{doc_id}/file")
    assert r.status_code == 200 and r.content == content
    assert r.headers["content-type"] == "application/pdf"
    assert r.headers["content-disposition"] == "inline; filename*=UTF-8''%EB%82%A9%EC%9E%85%EC%A6%9D%EB%AA%85%EC%84%9C.pdf"
    assert r.headers["x-content-type-options"] == "nosniff"


def test_media_type_comes_from_the_file_not_the_client(client):
    png = make_image("PNG")
    claim_id = client.post("/claims").json()["id"]
    doc_id = client.post(f"/claims/{claim_id}/documents",
                         files={"file": ("x.html", png, "text/html")}).json()["document_id"]
    r = client.get(f"/claims/{claim_id}/documents/{doc_id}/file")
    assert r.headers["content-type"] == "image/png" and r.content == png


def test_document_of_another_claim_is_not_found(client, upload):
    up = upload()
    other = client.post("/claims").json()["id"]
    assert client.get(f"/claims/{other}/documents/{up['document_id']}/file").status_code == 404
    assert client.get(f"/claims/{up['claim_id']}/documents/999999/file").status_code == 404


def test_missing_stored_object_is_404_with_code(client, upload, tmp_upload_dir):
    up = upload()
    (tmp_upload_dir / _storage_path(up["document_id"])).unlink()
    r = client.get(f"/claims/{up['claim_id']}/documents/{up['document_id']}/file")
    assert r.status_code == 404 and r.json()["detail"]["code"] == "STORED_FILE_MISSING"


def test_changed_stored_object_is_not_served(client, upload, tmp_upload_dir):
    up = upload()
    (tmp_upload_dir / _storage_path(up["document_id"])).write_bytes(make_pdf(pages=3))
    r = client.get(f"/claims/{up['claim_id']}/documents/{up['document_id']}/file")
    assert r.status_code == 500 and r.json()["detail"]["code"] == "STORED_FILE_MISMATCH"


def test_slash_in_filename_is_encoded(client):
    claim_id = client.post("/claims").json()["id"]
    doc_id = client.post(f"/claims/{claim_id}/documents",
                         files={"file": ("a/b.pdf", make_pdf(), "application/pdf")}).json()["document_id"]
    r = client.get(f"/claims/{claim_id}/documents/{doc_id}/file")
    assert "/" not in r.headers["content-disposition"].split("filename*=UTF-8''")[1]
