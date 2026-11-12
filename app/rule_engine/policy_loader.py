"""정책 파일 I/O, YAML 파싱, 순수 검증과 명시적 버전 조회를 분리한다."""

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from types import MappingProxyType

from pydantic import ValidationError
import yaml

from .policy_schemas import PolicyCondition, PolicyDefinition
from .schemas import PolicyRef
from .errors import (
    PolicyConditionNotFoundError, PolicyNotExecutableError, PolicyNotFoundError,
    PolicyParseError, PolicyValidationError,
)

MAX_POLICY_BYTES = 1024 * 1024
MAX_YAML_DEPTH = 32


class _PolicyYamlLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        # 덮어쓰기·병합 키에 의해 중복 설정이 숨겨지지 않게 한다.
        seen = set()
        for key_node, _ in node.value:
            if key_node.tag != "tag:yaml.org,2002:str" or key_node.value == "<<":
                raise PolicyParseError("정책 객체의 키는 병합 키가 아닌 문자열이어야 합니다.")
            if key_node.value in seen:
                raise PolicyParseError("YAML 객체에 중복 키가 있습니다.")
            seen.add(key_node.value)
        return super().construct_mapping(node, deep=deep)


def read_policy_file(path: str | Path) -> bytes:
    """파일만 읽는다. 파일 없음·권한 오류는 OSError로 호출자에게 전달한다."""
    with Path(path).open("rb") as stream:
        content = stream.read(MAX_POLICY_BYTES + 1)
    if len(content) > MAX_POLICY_BYTES:
        raise PolicyParseError("정책 파일이 허용 크기를 초과했습니다.")
    return content


def parse_policy_yaml(content: bytes) -> dict:
    """전달된 UTF-8 바이트를 파싱하며 파일·DB·스토리지에는 접근하지 않는다."""
    if not isinstance(content, bytes):
        raise PolicyParseError("정책 원본은 bytes로 전달해야 합니다.")
    if len(content) > MAX_POLICY_BYTES:
        raise PolicyParseError("정책 원본이 허용 크기를 초과했습니다.")
    try:
        text = content.decode("utf-8")
        depth = 0
        for event in yaml.parse(text, Loader=yaml.SafeLoader):
            if isinstance(event, yaml.events.AliasEvent):
                raise PolicyParseError("정책 YAML에서는 별칭을 허용하지 않습니다.")
            if isinstance(event, (yaml.events.MappingStartEvent, yaml.events.SequenceStartEvent)):
                depth += 1
                if depth > MAX_YAML_DEPTH:
                    raise PolicyParseError("정책 YAML의 중첩 깊이가 허용 범위를 초과했습니다.")
            elif isinstance(event, (yaml.events.MappingEndEvent, yaml.events.SequenceEndEvent)):
                depth -= 1
        data = yaml.load(text, Loader=_PolicyYamlLoader)
    except PolicyParseError:
        # 별칭·중복 키·깊이 제한의 기존 진단을 그대로 유지한다.
        raise
    except (ValueError, yaml.YAMLError) as exc:
        raise PolicyParseError("정책은 올바른 UTF-8 단일 YAML 문서여야 합니다.") from exc
    if not isinstance(data, dict):
        raise PolicyParseError("정책의 최상위 값은 객체여야 합니다.")
    return data


def validate_policy(
    data: Mapping, *, allowed_condition_ids: Collection[str] | None = None,
) -> PolicyDefinition:
    """외부에서 읽은 데이터도 같은 스키마로 검증하는 순수 함수."""
    if not isinstance(data, Mapping):
        raise PolicyValidationError("정책 데이터는 객체여야 합니다.")
    try:
        policy = PolicyDefinition.model_validate(dict(data))
    except ValidationError as exc:
        raise PolicyValidationError(f"정책 구조 또는 참조 검증에 실패했습니다: {exc.error_count()}개 오류") from exc
    if allowed_condition_ids is not None:
        allowed = set(allowed_condition_ids)
        if any(condition.id not in allowed for condition in policy.conditions):
            raise PolicyValidationError("명칭 사전에 없는 조건 ID가 있습니다.")
    return policy


@dataclass(frozen=True)
class LoadedPolicy:
    """검증한 정책과 읽은 원본 바이트의 해시를 함께 보존한다."""

    definition: PolicyDefinition
    source_sha256: str

    @property
    def ref(self) -> PolicyRef:
        return PolicyRef(
            program_code=self.definition.program_code,
            policy_version=self.definition.policy_version,
            policy_sha256=self.source_sha256,
        )


def load_policy_bytes(
    content: bytes, *, allowed_condition_ids: Collection[str] | None = None,
) -> LoadedPolicy:
    """스토리지에서 받은 원본도 I/O 없이 파싱·검증하고 해시를 고정한다."""
    policy = validate_policy(parse_policy_yaml(content), allowed_condition_ids=allowed_condition_ids)
    return LoadedPolicy(definition=policy, source_sha256=sha256(content).hexdigest())


def load_policy_file(
    path: str | Path, *, allowed_condition_ids: Collection[str] | None = None,
) -> LoadedPolicy:
    """명시한 파일을 읽는 편의 함수. 조회·실행 경로는 이 함수에 의존하지 않는다."""
    return load_policy_bytes(read_policy_file(path), allowed_condition_ids=allowed_condition_ids)


class PolicyResolver:
    """호출자가 전달한 정책만 조회하며 최신 버전이나 파일 경로를 추측하지 않는다."""

    def __init__(self, policies: Iterable[LoadedPolicy]):
        index = {}
        for policy in policies:
            key = (policy.definition.program_code, policy.definition.policy_version)
            if key in index:
                raise PolicyValidationError("같은 지원 종류·버전의 정책이 중복 등록되었습니다.")
            index[key] = policy
        self._index = MappingProxyType(index)

    def resolve(self, program_code: str, policy_version: str, *, for_execution: bool = False) -> LoadedPolicy:
        try:
            policy = self._index[(program_code, policy_version)]
        except KeyError:
            raise PolicyNotFoundError("지정한 지원 종류와 버전의 정책이 없습니다.") from None
        if for_execution and not policy.definition.execution_enabled:
            raise PolicyNotExecutableError("실행이 비활성화된 정책입니다.")
        return policy

    def conditions(
        self, program_code: str, policy_version: str, *, stage: int | None = None,
    ) -> tuple[PolicyCondition, ...]:
        if stage is not None and (type(stage) is not int or stage not in (0, 1, 2)):
            raise PolicyValidationError("stage는 정수 0, 1, 2 중 하나여야 합니다.")
        policy = self.resolve(program_code, policy_version).definition
        return tuple(condition for condition in policy.conditions if stage is None or condition.stage == stage)

    def condition(self, program_code: str, policy_version: str, condition_id: str) -> PolicyCondition:
        for condition in self.conditions(program_code, policy_version):
            if condition.id == condition_id:
                return condition
        raise PolicyConditionNotFoundError("지정한 정책에 해당 조건이 없습니다.")
