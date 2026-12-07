"""DocumentAiExtractor without document-ai installed: fake document_ai modules stand in, so this
runs in CI (no `extract` group). Checks the call options and how errors are translated."""

import importlib
import sys
import types

import pytest

from app.worker.extractor import ExtractionError


class FakeDocumentAiError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


@pytest.fixture
def fake(monkeypatch):
    calls = {"review": [], "reader": []}
    state = {"raise": None}

    class FakeReader:
        def __init__(self, model_dir):
            calls["reader"].append(model_dir)
            if model_dir is None:
                raise FakeDocumentAiError("MODEL_NOT_CONFIGURED", "no model dir")

    def extract_for_review(path, **kwargs):
        calls["review"].append(kwargs)
        if state["raise"]:
            raise FakeDocumentAiError(state["raise"], "fail")
        result = {"extraction": {}, "review": {}, "timing": {}}
        if kwargs.get("include_items"):
            result["item_result"] = {}
        return result

    pkg = types.ModuleType("document_ai")
    errors = types.ModuleType("document_ai.errors")
    errors.ExtractionError = FakeDocumentAiError
    ocr = types.ModuleType("document_ai.ocr")
    ocr.PaddleReader = FakeReader
    review = types.ModuleType("document_ai.review")
    review.extract_for_review = extract_for_review
    for name, mod in [("document_ai", pkg), ("document_ai.errors", errors),
                      ("document_ai.ocr", ocr), ("document_ai.review", review)]:
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.delitem(sys.modules, "app.worker.extract_document_ai", raising=False)
    module = importlib.import_module("app.worker.extract_document_ai")
    yield module, calls, state
    sys.modules.pop("app.worker.extract_document_ai", None)


def test_passes_ids_mode_and_no_image_reader(fake, tmp_path):
    module, calls, _ = fake
    ex = module.DocumentAiExtractor(model_dir=tmp_path, mode="paddle", version="abc")
    ex.extract(tmp_path / "a.pdf", document_id="7", extraction_run_id="run-1")
    (kwargs,) = calls["review"]
    assert kwargs == {
        "document_id": "7", "extraction_run_id": "run-1", "image_reader": None,
        "document_quality": None, "mode": "paddle", "model_dir": str(tmp_path),
    }


@pytest.mark.parametrize("code,retryable", [
    ("UNSUPPORTED_FILE", False), ("MODEL_FILES_MISSING", False), ("OCR_EXECUTION_FAILED", True),
])
def test_document_ai_errors_keep_their_code(fake, tmp_path, code, retryable):
    module, _, state = fake
    state["raise"] = code
    ex = module.DocumentAiExtractor(model_dir=tmp_path, version="abc")
    with pytest.raises(ExtractionError) as e:
        ex.extract(tmp_path / "a.pdf", document_id="7", extraction_run_id="run-1")
    assert e.value.code == code and e.value.retryable is retryable


def test_reuses_warmed_up_reader_instead_of_model_dir(fake, tmp_path):
    module, calls, _ = fake
    ex = module.DocumentAiExtractor(model_dir=tmp_path, mode="accurate", version="abc")
    ex.warm_up()
    ex.extract(tmp_path / "a.png", document_id="7", extraction_run_id="run-1")
    ex.extract(tmp_path / "b.png", document_id="8", extraction_run_id="run-2")
    assert calls["reader"] == [tmp_path]  # models loaded once, at warm-up
    for kwargs in calls["review"]:
        assert kwargs["mode"] == "accurate"
        assert kwargs["ocr_reader"] is ex._reader
        assert "model_dir" not in kwargs  # document-ai refuses both at once


@pytest.mark.parametrize("mode,version", [
    ("auto", "abc"), ("paddle", "abc+paddle"), ("accurate", "abc+accurate"),
])
def test_version_marks_non_default_mode_so_results_of_another_mode_are_not_reused(fake, tmp_path, mode, version):
    module, _, _ = fake
    assert module.DocumentAiExtractor(model_dir=tmp_path, mode=mode, version="abc").version == version


def test_invalid_ocr_configuration_is_a_config_error():
    from app import error_codes

    assert error_codes.retryable("INVALID_OCR_CONFIGURATION") is False


