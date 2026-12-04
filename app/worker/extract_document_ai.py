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
from app.worker.scenarios import accurate
from app.worker.source_items import ITEM_PROFILE_SUFFIX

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
    def __init__(self, *, model_dir: Path | None, mode: str = "auto", version: str | None = None,
                 include_items: bool = False) -> None:
        commit = version or installed_commit()
        # Stored as document_ai_version and used as the reuse key with input_sha256. Results of
        # another mode must not be reused, so non-default modes are marked; auto keeps the plain
        # commit so results saved before modes were configurable stay reusable.
        # (scenarios.ACCURATE_SUFFIX is the accurate mark, dropped for scenarios read in auto.)
        self.version = commit if mode == "auto" else f"{commit}+{mode}"
        self._include_items = include_items
        if include_items:
            self.version += ITEM_PROFILE_SUFFIX
        self._model_dir = model_dir
        self._mode = mode
        # One OCR reader per worker process, created in warm_up() and passed to every call.
        self._reader: PaddleReader | None = None

    @classmethod
    def from_settings(cls) -> "DocumentAiExtractor":
        return cls(model_dir=settings.document_ai_model_dir, mode=settings.document_ai_mode,
                   include_items=settings.document_ai_include_items)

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

        After warm_up() the reader loaded there is reused (document-ai `ocr_reader`, #21), so the
        models are not loaded again for every document. Without warm_up() (scripts, tests)
        document-ai loads them from model_dir. document-ai refuses both at once.
        One reader per worker process: the worker handles one job at a time."""
        if self._reader is not None:
            return {"ocr_reader": self._reader}
        return {"model_dir": str(self._model_dir) if self._model_dir is not None else None}

    def extract(self, path: Path, *, document_id: str, extraction_run_id: str,
                scenario_id: str = "tuition") -> dict[str, Any]:
        # Tuition is document-ai's default: the call stays exactly as before, so a document-ai
        # without scenarios (the pinned ca067a8) keeps working. Others are passed explicitly.
        scenario = {} if scenario_id == "tuition" else {"scenario_id": scenario_id}
        # Source items are a tuition projection; document-ai refuses them for other scenarios.
        items = self._include_items and scenario_id == "tuition"
        # document-ai refuses accurate for some scenarios (medical, #187): read those in auto.
        # scenarios.result_version drops the accurate mark from their reuse key to match.
        mode = "auto" if self._mode == "accurate" and not accurate(scenario_id) else self._mode
        try:
            result = extract_for_review(
                path,
                document_id=document_id,
                extraction_run_id=extraction_run_id,
                image_reader=None,  # VLM image reading is off: no key in extract-worker
                # Kept None (agreed 11/12): missing OCR values alone never mean "unreadable";
                # HR decides re-upload requests (docs/real-ocr.md).
                document_quality=None,
                mode=mode,
                **scenario,
                **self._reader_options(),
                **({"include_items": True} if items else {}),
            )
            if items and not isinstance(result.get("item_result"), dict):
                raise ExtractionError("UNEXPECTED_RESULT", "requested item projection is absent")
            return result
        except DocumentAiError as e:
            raise ExtractionError(e.code, str(e)) from e
