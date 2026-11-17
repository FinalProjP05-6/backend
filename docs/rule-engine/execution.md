# Rule Engine 실행 계약과 검증

관련 이슈: #28·#29·#30·#31, 상위 #5. [PR #33](https://github.com/FinalProjP05-6/backend/pull/33)은 2026-11-17 09:10 KST에 main f18e1dd로 병합됐다. 이 문서는 공통 검사(PR #32)와 현업 정책표(PR #33)에 이어 추가한 실행 기능의 기준이다. 선행 PR #32·#33 병합 후 후속 실행 변경만 최신 main 위로 정리했으며, 실제 API·jobs·worker·DB는 수정하지 않는다.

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

컴파일에는 확정 버전, 현업 검토 완료, 작성 원본 SHA-256 일치, 입력 타입·단위, 지급 대상 선택값, 모든 조건·추가 기준 및 구조화한 수치의 연결이 필요하다.

연결 v3의 conditions[].benefit_ids는 빈 목록이면 모든 지급 표에 적용하는 공통 조건이다. 수치 참조는 경로별 소비 지급 표 집합으로 기록한다. 지급 표 수치는 해당 표, 조건 수치는 그 조건의 적용 표, 부칙 수치는 연결된 조건들의 적용 표 전체에서 실행되어야 한다. 원본 가드와 지급 구분이 확정적으로 다른 대상의 참조는 사용으로 인정하지 않는다. 하나라도 연결이 빠지거나 적용 대상이 없으면 PolicyNotExecutableError로 거부한다. 공통 조건의 다른 확정 지급 표는 비적용으로 보존하고 미지원/미확보 선택값은 review로 남긴다.

계산 한도의 원본 selector는 지급 표 selector의 필드·값·자료형과 모두 일치해야 한다. 지급 구분·과정·조건 한도·승인 한도의 선택 기준은 어떤 계산 사례의 eligible_fact/candidate_fact도 참조할 수 없다. 계산 후에 생길 값으로 계산 전 대상을 고르는 순환 연결을 허용하지 않는다.

`count_limit`·`duration_limit`은 단위뿐 아니라 원본의 input_id와 검사 field를 대조하며, 일치 검증 전에 수치 연결 완료로 기록하지 않는다. AI 조건은 적용되는 각 지급 구분에서 항목 분류로 해석되거나 명시적 decision 해석이 있어야 한다. stage 2 검사는 그 블록이 실제 적용될 지급 표의 산출 키만 읽을 수 있다. 공유 키는 모든 적용 표가 생산할 때, 대상별 키는 해당 표에 제한된 검사에서만 허용한다. 활성 실행 정책 v3를 직접 로딩할 때도 AI 해석과 산출 키 범위를 재검증한다. 원문 의미와 예외 우선순위의 타당성은 사람의 검토 사항이다. `reviewed: true`는 전자 승인이나 서명이 아니며 신뢰할 수 있는 검토·배포 절차에서만 설정한다.

분류 조건으로 `decision` 없이 해석되는 방식은 `jev`뿐이며, 다른 AI·혼합 조건에는 `decision`이 필요하다. 현재 `classification_condition_id`가 가리키는 조건 자체는 stage 1의 `jev`만 허용하므로 `code+jev`는 `decision`을 넣어도 분류 조건으로 등록할 수 없다. 일반 혼합 조건은 별도 조건으로 연결하고 코드 검사와 명시적 AI 판단을 결합한다.

### when 가드·분류 방식 조사 결과 (2026-11-17)

