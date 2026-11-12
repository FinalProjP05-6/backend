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
        return {"extraction": {}, "review": {}, "timing": {}}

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
