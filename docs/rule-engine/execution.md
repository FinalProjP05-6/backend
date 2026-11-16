# Rule Engine 실행 계약과 검증

관련 이슈: #28·#29·#30·#31, 상위 #5. 이 문서는 공통 검사(PR #32)와 현업 정책표(PR #33)에 이어 추가한 실행 기능의 기준이다. 선행 PR 병합 전에는 의존 변경이 함께 보이며, 실제 API·jobs·worker·DB는 수정하지 않는다.

## 실행 경계

```mermaid
flowchart LR
    A[현업 정책표 YAML] --> C[순수 컴파일러]
    B[개발자가 검토한 입력·실행 연결] --> C
    C --> D[버전·원본 해시가 고정된 실행 정책]
    D --> E[PolicyResolver]
    W[BE 워커: 문서·인사·이력 조회] --> F[check]
    E --> F
    F --> J[Decision AI: 조건·대상별 decide]
    J --> H[원본 응답 대조·순수 어댑터]
    H --> K[calculate]
    F --> K
    E --> K
    K --> S[BE: 원본·결과 저장 / HR 검토]
    S --> T[BE: 승인 트랜잭션에서 최신 이력 조회]
    T --> U[revalidate_limit]
    E --> U
    U --> V[BE: 최종 저장·승인]
```

코어는 DB·파일·큐·Jev를 호출하지 않는다. 파일 읽기·저장은 `policy_loader`의 I/O 함수와 CLI 진입점에서만 한다. 컴파일러는 전달받은 원본 바이트와 연결 데이터를 검증한다. 정책 작성 화면·승인 화면·RAG 갱신·자동 배포는 제공하지 않는다.

## 현업 수정과 실행 정책 생성

현업은 한국어 표시명·설명이 있는 작성용 정책표의 지급액·기준·지원/제외 목록을 수정한다. 개발자는 별도 연결 설정에서 입력 키, 적용 대상, 코드/AI 단계, 비교 연산, 차감·감액 방식, 조항을 연결한다. **금액·선택지는 작성용 정책을 참조하며 연결 파일에 숫자를 복제하지 않는다.** Python 표현식이나 `criteria` 문장은 실행하지 않는다.

컴파일에는 확정 버전, 현업 검토 완료, 작성 원본 SHA-256 일치, 입력 타입·단위, 지급 대상 선택값, 모든 조건·추가 기준 및 구조화한 수치의 연결이 필요하다. 원문 의미와 예외 우선순위의 타당성은 사람의 검토 사항이다. `reviewed: true`는 전자 승인이나 서명이 아니며 신뢰할 수 있는 검토·배포 절차에서만 설정한다.

아래 파일은 **실제 사규와 무관한 가상 예제**다.

```sh
uv run python -m app.rule_engine.policy_review policies/examples/execution_authoring.yaml \
  --bindings policies/examples/execution_bindings.yaml \
  --runtime-output /tmp/p3-runtime.json --require-executable
```

생성한 JSON은 YAML 로더로도 읽을 수 있다. 저장 바이트와 `PolicyRef.policy_sha256`가 일치한다. 원본 변경 시 기존 연결의 해시가 맞지 않아 재검토 전에는 컴파일되지 않는다. 배포 버전은 새로 발급하고 기존 버전은 보존한다. Resolver는 같은 지원 종류·버전의 중복 등록을 거부하며 최신 버전으로 자동 대체하지 않는다.

`execution_ready=true`는 제공한 실행 설정으로 엔진을 실행할 수 있다는 뜻이다. 실제 신청의 모든 조건 통과·HR 승인·워커 배포 완료를 뜻하지 않는다. 연결 설정 없는 검토는 항상 실행 보류다. CLI 종료 코드는 정상 0, 입력/파일 오류 1, 실행 필수 검사 또는 연결 설정이 있는 상태의 실행 보류 2다.

## 공개 함수와 BE 호출 순서