- 컴파일러의 `CheckBinding`에는 `when` 필드가 없고, 추가 필드는 거부한다. `block.model_dump(exclude_none=True)`로 만든 raw dict에도 `when`은 없다. 실행 블록의 `when`은 `_ref` 경로의 원본 `selector`에서만 생성되는 `{field, equals}` dict 목록이며 로더에서는 `FactMatch` 튜플로 바뀐다. 원본의 `input_id`는 `selector_fact()`를 통과하므로 어떤 지급 표의 산출값도 가드 입력으로 사용할 수 없다. 따라서 stage 1·다른 지급 표의 stage 2 산출값을 가드로 주입하는 경로는 이미 차단되어 있으며 aliases 추가나 입력 계약 확장은 하지 않았다.
- 원본 가드의 적용 표 축소는 `applicable_consumers()`가 처리한다. stage 2 공통 조건이 지급 표 A의 기준을 참조하고 A의 산출값을 읽는 정책은 컴파일·로더 재검증·A/B 계산까지 통과한다. 컴파일러가 생성하는 가드는 외부 입력 선택 기준으로 제한되며, 직접 작성하는 실행 정책의 stage 2 가드보다 허용 범위가 좁다.
- 허용 method는 `code`, `jev`, `code+jev`다. `calculator.ai_outcome()`은 `decision`이 없으면 None을 반환한다. 분류 전용 분기는 method를 재확인하지 않고 항목 분류로 완료 처리한 뒤 `continue`하므로 혼합 코드 블록을 결합하지 않는다. 로더는 이 분기에 들어오기 전부터 분류 조건을 `jev`로 제한한다. 이 제한은 5ab6d2d 이전 be77e23에도 존재한다. 분류 분기만 보고 혼합 방식을 허용하면 코드 검사를 생략하게 되므로 제한을 유지했다. `runtime.select_plan()`은 대상 조건만 선택하며 method를 변환하지 않는다.
- 검색한 가상 fixture의 분류 조건과 RAG 참조의 `item_class`는 `jev`다. `code+jev` 사례는 학교 등 일반 혼합 조건이며 실행 fixture에는 명시적 `decision`이 있다. 혼합 분류를 `decision`만으로 허용하는 양성 테스트 대신, 그 정책은 계속 거부하고 일반 혼합 조건의 판단 누락/통과/위반을 검증했다.

아래 파일은 **실제 사규와 무관한 가상 예제**다.

```sh
uv run python -m app.rule_engine.policy_review policies/examples/execution_authoring.yaml \
  --bindings policies/examples/execution_bindings.yaml \
  --runtime-output /tmp/p3-runtime.json --require-executable
```

출력 경로가 작성표·연결·`--previous` 원본과 같으면 저장을 거부한다. 심볼릭 링크로 같은 원본을 가리키는 경우도 거부한다. 계산 한도는 다른 지급 표의 금액을 참조할 수 없다.

생성한 JSON은 YAML 로더로도 읽을 수 있다. 저장 바이트와 `PolicyRef.policy_sha256`가 일치한다. 원본 변경 시 기존 연결의 해시가 맞지 않아 재검토 전에는 컴파일되지 않는다. 배포 버전은 새로 발급하고 기존 버전은 보존한다. Resolver는 같은 지원 종류·버전의 중복 등록을 거부하며 최신 버전으로 자동 대체하지 않는다.

`execution_ready=true`는 제공한 실행 설정으로 엔진을 실행할 수 있다는 뜻이다. 실제 신청의 모든 조건 통과·HR 승인·워커 배포 완료를 뜻하지 않는다. 연결 설정 없는 검토는 항상 실행 보류다. CLI 종료 코드는 정상 0, 입력/파일 오류 1, 실행 필수 검사 또는 연결 설정이 있는 상태의 실행 보류 2다.

## 공개 함수와 BE 호출 순서

```python
from app.rule_engine import check, calculate, revalidate_limit, resolve_approval_limit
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
# adapt_item_classification(..., condition_id=selected_plan.classification_condition_id),
# adapt_condition_decision(...)에
# 실제로 전송한 기대 요청 문맥을 넘기고 원본 응답은 별도로 보존한다.
request = CalculationRequestV2.model_validate({
    **calculation_payload,
    "initial_check": initial.model_dump(),
    "checks": checked.model_dump(),
})
result = calculate(request, resolver=resolver)
result_json = result.model_dump(mode="json")

# 계산에 사용한 지급 대상 facts와 확정 후보를 그대로 연결한다.
# 한도 요청 v2는 이력 없이 사전 조회할 수 있다.
approval_request = LimitRevalidationRequest.model_validate(limit_payload_without_usage)
plan = resolve_approval_limit(approval_request, resolver=resolver)
if plan is not None and plan.kind == "none":
    approval_result = revalidate_limit(approval_request, resolver=resolver)
    # not_applicable: 한도용 이력 조회/잠금 생략 가능. 최종 승인·중복 방지는 BE 책임.
else:
    # None 또는 불완전한 fixed 설정이면 보류한다.
    # 확정 fixed인 경우 BE 트랜잭션에서 최신 이력을 조회해 추가한 뒤 재검증한다.
    approval_request = LimitRevalidationRequest.model_validate(latest_limit_payload)
    approval_result = revalidate_limit(approval_request, resolver=resolver)
```

