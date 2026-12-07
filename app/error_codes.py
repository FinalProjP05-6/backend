"""Job error codes and how the worker and the API treat them.

document-ai codes are taken as-is from document_ai.ExtractionError (main 4d0e2cf, #18 and #27 merged; unchanged through ca067a8, #83).
BE adds its own codes only for failures that happen outside document-ai.
Rule Engine codes (POLICY_*, RULE_ENGINE_ERROR) are not listed here: review-worker takes their
retry flag from app/rule_engine/be_adapter.py (ERROR_CATALOG), as tests/rule_engine expects.

Neither category is the applicant's fault on screen: both end as "system failure".
`input` only tells HR/operators that a re-upload would likely fix it.
"""

from typing import Literal

Category = Literal["input", "config", "transient", "internal"]

# The file itself cannot be processed. Retrying gives the same answer.
INPUT = frozenset({
    "FILE_TOO_LARGE", "UNSUPPORTED_FILE", "INVALID_DOCUMENT", "ENCRYPTED_DOCUMENT",
    "IMAGE_TOO_LARGE", "PAGE_LIMIT_EXCEEDED",
})

# review-worker start-up problems (it exits before claiming jobs; never stored on a job).
POLICY_NOT_CONFIGURED = "POLICY_NOT_CONFIGURED"
REVIEW_FIXTURE_INVALID = "REVIEW_FIXTURE_INVALID"
DECISION_CLIENT_UNAVAILABLE = "DECISION_CLIENT_UNAVAILABLE"
REVIEW_CONTEXT_INVALID = "REVIEW_CONTEXT_INVALID"
SCHOOL_REGISTRY_INVALID = "SCHOOL_REGISTRY_INVALID"

INVALID_SCENARIO = "INVALID_SCENARIO"
UNSUPPORTED_PROGRAM = "UNSUPPORTED_PROGRAM"
# review job: the claim's program has no policy loaded in this review-worker (#122). Never reviewed
# with another program's policy.
POLICY_PROGRAM_NOT_CONFIGURED = "POLICY_PROGRAM_NOT_CONFIGURED"

# Deployment or caller (BE) mistake. Retrying gives the same answer until someone fixes it.
CONFIG = frozenset({
    "MODEL_NOT_CONFIGURED", "MODEL_FILES_MISSING",
    "OCR_DEPENDENCY_MISSING", "PDF_DEPENDENCY_MISSING", "PREPROCESS_DEPENDENCY_MISSING",
    "INVALID_MODE", "INVALID_IDENTIFIER", "INVALID_LIMIT", "INVALID_OCR_CONFIGURATION",
    # document-ai #177: the scenario BE asked for is not one the installed document-ai reads.
    INVALID_SCENARIO,
    # BE: the claim's program_code has no document scenario (app/worker/scenarios.py).
    UNSUPPORTED_PROGRAM, POLICY_PROGRAM_NOT_CONFIGURED,
    POLICY_NOT_CONFIGURED, REVIEW_FIXTURE_INVALID, DECISION_CLIENT_UNAVAILABLE,
    REVIEW_CONTEXT_INVALID,
    SCHOOL_REGISTRY_INVALID,
    # Upload storage (app/storage.py): wrong settings or no access (no bucket, denied, no credentials).
    "STORAGE_CONFIG_ERROR",
})
STORAGE_CONFIG_ERROR = "STORAGE_CONFIG_ERROR"
# Upload storage temporarily unreachable (S3 connection, timeout, 5xx, throttling). Transient: retried.
STORAGE_UNAVAILABLE = "STORAGE_UNAVAILABLE"

# BE-side failures that retrying will not fix.
DOCUMENT_NOT_FOUND = "DOCUMENT_NOT_FOUND"
INPUT_FILE_MISSING = "INPUT_FILE_MISSING"
INPUT_SHA256_MISMATCH = "INPUT_SHA256_MISMATCH"
UNEXPECTED_RESULT = "UNEXPECTED_RESULT"
# review job: no saved extraction result of that document matches the job's input_sha256.
EXTRACTION_RESULT_NOT_FOUND = "EXTRACTION_RESULT_NOT_FOUND"
INTERNAL = frozenset({
    DOCUMENT_NOT_FOUND, INPUT_FILE_MISSING, INPUT_SHA256_MISMATCH, UNEXPECTED_RESULT,
    EXTRACTION_RESULT_NOT_FOUND,
})

# Decision AI returned an error that decision_ai.is_retryable_error() accepts (timeout,
# connection_error, rate_limit, service_unavailable). Transient: the review job is retried.
DECISION_UNAVAILABLE = "DECISION_UNAVAILABLE"

# Saving the result failed: either preparing it (record, summary, hash; fails the same way every
# time, so never retried) or the one-transaction save itself (rolled back). The save is retried,
# except for SQLSTATE class 22 (data exception, e.g. a NUL character in OCR text that JSONB
# rejects), which fails the same way every time; the worker decides from the SQLSTATE.
RESULT_SAVE_FAILED = "RESULT_SAVE_FAILED"

# Unclassified exception in the worker: retried like document-ai's EXTRACTION_FAILED.
WORKER_ERROR = "WORKER_ERROR"
# Set by the queue when a worker kept losing its lease until max_attempts.
LEASE_EXPIRED = "LEASE_EXPIRED"


def category(code: str | None) -> Category:
    if code in INPUT:
        return "input"
    if code in CONFIG:
        return "config"
    if code in INTERNAL:
        return "internal"
    # EXTRACTION_FAILED, OCR_*_FAILED, INPUT_UNAVAILABLE, INVALID_EXTRACTION_RESPONSE,
    # unknown future codes, WORKER_ERROR, LEASE_EXPIRED
    return "transient"


def retryable(code: str) -> bool:
    return category(code) == "transient"
