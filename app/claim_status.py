"""Screen status for clients, computed from the extract job and its saved result.

FE draws the four screen states from `screen_status` only and never reads job kinds:
- processing          시스템 처리 중 (queued, running, waiting for retry)
- hr_review           HR 확인 필요
- reupload_candidate  파일 보완 요청 후보 (document-ai followup reject_and_request_reupload; never auto-rejected)
- system_failed       시스템 실패 (input or system error; not the applicant's fault, not an HR rejection)
A claim with no documents yet is `no_documents`.

A finished extraction with followup ready_for_policy_check stays `processing` until review-worker
finishes the policy check (pending/running), then shows hr_review. If the policy check fails it is a
system failure, like a failed extraction. hr_review and reupload_candidate followups do not wait for
the policy check: HR sees them right away, and their policy_check is shown as it progresses.
"""

from collections.abc import Sequence
from typing import Literal

ProcessingStatus = Literal["queued", "retry_wait", "running", "succeeded", "failed"]
# not_available: will not run (the extraction failed) or no result row exists for a finished job.
PolicyCheckStatus = Literal["pending", "running", "completed", "failed", "not_available"]
ScreenStatus = Literal["no_documents", "processing", "hr_review", "reupload_candidate", "system_failed",
                       "approved", "rejected", "supplement_requested"]
# HR decisions (claim_decisions). approved/rejected close the claim; supplement_requested asks the
# applicant for more and policy_inquiry parks it with the policy owner, so a later decision can follow.
DecisionKind = Literal["approved", "rejected", "supplement_requested", "policy_inquiry"]
FINAL_DECISIONS = frozenset({"approved", "rejected"})

# Higher wins when a claim has several documents.
_PRIORITY: dict[str, int] = {"hr_review": 0, "reupload_candidate": 1, "processing": 2, "system_failed": 3}


def processing_status(job_status: str, attempt_count: int) -> ProcessingStatus:
    if job_status == "queued":
        return "retry_wait" if attempt_count > 0 else "queued"
    if job_status in ("failed", "dead"):
        return "failed"
    return job_status  # running, succeeded


def policy_check_status(processing: ProcessingStatus, review_job_status: str | None,
                        has_result: bool) -> PolicyCheckStatus:
    """From the extract stage and the latest review job queued after it."""
    if processing == "failed":
        return "not_available"
    if review_job_status is None:
        # The review job is enqueued in the transaction that finishes the extract job, so a finished
        # reading without one never gets a check: a document read before its program had a policy (#122).
        return "not_available" if processing == "succeeded" else "pending"
    if review_job_status == "queued":
        return "pending"  # also while the review job waits for a retry
    if review_job_status == "running":
        return "running"
    if review_job_status in ("failed", "dead"):
        return "failed"
    return "completed" if has_result else "not_available"


def document_screen_status(processing: ProcessingStatus, followup_action: str | None,
                           policy_check: PolicyCheckStatus) -> ScreenStatus:
    if processing == "failed":
        return "system_failed"
    if processing != "succeeded":
        return "processing"
    if followup_action == "reject_and_request_reupload":
        return "reupload_candidate"
    if followup_action == "ready_for_policy_check":
        if policy_check in ("pending", "running"):
            return "processing"
        if policy_check == "failed":
            return "system_failed"
    return "hr_review"


def claim_policy_check_status(documents: Sequence[PolicyCheckStatus]) -> PolicyCheckStatus:
    """failed > running > pending > completed. Documents whose check will not run are left out."""
    if not documents:
        return "pending"
    running = [d for d in documents if d != "not_available"]
    if not running:
        return "not_available"
    for status in ("failed", "running", "pending"):
        if status in running:
            return status
    return "completed"


def claim_screen_status(documents: Sequence[ScreenStatus]) -> ScreenStatus:
    if not documents:
        return "no_documents"
    return max(documents, key=_PRIORITY.__getitem__)


def decided_screen_status(base: ScreenStatus, latest_decision: str | None, *,
                          uploaded_after_decision: bool) -> ScreenStatus:
    """An HR decision outranks the computed status. policy_inquiry keeps the claim with HR (hr_review
    or whatever the documents say), since nothing was decided for the applicant yet.

    supplement_requested holds only until the applicant uploads again: with a document uploaded after
    that decision, base (computed from the documents that replaced the earlier ones, see _claim_view in
    app/api/claims.py) decides: processing, then hr_review. The decision history is unchanged and HR
    decides again."""
    if latest_decision in FINAL_DECISIONS:
        return latest_decision  # type: ignore[return-value]
    if latest_decision == "supplement_requested" and not uploaded_after_decision:
        return "supplement_requested"
    return base