```python
from app.rule_engine import check, calculate, revalidate_limit
from app.rule_engine.decision_adapter import adapt_item_classification, adapt_condition_decision
from app.rule_engine.execution_schemas import CalculationRequestV2, LimitRevalidationRequest
from app.rule_engine.policy_loader import PolicyResolver, load_policy_file
from app.rule_engine.schemas import CheckRequest

# 파일 위치와 배포는 BE에서 정한다.
loaded = load_policy_file("/tmp/p3-runtime.json")
resolver = PolicyResolver([loaded])
initial = CheckRequest.model_validate(check_payload)
checked = check(initial, resolver=resolver)

# BE가 checked의 미실행 조건·대상별로 Decision AI를 호출한다.
# rule_results는 [row.to_decision_rule() for row in checked.results]로 전달한다.
# 원본 응답은 개별 요청 ID·규정 버전·조건·문서/행·rule_results와 대조한다.
# adapt_item_classification(...), adapt_condition_decision(...)에
# 실제로 전송한 기대 요청 문맥을 넘기고 원본 응답은 별도로 보존한다.
request = CalculationRequestV2.model_validate({
    **calculation_payload,
    "initial_check": initial.model_dump(),
    "checks": checked.model_dump(),
})
result = calculate(request, resolver=resolver)
result_json = result.model_dump(mode="json")

# HR 승인 트랜잭션 안에서 BE가 최신 이력을 다시 조회한다.
approval_request = LimitRevalidationRequest.model_validate(latest_limit_payload)
approval_result = revalidate_limit(approval_request, resolver=resolver)
```

`check_payload`·`calculation_payload`·`latest_limit_payload`는 BE가 해당 모델에 맞게 만드는 데이터다. 바로 실행 가능한 합성 전체 흐름은 `tests/rule_engine/test_execution_flow.py`, 입력 예시는 `execution_fixtures.py`를 따른다. 실제 테이블·필드 매핑은 미합의다.

`check()`는 stage 0·1 코드 조건만 실행한다. `calculate()`는 동일 정책과 최초 요청으로 검사를 다시 실행하여 전달된 결과와 대조한다. 최초 fail/review를 덮어쓰지 않고 나머지 코드·AI·혼합·stage 2 조건을 결합한다. 적용 필수 조건은 선택 정책에서 만들며, 미실행 조건은 `pending_condition_ids`에 남긴다. 지급 대상 선택값 미확보·미지원이면 모든 조건을 미실행으로 보존한다.

AI 어댑터는 기존 `decision-common-result-v1-draft`의 필요한 필드만 소비한다. 전체 Decision AI 응답 검증의 대체물이 아니며 AI를 호출하지 않는다. J5의 `judgment.value`는 분류명, `judgment.treatment`는 지원/제외다. 두 값이 선택 정책의 지원/제외 목록과 일치해야 한다. 영어/한국어 분류명을 임의 번역하지 않는다. 실제 J5 선택지와 새 사규 목록의 일치 여부는 Decision AI·RAG와 확인해야 한다. 공통 응답에는 정책 원본 해시가 없으므로 BE가 요청 당시의 `PolicyRef`를 함께 고정·보존한다.

## 계산 기준

- 정액: 선택한 지급 표의 확정액. 실제 자격 조건은 별도 필수 조건으로 모두 통과해야 한다.
- 실비: 전체 항목의 실납입액 합계가 납입 총액과 일치하고 목록 완전성·전체 분류가 확인되어야 한다. 지원 항목 합계만 산정한다.
- 차감: `additional`은 아직 반영되지 않은 차감액을 한 번 빼고, `already_reflected`는 이미 반영된 차감액을 다시 빼지 않는다. 차감 관계·항목 금액 기준이 불명확하면 보류한다.
- 신청액: `exact`는 규정 산정액과 정확히 일치해야 하고, `cap_to_eligible`는 신청액과 산정액 중 작은 값을 후보로 둔다. 실제 사규 적용 방식은 합의 후 명시한다.
- 한도: `none` 또는 확정 금액 한도를 명시한다. 초과 시 감액/위반도 명시하며 관행으로 추측하지 않는다.
- 결과: 정상은 `calculated`, 확인 필요/미실행은 `undetermined`, 확정 위반은 `policy_violation`. 정상 외 `amount`는 null이다. `eligible_amount`는 산술상 산정액이며 자격 통과나 지급 승인을 뜻하지 않는다. 모든 경로는 `hr_review`다.

0은 확정된 값이고 null·키 누락·판독 불가·확인 필요·충돌은 별도 상태다. `not_found`를 0/미기재로 바꾸지 않는 기존 `to_rule_value()`를 사용한다. `compare`는 같은 단위의 비음수 정수에 lt/lte/gt/gte를 적용한다. 대상별 기준은 `when`으로 구분하며 미지원 과정 값은 pass로 빠지지 않고 review로 남긴다.

