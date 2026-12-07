"""Which document-ai scenario reads a claim's documents, and which result contract versions it accepts.

The server picks the scenario from the claim's program_code, never from a value the user sends.
document-ai reads a document only as the scenario it is told (document-ai #177: a vehicle registration
is read with scenario_id='vehicle_registration'), and each scenario returns its own contract versions.

Adding a program means one entry here; the extract-worker and the claim view have no per-program branch.
A scenario without a policy (policy_review=False) is not sent to review-worker: its reading goes
straight to HR, and nothing from it reaches the tuition policy, J5 or the amount calculation.
"""
from dataclasses import dataclass

from app.worker.extractor import EXTRACTION_SCHEMA_VERSION, REVIEW_SCHEMA_VERSION
from app.worker.source_items import ITEM_PROFILE_SUFFIX

TUITION = "tuition"
VEHICLE_REGISTRATION = "vehicle_registration"


@dataclass(frozen=True)
class Scenario:
    scenario_id: str
    extraction_schema_versions: frozenset[str]
    review_schema_versions: frozenset[str]
    # True: a saved result is queued for review-worker (policy check). False: no policy yet, HR reads it.
    policy_review: bool = True


SCENARIOS: dict[str, Scenario] = {
    "TUITION": Scenario(TUITION, frozenset({EXTRACTION_SCHEMA_VERSION}), frozenset({REVIEW_SCHEMA_VERSION})),
    # document-ai #177/#185. Read only: owner match with the employee and 비과세 eligibility are not
    # decided here (no policy yet), so the result is not queued for review-worker.
    "VEHICLE": Scenario(VEHICLE_REGISTRATION, frozenset({"document-vehicle-registration-v3-draft"}),
                        frozenset({"document-vehicle-review-v2-draft"}), policy_review=False),
}
# Claims made without an application (before #50, and the bare demo upload) are tuition.
DEFAULT_PROGRAM = "TUITION"


class UnsupportedProgram(Exception):
    """The claim's program_code has no scenario. Retrying will not help."""


def policy_review(program_code: str | None) -> bool:
    """Whether a claim's documents get a policy check. An unknown program keeps the default (its
    extraction already fails with UNSUPPORTED_PROGRAM), so the claim view never invents a state."""
    try:
        return for_program(program_code).policy_review
    except UnsupportedProgram:
        return True


def for_program(program_code: str | None) -> Scenario:
    try:
        return SCENARIOS[program_code or DEFAULT_PROGRAM]
    except KeyError:
        raise UnsupportedProgram(program_code) from None


def result_version(extractor_version: str, scenario: Scenario) -> str:
    """Stored as document_ai_version, the reuse key with input_sha256. The same file read as another
    scenario is another result, so other scenarios are marked; tuition keeps the plain version so
    results saved before scenarios existed stay reusable. Source items are tuition only (never
    requested for other scenarios), so their mark is dropped there."""
    if scenario.scenario_id == TUITION:
        return extractor_version
    return f"{extractor_version.removesuffix(ITEM_PROFILE_SUFFIX)}+scenario={scenario.scenario_id}"
