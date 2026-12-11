# Rule Engine 실행 계약과 검증

관련 이슈: #28·#29·#30·#31, 상위 #5. [PR #33](https://github.com/FinalProjP05-6/backend/pull/33)은 2026-11-17 09:10 KST에 f18e1dd, [PR #34](https://github.com/FinalProjP05-6/backend/pull/34)는 같은 날 10:15 KST에 5dbe0d5로 main에 병합됐다. 이 문서는 공통 검사(PR #32)와 현업 정책표(PR #33)에 이어 추가한 실행 기능의 기준이다. 병합 후 가드·분류 회귀와 학자금 연동 예제는 최신 main에서 분리한 feature/31-tuition-integration의 후속 변경이며 실제 API·jobs·worker·DB는 수정하지 않는다.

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

## 사규 기반 학자금 연동 예제

`policies/examples/tuition_integration_authoring.yaml`은 현업이 읽는 원문 기준과 한국어 설명, `tuition_integration_bindings.yaml`은 개발자용 실행 연결이다. 사규.html의 SHA-256을 보존하고 4.4.의 국내 일반 4년제 대학 실비 일부 기준을 사용한다. 지원/제외 항목과 최대 8학기는 원문 값이다. 가상 금액은 테스트 증빙에만 사용하며 사규 상한으로 추가하지 않았다. 정액·전문대·3년제·해외·국내 외국인학교는 이 샘플의 실행 범위 밖이다.

사규 공식 버전·RAG chunk ID가 미합의이므로 연동 전용 버전과 `INTEGRATION-*` 조항 식별자를 사용한다. 학교 명부 입력을 연결한 현재 예제는 `TUITION-INTEGRATION-v2-draft`이며 과거 fixture 기반 v1과 구분한다. 실제 사규의 전체 시행 버전이나 RAG의 기존 TU-REG-v0.2를 선언한 것이 아니다. `item_class`만 기존 J5 의미 ID를 사용한다. RAG의 학교 명부·J3 질문 출처 버전과 BE 적용 정책 버전은 별도 보존하며 요청/응답의 버전을 이름만 바꿔 우회하지 않는다. J1 `document_kind`는 필수 서류 충족과 의미가 달라 이번 설정에 넣지 않았다. [학교 연결 계약](../school-review.md)을 따른다.

```sh
uv run python -m app.rule_engine.policy_review \
  policies/examples/tuition_integration_authoring.yaml \
  --bindings policies/examples/tuition_integration_bindings.yaml \
  --runtime-output /tmp/tuition-integration.json --require-executable

python -m pytest --confcutdir=tests/rule_engine \
  tests/rule_engine/test_tuition_integration_policy.py -q
```

생성 JSON 경로를 명시하여 Resolver에 등록한다. 운영 `policies/runtime/`에 복사하거나 정책 미확보 시 기본값으로 선택하지 않는다. `execution_enabled: false`인 작성표를 컴파일할 때만 실행 JSON이 생성된다. `review_status: 검토완료`·`reviewed: true`는 이 제한된 연결 예제의 검토 표시이며 현업 운영 승인·배포 승인이 아니다. 작성표 수정 시 연결 설정의 `authoring_sha256`을 실제 파일 바이트 기준으로 재검토해야 한다.

입력 연결은 다음과 같은 **BE 협의용 제안**이다. 자동 매핑 어댑터나 review-worker를 이번 작업에서 구현하지 않았다.

