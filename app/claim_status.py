"""Claim-level status for clients, computed from job states so FE never depends on job kinds.

`failed` means processing could not finish (system or input problem). It is not an HR
decision: the contract says a system failure must not reject the applicant."""

from collections.abc import Mapping, Sequence

from app.jobs import kinds

SUBMITTED = "submitted"
ANALYZING = "analyzing"
HR_REVIEW = "hr_review"
FAILED = "failed"

_TERMINAL_FAILURE = {"failed", "dead"}


def claim_status(latest_by_document: Sequence[Mapping[str, str]]) -> str:
    """latest_by_document: per document, {job kind: status of the latest job of that kind}."""
    if not latest_by_document:
        return SUBMITTED
    if any(s in _TERMINAL_FAILURE for jobs in latest_by_document for s in jobs.values()):
        return FAILED
    if all(jobs.get(kinds.REVIEW) == "succeeded" for jobs in latest_by_document):
        return HR_REVIEW
    # queued, running, waiting for retry, or review not created yet
    return ANALYZING
