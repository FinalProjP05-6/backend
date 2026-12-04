"""What the applicant enters with a claim. Stored as submitted (claims.application) and never edited.

requested_amount feeds the Rule Engine as money.requested_amount. academic_year and semester feed it as
application.* facts (rule_facts), so a policy can compare them with the document's values; comparing
is the policy's job, not BE's. Names and the student are personal data: never log them, and they are
not offered as facts.
"""
import hashlib
import json
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

# Each program reads its documents as one document-ai scenario (app/worker/scenarios.py).
ProgramCode = Literal["TUITION", "VEHICLE", "MEDICAL"]


class TuitionApplication(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    program_code: Literal["TUITION"]
    # Who the support is for: the employee or a child (사규 학자금 대상).
    beneficiary: Literal["self", "child"]
    student_name: str = Field(min_length=1, max_length=50)
    academic_year: int = Field(ge=2000, le=2100)
    # "1"/"2" regular semesters; summer/winter for 계절학기 (excluded by the policy, still recorded).
    semester: Literal["1", "2", "summer", "winter"]
    requested_amount: int = Field(ge=0, le=100_000_000)


class VehicleApplication(BaseModel):
    """자동차등록증 (차량 보유 비과세 확인). The applicant enters nothing beyond the program: the owner,
    plate and dates come from the document, and matching them to the employee is HR's (or a later
    policy's) job, not the application's. No amount: nothing is paid out from this document."""
    model_config = ConfigDict(extra="forbid", strict=True)

    program_code: Literal["VEHICLE"]


class MedicalApplication(BaseModel):
    """진료비 계산서·영수증. The applicant enters only the amount asked for; the hospital, patient,
    date and amounts come from the document. requested_amount caps an HR approval (claims.py). Which
    receipt amount (paid / patient burden / non-covered) counts, and whether the patient is the
    employee or family, is a medical policy's job, and there is none yet."""
    model_config = ConfigDict(extra="forbid", strict=True)

    program_code: Literal["MEDICAL"]
    requested_amount: int = Field(ge=0, le=100_000_000)


Application = Annotated[TuitionApplication | VehicleApplication | MedicalApplication,
                        Field(discriminator="program_code")]

# Programs whose approval pays nothing: 자동차등록증 confirms a tax-free allowance, it is not a
# reimbursement. They are approved without an amount (app/api/claims.py create_decision). A claim
# without a program (before #50) is tuition and pays out.
_NO_PAYOUT = frozenset({"VEHICLE"})


def pays_out(program_code: str | None) -> bool:
    return program_code not in _NO_PAYOUT


def stored(app: TuitionApplication | VehicleApplication | MedicalApplication) -> dict[str, Any]:
    """The JSON kept in claims.application (program_code is its own column)."""
    return app.model_dump(mode="json", exclude={"program_code"})


def application_sha256(application: dict[str, Any] | None) -> str | None:
    if application is None:
        return None
    canonical = json.dumps(application, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


# Fact keys a policy can read from the application (app/worker/review_inputs.py).
APPLICATION_PREFIX = "application."
# Regular semesters as document-ai normalizes them (document.semester: int 1|2). 계절학기 has no
# document counterpart, so it is not offered and a check that reads it goes to review.
_SEMESTER_NUMBER = {"1": 1, "2": 2}


def rule_facts(application: dict[str, Any] | None) -> dict[str, int]:
    """Application values offered to the Rule Engine, by name (without the prefix), in the form the
    document gives them. Only values a policy compares with the document: not the student name and not
    the amount (money input). A value that has no such form (계절학기) is left out."""
    if application is None:
        return {}
    facts: dict[str, int] = {}
    if type(application.get("academic_year")) is int:
        facts["academic_year"] = application["academic_year"]
    if application.get("semester") in _SEMESTER_NUMBER:
        facts["semester"] = _SEMESTER_NUMBER[application["semester"]]
    return facts
