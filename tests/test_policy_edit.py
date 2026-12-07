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
