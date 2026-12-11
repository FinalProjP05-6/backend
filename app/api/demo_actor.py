"""시연용 역할 (12/2 시연, #60).

첫 화면에서 가상 신청자/HR을 고르면 FE가 요청마다 아래 두 헤더를 붙이고, BE는 그 값으로 역할별 동작만 나눈다
(11/27 팀 합의). 헤더는 누구나 바꿀 수 있으므로 이 모듈은 사용자를 확인하지 않는다. 정식 로그인은 시연 후 과제다.

역할 확인은 이 모듈 한 곳에만 있다.
- allow(...): 엔드포인트가 받는 역할을 정하는 의존성. 헤더를 읽고, 다른 역할이면 403.
- scope_claims / visible_claim: 신청 조회 계층. employee에게는 본인 신청만 보이고, 남의 신청은 없는 신청과
  같은 404가 된다(있는지 드러내지 않는다).

DEMO_ROLE_CHECK=false(로컬 개발·기존 테스트)이면 헤더를 보지 않고 actor는 None이다. 이때는 전부 열린다.
헤더 값은 로그에 남기지 않는다(가상 값이어도 이름 형태일 수 있다).
"""
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Annotated, Literal, get_args

from fastapi import Header, HTTPException, status
from sqlalchemy import Select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Claim

# 헤더 이름은 FE와 맞추는 값이다. 바뀌면 여기만 고친다.
ROLE_HEADER = "X-Demo-Role"
USER_HEADER = "X-Demo-User"

# policy_admin: 규정 관리자(#120). 규정 YAML 편집만 하고 신청은 보지 않는다.
# admin: 시스템 관리자(#199). 작업 상태·재처리·감사 로그(/admin)만 보고 신청 업무 API는 쓰지 않는다.
DemoRole = Literal["employee", "hr", "policy_admin", "admin"]
ROLES: tuple[str, ...] = get_args(DemoRole)

# 가상 사용자 ID. 브라우저 fetch는 헤더에 한글 같은 비 Latin-1 문자를 넣지 못하므로 ASCII로 정한다.
USER_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,64}")

DEMO_ROLE_REQUIRED = "DEMO_ROLE_REQUIRED"
DEMO_ROLE_FORBIDDEN = "DEMO_ROLE_FORBIDDEN"


@dataclass(frozen=True)
class DemoActor:
    role: DemoRole
    # applicant: 필수, claims.applicant_id와 비교한다. hr: 선택, 결정자 이름(decided_by)으로 쓴다.
    # repr에서 빼서 예외·디버그 출력에 값이 찍히지 않게 한다.
    user: str | None = field(repr=False)


def _required(message: str) -> HTTPException:
    return HTTPException(status.HTTP_401_UNAUTHORIZED, {"code": DEMO_ROLE_REQUIRED, "message": message})


def _parse(role: str | None, user: str | None) -> DemoActor:
    if role not in ROLES:
        # 값을 메시지에 되풀이하지 않는다.
        raise _required(f"시연용 역할 헤더 {ROLE_HEADER}(employee, hr, policy_admin 또는 admin)가 필요합니다.")
    if user is not None and not USER_PATTERN.fullmatch(user):
        raise _required(f"{USER_HEADER}는 영문·숫자·._- 1~64자입니다.")
    if role == "employee" and user is None:
        raise _required(f"employee 역할에는 {USER_HEADER}(가상 사용자 ID)가 필요합니다.")
    return DemoActor(role=role, user=user)  # type: ignore[arg-type]


def allow(*roles: DemoRole) -> Callable[..., DemoActor | None]:
    """Dependency: the endpoint takes these demo roles. Missing or malformed headers → 401
    DEMO_ROLE_REQUIRED, another role → 403 DEMO_ROLE_FORBIDDEN. None when DEMO_ROLE_CHECK is off."""
    allowed = frozenset(roles)

    def dependency(
        role: Annotated[str | None, Header(alias=ROLE_HEADER, description="시연용 역할: employee | hr | policy_admin | admin")] = None,
        user: Annotated[str | None, Header(alias=USER_HEADER, description="시연용 가상 사용자 ID")] = None,
    ) -> DemoActor | None:
        if not settings.demo_role_check:
            return None
        actor = _parse(role, user)
        if actor.role not in allowed:
            raise HTTPException(status.HTTP_403_FORBIDDEN, {
                "code": DEMO_ROLE_FORBIDDEN, "message": f"{actor.role} 시연용 역할로는 할 수 없는 요청입니다."})
        return actor

    return dependency


def scope_claims(query: Select, actor: DemoActor | None) -> Select:
    """Claims this actor may see. employee: own claims only (claims created before #60 have no
    applicant_id and never match). hr and check off: all."""
    if actor is not None and actor.role == "employee":
        return query.where(Claim.applicant_id == actor.user)
    return query


def visible_claim(session: Session, claim_id: int, actor: DemoActor | None, *, for_update: bool = False) -> Claim:
    """One claim, or 404 when it does not exist or is not this applicant's (same response for both)."""
    claim = session.get(Claim, claim_id, with_for_update=for_update)
    if claim is None or (actor is not None and actor.role == "employee" and claim.applicant_id != actor.user):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "claim not found")
    return claim
