# 정책 로더·Resolver

관련 이슈: #5. 아래 내용은 준비 PR #12에 이은 로더 PR 당시 범위의 기록이다. 현재는 공통 검사·작성표 컴파일·calculate()·승인 한도 함수를 추가했으며 최신 버전과 사용법은 [실행 안내](execution.md)를 따른다. 실제 학자금 실행 정책은 버전·입력·미확정 기준의 합의 후 별도 검토한다.

## 브랜치와 리뷰 의존 관계

- 작업 브랜치: `feature/5-policy-loader`
- 분기 기준: 준비 브랜치 `feature/5-rule-engine`의 로컬 `821504c`
- 분기 시 원격 main: `e37ab30` (실제 OCR 연결 PR #6 병합). 로컬 준비 브랜치에는 이 main 변경을 합친 커밋이 있었다.
- 준비 PR #12는 `206694e`로 Squash 병합됐다. 후속 커밋만 최신 main `6884585` 위로 재배치했으며, 준비 커밋과 로컬 병합 커밋은 후속 PR 이력에서 제외했다.
- main의 계산 결과 `rule-calculate-result-v2-draft`와 리뷰 보완을 유지하고 전체 Rule Engine 테스트를 재실행했다. 이 PR의 병합 대상은 main이며 준비 PR의 변경을 중복 적용하지 않는다.

## 책임 분리

| 함수·객체 | 역할 |
| --- | --- |
| `read_policy_file(path)` | 최대 1 MiB의 파일 바이트 읽기. 파일·권한 오류는 OSError |
| `parse_policy_yaml(content)` | UTF-8 원본을 YAML 객체로 변환. 파일 접근 없음 |
| `validate_policy(data, allowed_condition_ids=...)` | 이미 전달받은 객체의 스키마·조건·조항·버전 검증. I/O 없음 |
| `load_policy_bytes(content, ...)` | 스토리지 등에서 받은 바이트의 파싱·검증과 원본 SHA-256 고정. I/O 없음 |
| `load_policy_file(path, ...)` | 파일 읽기와 바이트 로더를 연결하는 편의 함수 |
| `PolicyResolver` | 호출자가 전달한 정책만 지원 종류·명시적 버전·조건 ID로 조회 |

파일명과 무관하게 YAML의 `policy_version`을 사용한다. Resolver는 현재 날짜, 파일명, 등록 순서나 버전 정렬로 최신 규정을 추측하지 않는다. 같은 지원 종류·버전이 두 번 등록되면 내용이 같아도 거부한다. 원본 바이트의 해시는 포맷·주석 변경 시에도 달라진다.

검증된 정책은 불변 모델과 튜플로 보존한다. 전달한 원본 dict를 나중에 수정해도 이미 검증한 정책은 바뀌지 않는다. Resolver의 내부 조회 인덱스도 생성 후 수정할 수 없다.

## 정책 스키마 초안

실행 정책 구조의 식별자는 `rule-policy-v1-draft`다. 기존 참조용 `rule-policy-reference-v1-draft`와 구분한다. 기존 `rule-check-*`, `rule-calculate-*`, Document AI 및 Decision AI 계약은 변경하지 않았다. 이 신규 정책 스키마도 확정된 공통 계약을 뜻하지 않으며 정책 작성자와 소비하는 BE/P3의 확인이 필요하다.

필수 메타데이터는 `program_code`, `policy_version`, `approval_status`, `execution_enabled`, `clauses`, `conditions`다. 조건은 `id`, `stage`, `method`, `configuration_status`, `sources`, `clauses`, `checks`를 가진다. 미지원 필드·검사 종류·타입의 자동 변환은 허용하지 않는다.

| 검사 구성 | 필드 | 다음 단계에서 구현할 의미 |
| --- | --- | --- |
| `required` | `fields` | 해당 fact들의 확보 상태와 값 확인 |
| `equals` | `left`, `right` | 두 fact의 값·타입·불확실성 비교 |
| `allowed_values` | `field`, `values` | 명시한 허용값에 해당하는지 검사 |
| `limit` | `field`, `maximum` | 명시한 비음수 정수 한도와 비교. 0과 null 구분 |
| `no_duplicate` | `flag_field` | 워커가 조회 범위에 맞춰 전달한 중복 존재 여부 검사 |

이 표는 검사 블록의 **구성 형식**이며 해당 검사가 실행된다는 뜻은 아니다. 문자열을 Python 코드로 평가하지 않는다. fact 키와 BE 데이터의 연결, 한도와 중복 조회 범위는 별도 계약이다. `jev` 전용 조건에는 코드 블록을 넣지 않고 `code+jev`는 코드 부분과 AI 부분을 구분한다.

조건과 조항 ID의 중복, 없는 조항 참조, 정책·조항 버전 혼합을 거부한다. 조건 명칭 검증이 필요하면 호출자가 해당 지원 종류의 명칭 사전 ID 집합을 `allowed_condition_ids`로 전달한다. 생략했을 때 임의로 RAG를 읽거나 다른 지원 종류의 조건 ID를 학자금 ID로 제한하지 않는다.

`maximum: null`은 미확정이다. 해당 조건을 `configuration_status: confirmed`로 표시하면 검증에 실패한다. 실행을 활성화하려면 정책의 `approval_status`와 모든 조건의 `configuration_status`가 `confirmed`여야 한다. 이 표시는 정책 작성자가 전달한 메타데이터이며 실제 담당자의 승인 이력·권한을 검증하는 기능은 Backend 책임이다. 출처 코드가 있다고 현업 원본 확인이나 운영 승인이 완료된 것으로 간주하지 않는다.

기존 참조 스냅샷은 `policies/references/tuition_rag_v0_2.yaml`에 보존했다. 현재 `policies/drafts/tuition_v1.yaml`은 [현업 사규 작성용 정책표](tuition-source-policy.md)다. 두 형식 모두 이 실행 로더가 받지 않는다. 형식을 조용히 변환하거나 미확정 한도를 채워 넣지 않는다. `tests/rule_engine/fixtures/synthetic_policy.yaml`은 가상 지원 종류·조항·조건을 사용하며 운영 정책으로 배포하지 않는다.

## 호출 예시

아래 예시는 실제 구현된 정책 API다. 저장소 루트에서 실행할 수 있고 DB·큐·Jev를 호출하지 않는다.

```python
from pathlib import Path
from app.rule_engine.policy_loader import (
    PolicyNotExecutableError, PolicyResolver, load_policy_bytes, load_policy_file,
    parse_policy_yaml, validate_policy,
)

path = Path("tests/rule_engine/fixtures/synthetic_policy.yaml")
loaded = load_policy_file(path)

# 파일을 직접 읽지 않는 검증 경계: worker의 스토리지 구현도 bytes만 전달하면 된다.
content = path.read_bytes()
same_policy = load_policy_bytes(content)
definition = validate_policy(parse_policy_yaml(content))
assert same_policy == loaded
assert definition == loaded.definition

resolver = PolicyResolver([loaded])
selected = resolver.resolve("DEMO_SUPPORT", "SYNTHETIC-REG-v1")
assert selected.ref.policy_version == "SYNTHETIC-REG-v1"
assert resolver.condition("DEMO_SUPPORT", "SYNTHETIC-REG-v1", "item_class").method == "jev"
assert resolver.conditions("DEMO_SUPPORT", "SYNTHETIC-REG-v1", stage=2)[0].id == "amount_match"

# 예제에는 미확정 한도가 있어 조회만 가능하다. 실행용 선택은 명시적으로 실패한다.
try:
    resolver.resolve("DEMO_SUPPORT", "SYNTHETIC-REG-v1", for_execution=True)
except PolicyNotExecutableError:
    pass
else:
    raise AssertionError("미확정 정책이 실행용으로 선택되었습니다.")
```

향후 `check()`와 `calculate()` 진입점은 `for_execution=True`로 선택한 정책만 실행하고 요청의 `PolicyRef`와 원본 해시까지 일치하는지 확인해야 한다. 단순 조회가 실행 허가를 뜻하지 않는다.

오류는 YAML 문제 `PolicyParseError`, 정책 계약 문제 `PolicyValidationError`, 조회 실패 `PolicyNotFoundError`, 실행 비활성 `PolicyNotExecutableError`, 파일 I/O 오류로 나뉜다. 정책 로딩 실패는 신청자의 업무 위반이나 0원 지급 결과로 변환하지 않는다.

## 오류 코드와 BE 변환

`errors.py`는 BE를 import하지 않는 순수 오류 정의다. 기존 로더의 예외는 이 파일로 옮겼으며 `policy_loader`에서의 기존 import와 ValueError/LookupError 계열 상속을 유지한다. 없는 조건은 `PolicyConditionNotFoundError`로 세분화했고 `PolicyNotFoundError`로도 잡을 수 있다. 잘못된 stage 조회는 일반 ValueError 대신 `PolicyValidationError`로 분류한다.

| 상황 | 코드 | BE와 같은 분류 이름 | 기본 재시도 |
| --- | --- | --- | --- |
| YAML 형식·인코딩·중복 키 오류 | `POLICY_PARSE_FAILED` | config | 아니오 |
| 정책 구조·버전·참조 오류 | `POLICY_VALIDATION_FAILED` | config | 아니오 |
| 지정한 정책 없음 | `POLICY_NOT_FOUND` | config | 아니오 |
| 정책의 지정한 조건 없음 | `POLICY_CONDITION_NOT_FOUND` | config | 아니오 |
| 초안 등 실행 비활성 | `POLICY_NOT_EXECUTABLE` | config | 아니오 |
| 정책 파일 없음 | `POLICY_SOURCE_NOT_FOUND` | config | 아니오 |
| 정책 파일 접근 권한 없음 | `POLICY_SOURCE_FORBIDDEN` | config | 아니오 |
| 정책 읽기의 연결·시간 초과, 명시한 일시적 OS 오류 | `POLICY_SOURCE_UNAVAILABLE` | transient | 예 |
| 그 밖의 정책 읽기 OS 오류 | `POLICY_SOURCE_READ_FAILED` | internal | 아니오 |
| 분류되지 않은 내부 예외 | `RULE_ENGINE_ERROR` | internal | 아니오 |

같은 잘못된 정책을 그대로 반복해도 해결되지 않으므로 구성 오류를 자동 재시도하지 않는다. 설정을 수정한 뒤 재실행하는 책임은 Backend/운영자에게 있다. 재시도 가능한 오류도 횟수·간격·작업 상태는 기존 큐가 결정한다. 이 어댑터는 정책 호출 경계의 예외에만 적용하며, 저장소 SDK 고유 예외나 HTTP 상태의 해석은 해당 I/O 어댑터에서 먼저 정규화해야 한다.

`describe_policy_error(exc).to_result()`의 실행 오류 형식은 신규 `rule-error-v1-draft`다.

```json
{
  "schema_version": "rule-error-v1-draft",
  "execution_status": "failed",
  "error": {
    "code": "POLICY_PARSE_FAILED",
    "category": "config",
    "retryable": false,
    "message": "정책 원본의 YAML 형식을 확인해야 합니다."
  }
}
```

응답의 message는 코드별 고정 문구다. 예외 원문·체인에 있는 경로, YAML 원문, 외부 공급자 응답은 직렬화하지 않는다. 이 형식에는 `amount`, `POLICY_VIOLATION` 같은 업무 판정 필드를 넣지 않는다. 정상적인 fail/review 결과는 실행 예외가 아니며 오류 변환 함수에 전달하면 TypeError가 발생한다.

`be_adapter.py`만 `app.error_codes`를 import한다. 신규 Rule Engine 코드는 자체 기준으로 먼저 분류하고, 기존 BE 코드는 공통 `category()`·`retryable()`에 그대로 위임한다. BE 공통 등록 전에는 모르는 코드가 transient로 분류될 수 있으므로 어댑터의 명시적 retryable을 전달한다. PR #36 후속 합의에 따라 P3 공개 계약 변경 병합 후 BE가 설정/일시/내부 오류로 나누어 등록한다. 등록 후에도 안전한 예외 변환을 위해 어댑터는 유지하며 테스트는 미등록 상태를 요구하지 않고 등록 전·후와 분류 일치를 검증한다. [BE 공통 등록 기준](execution.md#be-공통-오류-등록-기준--pr-36-후속-합의)을 따른다. P3에서 BE 공통 파일을 변경한 것은 아니다.

아래 API는 실제로 구현되었으며 코드·인자 생성만 수행한다.

```python
from app.rule_engine.be_adapter import category, retryable, to_be_failure
from app.rule_engine.errors import PolicyParseError

failure = to_be_failure(PolicyParseError("내부 디버깅용 메시지"))
assert category("POLICY_PARSE_FAILED") == "config"
assert retryable("POLICY_PARSE_FAILED") is False
assert failure.queue_kwargs() == {
    "error": "POLICY_PARSE_FAILED",
    "code": "POLICY_PARSE_FAILED",
    "retryable": False,
}
assert failure.processing_error() == {
    "code": "POLICY_PARSE_FAILED", "category": "system",
}
```

워커의 후속 연결은 `except Exception as exc`로 정책 호출 실패를 잡은 지점에서 `failure = to_be_failure(exc)` 후 `queue.fail(job.id, job.lease_token, **failure.queue_kwargs())`를 호출하는 방식이다. 이는 연결 방법을 설명한 것이며 실제 worker 파일은 변경하지 않았다. API에 전달할 `processing_error()`는 현재 `ProcessingError`의 code/category 형식이며 모든 정책 오류는 신청자 파일 오류가 아닌 system으로 표시한다. DB에 오류 코드 저장, 실제 HTTP 상태·응답 연결과 화면 상태 결정은 기존 BE 경계에서 수행한다.

## 검증

```bash
python -m pytest --confcutdir=tests/rule_engine tests/rule_engine -q
uv lock --check --offline
```

Python 3.11·Pydantic 2.14.3·PyYAML 6.0.2·pytest 9.2.0의 별도 환경에서 검증한다. PyYAML을 `>=6.0.2,<7` 직접 의존성으로 선언했고 OCR이 고정한 기존 6.0.2와 다른 패키지 버전은 유지했다. uv.lock 변경은 Backend의 직접 의존성 목록과 제약 추가뿐이다.

추가 리뷰 보완 후 기존 계약 검증 72개, 정책 로더·Resolver 검증 53개, 오류·BE 변환 검증 57개를 합해 182개가 통과했다. 잘못된 YAML 정수·실수·날짜의 스칼라 생성 오류도 `POLICY_PARSE_FAILED` 설정 오류로 변환하며 재시도하지 않는다. 기존 별칭·중복 키·깊이 제한 진단은 유지한다. 파일/바이트 경로 일치, 순수 검증 중 파일 접근 금지, 원본 해시, 다른 지원 종류와 복수 버전 조회, 미확정 한도·잘못된 참조·중복 키·타입·별칭·과도한 깊이·실행 선택 차단을 포함한다. 오류 테스트는 기존 BE 코드 처리 유지, 신규 코드의 재시도 기본값 보정, 실제 API 모델과 큐 실패 인자의 형식, 예외 원문 비노출 및 코어와 BE의 의존 분리도 확인한다. API 모델·큐 계약 정의만 읽어 검증했으며 API·DB 통합 실행은 하지 않았다. OCR·Jev 실행이나 금액 계산식도 이 검증 범위에 포함하지 않았다.

리뷰 시 확인할 내용은 신규 정책·오류 스키마, 불변 모델, 조건 ID 사전 전달 방식, 미확정 설정의 실행 차단 및 BE의 오류 코드·재시도·응답 변환 경계다. 다음 구현은 공통 검사 블록과 `check()`, 이후 `calculate()`·승인 한도 재계산 및 알고리즘 테스트다. 기존 `app/error_codes.py`, API·worker·DB·화면 상태는 이 후속 변경에서도 수정하지 않았다.
