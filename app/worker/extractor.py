"""Call site for document-ai. The worker depends on this interface, not on the library,
so the in-process import can later be swapped for an HTTP client."""

from pathlib import Path
from typing import Any, Protocol

from app import error_codes

# Contract versions agreed 11/11 (document-ai PR #18).
EXTRACTION_SCHEMA_VERSION = "document-result-v1-draft"
REVIEW_SCHEMA_VERSION = "document-review-v2-draft"
FOLLOWUP_ACTIONS = frozenset({"ready_for_policy_check", "hr_review", "reject_and_request_reupload"})


class ExtractionError(Exception):
    """Mirrors document_ai.ExtractionError(code, message)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code

    @property
    def retryable(self) -> bool:
        return error_codes.retryable(self.code)


class Extractor(Protocol):
    # Identifies the code that produced a result (document-ai commit, or "mock").
    # Results are reused only for the same input_sha256 and the same version.
    version: str

    def warm_up(self) -> float:
        """Load models once at worker start; raise ExtractionError on a deployment problem.
        Returns the seconds it took."""
        ...

    def extract(self, path: Path, *, document_id: str, extraction_run_id: str,
                scenario_id: str = "tuition") -> dict[str, Any]:
        """Same shape as document_ai.review.extract_for_review: {extraction, review, timing}.
        scenario_id is chosen by the server from the claim (app/worker/scenarios.py).
        Raises ExtractionError on failure."""
        ...