def test_settings_accept_accurate_mode(monkeypatch):
    from app.config import Settings

    monkeypatch.setenv("DOCUMENT_AI_MODE", "accurate")
    assert Settings(database_url="postgresql+psycopg://u@h/d").document_ai_mode == "accurate"


def test_warm_up_fails_fast_on_missing_model_config(fake):
    module, calls, _ = fake
    ex = module.DocumentAiExtractor(model_dir=None, version="abc")
    with pytest.raises(ExtractionError) as e:
        ex.warm_up()
    assert e.value.code == "MODEL_NOT_CONFIGURED"
    assert calls["reader"] == [None]


def test_api_and_default_worker_do_not_import_document_ai():
    from app.worker.extract import make_extractor
    from app.worker.extract_mock import MockExtractor

    assert isinstance(make_extractor(), MockExtractor)
    assert "document_ai" not in sys.modules


def test_tuition_call_is_unchanged_and_other_scenarios_are_named(fake, tmp_path):
    # The pinned document-ai has no scenario_id parameter: tuition must not send one (#95).
    module, calls, _ = fake
    ex = module.DocumentAiExtractor(model_dir=tmp_path, mode="auto", version="abc")
    ex.extract(tmp_path / "a.pdf", document_id="7", extraction_run_id="run-1", scenario_id="tuition")
    ex.extract(tmp_path / "a.pdf", document_id="7", extraction_run_id="run-2",
               scenario_id="vehicle_registration")
    tuition, vehicle = calls["review"]
    assert "scenario_id" not in tuition
    assert vehicle["scenario_id"] == "vehicle_registration"


def test_source_items_are_explicitly_opt_in_and_have_a_separate_reuse_key(fake, tmp_path):
    module,calls,_=fake
    off=module.DocumentAiExtractor(model_dir=tmp_path,mode='accurate',version='a'*40)
    on=module.DocumentAiExtractor(model_dir=tmp_path,mode='accurate',version='a'*40,include_items=True)
    off.extract(tmp_path/'a.pdf',document_id='7',extraction_run_id='run-1')
    on.extract(tmp_path/'a.pdf',document_id='7',extraction_run_id='run-1')
    assert 'include_items' not in calls['review'][0]
    assert calls['review'][1]['include_items'] is True
    assert off.version=='a'*40+'+accurate'
    assert on.version==off.version+'+items-v1'
    assert len(on.version)<=64


def test_requested_but_missing_projection_is_a_system_contract_error(fake, tmp_path, monkeypatch):
    module,_,_=fake
    monkeypatch.setattr(module,"extract_for_review",lambda *a,**k:{"extraction":{},"review":{},"timing":{}})
    producer=module.DocumentAiExtractor(model_dir=tmp_path,version='abc',include_items=True)
    with pytest.raises(ExtractionError) as error:
        producer.extract(tmp_path/'a.pdf',document_id='7',extraction_run_id='run-1')
    assert error.value.code=='UNEXPECTED_RESULT'


def test_source_items_are_never_requested_for_other_scenarios(fake, tmp_path):
    module, calls, _ = fake
    ex = module.DocumentAiExtractor(model_dir=tmp_path, version="abc", include_items=True)
    ex.extract(tmp_path / "a.pdf", document_id="7", extraction_run_id="run-1", scenario_id="vehicle_registration")
    assert "include_items" not in calls["review"][0]


@pytest.mark.parametrize(("worker_mode", "scenario_id", "mode"), [
    ("accurate", "medical", "auto"),        # document-ai #187 refuses accurate for medical
    ("accurate", "vehicle_registration", "accurate"),
    ("accurate", "tuition", "accurate"),
    ("paddle", "medical", "paddle"),        # only accurate falls back
])
def test_scenario_without_accurate_is_read_in_auto(fake, tmp_path, worker_mode, scenario_id, mode):
    module, calls, _ = fake
    ex = module.DocumentAiExtractor(model_dir=tmp_path, mode=worker_mode, version="abc")
    ex.extract(tmp_path / "a.pdf", document_id="7", extraction_run_id="run-1", scenario_id=scenario_id)
    (kwargs,) = calls["review"]
    assert kwargs["mode"] == mode
