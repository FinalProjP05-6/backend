"""review-worker policy per program (#122): a job runs its claim's program policy, never another's.

Synthetic claims only. The vehicle claim gets a review job enqueued by hand: VEHICLE is not
reviewed yet (scenarios policy_review=False), which is exactly the state this guard protects."""
from pathlib import Path

import pytest
from sqlalchemy import select

from app import error_codes
from app.config import settings
from app.db import SessionLocal
from app.jobs import kinds
from app.jobs.postgres import PostgresJobQueue
from app.models import Job, ReviewResult
from app.worker import review
from app.worker.decision import MockDecisionClient
from app.worker.review import ReviewConfigError
from tests.test_review_worker import policy_path  # noqa: F401  (session fixture)

ROOT = Path(__file__).resolve().parents[1]
VEHICLE = {"program_code": "VEHICLE"}


def _review_job(document_id: int) -> int:
    with SessionLocal() as s, s.begin():
        return PostgresJobQueue().enqueue(s, kind=kinds.REVIEW, document_id=document_id, input_sha256="0" * 64)


def test_a_program_without_a_policy_is_not_reviewed_with_another(upload, policy_path):  # noqa: F811
    up = upload(application=VEHICLE)
    job_id = _review_job(up["document_id"])
    tuition = review.load_setup(policy_path, None)
    assert review.run_once(PostgresJobQueue(), tuition, MockDecisionClient()) is True
    with SessionLocal() as s:
        job = s.get(Job, job_id)
        assert (job.status, job.last_error_code) == ("failed", error_codes.POLICY_PROGRAM_NOT_CONFIGURED)
        assert s.scalar(select(ReviewResult.id)) is None


def test_each_job_gets_its_claims_program(upload, policy_path, monkeypatch):  # noqa: F811
    """Tuition (and a claim without a program, before #50) gets the tuition setup, vehicle its own."""
    tuition = review.load_setup(policy_path, None)
    vehicle = object()
    seen = []
    monkeypatch.setattr(review, "with_active_policy", lambda setup, _sessions: setup)
    monkeypatch.setattr(review, "_process", lambda queue, setup, *a: seen.append(setup) or queue.fail(
        a[2].id, a[2].lease_token, error="X", code="X", retryable=False))
    for application in (None, VEHICLE):
        _review_job(upload(application=application)["document_id"])
        assert review.run_once(PostgresJobQueue(), {"TUITION": tuition, "VEHICLE": vehicle}, MockDecisionClient())
    assert seen == [tuition, vehicle]


def test_two_policies_of_one_program_are_refused(policy_path):  # noqa: F811
    with pytest.raises(ReviewConfigError) as e:
        review.load_setups(policy_path, None, None, [policy_path])
    assert e.value.code == error_codes.POLICY_NOT_CONFIGURED
    assert list(review.load_setups(policy_path, None, None, [])) == ["TUITION"]


def test_policy_edit_starts_from_each_programs_own_files(client, monkeypatch):
    v3 = (ROOT / "policies/examples/tuition_automatic_v3_authoring.yaml",
          ROOT / "policies/examples/tuition_automatic_v3_bindings.yaml")
    monkeypatch.setattr(settings, "policy_authoring_path", None)
    monkeypatch.setattr(settings, "policy_bindings_path", None)
    monkeypatch.setattr(settings, "policy_extra_sources", {"TUITION": v3, "VEHICLE": v3})
    assert client.get("/policies/TUITION").json()["policy_version"] == "TUITION-AUTOMATIC-v3-draft"
    # A pair registered under another program is not that program's starting point.
    r = client.get("/policies/VEHICLE")
    assert r.status_code == 404 and r.json()["detail"]["code"] == "POLICY_NOT_CONFIGURED"
    assert client.get("/policies/MEDICAL").status_code == 404


def test_decision_question_source_is_set_per_program_not_branched_on_its_code():
    """#128 review: whether Decision AI asks with the BE policy's questions or its own packaged profile
    is a scenario setting (CLAUDE.md: no per-program branch in code)."""
    from app.worker.scenarios import policy_questions
    assert policy_questions("TUITION") is True and policy_questions(None) is True
    assert policy_questions("VEHICLE") is False
    assert policy_questions("NO_SUCH_PROGRAM") is True
