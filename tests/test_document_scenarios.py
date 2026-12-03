"""extract-worker reads each document as the scenario of its claim's program (#95).

Only tuition exists. A second program is registered here for the test only, with its own contract
versions, to show the worker has no per-program branch. All documents and values are synthetic."""
import pytest
from sqlalchemy import select, update

from app.db import SessionLocal
from app.jobs import kinds
from app.jobs.postgres import PostgresJobQueue
from app.models import Claim, ExtractionResult, Job
from app.worker import scenarios
from app.worker.extract import run_once
from app.worker.extract_mock import MockExtractor
from app.worker.scenarios import Scenario
from tests.conftest import make_pdf

TUITION_APPLICATION = {"program_code": "TUITION", "beneficiary": "self", "student_name": "가상직원",
                       "academic_year": 2026, "semester": "2", "requested_amount": 1_000_000}
OTHER = Scenario("other_form", frozenset({"other-result-v1-draft"}), frozenset({"other-review-v1-draft"}))


class Recording(MockExtractor):
    """The mock's tuition result; for another scenario, the same shape under that scenario's versions."""

    def __init__(self):
        super().__init__(sleep=lambda _: None)
        self.scenarios = []

    def extract(self, path, *, document_id, extraction_run_id, scenario_id="tuition"):
        self.scenarios.append(scenario_id)
        result = super().extract(path, document_id=document_id, extraction_run_id=extraction_run_id)
        if scenario_id == OTHER.scenario_id:
            result["extraction"].update(schema_version="other-result-v1-draft", tables=[])
            result["review"]["schema_version"] = "other-review-v1-draft"
        return result


@pytest.fixture
def other_program(monkeypatch):
    monkeypatch.setitem(scenarios.SCENARIOS, "OTHER", OTHER)


def _set_program(claim_id, program_code):
    with SessionLocal() as s, s.begin():
        s.execute(update(Claim).where(Claim.id == claim_id).values(program_code=program_code))


def _result(document_id):
    with SessionLocal() as s:
        return s.scalars(select(ExtractionResult).where(ExtractionResult.document_id == document_id)).one()


def _job(job_id):
    with SessionLocal() as s:
        return s.get(Job, job_id)


@pytest.mark.parametrize("application", [None, TUITION_APPLICATION])
def test_tuition_and_claims_without_program_read_as_tuition_with_the_plain_version(upload, application):
    up = upload(application=application)
    ex = Recording()
    assert run_once(PostgresJobQueue(), ex) is True
    assert ex.scenarios == ["tuition"]
    assert _result(up["document_id"]).document_ai_version == "mock"  # earlier results stay reusable


def test_other_program_is_read_as_its_scenario_and_saved_under_its_versions(upload, other_program):
    up = upload()
    _set_program(up["claim_id"], "OTHER")
    ex = Recording()
    run_once(PostgresJobQueue(), ex)
    assert ex.scenarios == ["other_form"]
    r = _result(up["document_id"])
    assert r.document_ai_version == "mock+scenario=other_form"
    assert (r.extraction_schema_version, r.review_schema_version) == ("other-result-v1-draft",
                                                                      "other-review-v1-draft")
    assert r.extraction["tables"] == []
    assert _job(up["job_id"]).status == "succeeded"


def test_same_file_is_not_reused_across_scenarios(upload, other_program):
    content = make_pdf(marker="same-file")
    ex = Recording()
    tuition = upload(content)
    run_once(PostgresJobQueue(), ex)
    other = upload(content)
    _set_program(other["claim_id"], "OTHER")
    run_once(PostgresJobQueue(), ex)
    again = upload(content)
    _set_program(again["claim_id"], "OTHER")
    run_once(PostgresJobQueue(), ex)
    assert ex.scenarios == ["tuition", "other_form"]  # the third one reused the second
    assert _result(other["document_id"]).reused_from_id is None
    assert _result(again["document_id"]).reused_from_id == _result(other["document_id"]).id
    assert _result(tuition["document_id"]).document_ai_version == "mock"


def test_a_tuition_result_is_not_accepted_for_another_scenario(upload, other_program):
    class TuitionOnly(Recording):
        def extract(self, path, *, scenario_id="tuition", **ids):
            return super().extract(path, scenario_id="tuition", **ids)

    up = upload()
    _set_program(up["claim_id"], "OTHER")
    run_once(PostgresJobQueue(), TuitionOnly())
    job = _job(up["job_id"])
    assert (job.status, job.last_error_code) == ("failed", "UNEXPECTED_RESULT")


def test_program_without_scenario_fails_without_calling_document_ai(upload):
    up = upload()
    _set_program(up["claim_id"], "NOT_CONFIGURED")
    ex = Recording()
    run_once(PostgresJobQueue(), ex)
    job = _job(up["job_id"])
    assert ex.scenarios == []
    assert (job.status, job.last_error_code) == ("failed", "UNSUPPORTED_PROGRAM")
    with SessionLocal() as s:
        assert s.scalars(select(Job).where(Job.kind == kinds.REVIEW)).all() == []


def test_mock_refuses_other_scenarios_instead_of_answering_with_tuition(upload, other_program):
    up = upload()
    _set_program(up["claim_id"], "OTHER")
    run_once(PostgresJobQueue(), MockExtractor(sleep=lambda _: None))
    job = _job(up["job_id"])
    assert (job.status, job.last_error_code) == ("failed", "INVALID_SCENARIO")


def test_longest_version_is_saved_and_drops_the_tuition_items_mark(upload, monkeypatch):
    # <commit>+accurate+items-v1 read as vehicle_registration: over 64 characters before 0012.
    vehicle = Scenario("vehicle_registration", OTHER.extraction_schema_versions, OTHER.review_schema_versions)
    monkeypatch.setitem(scenarios.SCENARIOS, "OTHER", vehicle)

    class Long(Recording):
        version = "a" * 40 + "+accurate+items-v1"

        def extract(self, path, *, scenario_id="tuition", **ids):
            result = super().extract(path, scenario_id=OTHER.scenario_id, **ids)
            self.scenarios[-1] = scenario_id
            return result

    up = upload()
    _set_program(up["claim_id"], "OTHER")
    run_once(PostgresJobQueue(), Long())
    assert _job(up["job_id"]).status == "succeeded"
    assert _result(up["document_id"]).document_ai_version == "a" * 40 + "+accurate+scenario=vehicle_registration"
