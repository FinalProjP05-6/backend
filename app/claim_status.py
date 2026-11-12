"""Screen status for clients, computed from the extract job and its saved result.

FE draws the four screen states from `screen_status` only and never reads job kinds:
- processing          시스템 처리 중 (queued, running, waiting for retry)
- hr_review           HR 확인 필요
- reupload_candidate  파일 보완 요청 후보 (document-ai followup reject_and_request_reupload; never auto-rejected)
- system_failed       시스템 실패 (input or system error; not the applicant's fault, not an HR rejection)
A claim with no documents yet is `no_documents`.

Temporary rule until review-worker exists: a finished extraction with followup
ready_for_policy_check also shows hr_review, and the claim's policy_check stage stays pending.
Once review-worker runs, such documents should stay `processing` until the policy check finishes.
"""

from collections.abc import Sequence
from typing import Literal

ProcessingStatus = Literal["queued", "retry_wait", "running", "succeeded", "failed"]
ScreenStatus = Literal["no_documents", "processing", "hr_review", "reupload_candidate", "system_failed"]

# Higher wins when a claim has several documents.
_PRIORITY: dict[str, int] = {"hr_review": 0, "reupload_candidate": 1, "processing": 2, "system_failed": 3}


def processing_status(job_status: str, attempt_count: int) -> ProcessingStatus:
    if job_status == "queued":
        return "retry_wait" if attempt_count > 0 else "queued"
    if job_status in ("failed", "dead"):
        return "failed"
    return job_status  # running, succeeded


def document_screen_status(processing: ProcessingStatus, followup_action: str | None) -> ScreenStatus:
    if processing == "failed":
        return "system_failed"
    if processing != "succeeded":
        return "processing"
    if followup_action == "reject_and_request_reupload":
        return "reupload_candidate"
    return "hr_review"  # hr_review, and ready_for_policy_check until review-worker exists


def claim_screen_status(documents: Sequence[ScreenStatus]) -> ScreenStatus:
    if not documents:
        return "no_documents"
    return max(documents, key=_PRIORITY.__getitem__)