`check_payload`·`calculation_payload`·`limit_payload_without_usage`·`latest_limit_payload`는 BE가 해당 모델에 맞게 만드는 데이터다. 바로 실행 가능한 합성 전체 흐름은 `tests/rule_engine/test_execution_flow.py`, 입력 예시는 `execution_fixtures.py`를 따른다. 실제 테이블·필드 매핑은 미합의다.

`check()`는 stage 0·1 코드 조건만 실행한다. `calculate()`는 동일 정책과 최초 요청으로 검사를 다시 실행하여 전달된 결과와 대조한다. 최초 fail/review를 덮어쓰지 않고 나머지 코드·AI·혼합·stage 2 조건을 결합한다. 적용 필수 조건은 선택 정책에서 만들며, 미실행 조건은 `pending_condition_ids`에 남긴다. 지급 대상 선택값 미확보·미지원이면 모든 조건을 미실행으로 보존한다.

분류 전용 `adapt_item_classification()`의 `condition_id`는 필수 인자다. 워커가 선택 정책의 `CalculationPlan.classification_condition_id`를 전달하며 응답의 ID를 기대값으로 복사하거나 이름을 바꾸지 않는다. 다른 분류 ID의 실제 AI 지원 여부는 생산자 계약에서 확인해야 한다.

AI 어댑터는 기존 `decision-common-result-v1-draft`의 필요한 필드만 소비한다. 전체 Decision AI 응답 검증의 대체물이 아니며 AI를 호출하지 않는다. J5의 `judgment.value`는 분류명, `judgment.treatment`는 지원/제외다. 두 값이 선택 정책의 지원/제외 목록과 일치해야 한다. 영어/한국어 분류명을 임의 번역하지 않는다. 실제 J5 선택지와 새 사규 목록의 일치 여부는 Decision AI·RAG와 확인해야 한다. 공통 응답에는 정책 원본 해시가 없으므로 BE가 요청 당시의 `PolicyRef`를 함께 고정·보존한다.

## 계산 기준

- 정액: 선택한 지급 표의 확정액. 실제 자격 조건은 별도 필수 조건으로 모두 통과해야 한다.
- 실비: 전체 항목의 실납입액 합계가 납입 총액과 일치하고 목록 완전성·전체 분류가 확인되어야 한다. 지원 항목 합계만 산정한다.
- 차감: `additional`은 아직 반영되지 않은 차감액을 한 번 빼고, `already_reflected`는 이미 반영된 차감액을 다시 빼지 않는다. 차감 관계·항목 금액 기준이 불명확하면 보류한다.
- 신청액: `exact`는 규정 산정액과 정확히 일치해야 하고, `cap_to_eligible`는 신청액과 산정액 중 작은 값을 후보로 둔다. 실제 사규 적용 방식은 합의 후 명시한다.
- 한도: `none` 또는 확정 금액 한도를 명시한다. 초과 시 감액/위반도 명시하며 관행으로 추측하지 않는다.
- 결과: 정상은 `calculated`, 확인 필요/미실행은 `undetermined`, 확정 위반은 `policy_violation`. 정상 외 `amount`는 null이다. `eligible_amount`는 산술상 산정액이며 자격 통과나 지급 승인을 뜻하지 않는다. 모든 경로는 `hr_review`다.

0은 확정된 값이고 null·키 누락·판독 불가·확인 필요·충돌은 별도 상태다. `not_found`를 0/미기재로 바꾸지 않는 기존 `to_rule_value()`를 사용한다. `compare`는 같은 단위의 비음수 정수에 lt/lte/gt/gte를 적용한다. 대상별 기준은 `when`으로 구분하며 빈 문자열·공백 적용 대상은 확정 불일치로 처리하지 않고 review로 보존한다. 확정된 다른 대상의 검사는 건너뛰되 입력값을 정규화하지 않는다. 미지원 과정 값도 review로 남긴다.