| 원본/책임 | 엔진 입력 | 전달 의미 |
| --- | --- | --- |
| 연동 호출자 | facts.integration.benefit_type | 문자열 domestic_university. 외국·다른 학교급을 이 구분으로 바꾸지 않음 |
| 연동 전제 검토자 | facts.integration.review_status | 확인한 사례만 연동 전제 확인. 기본 주입 금지 |
| 지급일 인사·가족자료, BE | facts.hr.employee_status | 재직 임원 또는 재직 정사원. 자녀 관계는 별도 검토 |
| BE 최신 이력 | facts.history.couple_duplicate | 중복 true/false. 미조회는 unavailable |
| RAG 명부와 BE 학교 검수 | facts.registry.school_type | 단일 비가상 명부 후보와 정책 허용 종류가 맞을 때 대학교. 유사명·부설기관·범위 밖은 review. [학교 검수 정의](../school-review.md) |
| BE 이력 | facts.history.terms_including_current | 이번 신청 포함 학기 수. 단순 동일 과정 누적만 검증 |
| Document AI fields.school_name/student_name | facts.document.school_name/student_name | 원본 필드마다 to_rule_value() 적용 |
| Document AI fields.academic_year/semester | facts.document.academic_year/semester | 정규화 정수 학년도·학기 1/2. 원본 상태·문서 참조 유지 |
| Document AI 상세 행의 paid_amount | items[].amount | 행별 실제 납입액, amount_basis=paid_amount |
| Document AI fields.paid_amount | CalculationRequestV2.paid_amount | 전체 행과 같은 범위의 총 실납입액 |
| 신청 API | CalculationRequestV2.requested_amount | 신청액. 사규상의 지원액으로 미리 확정하지 않음 |
| 장학금·감면 검토 | CalculationRequestV2.deductible_amount | 이미 실납입액에 반영된 확보 금액. 미확보를 0으로 채우지 않음 |
| J5 공통 응답 | items[].classification | adapt_item_classification()으로 원래 요청·행·조건·버전·rule_results 대조 |

표의 `facts.*`는 facts 객체 내부의 점이 포함된 문자열 키를 뜻한다. 예를 들어 `facts["document.semester"]`이며 중첩 객체가 아니다. 금액은 facts로 자동 주입되지 않으며 계산 요청의 전용 필드로 전달한다. J5는 현재 총교육비로 항목을 분류하므로 분류 성공이 실납입액 확보를 뜻하지 않는다. 실제 납입액 열이 없는 공제용 C나 행이 없는 영수증 총액으로 가짜 비용 행을 만들지 않는다. 목록 완전성을 확인하지 못하면 items_complete=unknown이다.

`integration_review`는 **사규에 없는 개발용 안전장치**이며 TEAM_ASSUMPTION 근거다. 연간 횟수·지원 기간·입학금 1회·재입학 집계·관계/학교/서류 검토·신청 공지 기간·경과조치·지원 중단·예외 우선순위 등 이번에 자동화하지 않는 사항을 작성표 notes에 보존했다. 기본 확인값을 주입하지 않고 미확보 시 금액을 보류한다. 샘플의 `deduction_mode=already_reflected`·`requested_mode=exact`·`limit_kind=none`은 장학금 반영 완료·신청액 일치·한도 계산 제외라는 **연동 전제**이며 실제 사규 해석을 확정한 값이 아니다. 추가 차감이 남거나 한도 검증이 필요한 사례는 이 샘플로 확정하지 않는다. 승인용 approval_limit은 미설정하여 revalidate_limit()은 undetermined를 반환한다.

자동 검증은 고정 가상 입력/AI 응답으로 컴파일·재로딩, 0원/정상 계산, 장학금 중복 차감 방지, 8/9학기 경계, 사내부부 중복, 검토/이력/문서/금액 미확보, 분류/행 완전성 미확인, 미지원 대상, 승인 한도 미확정, 원본 해시 변경을 다룬다. 실제 OCR·Jev·RAG·DB·worker 통합은 미검증이다. 실제 학자금 초안과 엔진 실행 코드는 변경하지 않았다.

## 공개 함수와 BE 호출 순서

### 조건별 워커 인계 (#67)

