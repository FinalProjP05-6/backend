"""review-worker end to end with TUITION-AUTOMATIC-v2-draft (#92): upload with an application -> mock
extraction -> review job -> GET /claims/{id}. 문서 종류·학교·학기는 Jev 없이 규칙으로 판단된다.
All documents and values are synthetic."""

from pathlib import Path

import pytest

from app.config import settings
from app.jobs.postgres import PostgresJobQueue
from app.rule_engine.policy_review import main as policy_review
from app.worker.review import load_setup, run_once
from tests.test_review_worker import Recording, TableExtractor, _extract, _fixture

ROOT = Path(__file__).resolve().parents[1]
RULE_CONDITIONS = {"document_kind", "school_official", "term_regular"}
APPLICATION = {"program_code": "TUITION", "beneficiary": "child", "student_name": "김하늘",
               "academic_year": 2026, "semester": "2", "requested_amount": 3_000_000}


@pytest.fixture(scope="module")
def v2_policy_path(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("policy") / "tuition_automatic_v2.json"
    assert policy_review([
        str(ROOT / "policies/examples/tuition_automatic_v2_authoring.yaml"),
        "--bindings", str(ROOT / "policies/examples/tuition_automatic_v2_bindings.yaml"),
        "--runtime-output", str(out), "--require-executable",
    ]) == 0
    return out


@pytest.fixture
def setup(v2_policy_path, tmp_path, monkeypatch):
    # The deployed review-worker prepares unreviewed contexts; they must not change these conditions.
    monkeypatch.setattr(settings, "review_automatic_context", True)
    return load_setup(v2_policy_path, _fixture(tmp_path))


def _policy_check(client, claim_id):
    claim = client.get(f"/claims/{claim_id}").json()
    [document] = claim["documents"]
    return document["policy_check"]


def _status(pc, condition_id):
    return next(r["status"] for r in pc["condition_results"] if r["condition_id"] == condition_id)


def test_rule_conditions_pass_and_are_not_pending_or_sent(client, upload, setup):
    up = _extract(upload, TableExtractor([("수업료(2026학년도 2학기)", 3_000_000)]), application=APPLICATION)
    decision = Recording()
    assert run_once(PostgresJobQueue(), setup, decision) is True
    pc = _policy_check(client, up["claim_id"])
    assert {cid: _status(pc, cid) for cid in RULE_CONDITIONS} == dict.fromkeys(RULE_CONDITIONS, "pass")
    assert not RULE_CONDITIONS & set(pc["pending_condition_ids"])
    assert not RULE_CONDITIONS & {c["condition_id"] for c in decision.calls}
    # 해석이 필요한 조건만 남는다(미검토 발췌는 보내지 않으므로 보류).
    assert set(pc["pending_condition_ids"]) <= {"scholarship_class", "payment_status", "item_class"}


def test_semester_mismatch_is_shown_for_hr_review(client, upload, setup):
    up = _extract(upload, TableExtractor([("수업료(2026학년도 2학기)", 3_000_000)]),
                  application={**APPLICATION, "semester": "1"})
    assert run_once(PostgresJobQueue(), setup, Recording()) is True
    pc = _policy_check(client, up["claim_id"])
    assert _status(pc, "term_regular") == "review"
    assert _status(pc, "document_kind") == "pass"
