"""규정 YAML 편집 (#120): authoring만 고쳐 게시하면 다음 검수부터 그 버전이 쓰인다.

Policy: the integration example (authoring + reviewed bindings), the same files the image ships.
All documents and values are synthetic."""
import logging
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import select

from app.api.demo_actor import ROLE_HEADER, USER_HEADER
from app.config import settings
from app.db import SessionLocal
from app.jobs.postgres import PostgresJobQueue
from app.models import PolicyVersion, ReviewResult
from app.worker import extract, review
from app.worker.decision import MockDecisionClient
from app.worker.extract_mock import MockExtractor
from tests.test_review_worker import (  # noqa: F401  (session fixture)
    _fixture,
    policy_path,
)

ROOT = Path(__file__).resolve().parents[1]
AUTHORING = ROOT / "policies/examples/tuition_integration_authoring.yaml"
BINDINGS = ROOT / "policies/examples/tuition_integration_bindings.yaml"
BASE_VERSION = "TUITION-INTEGRATION-v2-draft"
URL = "/policies/TUITION"


@pytest.fixture(autouse=True)
def image_policy(monkeypatch):
    monkeypatch.setattr(settings, "policy_authoring_path", AUTHORING)
    monkeypatch.setattr(settings, "policy_bindings_path", BINDINGS)
    monkeypatch.setattr(settings, "policy_edit_enabled", True)


def _use_image(monkeypatch, name: str) -> None:
    """A deployment that brings another image policy (same program)."""
    monkeypatch.setattr(settings, "policy_authoring_path", ROOT / f"policies/examples/{name}_authoring.yaml")
    monkeypatch.setattr(settings, "policy_bindings_path", ROOT / f"policies/examples/{name}_bindings.yaml")


def _edited(version: str, *, max_terms: int = 10) -> str:
    text = AUTHORING.read_text(encoding="utf-8")
    assert text.count(f"policy_version: {BASE_VERSION}") == 1
    assert text.count("      maximum: 8\n") == 1
    return (text.replace(f"policy_version: {BASE_VERSION}", f"policy_version: {version}")
                .replace("      maximum: 8\n", f"      maximum: {max_terms}\n"))


def test_before_any_publish_the_image_authoring_is_shown(client):
    r = client.get(URL)
    assert r.status_code == 200
    body = r.json()
    assert body["source"] == "image"
    assert body["policy_version"] == BASE_VERSION
    assert body["authoring_yaml"] == AUTHORING.read_text(encoding="utf-8")
    assert body["history"] == []
    assert body["edit_enabled"] is True
    assert body["stale_published_version"] is None
    assert body["last_review_policy"] is None


def test_unconfigured_program_is_404(client):
    assert client.get("/policies/MEDICAL").status_code == 404


def test_validate_accepts_a_changed_limit_and_saves_nothing(client):
    r = client.post(f"{URL}/validate", json={"authoring_yaml": _edited("TUITION-HR-1")})
    assert r.status_code == 200
    body = r.json()
    assert body["valid"] is True, body["errors"]
    assert body["policy_version"] == "TUITION-HR-1"
    assert body["based_on"] == BASE_VERSION
    assert body["changed_fields"]
    assert len(body["policy_sha256"]) == 64
    with SessionLocal() as s:
        assert s.scalar(select(PolicyVersion.id)) is None


def test_same_version_name_is_refused(client):
    body = client.post(f"{URL}/validate", json={"authoring_yaml": _edited(BASE_VERSION)}).json()
    assert body["valid"] is False
    assert [e["code"] for e in body["errors"]] == ["POLICY_VERSION_EXISTS"]


def test_other_program_and_broken_yaml_are_refused(client):
    other = _edited("X-1").replace("program_code: TUITION", "program_code: MEDICAL", 1)
    body = client.post(f"{URL}/validate", json={"authoring_yaml": other}).json()
    assert body["valid"] is False and body["errors"][0]["code"] == "POLICY_PROGRAM_MISMATCH"
    body = client.post(f"{URL}/validate", json={"authoring_yaml": "a: [1, 2"}).json()
    assert body["valid"] is False and body["errors"][0]["code"] == "POLICY_YAML_INVALID"


def test_removing_a_condition_is_refused_because_the_bindings_no_longer_match(client):
    text = _edited("TUITION-HR-2")
    start = text.index("  - id: term_count\n")
    end = text.index("  - id: doc_required\n")
    body = client.post(f"{URL}/validate", json={"authoring_yaml": text[:start] + text[end:]}).json()
    assert body["valid"] is False
    assert body["errors"]


