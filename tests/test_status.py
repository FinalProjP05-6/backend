def test_claim_status_shows_documents_and_latest_job(client, upload):
    up = upload()
    claim_id = up["claim_id"]

    r = client.get(f"/claims/{claim_id}")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "submitted"
    [doc] = body["documents"]
    assert doc["id"] == up["document_id"]
    assert set(doc["jobs"]) == {"extract"}
    assert doc["jobs"]["extract"]["id"] == up["job_id"]
    assert doc["jobs"]["extract"]["status"] == "queued"
    assert doc["jobs"]["extract"]["result"] is None


def test_claim_without_documents(client):
    claim_id = client.post("/claims").json()["id"]
    assert client.get(f"/claims/{claim_id}").json()["documents"] == []


def test_missing_claim_is_404(client):
    assert client.get("/claims/999999").status_code == 404
