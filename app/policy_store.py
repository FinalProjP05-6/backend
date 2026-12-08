"""Policies HR edits in the service (#120): review, publish, and the active version per program.

HR edits only the authoring YAML (규정 문구·한도·지원/제외 항목). The execution bindings stay the
developer-reviewed ones: a new authoring is compiled with the bindings of the active version, re-pinned
to the new authoring (its hash and version). The compiler's own checks then decide: the same
conditions, inputs and references as the reviewed bindings compile; a changed structure (a condition
added or removed, an input renamed...) is refused and needs a developer review of new bindings.

Versions are append-only. Publishing adds a row and moves `active` to it in one transaction, under a
per-program advisory lock; an earlier version (or the image policy) can be made active again. A program
with no published row starts from the image's policy files (POLICY_AUTHORING_PATH /
POLICY_BINDINGS_PATH), the same pair the review-worker image compiles.

Every version records the image policy it descends from (image_policy_sha256). When a deployment
brings a new image policy, versions edited from the old one stop applying (the worker skips them and
this module shows the image again): a published edit never hides a newer reviewed policy.

Demo scope (PoC): a published version is compiled with the reviewed bindings but was not reviewed by a
developer; results say so (policy_ref.source = service_edit). Publishing is off unless
POLICY_EDIT_ENABLED, because the demo role headers are not an authentication.
"""
import copy
import functools
import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import or_, select, text, update
from sqlalchemy.orm import Session

from app.config import settings
from app.models import PolicyVersion
from app.rule_engine.errors import (
    PolicyParseError,
    RuleEngineError,
    describe_policy_error,
)
from app.rule_engine.policy_compiler import compiled_policy_bytes
from app.rule_engine.policy_loader import parse_policy_yaml
from app.rule_engine.policy_review import review_policy_bytes

SOURCE_DATABASE = "database"
SOURCE_IMAGE = "image"
# policy_ref.source in a review result that ran a version published here (developer review skipped).
RESULT_SOURCE = "service_edit"


