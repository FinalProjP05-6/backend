"""The per-job JSON metrics line written by extract-worker (app/worker/job_log.py)."""

import json

import pytest

from app.config import settings
from app.jobs.postgres import PostgresJobQueue
from app.worker import job_log
from app.worker.extract import run_once
from app.worker.extract_mock import MockExtractor
from tests.conftest import make_pdf
from tests.test_worker import FailingExtractor

mock = MockExtractor(sleep=lambda _: None)


@pytest.fixture
def events(monkeypatch):
    got = []
    monkeypatch.setattr(job_log, "emit", lambda event, *, warning=False: got.append((event, warning)))
    return got


def test_success_line_has_timings_and_no_file_name_or_values(upload, events):
    up = upload()
    run_once(PostgresJobQueue(), mock)
    [(e, warning)] = events
    assert warning is False
    assert (e["event"], e["job_id"], e["document_id"], e["attempt"]) == ("extract_job", up["job_id"], up["document_id"], 1)
    assert (e["outcome"], e["error_code"], e["reused"]) == ("succeeded", None, False)
    assert e["followup_action"] == "ready_for_policy_check"
    for key in ("queue_wait_ms", "since_enqueue_ms", "process_ms", "extraction_ms", "review_ms", "document_ai_total_ms"):
        assert isinstance(e[key], int) and e[key] >= 0, key
    text = json.dumps(e, ensure_ascii=False)
    assert "a.pdf" not in text and "서울대학교" not in text and up["sha256"] not in text


def test_reused_result_has_no_document_ai_timing(upload, events):
    content = make_pdf()
    upload(content)
    run_once(PostgresJobQueue(), mock)
    upload(content)
    run_once(PostgresJobQueue(), mock)
    e = events[-1][0]
    assert e["reused"] is True and e["extraction_ms"] is None and e["document_ai_total_ms"] is None


def test_failure_line_has_code_but_not_message(upload, events):
    upload()
    run_once(PostgresJobQueue(), FailingExtractor("OCR_EXECUTION_FAILED"))
    [(e, _)] = events
    assert (e["outcome"], e["error_code"], e["followup_action"]) == ("queued", "OCR_EXECUTION_FAILED", None)
    assert "boom" not in json.dumps(e)


def test_slow_job_is_a_warning(upload, events, monkeypatch):
    monkeypatch.setattr(settings, "extract_slow_seconds", 0.0)
    upload()
    run_once(PostgresJobQueue(), mock)
    [(e, warning)] = events
    assert warning is True and e["slow"] is True and e["slow_threshold_s"] == 0.0


def test_emit_writes_one_json_line(capsys, monkeypatch):
    monkeypatch.setattr(job_log._log, "handlers", [])
    job_log.emit({"event": "extract_job", "job_id": 1}, warning=True)
    [line] = capsys.readouterr().err.splitlines()
    assert json.loads(line) | {"ts": None} == {"ts": None, "level": "WARNING", "event": "extract_job", "job_id": 1}
