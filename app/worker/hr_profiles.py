"""신청 직원의 HR 기준 정보(이름·생년월일 앞 6자리·배우자 등록) 조회(#127).

자동차등록증 소유자 대조(decision-ai C2·C4)에 쓴다. BE에는 아직 HR 원천(DB)이 없어 지금은 가상 고정 파일
(REVIEW_HR_PROFILES_PATH)에서 applicant_id로 읽는다. HR DB가 생기면 같은 HrProfileSource를 구현해
바꾼다(review-worker는 lookup()만 부른다).

- 파일의 값은 가상 자료만 둔다. 실제 직원 이름·생년월일을 저장소·이미지에 넣지 않는다.
- 이름·생년월일은 로그와 review_results.inputs에 남기지 않는다(대조 결과 boolean과 출처만 남긴다).
- 이름은 Decision AI 요청 문맥(applicant_reference)으로 전달된다. 실제 이름의 외부(Jev) 전송은
  decision-ai #86 결정 전까지 decision-ai가 막는다(text_origin이 synthetic/deidentified일 때만 호출하며,
  업로드 자동 발췌의 auto_masked는 이름 비교에 받지 않는다. decision-ai #113).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

SCHEMA_VERSION = "review-hr-profiles-v1-draft"
_BIRTH = re.compile(r"^\d{6}$")


class HrProfileError(Exception):
    """파일 형식 오류. 워커 시작 단계에서 멈춘다(작업을 가져가지 않는다)."""


@dataclass(frozen=True)
class HrProfile:
    name: str | None
    birth_yymmdd: str | None
    spouse_registered: bool | None
    spouse_name: str | None
    spouse_birth_yymmdd: str | None
    # 결과 기록에 남기는 출처(예: fixture). HR DB 연결 후에는 그 원천 이름.
    source: str
    # HR 원천에서 확인한 표현인지. 가상 고정값도 그 자체로는 검증된 기준값으로 취급한다.
    reference_verified: bool = True

    def digest(self) -> str:
        """재사용 키용 해시. 값 자체는 결과에 남기지 않는다."""
        payload = json.dumps([self.name, self.birth_yymmdd, self.spouse_registered, self.spouse_name,
                              self.spouse_birth_yymmdd, self.source, self.reference_verified],
                             ensure_ascii=False)
        return hashlib.sha256(payload.encode()).hexdigest()


class HrProfileSource(Protocol):
    version: str

    def lookup(self, applicant_id: str | None) -> HrProfile | None: ...


def _text(value, field, limit=100):
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise HrProfileError(f"{field} must be a non-empty string of at most {limit} characters")
    return value


def _birth(value, field):
    if value is None:
        return None
    if not isinstance(value, str) or not _BIRTH.fullmatch(value):
        raise HrProfileError(f"{field} must be six digits (YYMMDD)")
    return value


class FixtureHrProfiles:
    """{"schema_version": ..., "profiles": {"<applicant_id>": {name, birth_yymmdd, spouse_*}}} 가상 파일."""

    def __init__(self, path: Path) -> None:
        try:
            raw = path.read_bytes()
            data = json.loads(raw)
        except (OSError, ValueError) as e:
            raise HrProfileError(f"HR profile file not readable ({type(e).__name__})") from None
        if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
            raise HrProfileError(f"schema_version must be {SCHEMA_VERSION}")
        if set(data) != {"schema_version", "profiles"} or not isinstance(data["profiles"], dict):
            raise HrProfileError("only schema_version and profiles are allowed")
        allowed = {"name", "birth_yymmdd", "spouse_registered", "spouse_name", "spouse_birth_yymmdd"}
        self._profiles: dict[str, HrProfile] = {}
        for applicant, row in data["profiles"].items():
            if not isinstance(row, dict) or not set(row) <= allowed:
                raise HrProfileError("unknown HR profile field")
            spouse = row.get("spouse_registered")
            if spouse is not None and type(spouse) is not bool:
                raise HrProfileError("spouse_registered must be a boolean")
            self._profiles[applicant] = HrProfile(
                name=_text(row.get("name"), "name"), birth_yymmdd=_birth(row.get("birth_yymmdd"), "birth_yymmdd"),
                spouse_registered=spouse, spouse_name=_text(row.get("spouse_name"), "spouse_name"),
                spouse_birth_yymmdd=_birth(row.get("spouse_birth_yymmdd"), "spouse_birth_yymmdd"),
                source="fixture")
        self.version = "fixture-" + hashlib.sha256(raw).hexdigest()[:16]

    def lookup(self, applicant_id: str | None) -> HrProfile | None:
        return self._profiles.get(applicant_id) if applicant_id else None
