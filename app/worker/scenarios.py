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
    # Independent of policy_review: 의료비 is checked by a policy that calculates no amount, and pays the
    # amount HR approves.
    pays_out: bool = True


SCENARIOS: dict[str, Scenario] = {
    "TUITION": Scenario(TUITION, frozenset({EXTRACTION_SCHEMA_VERSION}), frozenset({REVIEW_SCHEMA_VERSION})),
    # document-ai #177/#185. Reviewed by the vehicle policy (#127, policies/examples/vehicle_registration_v1_*:
    # project design VH-D01~D08, not 사규): rules + Decision AI C1~C6, recognized / not recognized /
    # resubmit / HR review. HR still decides; an approval pays nothing.
    "VEHICLE": Scenario(VEHICLE_REGISTRATION, frozenset({"document-vehicle-registration-v3-draft"}),
                        frozenset({"document-vehicle-review-v2-draft"}), pays_out=False),
    # document-ai #187. One form (진료비 계산서·영수증). Reviewed by the medical policy (#153,
    # policies/examples/medical_receipt_v1_*: project design MED-D01~D06, not 사규) using only what Document AI
    # reads: document kind, patient name·service date, Decision AI M2 (patient in the HR household) and
    # M5 (paid). No accurate mode. The policy confirms and does not calculate an amount: HR approves an
    # amount up to the request, with a reason.
    "MEDICAL": Scenario(MEDICAL, frozenset({"document-medical-receipt-v1-draft"}),
                        frozenset({"document-medical-review-v1-draft"}), accurate=False,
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
