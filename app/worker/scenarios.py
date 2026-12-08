"""Which document-ai scenario reads a claim's documents, and which result contract versions it accepts.

The server picks the scenario from the claim's program_code, never from a value the user sends.
document-ai reads a document only as the scenario it is told (document-ai #177: a vehicle registration
is read with scenario_id='vehicle_registration'), and each scenario returns its own contract versions.

Adding a program means one entry here; the extract-worker and the claim view have no per-program branch.
A scenario without a policy (policy_review=False) is not sent to review-worker: its reading goes
straight to HR, and nothing from it reaches the tuition policy, J5 or the amount calculation.
A scenario document-ai cannot read in accurate mode (accurate=False) is read in auto there, and its
reuse key says so (result_version).
"""
from dataclasses import dataclass

from app.worker.extractor import (
    EXTRACTION_SCHEMA_VERSION,
    FOLLOWUP_ACTIONS,
    REVIEW_SCHEMA_VERSION,
)
from app.worker.source_items import ITEM_PROFILE_SUFFIX

TUITION = "tuition"
VEHICLE_REGISTRATION = "vehicle_registration"
MEDICAL = "medical"
# extract_document_ai marks a result read in accurate mode with this (after the commit).
ACCURATE_SUFFIX = "+accurate"


@dataclass(frozen=True)
class Scenario:
    scenario_id: str
    extraction_schema_versions: frozenset[str]
    review_schema_versions: frozenset[str]
    # True: a saved result is queued for review-worker (policy check). False: no policy yet, HR reads it.
    policy_review: bool = True
    # False: document-ai refuses mode=accurate for this scenario (INVALID_MODE), so it is read in auto.
    accurate: bool = True
    # review.followup.action values this scenario's contract returns. Anything else is a contract error.
    followup_actions: frozenset[str] = FOLLOWUP_ACTIONS
    # False: an approval pays nothing (자동차등록증 confirms a tax-free allowance, not a reimbursement),
    # so HR approves without an amount and an amount is refused (app/api/claims.py create_decision).
    # Independent of policy_review: 의료비 has no policy yet but pays the approved amount.
    pays_out: bool = True
    # Where Decision AI gets the questions for this program's AI conditions. True: compiled from the BE
    # policy (RuntimeConditionProvider, tuition). False: Decision AI's own packaged profile for the
    # policy version (VEHICLE VH-DESIGN, decision-ai #85/#90), so that policy version must match it.
    policy_questions: bool = True


SCENARIOS: dict[str, Scenario] = {
    "TUITION": Scenario(TUITION, frozenset({EXTRACTION_SCHEMA_VERSION}), frozenset({REVIEW_SCHEMA_VERSION})),
    # document-ai #177/#185. Reviewed with the vehicle design policy (#122, VH-DESIGN, team assumption):
    # document kind and key fields by rule, ownership form by Decision AI C3. Nothing is paid (benefit
    # kind none): HR approves without an amount. Owner match with the employee is not decided yet.
    "VEHICLE": Scenario(VEHICLE_REGISTRATION, frozenset({"document-vehicle-registration-v3-draft"}),
                        frozenset({"document-vehicle-review-v2-draft"}), pays_out=False,
                        policy_questions=False),
    # document-ai #187. One form (진료비 계산서·영수증), read only: no medical policy yet (a made-up one
    # would be a separate version), so HR reads it. No accurate mode. followup "none" means every
    # field was read; HR still decides (claim_status: anything but reupload/policy wait is hr_review).
    # It pays out: HR approves an amount up to the request, with a reason (no policy amount to match).
    "MEDICAL": Scenario(MEDICAL, frozenset({"document-medical-receipt-v1-draft"}),
                        frozenset({"document-medical-review-v1-draft"}), policy_review=False, accurate=False,
                        followup_actions=frozenset({"hr_review", "none"})),
}
# Claims made without an application (before #50, and the bare demo upload) are tuition.
DEFAULT_PROGRAM = "TUITION"


class UnsupportedProgram(Exception):
    """The claim's program_code has no scenario. Retrying will not help."""


def pays_out(program_code: str | None) -> bool:
    """Whether an approval of this program pays an amount. An unknown program (or none: tuition before
    #50) pays out, so approval keeps requiring an amount."""
    try:
        return for_program(program_code).pays_out
    except UnsupportedProgram:
        return True


def policy_questions(program_code: str | None) -> bool:
    """Whether Decision AI asks this program's AI conditions with questions from the BE policy (True)
    or with its packaged profile (False). An unknown program keeps the default."""
    try:
        return for_program(program_code).policy_questions
    except UnsupportedProgram:
        return True


def policy_review(program_code: str | None) -> bool:
    """Whether a claim's documents get a policy check. An unknown program keeps the default (its
    extraction already fails with UNSUPPORTED_PROGRAM), so the claim view never invents a state."""
    try:
        return for_program(program_code).policy_review
    except UnsupportedProgram:
        return True


def accurate(scenario_id: str) -> bool:
    """Whether document-ai reads this scenario in accurate mode (extract_document_ai). An id no
    program uses keeps the configured mode: document-ai rejects the id itself."""
    return all(s.accurate for s in SCENARIOS.values() if s.scenario_id == scenario_id)


def for_program(program_code: str | None) -> Scenario:
    try:
        return SCENARIOS[program_code or DEFAULT_PROGRAM]
    except KeyError:
        raise UnsupportedProgram(program_code) from None


def result_version(extractor_version: str, scenario: Scenario) -> str:
    """Stored as document_ai_version, the reuse key with input_sha256. The same file read as another
    scenario is another result, so other scenarios are marked; tuition keeps the plain version so
    results saved before scenarios existed stay reusable. Source items are tuition only (never
    requested for other scenarios), so their mark is dropped there. A scenario read in auto though the
    worker is set to accurate (Scenario.accurate) drops the accurate mark: the key names the mode that
    actually ran, so switching the worker's mode keeps reusing it."""
    if scenario.scenario_id == TUITION:
        return extractor_version
    version = extractor_version.removesuffix(ITEM_PROFILE_SUFFIX)
    if not scenario.accurate:
        version = version.removesuffix(ACCURATE_SUFFIX)
    return f"{version}+scenario={scenario.scenario_id}"