## 승인 직전 한도

`revalidate_limit()`는 정책·원본 해시·집계 대상 유형/키·기간 유형/키가 일치하는 이력만 받는다. 한도·집계 기준이 없거나 이력 불완전/미확보이면 `undetermined`, 한도 초과는 `exceeded`와 amount=null이다. 명시적 감액인 경우에만 `reduced`, 이내는 `within_limit`이다. 결과의 remaining_amount는 이번 후보 차감 전 남은 한도다. 현재 clauses는 선택 정책의 전체 근거이며 특정 한도 조항만 정밀 추적하는 계약은 별도 보완할 수 있다.

이력의 최신성·조회 정확성·트랜잭션·잠금·동시 승인 방지는 BE 책임이다. 함수의 complete 플래그만으로 이를 증명하지 않는다. 실제 학자금의 범위/주기/평균액 기준이 미확정이므로 가상 한도를 실제 사규로 전용하지 않는다.

## 계약 버전과 오류

| 계약 | 버전/호환성 |
| --- | --- |
| 현업 작성용 | v6: 정수 입력 단위 필수. v5는 읽기·미리보기만 지원 |
| 개발자 연결 | rule-execution-bindings-v1-draft 신규 |
| 실행 정책 | rule-policy-v2-draft 신규. v1 읽기는 유지하고 v2 필드 혼입은 거부 |
| 검사 요청/결과 | 기존 v1 유지 |
| 계산 요청 | rule-calculate-request-v2-draft 신규: 최초 검사 요청·분류명·증빙·개별 조건 판단 포함 |
| 계산 결과 | 기존 rule-calculate-result-v2-draft 유지 |
| 한도 요청/결과 | rule-limit-request-v1-draft / rule-limit-result-v1-draft 신규 |
| 작성 검토 결과 | policy-authoring-review-v2-draft: 컴파일 상태·실행 정책 참조 포함 |

계산은 v1 요청을 자동 보정하지 않는다. 생산자 BE·Decision AI와 소비자 BE/P3의 계약 리뷰가 필요하다. 입력 모델 생성 시 Pydantic 원문에 입력값이 포함될 수 있으므로 BE가 원문 ValidationError를 로그/응답에 노출하지 않아야 한다. 공개 실행 함수의 재검증 오류는 고정 문구와 기존 RuleEngineError 계층으로 전달한다. 엔진은 HTTP 응답이나 큐 재시도를 결정하지 않는다. POLICY_* 공통 CONFIG 등록은 BE의 워커 연결 작업이며 app/error_codes.py를 수정하지 않았다.

## 검증 범위와 남은 배포 조건

가상 회귀는 지급액 변경 전후, 정액/실비 선택, 정상·위반·보류, 0/null, 미실행 보존, AI 실패·범위 누락·대상 혼합·문맥 위조, 장학금 이중 차감 방지, 한도 경계·감액·최신 이력, 원본 해시와 저장/재로딩을 다룬다. 실제 AI 호출·실제 증빙 정답 세트·API/DB 통합 성능 평가는 포함하지 않는다.

2026-11-16 로컬 `python -m pytest --confcutdir=tests/rule_engine tests/rule_engine -q`: **527개 통과**. main 252개 + 선행 검사 82개 + 선행 작성표 65개 + 이번 실행 회귀 128개다. 기존에는 최종 계산 알고리즘이 없어 동일 알고리즘의 전후 정확도를 비교하지 않았다. 신규 함수의 결과를 명시적 가상 기대값과 비교했으며 이 테스트 실행 시간을 서비스 처리 성능으로 해석하지 않는다. CI의 DB 포함 전체 검증 상태는 PR에서 관리한다.

실제 `tuition_v1.yaml`은 여전히 비활성이다. 규정 버전/조항 ID, 5개 보류 조건, 입력 키/대상 값, 대학 평균액·기간, 나이 계산, 입학금 집계, 중단/예외 우선순위, 실납입/차감 정의가 남았다. 실제 실행 연결은 이 확인 후 별도 검토한다. 선행 PR #32·#33 병합 뒤에는 후속 실행 커밋만 최신 main 위로 재배치하고 CI를 다시 확인한다.