최신 main의 학교 명부·선택적 J3 경로와 신청 정보/입력 규칙을 유지한 확장이다.
일반 조건 기준 공급 계약은 [Decision AI PR #67](https://github.com/FinalProjP05-6/decision-ai/pull/67)
(검증 커밋 `2ba7075`)을 함께 사용한다. HTML/LAB은 이 변경에 포함하지 않는다.

BE의 `decision_flow.execute_decisions()`는 최초 검사 결과의 pending 중 적용 정책에
있는 stage 0·1 AI/혼합 조건만 실행한다. 행 분류는 선택된 계산 계획의 조건 ID를,
일반 판단은 `decision.scope=all_documents|all_items`를 따른다. 일반 조건의 의미
요청은 기존 `decision-common-request-v2-draft`, J5는 v1 형식을 유지한다.
대상은 실제 문서·기존 상세 행이며 빈 목록을 가짜 행으로 채우지 않는다.

원본 응답을 개별 요청 ID·조건·정책·대상·rule_results와 대조한다. J5는
`items[].classification`, 그 외는 `decisions: list[ConditionDecision]`으로 전달한다.
응답 불일치·실패의 원본과 오류는 저장하되 확정값은 전달하지 않는다. 미제공·미지원
결과는 null이며 계산기의 pending/review로 남는다. 모델 출력으로 최초 fail/review를
덮어쓰거나 BE가 금액 계산을 복제하지 않는다. 코드·계산 후 검사는 calculate()가 수행한다.

#### BE 미실행 기록과 응답 출처

`decision_responses`는 외부 모델 응답만 모은 목록이 아니다. 최초 검사에 fail이 있거나
Document AI가 재업로드를 권고하면 클라이언트를 호출하지 않고 BE가 다음 기록을 만든다.

| 구분 | origin | reasons | 모델 결과 |
| --- | --- | --- | --- |
| 선행 규칙 위반으로 생략 | be_input_gate | INITIAL_CHECK_FAILED | null |
| 재업로드 권고로 생략 | be_input_gate | DOCUMENT_REUPLOAD_REQUIRED | null |

두 경우 모두 execution_status=skipped, condition_status=needs_review이며 판단값은 null이다.
이 기록을 모델이 판단한 결과나 모델 실행 실패로 집계하지 않는다. origin이 없더라도 실제
Jev 호출을 보장하지 않는다. Mock·Decision AI 내부 생략·구조화 필드 경로도 있으므로
execution_status·decision_method·model_result와 decision_client_version을 함께 확인한다.
잘못된 응답의 원본은 그대로 보존하며 계산 어댑터의 실패 대체값으로 원본을 덮어쓰지 않는다.

이전 mock 경로와 달리 선행 규칙 위반 시 J5의 고정 분류도 실행하지 않는다. 따라서
HR 화면에는 개별 항목이 분류 확인 필요로 보일 수 있다. 최종 policy_violation은 유지되며,
항목의 needs_review만으로 기존 위반이 해제되거나 검수 전체가 보류로 바뀐다고 해석하지 않는다.

요청 ID는 `decision-{run_id}-{item_id}`에서 `decision-<sha256>`으로 바뀌었다. 기존 저장
결과와 새 형식이 함께 존재할 수 있다. 소비자는 ID를 분해해 문서·행·조건을 추정하지 않고,
명시된 target·condition_id·PolicyRef로 해석하며 request_id는 원본 요청/응답의 일치만 대조한다.

정책 범위를 표현할 수 있다는 것이 모든 Decision AI 조건이 모든 target kind를
지원한다는 뜻은 아니다. 소비자가 지원하지 않는 대상·문맥은 미실행/실패로 보존한다.
J8은 여전히 미지원이며, J10 보완 관계의 실제 이전 제출·독립 재검사·relation 인계와
계산 후 AI 호출은 이번 워커 확장에서 자동 구성하지 않는다.

Decision AI는 내부 `ConditionProvider`가 공급한 조건 계획을 대조해 사용한다.
질문 의미는 Decision AI 정의, 업무 pass/fail 해석과 최종 금액은 BE 실행 정책과
Rule Engine의 책임이다. 다른 패키지 정책 버전으로 요청 이름을 바꾸지 않는다.
질문 템플릿 버전·BE 정책 참조·구조화 근거를 기록하며 사규 원문을 생성하지 않는다.

검토된 문맥은 `REVIEW_DECISION_CONTEXT_PATH`로 지정한 `be-decision-context-v1`
파일에서 읽을 수 있다. 각 record는 `condition_id`, `target`, `policy`(전체 PolicyRef),
`submission_id`, `bundle_sha256`, `context`를 가진다. 제출본·문서/실행·정책·원본 묶음이
일치하는 record만 사용하며 미일치는 빈 문맥으로 남긴다. 파일은 워커 시작 시 읽고
해시를 결과 재사용 키에 반영한다. 외부 전송 검토·대상자·보완 사유·이미지를 기본값으로
주입하지 않는다. 설정하지 않은 텍스트 의미 판단은 기존 입력 방어에 따라 생략된다.

구조화된 두 장학금 열이 확인되면 J6는 decide() 내부의 기존 구조화 경로를 사용해
모델 없이 후보를 반환할 수 있다. 장학금 차감액을 BE가 추정하는 기능은 아니다.
현재 연동 샘플에 없는 필수 조건을 자동 추가하지 않으며 운영 기준 합의는 #28이다.
실제 전송 문맥의 생산 API·검토 UI와 운영 배포는 별도다.

### review-worker 공개 조회 계약

PR #36의 호출 경계에서 `from app.rule_engine import select_plan, external_fact_keys`를 사용한다. 기존 `app.rule_engine.runtime.select_plan` 경로도 유지하며 별도의 선택 로직을 만들지 않는다.

| 함수 | 입력 | 반환과 제한 |
| --- | --- | --- |
| `external_fact_keys(policy)` | 로더가 검증한 `PolicyDefinition` | 검사 본문/when·지급 구분 selector·승인 한도 하위 selector가 참조하는 외부 fact 키의 중복 없는 tuple. 모든 계산 계획의 eligible_fact/candidate_fact는 이름으로 제외한다. 모든 대상·단계의 합집합이며 필수값·DB/문서 매핑·기본값은 정의하지 않는다 |
| `select_plan(policy, facts)` | 검증한 정책, `Mapping[str, Value[Scalar]]` | `(CalculationPlan 또는 None, 적용 조건 tuple)`. 선택값의 자료형까지 비교하며 미확보/미지원은 `(None, 전체 조건)`, 복수 일치는 PolicyValidationError. 단일 계획은 selector 없이 반환 |

`referenced_fact_keys()`는 기존대로 검사 본문·when의 모든 참조 키만 조회한다. 지급 구분 선택 키는 없고 계산 후 산출 키가 포함될 수 있으므로 BE 외부 입력 수집 목록으로 대신 쓰지 않는다. `external_fact_keys()`는 모든 지급 표의 산출 키를 제외하며 `engine.` 접두사만으로 외부 입력을 제거하지 않는다. 반환 순서는 검사 참조 → 지급 선택 → 승인 선택의 최초 참조 순서다. 지급 전 검사에 현재 필요 없는 대상/승인 키가 포함될 수 있다. 선택값/가드가 미확보이면 해당 실행 경로의 기존 보류 처리를 따르며 모든 키를 일괄 필수화하지 않는다.

```python
from app.rule_engine import external_fact_keys, select_plan

# worker 시작 시 정책 로더/Resolver로 실행 가능한 정책을 명시적으로 선택한다.
loaded = resolver.resolve(program_code, policy_version, for_execution=True)
input_keys = external_fact_keys(loaded.definition)
# BE가 각 키의 실제 출처로 facts를 구성한다. 미확보는 unavailable이며 기본값을 주입하지 않는다.
# requested_amount/paid_amount/deductible_amount/items/items_complete는 별도 계산 요청 필드다.

# 아래 initial은 loaded.ref를 지정한 검증된 CheckRequest이며 check()가 원본 참조도 대조한다.
checked = check(initial, resolver=resolver)
plan, conditions = select_plan(loaded.definition, initial.facts)
if plan is None:
    classification_condition_id = None  # AI 호출을 보류하고 pending을 유지한다.
else:
    classification_condition_id = plan.classification_condition_id
    # 정액 계획은 이 ID가 None이다. J5용 가짜 행이나 기본 item_class를 만들지 않는다.
```

두 조회 함수는 정책 실행 허가/PolicyRef 대조, `check()`·`calculate()` 실행, HR 승인, 입력 출처 검증을 대신하지 않는다. 기존 입출력 JSON/YAML 필드·상태·타입과 schema_version은 유지한다.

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

AI 어댑터는 `decision-common-result-v1-draft`와 `decision-common-result-v2-draft`의 필요한 필드만 소비한다(아래 v2 소비 보완 참고). 전체 Decision AI 응답 검증의 대체물이 아니며 AI를 호출하지 않는다. J5의 `judgment.value`는 분류명, `judgment.treatment`는 지원/제외다. 두 값이 선택 정책의 지원/제외 목록과 일치해야 한다. 영어/한국어 분류명을 임의 번역하지 않는다. 실제 J5 선택지와 새 사규 목록의 일치 여부는 Decision AI·RAG와 확인해야 한다. 공통 응답에는 정책 원본 해시가 없으므로 BE가 요청 당시의 `PolicyRef`를 함께 고정·보존한다.

## 계산 기준

- 정액: 선택한 지급 표의 확정액. 실제 자격 조건은 별도 필수 조건으로 모두 통과해야 한다.
- 인정형 결과의 `payout`(#128): 계산 결과에 `payout`을 남긴다. 지급 계획은 `amount`, 인정형(`confirmation`)은 `none`이라 금액이 null이어도 누락과 구분된다. 이전 결과에는 키가 없어 API가 `amount`로 응답한다.
- 실비: 전체 항목의 실납입액 합계가 납입 총액과 일치하고 목록 완전성·전체 분류가 확인되어야 한다. 지원 항목 합계만 산정한다.
- 실비 항목 행이 0개면 `items_complete`와 실납입액 값과 상관없이 분류 조건과 금액 산정을 review로 둔다. 분류할 대상이 없는데 "전체 분류 완료"로 통과하거나, 행 합계 0과 실납입액 0원이 일치해 0원으로 확정되지 않게 하기 위해서다. 정액 계획은 항목 행을 요구하지 않는다.
- 차감: `additional`은 아직 반영되지 않은 차감액을 한 번 빼고, `already_reflected`는 이미 반영된 차감액을 다시 빼지 않는다. 차감 관계·항목 금액 기준이 불명확하면 보류한다.
- 신청액: `exact`는 규정 산정액과 정확히 일치해야 하고, `cap_to_eligible`는 신청액과 산정액 중 작은 값을 후보로 둔다. `within_eligible`은 사규 제14조대로 신청액이 산정액보다 크면 금액을 확정하지 않고 확인 필요(금액 정정 보완)로, 같거나 작으면 신청액을 후보로 둔다. 학자금 v3(`TUITION-AUTOMATIC-v3-draft`)가 `within_eligible`을 쓰고, 배포된 v2는 `exact` 그대로다.
- 한도: `none` 또는 확정 금액 한도를 명시한다. 초과 시 감액/위반도 명시하며 관행으로 추측하지 않는다.
- 결과: 정상은 `calculated`(지급 계산) 또는 `confirmed`(지급액 없는 인정형, `amount`·`eligible_amount` null, #127), 확인 필요/미실행은 `undetermined`, 확정 위반은 `policy_violation`. 정상 외 `amount`는 null이다. `eligible_amount`는 산술상 산정액이며 자격 통과나 지급 승인을 뜻하지 않는다. `candidate_amount`(#202)는 금액 전제가 통과하고 위반이 없는데 다른 필수 조건이 확인 필요·미실행이라 `amount`를 확정하지 않은 경우의 지급 후보 참고값이다. `calculated`면 `amount`와 같고, 금액 미확정·위반·인정형이면 null이며 null이면 직렬화하지 않는다. 승인 비교와 결정 근거는 계속 `amount`다. 모든 경로는 `hr_review`다.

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

계산은 v1 요청을 자동 보정하지 않는다. 생산자 BE·Decision AI와 소비자 BE/P3의 계약 리뷰가 필요하다. 입력 모델 생성 시 Pydantic 원문에 입력값이 포함될 수 있으므로 BE가 원문 ValidationError를 로그/응답에 노출하지 않아야 한다. 공개 실행 함수의 재검증 오류는 고정 문구와 기존 RuleEngineError 계층으로 전달한다. 엔진은 fact 출처를 인증하지 않으며 available 값은 빈 evidence_refs여도 사용한다. BE가 available을 만들기 전에 출처·정규화·제출본 매핑을 확인해야 한다. 엔진은 HTTP 응답이나 큐 재시도를 결정하지 않는다. BE 공통 오류 등록은 워커 연결 후속이며 P3가 app/error_codes.py를 수정하지 않는다. POLICY_*를 전부 CONFIG로 등록하지 않고 아래 분류를 따른다.

### BE 공통 오류 등록 기준 — PR #36 후속 합의

기준은 순수 모듈의 `app.rule_engine.errors.ERROR_CATALOG`다. BE는 P3 공개 계약 변경이 병합된 후 공통 분류기에 등록한다. 미등록 여부를 고정한 테스트는 제거하고 등록 전/후 안전한 변환, 실제 등록된 코드의 카탈로그 일치를 검증한다.

| 코드 | category | retryable |
| --- | --- | --- |
| POLICY_PARSE_FAILED | config | false |
| POLICY_VALIDATION_FAILED | config | false |
| POLICY_NOT_FOUND | config | false |
| POLICY_CONDITION_NOT_FOUND | config | false |
| POLICY_NOT_EXECUTABLE | config | false |
| POLICY_SOURCE_NOT_FOUND | config | false |
| POLICY_SOURCE_FORBIDDEN | config | false |
| POLICY_SOURCE_UNAVAILABLE | transient | true |
| POLICY_SOURCE_READ_FAILED | internal | false |
| RULE_ENGINE_ERROR | internal | false |

등록 전에도 `to_be_failure(error).queue_kwargs()`가 명시적 재시도 기준을 제공한다. 등록 후에도 어댑터를 유지하여 파일/연결/OSError 등의 변환과 예외 원문·경로 비노출을 보장한다. `processing_error()`의 category=system은 현재 API 표시 계약이며 위 실행 오류 category와 구분한다. 정책의 정상 fail/review 결과는 예외로 바꾸지 않는다. Rule Engine 코어는 BE 공통 파일을 import하지 않으며 BE 등록 자체는 이 P3 변경에 포함하지 않는다.

## 검증 범위와 남은 배포 조건

2026-11-17 PR #36 연동 경계 후속: `python -m pytest --confcutdir=tests/rule_engine tests/rule_engine -q` **686개 통과**. 기존 646개 + 공개 계획/외부 입력 조회 회귀 21개 + 오류 등록 전/후 검증 순증 19개다. 미등록 전제를 고정한 테스트 1개를 10종 × 등록 여부 2개로 대체했다. 산출 키/가드/승인 선택/구버전 조회와 미확보/잘못된 타입/복수 일치/0·False/조건 적용 범위를 검증했다. 실제 BE 코드 등록·worker 호출부 교체는 BE 후속이며 실제 모델·프롬프트·검색·사규 기준은 바꾸지 않았다.

가상 회귀는 지급액 변경 전후, 정액/실비 선택, 정상·위반·보류, 0/null, 미실행 보존, AI 실패·범위 누락·대상 혼합·문맥 위조, 장학금 이중 차감 방지, 한도 경계·감액·최신 이력, 원본 해시와 저장/재로딩을 다룬다. 실제 AI 호출·실제 증빙 정답 세트·API/DB 통합 성능 평가는 포함하지 않는다.

PR #35 병합 기준의 2026-11-17 로컬 검증: **646개 통과**. main 403개(계약/로더/상태 변환 252 + 검사 82 + 작성표/변경 비교 69) + 후속 실행 회귀 243개다. 이번 사규 기반 학자금 연동 예제 회귀 14개를 추가했다. 직전 보완은 가드의 산출값 참조·직접 주입 거부, 자기 지급 표 산출값의 컴파일/재로딩/실행, 혼합 분류 거부와 일반 혼합 조건의 명시적 판단 처리 회귀 14개다. 앞선 618개에는 수치 입력의 정체성, 지급 대상별 AI 해석, stage 2 산출 키 소유권과 직접 실행 로더 검증의 음성/양성 대조 20개가 포함된다. 이전 기록은 527→556→573→598개이며, 598개 단계에서 대상별 수치 연결·선택 기준·연결 v3 회귀 25개를 추가했다. 이전 컴파일러가 엔진 산출값 선택·다른 대상 한도·다른 지급 표에서만 검사한 기준을 받아들이는 것을 재현한 뒤 새 컴파일러가 각각 거부하는 결과를 대조했다. 기존에는 최종 계산 알고리즘이 없어 동일 알고리즘의 전후 정확도를 비교하지 않았다. 신규 함수의 결과를 명시적 가상 기대값과 비교했으며 이 테스트 실행 시간을 서비스 처리 성능으로 해석하지 않는다. CI의 DB 포함 전체 검증 상태는 PR에서 관리한다. 632개 단계의 가드/분류 회귀 14개와 이번 연동 회귀 14개는 이 후속 변경에서 로컬 검증했다. CI 상태는 후속 PR에서 별도로 기록한다.

실제 `tuition_v1.yaml`은 여전히 비활성이다. 규정 버전/조항 ID, 5개 보류 조건, 입력 키/대상 값, 대학 평균액·기간, 나이 계산, 입학금 집계, 중단/예외 우선순위, 실납입/차감 정의가 남았다. 실제 실행 연결은 이 확인 후 별도 검토한다. PR #32·#33·#34의 기능은 병합됐으며 실제 정책·입력 계약은 #28, 연동·공동 검증은 #31, 워커·저장·승인 트랜잭션은 BE #7에서 추적한다. 새 연동 예제의 CI·사람 리뷰는 후속 PR에서 별도로 확인한다.

## Decision AI 결과 v2 소비 보완 (관련 #31, 2026-11-26)

`decision_adapter.py`는 기존 공통 결과 v1과 새 v2를 명시적으로 수용한다. 요청 ID·조건·정책 버전·대상·규칙 결과 대조는 유지한다. v2의 `decision_method=structured_fields`는 장학금 조건의 완료 결과에만 허용하고 모델 응답 없음·원문 근거·등록된 후보를 확인한다. v2 Score는 `readability`에만 허용하며 1~5 확률 분포·합·평균 점수 일치를 확인한다. 원본 모델 결과는 기존처럼 워커가 보존할 자료이며 순수 엔진 입력은 판단 후보·근거를 전달한다. 구조화 장학금·Score·work_scholarship을 승인이나 차감액으로 자동 변환하지 않는다.

검증은 DB conftest를 제외한 `python -m pytest --confcutdir=tests/rule_engine tests/rule_engine -q`의 순수 회귀다. Decision AI의 사전 고정 합성 사례로 실제 decide() → 이 어댑터 연결을 별도로 확인한다. 실제 API·DB·큐·정책 실행 활성화 검증이 아니다. 관계 대상(J10)은 현재 엔진의 document/row 입력과 다르므로 소비 계약을 #7/#31에서 별도 확정해야 한다. #31을 이 변경으로 자동 종료하지 않는다.

### PR #47 리뷰 반영 (2026-11-27)

v1에서는 `decision_method` 생략 또는 `model`만 허용하며 Score와 구조화 필드 판단을 거부한다. v2의 `skipped` 결과는 모델 결과가 없어야 한다. 이 검증은 생산자 계약에 맞춘 소비자 입력 검증이며 사규나 지급 기준 변경이 아니다. 원시 Score·확률의 영속화는 BE #7 후속이며 현재 review-worker의 저장 구현 완료를 뜻하지 않는다.

## 조건별 자동 문맥 및 기술 관찰 후속 (#74, 구현 진행)

PR #73의 범용 인계를 재사용한다. 문서 전체를 전송하거나 외부 전송 검토를 자동으로 true로 만들지 않는다. 새 문서 단위 검토 기록(v2)은 문서/추출 실행/정책/묶음 해시에 연결된 허용 근거와 검토 영역을 한 번 선언하며, 워커는 그 범위 안에서 조건별 근거를 자동 선별한다. 기존 조건별 v1 문맥 파일은 유지한다. 원본 이미지 영역은 저장소의 원본 해시·페이지·검토 영역에 연결해 준비하고, 이미지 바이트는 저장 응답에 넣지 않는다.

J1/J3/J4/J6/J7은 선택 실행 정책에 따라 자동 요청한다. J2/J10은 이번 신규 제출 시나리오에서 미호출이다. J8/J9는 정책의 지급 조건과 별도인 기술 관찰로 실행·저장한다. 관찰 결과만으로 지급 조건을 통과/실패시키지 않는다. 근거·검토 범위가 없으면 생략하며, 입력을 만들어 채우지 않는다. 이 연동 예제는 운영 사규의 확정·배포를 뜻하지 않는다.

후속 구현·검증: 문서별 자동 선별/이미지 준비/기술 관찰 저장은 [review-worker 실행 문서](../review-worker.md#자동-조건-입력과-이미지-관찰-74)를 기준으로 관리한다. 새 자동 연결 예제는 `TUITION-AUTOMATIC-v1-draft`이고 기존 `TUITION-INTEGRATION-v2-draft` 예제나 운영 정책을 대체하지 않는다. J8/J9는 계산 필수 조건이 아니며 자동 원문 전송 승인이 아니다. Score의 확률/점수 반올림 구간 검증은 Decision AI #69와 동일한 순수 계약을 사용한다.



확정 일반 조건의 원문 근거 게이트: 워커는 completed/classified 일반 조건을 계산에 넣기 전에 비어 있지 않은 document_evidence_refs가 현재 문서·추출 실행과 일치하고 evidence_id가 실제 extraction.evidence에 존재하는지 확인한다. 구조화 장학금도 동일하다. 누락/다른 문서·실행/없는 근거는 DECISION_RESPONSE_MISMATCH 오류로 남기고 확정 금액 계산을 막는다. 미실행·검토 상태에는 확정 근거를 강제하지 않는다.

## 인정형 계산과 조건 간 연결 (#127)

자동차등록증(VEHICLE) 연결을 위해 Rule Engine에 지급액 없는 계산과 조건 간 연결을 추가했다. 지원 종류로 분기하지 않고 정책 필드로만 동작한다. 필드 정의는 [작성 안내](policy-authoring.md#인정형-정책과-조건-간-연결-127), 차량 판정 흐름은 [review-worker](../review-worker.md#자동차등록증vehicle-검수-127)를 따른다.

- `CalculationPlan.kind: confirmation`: 금액 조건·분류·한도·산출 입력이 없다. 모든 필수 조건이 통과하면 `status: confirmed`(`result_code: NORMAL`, `amount`·`eligible_amount` null), 위반이면 `policy_violation`, 나머지는 `undetermined`다. 인정형에만 `outcome`이 붙는다: 재제출 요청 위반(`RuleResult.action: resubmit`)이 하나라도 있으면 `resubmit`, 다른 위반이면 `not_recognized`, 확인 필요·미실행이면 `hr_review`, 통과면 `recognized`. 인정형에는 stage 2 조건을 둘 수 없다.
- 판단 해석(`app/rule_engine/decision_outcome.py`)은 계산기와 워커가 같이 쓴다. 미완료 판단은 결과를 만들지 않고, 보류는 `hold`, 확정값은 재제출 사유 코드 → 통과값 → 위반값 → 확인 필요 순으로 본다. `ConditionDecision.reason_codes`는 어댑터가 공급자 사유의 `CODE:` 접두에서 읽는다.
- 선행 조건(`requires`)은 정책에서 앞에 나온 같은 단계 이하 조건만 가리킨다. 워커는 정책 순서대로 요청하며 미충족이면 요청하지 않고(`PREREQUISITE_NOT_MET`) 미확인이면 보류한다(`PREREQUISITE_UNRESOLVED`). 계산기는 같은 규칙으로 `not_applicable_condition_ids`를 만든다. 적용 대상이 아닌 조건의 판단이 전달되면 계산 입력 오류다.
- 규칙 우선(`ai_fallback_only`): 코드 검사가 모두 통과하면 요청하지 않고(`RESOLVED_BY_RULE`) 통과한다. 코드가 확정하지 못하면 AI 판단이 코드의 확인 필요를 대신하고(코드 위반은 유지), AI가 실행되지 않으면 코드 결과(확인 필요)로 남는다.
- 구조화 판단 허용(`decision_adapter.STRUCTURED_VALUES`): 장학금(J6) 외에 `ownership_type`(`sole_individual`·`joint`), `owner_match`·`co_owner_match`(`true`). 그 밖의 값은 모델 경로나 보류로만 받는다.
- 회귀: 확장 필드는 기본값이면 직렬화하지 않는다. 학자금 실행 정책 6종의 컴파일 해시는 확장 전(`13d6c03`)과 같다(`tests/test_vehicle_policy.py::test_tuition_compiled_policies_are_unchanged`).
