def test_claim_status_shows_documents_and_latest_job(client):
    claim_id = client.post("/claims").json()["id"]
    up = client.post(f"/claims/{claim_id}/documents", files={"file": ("a.pdf", b"x", "application/pdf")}).json()

    r = client.get(f"/claims/{claim_id}")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "submitted"
    [doc] = body["documents"]
    assert doc["id"] == up["document_id"]
    assert doc["job"]["id"] == up["job_id"]
    assert doc["job"]["status"] == "queued"
    assert doc["job"]["result"] is None


def test_claim_without_documents(client):
    claim_id = client.post("/claims").json()["id"]
    assert client.get(f"/claims/{claim_id}").json()["documents"] == []


def test_missing_claim_is_404(client):
    assert client.get("/claims/999999").status_code == 404