def test_publish_activates_the_new_version_and_keeps_history(client):
    r = client.post(URL, json={"authoring_yaml": _edited("TUITION-HR-1"), "note": "학기 한도 시연"})
    assert r.status_code == 201, r.text
    first = r.json()
    assert first["active"] is True and first["based_on"] == BASE_VERSION

    view = client.get(URL).json()
    assert view["source"] == "database" and view["policy_version"] == "TUITION-HR-1"

    r = client.post(URL, json={"authoring_yaml": _edited("TUITION-HR-2", max_terms=9)})
    assert r.status_code == 201, r.text
    assert r.json()["based_on"] == "TUITION-HR-1"
    history = client.get(URL).json()["history"]
    assert [(h["policy_version"], h["active"]) for h in history] == [("TUITION-HR-2", True), ("TUITION-HR-1", False)]
    assert history[1]["note"] == "학기 한도 시연"


def test_publish_of_a_refused_candidate_is_422_and_saves_nothing(client):
    r = client.post(URL, json={"authoring_yaml": _edited(BASE_VERSION)})
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "POLICY_REFUSED"
    assert r.json()["detail"]["errors"][0]["code"] == "POLICY_VERSION_EXISTS"
    with SessionLocal() as s:
        assert s.scalar(select(PolicyVersion.id)) is None


@pytest.mark.parametrize("role,expected", [("employee", 403), ("hr", 200), ("policy_admin", 200)])
def test_only_hr_and_policy_admin_may_edit(client, monkeypatch, role, expected):
    monkeypatch.setattr(settings, "demo_role_check", True)
    headers = {ROLE_HEADER: role, USER_HEADER: f"{role}-001"}
    assert client.get(URL, headers=headers).status_code == expected
    r = client.post(f"{URL}/validate", headers=headers, json={"authoring_yaml": _edited("TUITION-HR-1")})
    assert r.status_code == expected


def test_policy_admin_cannot_use_the_claim_endpoints(client, monkeypatch):
    monkeypatch.setattr(settings, "demo_role_check", True)
    headers = {ROLE_HEADER: "policy_admin", USER_HEADER: "admin-001"}
    assert client.get("/claims", headers=headers).status_code == 403


def _review_once(upload, setup) -> ReviewResult:
    upload()
    assert extract.run_once(PostgresJobQueue(), MockExtractor(sleep=lambda _: None))
    assert review.run_once(PostgresJobQueue(), setup, MockDecisionClient())
    with SessionLocal() as s:
        return s.scalars(select(ReviewResult).order_by(ReviewResult.id.desc())).first()


def test_review_worker_uses_the_published_version_from_the_next_job(client, upload, policy_path, tmp_path):  # noqa: F811
    setup = review.load_setup(policy_path, _fixture(tmp_path, requested_amount=3_000_000))
    before = _review_once(upload, setup)
    assert before.policy_ref["policy_version"] == BASE_VERSION

    published = client.post(URL, json={"authoring_yaml": _edited("TUITION-HR-1")}).json()
    after = _review_once(upload, setup)
    assert after.policy_ref["policy_version"] == "TUITION-HR-1"
    assert after.policy_ref["policy_sha256"] == published["policy_sha256"]
    # The earlier result keeps the version it was reviewed with.
    with SessionLocal() as s:
        assert s.get(ReviewResult, before.id).policy_ref["policy_version"] == BASE_VERSION


def test_without_a_published_version_the_image_policy_runs(policy_path, tmp_path):  # noqa: F811
    setup = review.load_setup(policy_path, None)
    assert review.with_active_policy(setup, SessionLocal) is setup


def test_published_version_judged_another_way_is_not_used(client, upload, policy_path, tmp_path, caplog):  # noqa: F811
    """The worker runs a variant whose conditions are judged differently from the edit base (the
    image's code+jev policy vs the v2 authoring): inputs match, but the version must not replace it."""
    setup = review.load_setup(policy_path, None)
    client.post(URL, json={"authoring_yaml": _edited("TUITION-HR-1")})
    condition = setup.policy.definition.conditions[0]
    other = "jev" if condition.method != "jev" else "code"
    variant = replace(setup.policy, definition=setup.policy.definition.model_copy(update={
        "conditions": (condition.model_copy(update={"method": other}),) + setup.policy.definition.conditions[1:]}))
    image = replace(setup, policy=variant)
    with caplog.at_level(logging.WARNING, logger="review-worker"):
        assert review.with_active_policy(image, SessionLocal) is image
    assert "POLICY_WIRING_CHANGED" in caplog.text