## 승인 직전 한도

`resolve_approval_limit()`로 이력 조회 전에 적용할 한도를 확인한다. 승인 요청 v2의 facts는 계산 당시와 같은 지급 대상·학교 구분 스냅샷이어야 하며 BE가 연결을 보장한다. 반환 None은 미설정·미선택으로 **한도 없음이 아니다**. plan.kind=none인 경우에만 한도용 이력 조회를 생략할 수 있다.

실행 정책 v3의 `calculation_cases[].approval_limit`에 지급 대상별 한도를 지정한다. 같은 지급 대상 안에서 학교 구분으로 달라지면 `approval_limit_cases`의 고정 ID·selector_field/value·plan으로 나눈다. 미지원/미확보 값은 한도 없음으로 빠지지 않고 보류한다. 전체 정책 한도와 대상별 한도는 혼용하지 않는다. 단일 계산 계획·이전 실행 정책 v2의 전체 fixed 한도는 읽기 호환성을 유지한다.

- 명시적 `kind: none`: 확정 후보는 `not_applicable`과 amount로 보존하고 remaining_amount는 null. 후보가 미확보이면 undetermined.
- `kind: fixed`: 금액·집계 대상/기간·초과 처리가 확정되어야 한다. 이력 없거나 불완전/미확보이면 undetermined.
- 확정 이력의 정책·원본 해시·집계 유형/키·기간 유형/키를 대조한다. 이내는 within_limit, 초과는 exceeded와 amount=null이다.
- reduce로 명시한 경우 남은 한도가 양수일 때만 reduced. 잔여 0에 양수 후보면 exceeded로 소진을 표시한다. 확정 0원 후보는 이력이 한도 이내일 때 within_limit이다.

remaining_amount는 이번 후보 차감 전 남은 한도다. clauses는 선택 정책의 전체 근거다. 이력 최신성·조회 정확성·트랜잭션·잠금·동시 승인 방지는 BE 책임이며 complete 플래그만으로 증명하지 않는다. 한도 없음이 최종 승인·권한·중복 처리 잠금까지 생략해도 된다는 뜻은 아니다.

컴파일 연결 v3는 대상별 승인 한도와 하위 학교 선택 기준을 선언한다. fixed의 금액·집계 범위/기간은 작성표의 구조화한 값을 참조하고 원본의 대상 selector와 실행 selector를 대조한다. none은 현업·개발 검토 후에만 명시한다. 실제 학자금 금액·평균 기준·기간은 확정하지 않았고 정책표도 비활성으로 유지한다.

## 정책 제공과 감사 추적

P3는 BE 제안인 **backend 이미지의 policies/runtime/에 컴파일된 실행 JSON 포함 → review-worker 시작 시 Resolver 등록** 방식에 동의한다. Dockerfile COPY·정책 목록 검증·시작 실패 처리·ArgoCD 배포는 BE #7에서 구현한다. 이 PR은 이미지나 워커를 수정하지 않으며 실제 배포 완료로 표시하지 않는다. 가상 예제는 policies/examples/에만 두고 운영 등록 대상으로 혼합하지 않는다.

정책 변경은 원본/연결 검토·새 버전 발급·컴파일·PR·이미지·배포 이력으로 남긴다. BE는 최초 CheckRequest/facts, CheckResult, 개별 Decision 요청/원본 응답, CalculationRequest/Result, PolicyRef와 승인 이력 스냅샷을 함께 보존한다. 모델 생성 단계 ValidationError 원문도 로그에 출력하지 않는다.

## 계약 버전과 오류

