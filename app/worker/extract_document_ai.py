"""Real extractor: document_ai.review.extract_for_review, imported in-process.

Needs the `extract` dependency group (extract-worker image only). Nothing else in the app
imports this module, so api and tests run without document-ai or Paddle installed.
"""

import json
import logging
import time
from importlib import metadata
from pathlib import Path
from typing import Any

from document_ai.errors import ExtractionError as DocumentAiError
from document_ai.ocr import PaddleReader
from document_ai.review import extract_for_review

from app.config import settings
from app.worker.extractor import ExtractionError

log = logging.getLogger("extract-worker")

_DISTRIBUTION = "skala-document-ai"


def installed_commit() -> str:
    """The document-ai commit uv installed (from the lock), used as document_ai_version.
    Read from the install record so it can never drift from what actually runs."""
    raw = metadata.distribution(_DISTRIBUTION).read_text("direct_url.json")
    commit = json.loads(raw or "{}").get("vcs_info", {}).get("commit_id")
    if not commit:
        raise RuntimeError(f"{_DISTRIBUTION} is not installed from a pinned git commit")
    return commit


class DocumentAiExtractor:
    def __init__(self, *, model_dir: Path | None, mode: str = "auto", version: str | None = None) -> None:
        self.version = version or installed_commit()
        self._model_dir = model_dir
        self._mode = mode
        # One OCR reader per worker process, created in warm_up(). document-ai cannot take it yet
        # (extract_document builds its own PaddleReader per call); see _reader_options().
        self._reader: PaddleReader | None = None

    @classmethod
    def from_settings(cls) -> "DocumentAiExtractor":
        return cls(model_dir=settings.document_ai_model_dir, mode=settings.document_ai_mode)

    def warm_up(self) -> float:
        """Load the OCR models once at worker start. A deployment problem (MODEL_NOT_CONFIGURED,
        MODEL_FILES_MISSING, OCR_DEPENDENCY_MISSING) then stops the worker before it claims any job,
        instead of failing every claim. Returns the seconds it took."""
        started = time.perf_counter()
        try:
            self._reader = PaddleReader(self._model_dir)
        except DocumentAiError as e:
            raise ExtractionError(e.code, str(e)) from e
        return time.perf_counter() - started

    def _reader_options(self) -> dict[str, Any]:
        """The only place that tells document-ai how to read with OCR.

        TODO(document-ai): once extract_for_review accepts an injected reader (agreed 11/11, not
        built yet), return {"reader": self._reader} here so the models loaded in warm_up() are reused.
        Until then document-ai loads the models again for every document that needs OCR."""
        return {"model_dir": str(self._model_dir) if self._model_dir is not None else None}

    def extract(self, path: Path, *, document_id: str, extraction_run_id: str) -> dict[str, Any]:
        try:
            return extract_for_review(
                path,
                document_id=document_id,
                extraction_run_id=extraction_run_id,
                image_reader=None,  # VLM image reading is off: no key in extract-worker
                # Kept None (agreed 11/12): missing OCR values alone never mean "unreadable";
                # HR decides re-upload requests (docs/real-ocr.md).
                document_quality=None,
                mode=self._mode,
                **self._reader_options(),
            )
        except DocumentAiError as e:
            raise ExtractionError(e.code, str(e)) from e
