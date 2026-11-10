"""Call site for document-ai. The worker depends on this interface, not on the library,
so the in-process import can later be swapped for an HTTP client."""

from pathlib import Path
from typing import Any, Protocol

SCHEMA_VERSION = "document-result-v0-draft"

# Input problems: retrying gives the same answer. Everything else is treated as a
# system error and retried (contract: system failures must not reject the applicant).
NON_RETRYABLE_CODES = frozenset({
    "INVALID_MODE", "INVALID_IDENTIFIER", "INVALID_LIMIT", "FILE_TOO_LARGE", "UNSUPPORTED_FILE",
    "INVALID_DOCUMENT", "ENCRYPTED_DOCUMENT", "IMAGE_TOO_LARGE", "PAGE_LIMIT_EXCEEDED",
})


class ExtractionError(Exception):
    """Mirrors document_ai.ExtractionError(code, message)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code

    @property
    def retryable(self) -> bool:
        return self.code not in NON_RETRYABLE_CODES


class Extractor(Protocol):
    def extract(self, path: Path, *, document_id: str, extraction_run_id: str) -> dict[str, Any]:
        """Same shape as document_ai.extract_document. Raises ExtractionError on failure."""
        ...
