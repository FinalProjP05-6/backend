"""Policies HR edits in the service (#120): review, publish, and the active version per program.

HR edits only the authoring YAML (규정 문구·한도·지원/제외 항목). The execution bindings stay the
developer-reviewed ones: a new authoring is compiled with the bindings of the active version, re-pinned
to the new authoring (its hash and version). The compiler's own checks then decide: the same
conditions, inputs and references as the reviewed bindings compile; a changed structure (a condition
added or removed, an input renamed...) is refused and needs a developer review of new bindings.

Versions are append-only. Publishing adds a row and moves `active` to it in one transaction, under a
per-program advisory lock. A program with no published row starts from the image's policy files
(POLICY_AUTHORING_PATH / POLICY_BINDINGS_PATH), the same pair the review-worker image compiles.
"""
import copy
import hashlib
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select, text, update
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
    row: PolicyVersion | None = None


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


def _image_policy(program_code: str) -> Current:
    if settings.policy_authoring_path is None or settings.policy_bindings_path is None:
        raise PolicyEditError(404, "POLICY_NOT_CONFIGURED", "이 지원 종류의 편집 기준 정책이 설정되지 않았습니다.")
    try:
        authoring = settings.policy_authoring_path.read_bytes()
        bindings = parse_policy_yaml(settings.policy_bindings_path.read_bytes())
        author = parse_policy_yaml(authoring)
    except (OSError, PolicyParseError):
        raise PolicyEditError(500, "POLICY_SOURCE_UNREADABLE", "편집 기준 정책 파일을 읽을 수 없습니다.") from None
    if author.get("program_code") != program_code:
        raise PolicyEditError(404, "POLICY_NOT_CONFIGURED", "이 지원 종류의 편집 기준 정책이 설정되지 않았습니다.")
    return Current(SOURCE_IMAGE, program_code, str(author.get("policy_version")), authoring.decode("utf-8"), bindings)


def current(session: Session, program_code: str) -> Current:
    row = session.scalars(select(PolicyVersion).where(
        PolicyVersion.program_code == program_code, PolicyVersion.active)).one_or_none()
    if row is not None:
        return Current(SOURCE_DATABASE, program_code, row.policy_version, row.authoring_yaml, row.bindings, row)
    return _image_policy(program_code)


def history(session: Session, program_code: str) -> list[PolicyVersion]:
    return list(session.scalars(select(PolicyVersion).where(PolicyVersion.program_code == program_code)
                                .order_by(PolicyVersion.id.desc())))


def _error(code: str, message: str) -> dict[str, str]:
    return {"code": code, "message": message}


def review(session: Session, program_code: str, authoring_yaml: str) -> Reviewed:
    """Compile a candidate authoring with the current bindings. Nothing is saved."""
    base = current(session, program_code)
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
    elif version == base.policy_version or session.scalar(select(PolicyVersion.id).where(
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


def publish(session: Session, program_code: str, authoring_yaml: str, *, created_by: str | None,
            note: str | None) -> PolicyVersion:
    """Review again under the program lock, then add the row and make it the only active one.
    The caller commits. Raises PolicyEditError(422) with the errors when the candidate is refused."""
    # Serialize publishes per program: two HR screens cannot both base a version on the same one.
    session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": f"policy_versions:{program_code}"})
    reviewed = review(session, program_code, authoring_yaml)
    if not reviewed.valid:
        raise PolicyEditError(422, "POLICY_REFUSED", "규정을 게시할 수 없습니다.", {"errors": reviewed.errors})
    session.execute(update(PolicyVersion).where(PolicyVersion.program_code == program_code, PolicyVersion.active)
                    .values(active=False))
    row = PolicyVersion(
        program_code=program_code, policy_version=reviewed.policy_version, policy_sha256=reviewed.policy_sha256,
        authoring_sha256=reviewed.bindings["authoring_sha256"], authoring_yaml=authoring_yaml,
        bindings=reviewed.bindings, runtime_policy=reviewed.runtime_policy.decode("utf-8"), active=True,
        based_on=reviewed.current.policy_version, note=note, created_by=created_by)
    session.add(row)
    session.flush()
    return row


def active_runtime(session: Session, program_code: str) -> tuple[str, bytes] | None:
    """(policy_sha256, compiled runtime policy bytes) of the program's active published version, or
    None when nothing was published (the review-worker keeps its image policy)."""
    row = session.execute(select(PolicyVersion.policy_sha256, PolicyVersion.runtime_policy).where(
        PolicyVersion.program_code == program_code, PolicyVersion.active)).one_or_none()
    return None if row is None else (row[0], row[1].encode("utf-8"))