| 계약 | 버전/호환성 |
| --- | --- |
| 현업 작성용 | v6: 정수 입력 단위 필수. v5는 읽기·미리보기만 지원 |
| 개발자 연결 | rule-execution-bindings-v3-draft: 대상별 수치 연결 검증·공통 조건. v1/v2 연결은 명시적 이행 필요 |
| 실행 정책 | rule-policy-v3-draft: 한도 없음·대상별 승인 한도. v1/v2 읽기 유지, v3 기능의 구버전 혼입 거부 |
| 검사 요청/결과 | 기존 v1 유지 |
| 계산 요청 | rule-calculate-request-v2-draft 신규: 최초 검사 요청·분류명·증빙·개별 조건 판단 포함 |
| 계산 결과 | 기존 rule-calculate-result-v2-draft 유지 |
| 한도 요청/결과 | rule-limit-request-v2-draft / rule-limit-result-v2-draft: 대상 facts·선택적 이력·not_applicable. v1 자동 보정 없음 |
| 작성 검토 결과 | policy-authoring-review-v2-draft: 컴파일 상태·실행 정책 참조 포함 |

계산은 v1 요청을 자동 보정하지 않는다. 생산자 BE·Decision AI와 소비자 BE/P3의 계약 리뷰가 필요하다. 입력 모델 생성 시 Pydantic 원문에 입력값이 포함될 수 있으므로 BE가 원문 ValidationError를 로그/응답에 노출하지 않아야 한다. 공개 실행 함수의 재검증 오류는 고정 문구와 기존 RuleEngineError 계층으로 전달한다. 엔진은 fact 출처를 인증하지 않으며 available 값은 빈 evidence_refs여도 사용한다. BE가 available을 만들기 전에 출처·정규화·제출본 매핑을 확인해야 한다. 엔진은 HTTP 응답이나 큐 재시도를 결정하지 않는다. POLICY_* 공통 CONFIG 등록은 BE의 워커 연결 작업이며 app/error_codes.py를 수정하지 않았다.

## 검증 범위와 남은 배포 조건

가상 회귀는 지급액 변경 전후, 정액/실비 선택, 정상·위반·보류, 0/null, 미실행 보존, AI 실패·범위 누락·대상 혼합·문맥 위조, 장학금 이중 차감 방지, 한도 경계·감액·최신 이력, 원본 해시와 저장/재로딩을 다룬다. 실제 AI 호출·실제 증빙 정답 세트·API/DB 통합 성능 평가는 포함하지 않는다.

2026-11-17 로컬 `python -m pytest --confcutdir=tests/rule_engine tests/rule_engine -q`: **632개 통과**. main 403개(계약/로더/상태 변환 252 + 검사 82 + 작성표/변경 비교 69) + 후속 실행 회귀 229개다. 최신 보완은 가드의 산출값 참조·직접 주입 거부, 자기 지급 표 산출값의 컴파일/재로딩/실행, 혼합 분류 거부와 일반 혼합 조건의 명시적 판단 처리 회귀 14개다. 앞선 618개에는 수치 입력의 정체성, 지급 대상별 AI 해석, stage 2 산출 키 소유권과 직접 실행 로더 검증의 음성/양성 대조 20개가 포함된다. 이전 기록은 527→556→573→598개이며, 598개 단계에서 대상별 수치 연결·선택 기준·연결 v3 회귀 25개를 추가했다. 이전 컴파일러가 엔진 산출값 선택·다른 대상 한도·다른 지급 표에서만 검사한 기준을 받아들이는 것을 재현한 뒤 새 컴파일러가 각각 거부하는 결과를 대조했다. 기존에는 최종 계산 알고리즘이 없어 동일 알고리즘의 전후 정확도를 비교하지 않았다. 신규 함수의 결과를 명시적 가상 기대값과 비교했으며 이 테스트 실행 시간을 서비스 처리 성능으로 해석하지 않는다. CI의 DB 포함 전체 검증 상태는 PR에서 관리한다. 최신 14개는 로컬 검증이며 아직 push·CI 실행 전이다.

실제 `tuition_v1.yaml`은 여전히 비활성이다. 규정 버전/조항 ID, 5개 보류 조건, 입력 키/대상 값, 대학 평균액·기간, 나이 계산, 입학금 집계, 중단/예외 우선순위, 실납입/차감 정의가 남았다. 실제 실행 연결은 이 확인 후 별도 검토한다. 선행 PR #32·#33은 병합됐으며, main f18e1dd 위로 후속 실행 커밋만 재배치했다. 이후 PR #34의 최신 CI·사람 코드 승인을 확인한다.