def test_publishing_is_off_unless_enabled(client, monkeypatch):
    """The demo role headers are not an authentication: publishing and undo stay off by default."""
    monkeypatch.setattr(settings, "policy_edit_enabled", False)
    assert client.get(URL).json()["edit_enabled"] is False
    assert client.post(f"{URL}/validate", json={"authoring_yaml": _edited("TUITION-HR-1")}).json()["valid"] is True
    r = client.post(URL, json={"authoring_yaml": _edited("TUITION-HR-1")})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "POLICY_EDIT_DISABLED"
    r = client.post(f"{URL}/versions/{BASE_VERSION}/activate")
    assert r.status_code == 403
    with SessionLocal() as s:
        assert s.scalar(select(PolicyVersion.id)) is None


def test_image_hash_is_the_one_the_worker_runs(policy_path):  # noqa: F811
    """The worker's policy (compiled at image build) and the api's compile of the same files agree."""
    from app import policy_store
    assert policy_store._image_policy("TUITION").image_policy_sha256 == \
        review.load_setup(policy_path, None).policy.ref.policy_sha256


def test_undo_reactivates_an_earlier_version_or_the_image(client):
    client.post(URL, json={"authoring_yaml": _edited("TUITION-HR-1")})
    client.post(URL, json={"authoring_yaml": _edited("TUITION-HR-2", max_terms=9)})

    r = client.post(f"{URL}/versions/TUITION-HR-1/activate")
    assert r.status_code == 200, r.text
    assert r.json()["policy_version"] == "TUITION-HR-1" and r.json()["source"] == "database"
    assert [(h["policy_version"], h["active"]) for h in r.json()["history"]] == [
        ("TUITION-HR-2", False), ("TUITION-HR-1", True)]

    r = client.post(f"{URL}/versions/{BASE_VERSION}/activate")
    assert r.json()["source"] == "image" and r.json()["policy_version"] == BASE_VERSION
    assert not any(h["active"] for h in r.json()["history"])

    r = client.post(f"{URL}/versions/NOPE/activate")
    assert r.status_code == 404 and r.json()["detail"]["code"] == "POLICY_VERSION_NOT_FOUND"


def test_the_image_version_name_cannot_be_reused_after_a_publish(client):
    client.post(URL, json={"authoring_yaml": _edited("TUITION-HR-1")})
    body = client.post(f"{URL}/validate", json={"authoring_yaml": _edited(BASE_VERSION)}).json()
    assert [e["code"] for e in body["errors"]] == ["POLICY_VERSION_EXISTS"]


def test_a_new_image_policy_retires_versions_edited_from_the_old_one(client, monkeypatch):
    """A deployment brings a newer reviewed policy: an HR edit of the old one must not hide it."""
    client.post(URL, json={"authoring_yaml": _edited("TUITION-HR-1")})
    _use_image(monkeypatch, "tuition_automatic_v3")
    view = client.get(URL).json()
    assert view["source"] == "image" and view["policy_version"] == "TUITION-AUTOMATIC-v3-draft"
    assert view["stale_published_version"] == "TUITION-HR-1"
    assert [h["current_image"] for h in view["history"]] == [False]
    r = client.post(f"{URL}/versions/TUITION-HR-1/activate")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "POLICY_BASE_CHANGED"


def test_worker_skips_a_version_edited_from_another_image_policy(client, policy_path, caplog):  # noqa: F811
    published = client.post(URL, json={"authoring_yaml": _edited("TUITION-HR-1")}).json()
    setup = review.load_setup(policy_path, None)
    with SessionLocal() as s:
        s.get(PolicyVersion, published["id"]).image_policy_sha256 = "0" * 64
        s.commit()
    with caplog.at_level(logging.WARNING, logger="review-worker"):
        assert review.with_active_policy(setup, SessionLocal) is setup
    assert "POLICY_BASE_CHANGED" in caplog.text


def test_result_and_policy_view_show_a_service_edit_ran(client, upload, policy_path, tmp_path):  # noqa: F811
    setup = review.load_setup(policy_path, _fixture(tmp_path, requested_amount=3_000_000))
    before = _review_once(upload, setup)
    assert "source" not in before.policy_ref
    client.post(URL, json={"authoring_yaml": _edited("TUITION-HR-1")})
    after = _review_once(upload, setup)
    assert after.policy_ref["source"] == "service_edit"
    assert after.policy_ref["image_policy_sha256"] == setup.policy.ref.policy_sha256
    assert client.get(URL).json()["last_review_policy"] == after.policy_ref
