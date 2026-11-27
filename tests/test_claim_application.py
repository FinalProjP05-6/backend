"""POST /claims with what the applicant entered, and GET /claims/{id} showing it as submitted."""
import pytest

APPLICATION = {"program_code": "TUITION", "beneficiary": "child", "student_name": "김하늘",
               "academic_year": 2026, "semester": "2", "requested_amount": 2_630_750}


def test_application_is_saved_and_shown_as_submitted(client):
    r = client.post("/claims", json=APPLICATION)
    assert r.status_code == 201 and r.json()["status"] == "submitted"
    body = client.get(f"/claims/{r.json()['id']}").json()
    assert body["program_code"] == "TUITION"
    assert body["application"] == {k: v for k, v in APPLICATION.items() if k != "program_code"}
    assert body["screen_status"] == "no_documents"


def test_claim_without_body_has_no_application(client):
    claim_id = client.post("/claims").json()["id"]
    body = client.get(f"/claims/{claim_id}").json()
    assert body["program_code"] is None and body["application"] is None


@pytest.mark.parametrize("change", [
    {"requested_amount": -1},
    {"requested_amount": "2630750"},       # strict: no string numbers
    {"semester": "3"},
    {"beneficiary": "spouse"},
    {"program_code": "MEDICAL"},
    {"student_name": ""},
    {"academic_year": 1999},
    {"unexpected": "x"},                   # unknown fields are refused, not silently dropped
])
def test_invalid_application_is_refused(client, change):
    r = client.post("/claims", json=APPLICATION | change)
    assert r.status_code == 422


def test_missing_field_is_refused(client):
    body = {k: v for k, v in APPLICATION.items() if k != "requested_amount"}
    assert client.post("/claims", json=body).status_code == 422
