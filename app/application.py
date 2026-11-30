"""What the applicant enters with a claim. Stored as submitted (claims.application) and never edited.

Only requested_amount feeds the Rule Engine today (money.requested_amount, source=application).
The other values are shown to HR next to the document values; comparing them is the policy's job,
not BE's. Names and the student are personal data: never log them.
"""
import hashlib
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

ProgramCode = Literal["TUITION"]


class Application(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    program_code: ProgramCode
    # Who the support is for: the employee or a child (사규 학자금 대상).
    beneficiary: Literal["self", "child"]
    student_name: str = Field(min_length=1, max_length=50)
    academic_year: int = Field(ge=2000, le=2100)
    # "1"/"2" regular semesters; summer/winter for 계절학기 (excluded by the policy, still recorded).
    semester: Literal["1", "2", "summer", "winter"]
    requested_amount: int = Field(ge=0, le=100_000_000)


def stored(app: Application) -> dict[str, Any]:
    """The JSON kept in claims.application (program_code is its own column)."""
    return app.model_dump(mode="json", exclude={"program_code"})


def application_sha256(application: dict[str, Any] | None) -> str | None:
    if application is None:
        return None
    canonical = json.dumps(application, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()
