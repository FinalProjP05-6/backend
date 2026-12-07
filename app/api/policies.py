"""규정 YAML 편집 (#120): HR·규정 관리자가 작성용(authoring) YAML을 고치면 다음 검수부터 적용한다.

- GET  /policies/{program_code}           현재 규정(authoring YAML 원문)과 게시 이력
- POST /policies/{program_code}/validate  검증만 한다(저장하지 않음). 바뀐 항목과 오류 목록
- POST /policies/{program_code}           검증을 통과하면 새 버전으로 저장하고 바로 활성화
- POST /policies/{program_code}/versions/{policy_version}/activate
                                          이전 버전(또는 이미지 기준 규정)을 다시 활성화(되돌리기)

검사 연결(bindings)은 개발자 검토본을 그대로 쓰고, 고칠 수 있는 것은 authoring뿐이다(app/policy_store.py).
이미 끝난 검수 결과는 그때의 규정 버전·해시를 그대로 갖는다.

시연 전용(PoC): 역할은 클라이언트가 보내는 X-Demo-Role 헤더라 인증이 아니다. 그래서 게시·되돌리기는
POLICY_EDIT_ENABLED일 때만 열린다(기본 꺼짐, 403 POLICY_EDIT_DISABLED). 운영에는 인증된 관리자 권한이 필요하다.
서비스 게시본은 개발자 검토를 거치지 않았으므로 검수 결과의 policy_ref에 source=service_edit로 남는다.
"""
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app import policy_store
from app.api.demo_actor import DemoActor, allow
from app.config import settings
from app.db import get_session

router = APIRouter(prefix="/policies", tags=["policies"])
EDITORS = ("hr", "policy_admin")


class PolicyHistoryItem(BaseModel):
    id: int
    policy_version: str
    policy_sha256: str
    active: bool
    # 이 버전이 지금 이미지 기준 규정에서 고친 것인지(false면 되돌리기로 다시 쓸 수 없다).
    current_image: bool
    based_on: str | None
    note: str | None
    created_by: str | None
    created_at: datetime


class PolicyView(BaseModel):
    program_code: str
    # database: 서비스에서 게시한 버전. image: 아직 게시한 적이 없어 이미지의 기준 파일을 보여 준다.
    source: str
    policy_version: str
    authoring_yaml: str
    history: list[PolicyHistoryItem]
    # 게시·되돌리기가 열려 있는지(POLICY_EDIT_ENABLED). false면 조회·검증만 된다.
    edit_enabled: bool
    # 예전 이미지 정책에서 고친 게시본이 활성으로 남아 있지만 적용되지 않는 경우 그 버전명(배포로 기준 규정이 바뀜).
    stale_published_version: str | None
    # 이 지원 종류의 가장 최근 검수 결과가 실제로 쓴 규정(policy_ref). 검수가 없으면 null.
    last_review_policy: dict[str, Any] | None


class PolicyEdit(BaseModel):
    authoring_yaml: str = Field(min_length=1)
    # 게시 이력에 남길 메모(바꾼 이유 등). validate에서는 쓰지 않는다.
    note: str | None = Field(default=None, max_length=500)


class PolicyCheckResult(BaseModel):
    valid: bool
    policy_version: str | None
    based_on: str
    # 직전 규정과 달라진 항목(authoring 경로). 검증이 막히기 전에 계산된 만큼만.
    changed_fields: list[str]
    errors: list[dict[str, str]]
    # 통과했을 때 실행 정책의 해시(게시하면 검수 결과에 남는 값).
    policy_sha256: str | None


class PolicyPublished(BaseModel):
    id: int
    program_code: str
    policy_version: str
    policy_sha256: str
    based_on: str | None
    active: bool
    created_at: datetime


def _raise(e: policy_store.PolicyEditError) -> None:
    raise HTTPException(e.status, {"code": e.code, "message": e.message, **e.details}) from None


def _history(session: Session, program_code: str, image_sha: str) -> list[PolicyHistoryItem]:
    return [PolicyHistoryItem(id=r.id, policy_version=r.policy_version, policy_sha256=r.policy_sha256,
                              active=r.active, current_image=r.image_policy_sha256 == image_sha,
                              based_on=r.based_on, note=r.note, created_by=r.created_by,
                              created_at=r.created_at) for r in policy_store.history(session, program_code)]


def _view(session: Session, program_code: str, cur: policy_store.Current) -> PolicyView:
    return PolicyView(program_code=program_code, source=cur.source, policy_version=cur.policy_version,
                      authoring_yaml=cur.authoring_yaml, history=_history(session, program_code, cur.image_policy_sha256),
                      edit_enabled=settings.policy_edit_enabled,
                      stale_published_version=cur.stale_row.policy_version if cur.stale_row else None,
                      last_review_policy=policy_store.last_review_policy(session, program_code))


@router.get("/{program_code}", response_model=PolicyView)
def get_policy(program_code: str, session: Session = Depends(get_session),
               _: DemoActor | None = Depends(allow(*EDITORS))) -> PolicyView:
    try:
        cur = policy_store.current(session, program_code)
    except policy_store.PolicyEditError as e:
        _raise(e)
    return _view(session, program_code, cur)


def _check(reviewed: policy_store.Reviewed) -> PolicyCheckResult:
    changed: list[Any] = reviewed.report.get("changed_fields", []) if reviewed.report else []
    return PolicyCheckResult(valid=reviewed.valid, policy_version=reviewed.policy_version,
                             based_on=reviewed.current.policy_version, changed_fields=[str(c) for c in changed],
                             errors=reviewed.errors, policy_sha256=reviewed.policy_sha256)


@router.post("/{program_code}/validate", response_model=PolicyCheckResult)
def validate_policy(program_code: str, body: PolicyEdit, session: Session = Depends(get_session),
                    _: DemoActor | None = Depends(allow(*EDITORS))) -> PolicyCheckResult:
    try:
        return _check(policy_store.review(session, program_code, body.authoring_yaml))
    except policy_store.PolicyEditError as e:
        _raise(e)


@router.post("/{program_code}", response_model=PolicyPublished, status_code=status.HTTP_201_CREATED)
def publish_policy(program_code: str, body: PolicyEdit, session: Session = Depends(get_session),
                   actor: DemoActor | None = Depends(allow(*EDITORS))) -> PolicyPublished:
    try:
        row = policy_store.publish(session, program_code, body.authoring_yaml,
                                   created_by=actor.user if actor else None, note=body.note)
        session.commit()
    except policy_store.PolicyEditError as e:
        session.rollback()
        _raise(e)
    return PolicyPublished(id=row.id, program_code=row.program_code, policy_version=row.policy_version,
                           policy_sha256=row.policy_sha256, based_on=row.based_on, active=row.active,
                           created_at=row.created_at)


@router.post("/{program_code}/versions/{policy_version}/activate", response_model=PolicyView)
def activate_policy(program_code: str, policy_version: str, session: Session = Depends(get_session),
                    _: DemoActor | None = Depends(allow(*EDITORS))) -> PolicyView:
    """되돌리기: 이전 게시 버전을 다시 활성화한다. 이미지 기준 규정의 버전명을 주면 게시본을 모두 내리고
    이미지 규정으로 돌아간다. 예전 이미지 정책에서 고친 버전은 409 POLICY_BASE_CHANGED."""
    try:
        cur = policy_store.activate(session, program_code, policy_version)
        session.commit()
    except policy_store.PolicyEditError as e:
        session.rollback()
        _raise(e)
    return _view(session, program_code, cur)