class PolicyEditError(Exception):
    """A request the service refuses. status: HTTP status; code: stable error code for the FE."""

    def __init__(self, status: int, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status, self.code, self.message, self.details = status, code, message, details or {}


@dataclass(frozen=True)
class Current:
    """The policy a program runs now, and where it came from."""
    source: str
    program_code: str
    policy_version: str
    authoring_yaml: str
    bindings: dict[str, Any]
    # The image policy this one is (or descends from): what the review-worker image runs.
    image_policy_sha256: str
    row: PolicyVersion | None = None
    # An active version edited from an older image policy, no longer applied (source is then image).
    stale_row: PolicyVersion | None = None


@dataclass(frozen=True)
class Reviewed:
    """A candidate authoring compiled (or refused) against the current bindings."""
    current: Current
    policy_version: str | None
    report: dict[str, Any]
    errors: list[dict[str, str]]
    bindings: dict[str, Any] | None
    runtime_policy: bytes | None
    policy_sha256: str | None

    @property
    def valid(self) -> bool:
        return not self.errors


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@functools.lru_cache(maxsize=8)
def _compile_image(authoring_path: Path, bindings_path: Path, _mtimes: tuple[int, int]) -> tuple[bytes, dict, dict, str]:
    """(authoring bytes, bindings, authoring, runtime policy_sha256) of the image policy files, compiled
    the way the Dockerfile compiles REVIEW_POLICY_PATH, so the hash equals the worker's policy_sha256."""
    authoring = authoring_path.read_bytes()
    bindings = parse_policy_yaml(bindings_path.read_bytes())
    _report, loaded = review_policy_bytes(authoring, bindings=bindings)
    if loaded is None:
        raise PolicyParseError("image policy is not executable")
    return authoring, bindings, parse_policy_yaml(authoring), _sha(compiled_policy_bytes(loaded))


def _source_paths(program_code: str) -> tuple[Path, Path] | None:
    """The image's authoring + bindings pair of a program: POLICY_EXTRA_SOURCES by program (#122), else the
    POLICY_AUTHORING_PATH pair when it is that program's (checked after reading it)."""
    if program_code in settings.policy_extra_sources:
        return settings.policy_extra_sources[program_code]
    a, b = settings.policy_authoring_path, settings.policy_bindings_path
    return None if a is None or b is None else (a, b)


def _image_policy(program_code: str) -> Current:
    paths = _source_paths(program_code)
    if paths is None:
        raise PolicyEditError(404, "POLICY_NOT_CONFIGURED", "이 지원 종류의 편집 기준 정책이 설정되지 않았습니다.")
    a, b = paths
    try:
        authoring, bindings, author, image_sha = _compile_image(a, b, (a.stat().st_mtime_ns, b.stat().st_mtime_ns))
    except (OSError, RuleEngineError):
        raise PolicyEditError(500, "POLICY_SOURCE_UNREADABLE", "편집 기준 정책 파일을 읽을 수 없습니다.") from None
    if author.get("program_code") != program_code:
        raise PolicyEditError(404, "POLICY_NOT_CONFIGURED", "이 지원 종류의 편집 기준 정책이 설정되지 않았습니다.")
    return Current(SOURCE_IMAGE, program_code, str(author.get("policy_version")), authoring.decode("utf-8"),
                   copy.deepcopy(bindings), image_sha)


def _active_row(session: Session, program_code: str) -> PolicyVersion | None:
    return session.scalars(select(PolicyVersion).where(
        PolicyVersion.program_code == program_code, PolicyVersion.active)).one_or_none()


def current(session: Session, program_code: str) -> Current:
    """The active published version if it descends from today's image policy, else the image policy."""
    image = _image_policy(program_code)
    row = _active_row(session, program_code)
    if row is None:
        return image
    if row.image_policy_sha256 != image.image_policy_sha256:
        return Current(**{**image.__dict__, "stale_row": row})
    return Current(SOURCE_DATABASE, program_code, row.policy_version, row.authoring_yaml, row.bindings,
                   row.image_policy_sha256, row)


def history(session: Session, program_code: str) -> list[PolicyVersion]:
    return list(session.scalars(select(PolicyVersion).where(PolicyVersion.program_code == program_code)
                                .order_by(PolicyVersion.id.desc())))


def _error(code: str, message: str) -> dict[str, str]:
    return {"code": code, "message": message}


def review(session: Session, program_code: str, authoring_yaml: str) -> Reviewed:
    """Compile a candidate authoring with the current bindings. Nothing is saved."""
    base = current(session, program_code)
    if base.bindings.get("version_pinned") is True:
        # 게시에는 새 버전명이 필요한데, 이 정책의 버전명은 판단 기준(decision-ai 프로필)과 묶여 있다.
        # 게시해도 review-worker가 쓰지 않으므로(POLICY_VERSION_PINNED) 여기서 미리 막는다(#135).
        return Reviewed(base, None, {}, [_error(
            "POLICY_VERSION_PINNED",
            "이 지원 종류의 규정 버전은 AI 판단 기준과 묶여 있어 서비스에서 게시할 수 없습니다. 개발 배포로 변경해 주세요.")],
            None, None, None)
    content = authoring_yaml.encode("utf-8")
    if len(content) > settings.policy_max_bytes:
        raise PolicyEditError(413, "POLICY_TOO_LARGE", f"규정 YAML은 {settings.policy_max_bytes}바이트 이하여야 합니다.")
    try:
        author = parse_policy_yaml(content)
    except PolicyParseError:
        return Reviewed(base, None, {}, [_error("POLICY_YAML_INVALID", "YAML 형식을 읽을 수 없습니다.")],
                        None, None, None)
    version = author.get("policy_version") if isinstance(author, dict) else None
    errors: list[dict[str, str]] = []
    if not isinstance(author, dict) or author.get("program_code") != program_code:
        errors.append(_error("POLICY_PROGRAM_MISMATCH", f"program_code는 {program_code}여야 합니다."))
    if not isinstance(version, str) or not version.strip():
        errors.append(_error("POLICY_VERSION_REQUIRED", "새 규정 버전명(policy_version)이 필요합니다."))
    elif version == base.policy_version or version == _image_policy(program_code).policy_version or session.scalar(select(PolicyVersion.id).where(
            PolicyVersion.program_code == program_code, PolicyVersion.policy_version == version)) is not None:
        errors.append(_error("POLICY_VERSION_EXISTS",
                             f"규정 버전 {version}은 이미 있습니다. 바꾼 규정에는 새 버전명을 붙여 주세요."))
    elif len(version) > 128:
        errors.append(_error("POLICY_VERSION_TOO_LONG", "규정 버전명은 128자 이하여야 합니다."))
    if errors:
        return Reviewed(base, version if isinstance(version, str) else None, {}, errors, None, None, None)

    # The reviewed bindings, re-pinned to this authoring. Everything else in them stays as reviewed.
    bindings = copy.deepcopy(base.bindings)
    bindings["authoring_sha256"] = _sha(content)
    bindings["policy_version"] = version
    for clause in bindings.get("clauses", []):
        if isinstance(clause, dict) and "policy_version" in clause:
            clause["policy_version"] = version
    try:
        previous = parse_policy_yaml(base.authoring_yaml.encode("utf-8"))
        report, loaded = review_policy_bytes(content, bindings=bindings, previous=previous)
    except RuleEngineError as e:
        info = describe_policy_error(e)
        return Reviewed(base, version, {}, [_error(info.code, info.message)], None, None, None)
    if loaded is None:
        compile_error = report.get("compile_error") or {}
        errors.append(_error(compile_error.get("code", "POLICY_NOT_EXECUTABLE"),
                             compile_error.get("message", "실행할 수 없는 규정입니다.")))
        errors += [_error("POLICY_BLOCKER", reason) for reason in report.get("blockers", [])]
        return Reviewed(base, version, report, errors, None, None, None)
    runtime = compiled_policy_bytes(loaded)
    return Reviewed(base, version, report, [], bindings, runtime, _sha(runtime))


def _require_edit_enabled() -> None:
    if not settings.policy_edit_enabled:
        raise PolicyEditError(403, "POLICY_EDIT_DISABLED",
                              "이 배포에서는 규정 게시가 꺼져 있습니다(POLICY_EDIT_ENABLED, 시연 전용).")


def _lock(session: Session, program_code: str) -> None:
    # Serialize publishes per program: two HR screens cannot both base a version on the same one.
    session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": f"policy_versions:{program_code}"})


def _deactivate(session: Session, program_code: str) -> None:
    session.execute(update(PolicyVersion).where(PolicyVersion.program_code == program_code, PolicyVersion.active)
                    .values(active=False))
    session.flush()


def publish(session: Session, program_code: str, authoring_yaml: str, *, created_by: str | None,
            note: str | None) -> PolicyVersion:
    """Review again under the program lock, then add the row and make it the only active one.
    The caller commits. Raises PolicyEditError(422) with the errors when the candidate is refused."""
    _require_edit_enabled()
    _lock(session, program_code)
    reviewed = review(session, program_code, authoring_yaml)
    if not reviewed.valid:
        raise PolicyEditError(422, "POLICY_REFUSED", "규정을 게시할 수 없습니다.", {"errors": reviewed.errors})
    _deactivate(session, program_code)
    row = PolicyVersion(
        program_code=program_code, policy_version=reviewed.policy_version, policy_sha256=reviewed.policy_sha256,
        authoring_sha256=reviewed.bindings["authoring_sha256"], authoring_yaml=authoring_yaml,
        bindings=reviewed.bindings, runtime_policy=reviewed.runtime_policy.decode("utf-8"),
        image_policy_sha256=reviewed.current.image_policy_sha256, active=True,
        based_on=reviewed.current.policy_version, note=note, created_by=created_by)
    session.add(row)
    session.flush()
    return row


def activate(session: Session, program_code: str, policy_version: str) -> Current:
    """Make an earlier version active again (undo a publish), or the image policy itself when
    policy_version names it. Only versions edited from today's image policy. The caller commits."""
    _require_edit_enabled()
    _lock(session, program_code)
    image = _image_policy(program_code)
    if policy_version == image.policy_version:
        _deactivate(session, program_code)
        return image
    row = session.scalars(select(PolicyVersion).where(
        PolicyVersion.program_code == program_code, PolicyVersion.policy_version == policy_version)).one_or_none()
    if row is None:
        raise PolicyEditError(404, "POLICY_VERSION_NOT_FOUND", f"규정 버전 {policy_version}이 없습니다.")
    if row.image_policy_sha256 != image.image_policy_sha256:
        raise PolicyEditError(409, "POLICY_BASE_CHANGED",
                              "이전 이미지 정책에서 고친 버전이라 다시 쓸 수 없습니다. 지금 규정에서 다시 고쳐 게시해 주세요.")
    _deactivate(session, program_code)
    row.active = True
    session.flush()
    return current(session, program_code)


@dataclass(frozen=True)
class ActiveRef:
    policy_sha256: str
    image_policy_sha256: str
    policy_version: str


def active_ref(session: Session, program_code: str) -> ActiveRef | None:
    """Hashes of the program's active published version, or None (the worker keeps its image policy).
    No policy body: the worker reads it with runtime_policy() only when it has not loaded it yet."""
    row = session.execute(select(PolicyVersion.policy_sha256, PolicyVersion.image_policy_sha256,
                                 PolicyVersion.policy_version).where(
        PolicyVersion.program_code == program_code, PolicyVersion.active)).one_or_none()
    return None if row is None else ActiveRef(*row)


def runtime_policy(session: Session, program_code: str, policy_sha256: str) -> bytes | None:
    body = session.scalar(select(PolicyVersion.runtime_policy).where(
        PolicyVersion.program_code == program_code, PolicyVersion.policy_sha256 == policy_sha256).limit(1))
    return None if body is None else body.encode("utf-8")


def last_review_policy(session: Session, program_code: str) -> dict[str, Any] | None:
    """policy_ref of the program's latest review result: the version a review actually ran."""
    from app.models import Claim, Document, ReviewResult
    program = Claim.program_code == program_code
    if program_code == "TUITION":  # a claim without a program (before #50) is tuition (app/application.py)
        program = or_(program, Claim.program_code.is_(None))
    return session.scalar(select(ReviewResult.policy_ref).join(Document, Document.id == ReviewResult.document_id)
                          .join(Claim, Claim.id == Document.claim_id).where(program)
                          .order_by(ReviewResult.id.desc()).limit(1))
