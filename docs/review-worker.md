# review-worker (1차 연결)

> 현재 범위: 날인 관찰(doc_seal, 구 J8)은 영구 제외(#87). 판독성은 새 J8(구 J9), 보완 적합성은 새 J9(구 J10). 아래 과거 검증 기록의 번호는 당시 표기를 유지한다.

관련 이슈: #7 (1차. HR 결정 API·인증·승인 한도 재확인은 이후 PR)

저장된 추출 결과를 Rule Engine과 Decision AI에 넘기고, 그 결과를 저장해 `GET /claims/{id}`에서 보여 줍니다. 1차 목표는 **업로드 → 추출 → review 작업 → check → Decision(목업) → calculate → 저장 → 조회**가 한 번 끝까지 도는 것입니다.

> 현재 연동 정책은 `policies/examples/tuition_integration_*.yaml`(`TUITION-INTEGRATION-v2-draft`)입니다. 학교 입력을 fixture에서 명부 조회로 바꿔 v1과 구분합니다. 사규 4.4.의 국내 일반 4년제 대학 실비 일부만 쓰는 **연동 검증용 예제**이고, 실제 사규 검사나 운영 정책이 아닙니다. 실제 `policies/drafts/tuition_v1.yaml`은 여전히 실행할 수 없습니다.

## 처리 순서

### 조건별 판단 인계 확장 (#67, 구현 브랜치)

main `b913ee1`(PR #63·#66 병합)을 반영한 확장이다. 신청 정보·입력 규칙·학교 명부의
출처와 재사용 키를 유지하며 `check()`의 적용 정책·미실행 조건에서 stage 0·1의
AI/혼합 조건만 실행한다. J5는 선택 계획의 행별 분류, 일반 조건은 정책의
`decision.scope`에 따라 문서별/행별 요청으로 만든다. 코드 및 stage 2 조건을
모델 호출로 대체하지 않는다. 정책에 없는 J1~J10을 임의 추가하지 않는다.

원본 응답의 개별 요청·조건·정책·문서/행·rule_results를 대조한 뒤 J5는
`items[].classification`, 일반 조건은 `CalculationRequestV2.decisions`로 전달한다.
입력 부족·미지원·오류는 확정값을 만들지 않고 미실행 사유/원본을 보존한다.
최초 fail/review와 최종 조건 결합·금액 산정은 Rule Engine이 담당한다.

`decision_responses`에는 `origin: be_input_gate`인 BE 미실행 기록도 포함된다.
선행 위반·재업로드 권고로 J5를 생략해도 원래 정책 위반/보완 상태는 유지한다.
응답 출처와 새 해시 요청 ID의 소비 규칙은 [실행 계약](rule-engine/execution.md#be-미실행-기록과-응답-출처)을 따른다.

의미 판단 입력의 검토 상태는 자동 true로 만들지 않는다. 검토된 문맥은 실제 문서·
실행·bundle 해시에 연결해 제공하고, 없으면 Decision AI의 기존 생략 경로를 따른다.
가족관계·보완 이력·이미지 등의 미구현 입력과 외부 모델 검증은 별도다.

일반 조건은 [Decision AI PR #67](https://github.com/FinalProjP05-6/decision-ai/pull/67)의
`feature/66-runtime-condition-provider` 브랜치(검증 커밋 `2ba7075`)에 추가된
`ConditionPlan` 계약을 함께 사용한다. 구버전 라이브러리는 실제 모드 시작 시
`DECISION_CLIENT_UNAVAILABLE`로 거부하고 mock 모드는 패키지 없이 유지한다.
정책에 필수로 등록하지 않은 J4/J6/J7 등을 자동으로 추가하지 않는다. 실행 범위와
문맥 파일 형식은 [조건별 워커 인계](rule-engine/execution.md#조건별-워커-인계-67)를 따른다.

2026-11-30 초기 로컬 검증: 당시 별도 PostgreSQL 테스트 DB의 backend **1,027 passed**.
동반 Decision AI 브랜치는 **327 passed, 880 subtests passed**. 합성 실행 정책에
J4·J6·J7을 추가하고 실제 `decide()`/`JevClient`와 고정 SDK 응답을 연결해
3,000,000원 산정, 입력 누락의 pending·미납 위반·혼합 코드 위반 보존을 확인했다.
실제 큐 → 원본·판단·계산 결과 저장 → API 조회도 검증했다. 외부 Jev API·모델 정확도·
운영 사규·실제 인사/보완 관계·배포 검증 수치는 아니다.
최신 main 통합 후에는 backend 전체 **1,230 passed**, 동반 Decision AI **327 passed /
880 subtests passed**를 확인했다. 학교 조회 → check → 기존 선택적 J3 → 조건별 decide →
원본 대조 → calculate 순서를 유지한다. 신청액은 실제 신청 정보가 fixture보다 우선하고,
재사용 키에는 신청 정보·입력 규칙·명부·조건 문맥 버전이 모두 포함된다.
HTML 작업 화면(#72)은 이 변경에 포함하지 않는다.

```
claim(kind=review)                                  ← 짧은 트랜잭션 (큐 인터페이스)
읽기: extraction_results 중 bundle_sha256 == job.input_sha256 인 행(다시 계산해 확인) + 재사용할 이전 결과  ← 짧은 세션
── 트랜잭션 밖 ─────────────────────────────────────
입력 조립(신청 정보와 값별 출처) → 학교 명부 확인 → check()
  → 기존 선택적 J3(학교 동일성 보류 유지)
  → 정책의 미판단 AI/혼합 조건별·대상별 Decision AI
  → 항목 분류와 일반 ConditionDecision을 원본 요청과 대조
  → calculate(items.classification + decisions)
────────────────────────────────────────────────
complete(lease_token 확인) + review_results 1행       ← 한 트랜잭션
```

- 순서와 함수는 `docs/rule-engine/execution.md`의 "공개 함수와 BE 호출 순서"를 따릅니다. 금액·정책 판단은 BE에서 다시 구현하지 않습니다.
- 큐 SQL은 쓰지 않습니다(`claim / complete / fail`만 사용).
- 상세 행(`extraction.tables`의 `kind=detail`)이 없는 문서(예: 영수증 목업)에는 Decision 요청도 가짜 행도 만들지 않습니다. 이 경우 금액은 `undetermined`입니다.
- `reject_and_request_reupload` 문서도 검사는 합니다. 판독되지 않은 값은 `unavailable`로 들어가서 금액이 보류됩니다. 화면은 그대로 `reupload_candidate`입니다.

## 입력 출처 (1차)

입력 연결 표(`execution.md` "사규 기반 학자금 연동 예제")의 행을 지금 BE에서 어디서 얻는지 정리했습니다. (a) 추출 결과에서 바로 나옴, (b) 신청 API·DB에 필드가 없어 추가가 필요함, (c) BE에 출처 자체가 없음.

| 엔진 입력 | 분류 | 1차 출처 | 비고 |
|---|---|---|---|
| `facts["integration.benefit_type"]` | (b) | fixture | `claims`에 지원 구분 필드가 없음 |
| `facts["integration.review_status"]` | (c) | fixture | 연동 전제 검토자. **기본값으로 넣지 않고** 결과에 `source: fixture`로 남김 |
| `facts["hr.employee_status"]` | (c) | fixture | 인사 자료 없음 |
| `facts["history.couple_duplicate"]` | (c) | fixture | 지원 이력 없음 |
| `facts["registry.school_type"]` | 명부 | RAG 고정 명부 조회 | 단일 비가상 후보·정책 범위 확인. 모호하면 J3 후보를 기록하고 review 유지 |
| `facts["history.terms_including_current"]` | (c) | fixture | 이력 없음 |
| `facts["document.school_name/student_name/academic_year/semester"]` | (a) | document | `review.fields.<id>` → `to_rule_value()` |
| `items[].amount` | (a) | document | `extraction.tables[kind=detail].cells.paid_amount`. `tuition_payment_table` 양식에만 있음 |
| `paid_amount` | (a) | document | `review.fields.paid_amount` |
| `requested_amount` | (a) | application → fixture | `POST /claims`의 신청 내용(`claims.application.requested_amount`)이 있으면 그 값(`source: application`), 없으면 fixture (#50) |
| `deductible_amount` | (a) | document | 사규 제13조 장학금등. 영수증 `review.fields.scholarship_amount`, 교육비 증명서·납입표 `scholarship_reduction + scholarship_direct`(두 칸 모두 판독됐을 때만 합산). 판독 못 한 칸은 그 상태 그대로(0으로 채우지 않음), 장학금 칸이 없는 문서 종류는 `source: none`. fixture에 넣으면 시작 시 거절(`FixtureError`, `paid_amount`도 같음). 실납입액에 이미 반영됐는지는 J6(`scholarship_class`) 통과값이 판단 — `already_reflected` 계획은 다시 빼지 않음 |
| `items_complete` | (a)+(c) | 문서 → fixture → 문서 합계 | 행을 읽지 못했거나 미지원 양식이면 fixture 값과 상관없이 `unknown`. 그다음 fixture 값, fixture 값이 없으면 항목 합계가 실납입액과 맞을 때만 `complete`(#49). 아래 "행 목록 완전성" 참고 |
| `items[].classification` | — | Decision(목업) | J5 공통 응답 → `adapt_item_classification()` |

- `facts` 키는 점이 들어간 문자열 키입니다(`facts["document.semester"]`). 금액은 `CalculationRequestV2`의 전용 필드로 넘깁니다.
- 엔진과 Decision에 넘기는 `DocumentRef`는 **저장된 JSON 안의 ID**(`extraction.document_id/extraction_run_id`)입니다. 재사용된 추출 결과는 처음 실행한 행의 ID를 그대로 갖고 있고, Decision AI는 대상·근거 ID가 이 묶음과 맞는지 검사하기 때문입니다. BE의 ID(`document_id`, `extraction_result_id`)는 `review_results` 컬럼에 따로 둡니다.
- fixture가 없으면(`REVIEW_FIXTURE_PATH` 미설정) (b)·(c) 값은 모두 `state: unavailable`, `source: none`으로 들어가고 금액은 보류됩니다.

### fixture로 채운 값 (`app/worker/review_fixtures/tuition_integration_demo.json`)

| 키 | 값 |
|---|---|
| `integration.benefit_type` | `domestic_university` |
| `integration.review_status` | `연동 전제 확인` |
| `hr.employee_status` | `재직 정사원` |
| `history.couple_duplicate` | `false` |
| `history.terms_including_current` | `3` |
| `requested_amount` | `4,000,000` (가상 PDF의 수업료 실제 납입액과 같음. 정책이 `requested_mode: exact`) |
| `items_complete` | `complete` (지원 양식이고 상세 행이 1개 이상일 때만 적용. 아래 "행 목록 완전성" 참고) |

fixture 값은 `state: available`, `method: review_fixture`, `reason: 시연용 가상 고정 입력입니다 (tuition-integration-demo-v1).`로 들어갑니다. 시작할 때 다음 경우는 거부합니다: 정책이 읽지 않는 키(오타), `document.*` 키(문서 값은 fixture로 덮어쓰지 않음), 음수·정수가 아닌 금액, `items_complete`가 `complete/unknown`이 아닌 값.

## 행 목록 완전성 (`items_complete`)

"상세 행이 문서의 전부인가"는 fixture가 아니라 문서가 먼저 정합니다. 행을 하나도 읽지 못했는데 `complete`가 넘어가면, 엔진이 `item_class`를 "전체 항목의 분류가 완료되었습니다"로 분류 대상 없이 통과시키기 때문입니다(11/17 클러스터 E2E, 신청 1번). 엔진 쪽은 #44에서 행이 0개면 `items_complete`와 상관없이 통과시키지 않게 고쳤습니다. 이 규칙은 그와 별개로, 저장되는 입력이 문서와 모순되게(행이 없는데 `complete`로) 남지 않게 합니다.

판단에는 저장된 추출 결과(`extraction`)에서 document-ai 계약(`document-result-v1-draft`)이 정의한 값만 씁니다.

| 순서 | 조건 | `items_complete` | 저장되는 `inputs.items_complete` |
|---|---|---|---|
| 1 | `document_type`이 `education_tax_certificate`·`tuition_payment_table`·`tuition_receipt`가 아님(`unknown` 포함), 또는 `issues[].code == "unsupported_document_layout"` | `unknown` | `{"source": "document", "value": "unknown", "reason": "unsupported_layout", "fixture_value": "complete"}` |
| 2 | 지원 양식인데 `tables`에 `kind=detail` 행이 0개 | `unknown` | `{"source": "document", "value": "unknown", "reason": "no_rows"}` (+ `fixture_value`) |
| 3 | 지원 양식이고 상세 행이 1개 이상 | fixture 값 | `{"source": "fixture", "value": "complete"}` |
| 4 | 3번인데 fixture가 없거나 `items_complete`가 없고, 상세 행의 실납입액과 문서의 실납입액이 모두 확보(`available`)됐으며 합이 정확히 같음 | `complete` | `{"source": "document", "value": "complete", "basis": "items_sum_equals_paid_amount"}` |
| 5 | 4번 조건이 아님(값 하나라도 미확보, 합이 다름) | `unknown` | `{"source": "none", "value": "unknown"}` |

- `fixture_value`는 fixture에 값이 있었는데 문서 때문에 덮어쓴 경우에만 들어갑니다. fixture 값이 무시되었다는 사실이 결과에서 보이게 하려는 것입니다.
- 1번은 `unknown` 양식만 보지 않고, 계약에 없는 `document_type`도 미지원으로 봅니다. document-ai가 새 양식을 추가하면 이 목록에 넣을 때까지 금액이 보류됩니다(보수적인 쪽).
- 엔진은 `items_complete=unknown`이면 `item_class`를 통과시키지 않고 금액을 `undetermined`로 둡니다(행이 있으면 `pending_condition_ids`에 두고, 행이 0개면 #44부터 `review`와 "분류할 항목이 없습니다."). 승인·금액이 늘어나는 변경이 아니라 확인 필요가 늘어나는 변경입니다.
- 가상 실납입액 표 PDF(`scripts/make_synthetic_payment_table.py`)는 3번이라 지금처럼 `calculated` 4,000,000원까지 갑니다. 영수증 목업(`tuition_receipt`, `tables == []`)은 2번입니다.
- 4번은 `kind=detail` 행만 더합니다. 합계 행(`kind=total`)은 항목이 아닙니다. 집계 행이 상세 행과 함께 detail로 오면 같은 돈이 두 번 더해져 합이 맞지 않으므로 `unknown`입니다. 지원·제외 분류와 장학금 차감은 이 판단과 별개로 금액 계산 단계에서 다룹니다.
- 이 순서를 바꾸면 이전 규칙으로 만든 검수 결과가 재사용되지 않도록 `INPUT_RULES_VERSION`을 올립니다(#49에서 `review-inputs-v3`).
- "행 0개 + complete"를 막는 것은 Rule Engine(#44)의 몫이고, BE는 입력만 바르게 넘깁니다.

## 정책 로딩

학교 조건은 [학교 검수 처리 정의](school-review.md)를 따른다. fixture가 학교
적격성을 대신하지 않으며 명부 미일치·미확보는 지급액 확정을 보류한다. J3는 기존
RAG의 기관 유형 Choice 질문을 Decision AI의 `JevClient`로 호출한다. 공통 `decide()`의
J5 항목 분류와 별도 입력이며 기존 J5 요청의 condition_id를 바꾸지 않는다.
질문 공급자·명부 버전과 BE 실행 정책 버전을 각각 보존한다.

- 이미지 빌드 중에 `policy_review ... --runtime-output /srv/review-policies/examples/tuition_integration.json --require-executable`로 컴파일합니다(`Dockerfile`의 `review-worker` 단계). 실행할 수 없는 정책이면 빌드가 실패합니다. 예제 정책이므로 운영 경로가 아니라 `examples/` 아래에 둡니다.
- 기본 정책(학자금) 경로는 `REVIEW_POLICY_PATH`로 정합니다(compose에 명시). 기본값은 없습니다. 다른 지원 종류의 정책은 아래 `REVIEW_EXTRA_POLICY_PATHS`로 올립니다. 값이 없거나, 파일이 없거나, 실행할 수 없는 정책(`execution_enabled: false`)이면 **작업을 가져가기 전에** 종료 코드 2와 오류 코드(`POLICY_NOT_CONFIGURED`, `POLICY_SOURCE_NOT_FOUND`, `POLICY_NOT_EXECUTABLE` …)를 남기고 멈춥니다.
- **프로그램별 정책(#122)**: `REVIEW_POLICY_PATH`(고정 입력 `REVIEW_FIXTURE_PATH` 포함) 외에 다른 지원 종류의 정책은 `REVIEW_EXTRA_POLICY_PATHS`(JSON 목록, 프로그램당 하나)로 올립니다. 고정 입력은 기본 정책에만 붙고, 검토된 문맥(`REVIEW_DECISION_CONTEXT_PATH`)과 자동 준비 문맥은 모든 정책에 붙습니다(문맥은 정책별 PolicyRef로 묶여 섞이지 않음, #127). 작업마다 신청의 `program_code`(없으면 학자금)로 정책을 고르고, 그 프로그램 정책이 없으면 다른 정책으로 검사하지 않고 `POLICY_PROGRAM_NOT_CONFIGURED`로 실패시킵니다(재시도 없음, 결과 저장 없음). 같은 프로그램 정책이 둘이면 시작하지 않습니다. 규정 편집 시작 파일도 `POLICY_EXTRA_SOURCES`(`{"VEHICLE": [authoring, bindings]}`)로 프로그램별로 둡니다.
- 서비스에서 게시한 규정(#120, `/policies`, 시연 전용)이 있으면 **작업마다** 그 지원 종류의 활성 버전 해시를 짧은 세션으로 조회하고, 처음 보는 버전일 때만 본문을 읽습니다(해시별 캐시). 재배포 없이 다음 작업부터 반영되고, 결과의 `policy_ref`에 실제로 쓴 버전과 `source: service_edit`, 기준 이미지 정책 해시가 남습니다. 게시본이 없으면 위 파일을 그대로 씁니다. 다음 경우에는 경고 로그 `published policy skipped`를 남기고 이미지 정책을 씁니다: 다른 이미지 정책에서 고친 게시본(`POLICY_BASE_CHANGED`, 배포로 기준 규정이 바뀜), 입력 키가 다름(`POLICY_INPUTS_CHANGED`), 조건별 판정 방식(단계, code/jev/code+jev, decision 규칙)이 다름(`POLICY_WIRING_CHANGED`).
- 결과에는 적용한 `PolicyRef`(`program_code`, `policy_version`, `policy_sha256`)를 고정 저장합니다. 이미지 안에서 컴파일한 sha256(`03b0fd6c…`)은 로컬 컴파일 결과와 같습니다.
- 코드는 지원 종류로 분기하지 않습니다. 작업마다 신청의 `program_code`로 고른 정책 하나를 실행하고, 정책이 조건·판단·계산 방식을 정합니다.

## 저장 (`review_results` migration 0006, `extraction_results.bundle_sha256` migration 0007)

작업 1건당 1행이고, 행을 수정하지 않습니다. 저장하는 것은 다음과 같습니다.
- 연결 ID: `job_id`(unique), `document_id`, `extraction_result_id`, `extraction_run_id`
- 해시: `input_sha256`, `reuse_key`
- 고정값: `policy_ref`, `decision_client_version`
- `status`: calculate 결과(`calculated` / `undetermined` / `policy_violation`)
- JSON: `inputs`(값마다 `source`: `document` / `fixture` / `none`), `check_request`, `check_result`, `decision_requests`, `decision_responses`(원본 그대로), `calculation_request`, `calculation_result`, `error`
- 시간: `rule_ms`, `decision_ms`

- **한 번만 반영**: `complete()`가 `lease_token`을 확인하고, 결과 행을 같은 트랜잭션에서 넣습니다. 리스를 잃으면 아무것도 저장하지 않습니다. `job_id` unique 제약이 한 번 더 막습니다.
- **추출 결과와의 연결**: `extraction_results.bundle_sha256`(0007, 기존 행은 저장된 JSON으로 채움)과 review 작업·결과의 `input_sha256`이 같은 값입니다. 해시는 `-0.0`을 `0.0`으로 바꾼 뒤 계산합니다. JSONB(numeric)는 음의 0을 보존하지 않아서, 그대로 두면 저장 후 다시 계산한 해시가 달라지기 때문입니다.
- **재사용**: `reuse_key = sha256(input_sha256, PolicyRef, fixture sha256, Decision 클라이언트 버전, 입력 규칙 버전)`이 같고 오류가 없던 이전 결과가 있으면, Decision을 다시 부르지 않고 복사합니다(`reused_from_id`). 입력 규칙 버전(`INPUT_RULES_VERSION`, `app/worker/review_inputs.py`)은 같은 추출 결과에서 만드는 입력이 바뀔 때 올립니다. 올리지 않으면 이전 규칙으로 만든 결과가 그대로 복사됩니다(같은 파일을 다시 올리면 추출 결과도 재사용되어 `input_sha256`이 같기 때문입니다).
- `decision_requests`에는 문서 묶음 대신 `{extraction_result_id, document_id, extraction_run_id}`를 저장합니다. 묶음 자체가 `extraction_results` 행이기 때문입니다.

## 오류와 재시도

| 상황 | 처리 |
|---|---|
| Decision `failed` + `is_retryable_error()` 참(timeout, connection_error, rate_limit, service_unavailable) | 마지막 시도가 아니면 작업 전체를 `DECISION_UNAVAILABLE`로 재시도(백오프). 마지막 시도면 그 행을 미실행으로 저장 |
| Decision `failed` + 재시도 불가, 요청 모델 검증 실패, 응답이 요청과 다름 | 재시도하지 않음. 그 행 분류를 `failed/error`로 두고 `error`에 `{item_id, code}`를 남김. 금액은 추정하지 않음(`undetermined`) |
| 저장된 추출 결과가 job 해시와 맞지 않음 | `EXTRACTION_RESULT_NOT_FOUND`, 재시도 안 함 |
| Rule Engine 입력 계약 오류(예: 음수 금액) | Rule Engine 오류 목록(`be_adapter.to_be_failure`)의 코드와 재시도 여부를 따름(`RULE_ENGINE_ERROR`, 재시도 안 함) |

- 판독 불가·미기재·값 미확보·0원은 `to_rule_value()`의 상태를 그대로 씁니다(`not_found` → `unavailable`, 0원은 `available` 0). BE가 값을 바꾸지 않습니다.
- 로그(`review_job` 한 줄)에는 ID·코드·횟수·시간만 남깁니다(`rule_ms`, `decision_ms` 따로). 필드 값·이름·금액·키는 남기지 않습니다.

## 조회 (`GET /claims/{id}`) — FE 공유 필요

- `documents[].policy_check`를 새로 추가했습니다.
  - 진행 중: `{status: pending|running|failed, job_id, attempt_count, max_attempts, updated_at, error}`
  - 완료: `{status: completed, calculation_status, result_code, payout, amount, eligible_amount, candidate_amount, reasons, required_condition_ids, pending_condition_ids, condition_results, items, inputs, decision_errors, policy, decision_client_version, reused, timing}`
  - 금액이 보류되면 `amount: null`이고, 사유는 `reasons`와 `pending_condition_ids`에 나옵니다.
  - #127 추가(지급액 없는 인정형, 자동차등록증): `calculation_status: confirmed`, `outcome`(`recognized`·`not_recognized`·`resubmit`·`hr_review`), `not_applicable_condition_ids`, 조건 결과의 `action: resubmit`. 학자금에서는 `outcome: null`, `not_applicable_condition_ids: []`이고 HR 목록 요약에도 `outcome`이 붙습니다. 저장된 학자금 결과(`calculation_result`)에는 이 필드가 없습니다.
- 문서의 `policy_check`는 **최신 추출 작업의 결과와 bundle 해시가 같은 review 작업**만 보여 줍니다. 작업 ID 순서로 판단하지 않습니다. 오래된 추출이 늦게 끝나면 그 review 작업 ID가 더 클 수 있기 때문입니다. 최신 추출이 대기 중이거나 실행 중이면 이전 결과를 숨기고 `pending`으로 두고, 최신 추출이 실패하면 `not_available`로 둡니다.
- 최상위 `policy_check.status`는 문서들의 상태를 모은 값입니다. 우선순위는 `failed` > `running` > `pending` > `completed`이고, 검사가 돌지 않는 문서는 빼고 셉니다. 모든 문서가 그런 경우에만 `not_available`입니다.
- **화면 상태 변경**(`app/claim_status.py`): followup이 `ready_for_policy_check`인 문서는 규정 검사가 끝날 때까지 `processing`이었다가, 끝나면 `hr_review`로 바뀝니다. 검사가 실패하면 `system_failed`입니다. `hr_review`·`reupload_candidate` followup은 기다리지 않고 바로 보입니다.
- 추출은 성공했는데 review 작업이 없는 문서(지원 종류에 정책이 생기기 전에 판독된 차량 문서 등)는 검사가 오지 않으므로 `not_available`이고 `hr_review`로 보입니다(#122).
- `payout`: `amount`는 금액을 주는 지원, `none`은 지급 없는 인정형(차량, 계산 종류 `confirmation`)입니다. `none`이면 `confirmed`여도 `amount`가 null입니다. #122 이전 결과에는 키가 없어 `amount`로 응답합니다. 금액이 없는 지원은 금액·사유로 이른 승인을 막을 수 없어, `hr_review`로 보이더라도 규정 검사가 대기·실행 중이면 승인을 `REVIEW_IN_PROGRESS`로 거절합니다(반려·보완 요청은 가능). 규정 검사 결과가 없는 문서(`failed`·`not_available`)가 있으면 금액 없는 승인에도 사유가 필요합니다(`DECISION_REASON_REQUIRED`).
- 예시: `docs/api-examples/claim-policy-check-completed.json`(실제 응답을 저장한 파일).

## BE 실행 정책과 Decision AI 연결 (#31)

이 작업 브랜치에서는 BE가 검증·선택한 실행 정책과 지급 구분의 계산 계획을
Decision 클라이언트에 함께 전달한다. 별도 사규 프로필을 복제하거나 요청 버전을
다른 버전으로 바꾸지 않는다. 지원·제외 선택지는 선택한 계획의
`support_labels`·`exclude_labels`에서 만들고 요청 버전은 그 실행 정책과 대조한다.
질문에 붙이는 근거는 실행 정책의 구조화된 분류 기준이며 사규 원문 인용이 아니다.
원래 조항 참조와 `PolicyRef`를 함께 보존한다.

학교 명부 조회, 실제 인사·이력 확보 및 운영 정책 확정은 이 연결과 별도다.
실제 Jev/배포 검증 여부는 아래 검증 기록과 구분한다.

호출은 `client.decide(request, policy=setup.policy, plan=선택한_계산_계획)`이다.
정액 계획이나 지급 구분을 선택하지 못한 경우에는 기존대로 항목 분류를 요청하지 않는다.
다른 버전·조건·정책에 속하지 않는 계산 계획은 모델 호출 전에 거부한다.
정책 변경 시 선택지와 처리 기준도 함께 바뀌고, 문서 원문과 선택지의 대응이 불명확하면
확정하지 않는다. 클라이언트 버전에 연결 어댑터 버전을 포함해 이전 공급자의 결과를
그대로 재사용하지 않는다. 공통 요청·응답 JSON 형식은 변경하지 않는다.

Decision AI가 설치된 환경에서 아래 명령으로 실제 `decide()`·`JevClient`와 고정 SDK
응답을 연결해 검증한다. API 키와 외부 네트워크·DB는 사용하지 않는다.
Decision AI 미설치 환경에서는 통합 테스트는 명시적으로 skip하고 순수 정책 테스트만 실행한다.

```bash
python -m pytest --confcutdir=tests/decision_policy tests/decision_policy -q
```

2026-11-30 로컬 검증: Rule Engine 회귀 715개, 정책 연결 검증 14개 통과.
Decision AI 로컬 소스 `4473ea1`과 typesafe-sdk 0.7.6을 사용했다.
실제 `_review()` → `decide()` → `JevClient` → `calculate()`를 호출하고 SDK 응답만
고정하여 3,000,000원 계산을 확인했다. BE 정책의 지원/제외 변경 반영,
지급 구분별 분리, 잘못된 버전·조건·계획의 호출 차단, 기존 fail·불확실 분류
보존을 검증했다. Decision AI 미설치 환경에서는 5개 통과·통합 모듈 1개 skip이다.
DB·큐 전체 통합, 실제 Jev API, 운영 사규·학교 적격성 검증 수치가 아니다.

2026-11-30 PR #63 후속: main의 신청 정보 전달(`application`)과 입력 규칙 버전을
보존한 상태로 재검증한다. 워커 통합 테스트는 신청 정보가 없는 이전 제출본과, fixture보다
실제 신청액을 우선하는 제출본을 모두 포함한다. 선택적 Decision AI 모듈은 기본 CI에서
skip될 수 있으므로 CI 성공과 실제 라이브러리 연결 검증을 구분한다.
### PR #63의 검증 소스와 후속 작업 구분 (2026-11-30)

**PR #63은 미공개 runtime-condition 변경에 의존하지 않는다.** 공식 Decision AI main
`765ad21d329ea0cea011e70c75c1e9694cbc0ed9`의 수정 없는 소스로 정책 연결 전용
**15 passed**를 별도 확인했다. `ALLOWED_FEE_NAMES`, `PROVIDED_POLICY_FEE_NAMES`,
`build_outbound_item`, `LABEL_PATTERN`도 이 공식 커밋에 있다.

이전 main `2af6688`을 반영할 당시 전체 **1,169 passed**를 확인한 환경에는
`765ad21` 기반의 로컬 runtime-condition 변경이 들어 있었다. 이 수치는 당시 실험 기록이며
PR #63에 해당 로컬 변경이 필요하다는 뜻이 아니다. 전용 15건의 공식 소스 재검증 기록을
기존 문서에서 구분하지 못해 이번에 명시했다.

당시 미공개였던 조건 기준 주입은 [Decision AI 이슈 #66](https://github.com/FinalProjP05-6/decision-ai/issues/66)에서
추적하며, 이후 [Decision AI PR #67](https://github.com/FinalProjP05-6/decision-ai/pull/67)
(`feature/66-runtime-condition-provider`, `2ba7075`)로 공유했다. BE 인계는
[Backend 이슈 #67](https://github.com/FinalProjP05-6/backend/issues/67)과
[PR #73](https://github.com/FinalProjP05-6/backend/pull/73)에서 진행한다.
이미 병합된 BE PR #63·#66에는 필요하지 않았고, 새 일반 조건 인계 경로가 이 계약을 사용한다.

공식 소스 재검증 시에는 editable 설치된 다른 로컬 소스가 아니라 위 커밋의 `git archive`
추출본을 PYTHONPATH 맨 앞에 지정하고 실제 `decision_ai.__file__` 위치도 확인한다.
고정 SDK 응답을 사용하며 실제 Jev API·모델 정답률·운영 배포 검증과 구분한다.
이번 재리뷰에서는 main `52a4ffc`(#49·#59 포함)을 반영하고 공식 커밋 추출본의
166개 파일이 원본과 같은지 대조한 뒤 전체 **1,179 passed**, 전용 **15 passed**를
확인했다. 미공개 ConditionPlan이 import되지 않는 것도 확인했다.


## 키 분리

- compose의 `review-worker`는 `.env`에 더해 `.env.review-worker`(gitignore·dockerignore 대상)를 읽습니다. Jev 키(`TYPESAFE_API_KEY`)와 `DECISION_CLIENT=jev`는 이 파일에만 둡니다. api·extract-worker·db에는 넘기지 않습니다. 예시는 `.env.review-worker.example`에 있습니다.
- 1차는 목업(`DECISION_CLIENT` 기본값 `mock`)이라 키 없이 돕니다. CI도 목업을 씁니다.
- `DecisionAiClient`(`DECISION_CLIENT=jev`)는 decision-ai 설치와 키가 필요합니다. decision-ai가 아직 backend 기본 의존성이 아니라 미설치 이미지에서는 시작 단계에서 `DECISION_CLIENT_UNAVAILABLE`로 멈춥니다. 설치된 환경에서는 위의 BE 실행 정책 공급자를 사용하며 별도 `ProvidedTuitionPolicyProvider`의 버전으로 대체하지 않습니다. 실제 네트워크 호출·배포 검증은 별도입니다.

## 로컬 E2E 재현

```bash
docker compose up -d --build
# 가상 실납입액 표 PDF (PyMuPDF는 extract-worker 이미지에만 있음)
docker run --rm --platform linux/amd64 -v "$PWD/scripts:/scripts:ro" -v "$PWD/data:/out" \
    backend-extract-worker python /scripts/make_synthetic_payment_table.py /out/synthetic_payment_table.pdf
uv run python scripts/capture_api_examples.py --policy-check data/synthetic_payment_table.pdf
```

2026-11-17 결과: document-ai `4d0e2cf`가 `tuition_payment_table`로 읽음(상세 행 1개, 수업료 실제 납입액 4,000,000원) → 조건 8개 모두 pass → `calculated` 4,000,000원, `screen_status: hr_review`, `rule_ms` 3, `decision_ms` 0(목업). 기존 개발 DB에 쌓여 있던 review 작업 19건도 시작하자마자 처리됐습니다(모두 `undetermined`. 상세 행이 없거나 fixture와 금액이 다름).

## Rule Engine 쪽에 보고할 것 (코드는 수정하지 않음)

1. 선택 정책의 `classification_condition_id`를 얻으려면 `app.rule_engine.runtime.select_plan`을 불러야 합니다. `execution.md`의 공개 함수 목록에는 이 함수가 없습니다. 공개 진입점으로 둘지 확인이 필요합니다.
2. `referenced_fact_keys()`에는 지급 대상 선택 키(`integration.benefit_type`)와 승인 한도 선택 키(`approval_limit_cases[].selector_field`)가 들어 있지 않습니다. 그래서 BE가 이 키들을 더해 입력 키 목록을 만듭니다(`policy_input_keys`). P3가 외부 입력 조회 함수를 제공하면 그 함수로 바꿀 예정입니다.
3. `tests/rule_engine/test_policy_errors.py`는 "BE `app/error_codes.py`에 `POLICY_*`가 등록되지 않았다"는 사실을 고정합니다. 그래서 Rule Engine 코드는 등록하지 않았고, 워커는 `be_adapter.to_be_failure()`로 재시도 여부를 정합니다. BE에 등록할지는 이 테스트와 함께 정해야 합니다.

## 남은 일

- (b)·(c) 입력의 실제 출처 합의: 신청 API의 지원 구분·신청액, 인사·이력 조회, 연동 전제 검토, 장학금·감면 검토, 행 목록 완전성 확인 주체.
- 실제 Jev: decision-ai 의존성 추가(고정 커밋), 정책 버전·RAG 출처 합의, review-worker 전용 env 파일로 키 전달.
- HR 결정 API·인증·`revalidate_limit` 연결. 이 정책은 `approval_limit`이 설정되지 않아 항상 `undetermined`입니다.
- 신청 단위 검사: 지금은 문서 1건을 제출 1건으로 봅니다(`submission_id = document-<id>`). 여러 문서를 함께 검사하는 방식은 미정입니다.
- 기존 `docs/api-examples/claim-*.json` 4개는 review-worker 이전에 저장한 것이라 `documents[].policy_check`가 없습니다.

## 자동 조건 입력과 이미지 관찰 (#74)

선행 Backend PR #73 / Decision AI PR #67의 인계·내부 조건 계획을 재사용한다. 후속 Decision AI #68(J8 및 J1 계획 연결), #69(Score 표시 정밀도 검증)의 검토된 커밋을 `review` 설치 그룹에 고정한다. `extract`와 `review`는 다른 워커 이미지이며 YAML 의존성 범위가 달라 동시에 설치하지 않는다.

```sh
uv sync --frozen --group review
DATABASE_URL=... uv run --group review python -m app.worker.review
```

실제 모델은 review-worker 전용 환경에 `DECISION_CLIENT=jev`, `TYPESAFE_API_KEY`로 구성한다. API·extract-worker·CI에 키를 넣지 않는다. 기본 mock 설정과 기존 연동 정책은 자동 전환하지 않는다. Compose review-worker 빌드에는 `DECISION_AI_DIR`의 로컬 clone(고정 커밋 포함)을 별도 build context로 전달한다.

새 `tuition_automatic_authoring.yaml`/`tuition_automatic_bindings.yaml`은 기본 연동 예제와 구분한 조건별 호출 검증 예제이며 운영 사규가 아니다. Dockerfile은 두 예제를 각각 컴파일한다. 자동 연결 예제를 선택하려면 실행 시 `REVIEW_POLICY_PATH=/srv/review-policies/examples/tuition_automatic.json`을 명시한다. 근거·신청·HR 입력 누락을 통과로 채우지 않는다.

### 문서 단위 검토 범위 v2

`REVIEW_DECISION_CONTEXT_PATH`는 기존 `be-decision-context-v1`을 계속 수용한다. 새 `be-decision-context-v2`는 `records`(기존 조건별 문맥)와 `document_approvals`(문서 단위 검토 범위)를 갖는다. 한 번 검토된 범위 안에서 워커가 J1/J3/J4/J6/J7별 문구를 자동 선택한다. J2/J10은 선택기를 제공하지 않는다.

각 `document_approvals` 항목은 `target:{document_id,extraction_run_id}`, `submission_id`, 전체 `policy` 참조, `bundle_sha256`에 연결한다. 다른 제출·정책·추출 결과에 검토를 재사용하지 않는다.

- `text`: `evidence_ids`, `readability`, `text_origin(synthetic/deidentified)`, `external_text_reviewed`. 근거 선별은 전송 검토/비식별화를 자동 승인하는 기능이 아니다. 검토된 범위가 없으면 일반 텍스트 조건은 보류한다.
- `images`: 선택적 `doc_seal`/`readability` 항목. 각 항목은 `evidence_ids`, `page`, `render_size:[width,height]`, `region:[x0,y0,x1,y1]`, `image_origin`, `external_image_reviewed`, `region_confirmed`를 갖는다. 좌표는 해당 원본 페이지를 `render_size`로 렌더링한 픽셀 기준이다.
- 이미지 영역은 원본 업로드 저장소에서 읽고 source_sha256을 확인한다. PNG/JPEG은 원본 크기를 대조하고 PDF는 명시 크기로 렌더링한다. 승인 영역만 자른 뒤 API 크기에 맞춰 축소/흰 여백 처리를 한다. 원문 향상·재작성은 하지 않는다. 문맥 파일의 임의 URL/로컬 경로를 읽지 않는다.
- 조건별 v1 문맥이 있으면 그 정확한 기록을 우선한다. v2 검토 범위가 누락/불일치하면 기본값으로 대체하지 않는다. 원본 파일 조회는 DB 트랜잭션 밖에서 수행한다.

현재 v2 검토 범위 공급은 운영자 JSON 계약이다. 승인/동의 UI나 HR 원문 검토 API를 추가한 작업은 아니다. 새 제출에 맞는 검토 범위 공급과 운영 정책 선택은 배포 측에서 연결해야 한다.

J8/J9는 `decision_requests/responses`, `inputs.decision_execution`에 `purpose:technical_observation_not_calculation`으로 보존하며 `calculate.decisions`에 넣지 않는다. SDK 이미지 바이트는 전송 요청에서만 사용하고 저장하는 요청에는 원본/이미지 해시·근거 참조만 남긴다. J8의 표시 미관찰을 문서 전체 날인 부재·진위·사규 위반으로 사용하지 않는다. 일반 조건의 정책 버전·target 검증과 오류/보류는 유지한다.

실제 클라이언트 식별자는 DB varchar(64) 안의 해시이고, 전체 라이브러리·SDK·어댑터 버전은 `inputs.decision_client.provenance`에 남긴다. 버전 문자열 길이 때문에 실제 응답 저장이 실패하던 경로도 함께 수정했다.

### 검증 범위

- 새로 lock에서 설치한 review 환경: 전체 BE 1,242 tests 통과. 고정 SDK 기반 자동 문맥→실제 Decision AI 라이브러리→계산의 합성 정상 사례, 승인 범위/해시/정책/근거 부족, 원본 이미지 저장소 연결, 이미지 바이트 미저장 및 관찰/계산 분리 포함.
- 개인 로컬 실제 호출: 원본 업로드→저장된 실제 OCR 결과 재사용(새 OCR 실행 아님)→review 큐→실제 Jev 8회→DB 저장→GET 조회 확인. J1/J3/J5(2행)/J6/J7/J8/J9 호출, J4는 명시 과정 근거 부족으로 생략, J2/J10 미호출. 신청·HR 자료 부족으로 최종 amount:null 유지. 개인 원본·정답·키·전체 결과는 공개하지 않는다.
- HR 정책 확정·Jev 정답률 평가·클러스터 배포·새 OCR 포함 전체 재실행을 완료한 것으로 표현하지 않는다.

CI는 비공개 레포·Jev 키 없는 `review-worker-mock` 타깃으로 기본 라이브러리/예제 정책을 검사한다. 실제 `review-worker`는 고정 Decision AI 패키지를 포함한다. 수동 Release는 기존 CI_APP을 decision-ai 한 레포/contents:read 범위로 발급해 소스를 build context로 전달하도록 확장했다. CI_APP의 해당 레포 설치/읽기 권한과 실제 Release·클러스터 반영은 별도 확인 대상이며 이번 작업에서 Release를 실행하지 않았다.

## 새 업로드 자동 입력 준비 후속 (#76)

`REVIEW_AUTOMATIC_CONTEXT=true`이고 선택 정책에 일반 의미 조건이 있으며 별도 문맥 파일을 지정하지 않으면, 워커가 저장된 OCR 근거와 원본 파일에서 입력을 준비한다. 이는 서버의 자동 사전검사이며 사람의 문서별 검토를 받았다는 의미가 아니다. 개인정보 필드·행을 제외한 최소 텍스트를 선택하고, 이미지 영역은 OCR 좌표로 준비한 후 식별정보 행을 마스킹한다. 원본/OCR 값은 변경하지 않는다. 근거·좌표가 불충분하면 보류한다. 기존 v1/v2 문맥 파일은 명시 지정한 경우 우선한다. 정책 편집 UI·HR 정보·운영 정책 확정·배포는 별도다.

실행 시 `REVIEW_POLICY_PATH`로 일반 판단이 포함된 실행본을 선택하고 `REVIEW_DECISION_CONTEXT_PATH`를 지정하지 않으면 된다. 문서별 승인 JSON을 만들거나 업로드 API에 새 필드를 추가하지 않는다. 새 업로드의 저장된 추출 결과를 읽는 `load_setup → _review`에서 자동 준비기를 사용한다.

- OCR 신뢰도 0.85 이상 또는 명시적인 PDF 텍스트 근거를 최소 발췌 대상으로 삼는다. 학생 이름·주민/학번/생년·연락처/계좌 등으로 식별된 값/행은 제외한다. 이는 모델 확신도 임계값 변경이나 완전한 비식별화 보장이 아니다.
- 판독성은 금액 근거 영역, 날인 관찰은 명시적인 발급자/날인 문구 주변 영역을 사용한다. 문서 전체에 대한 판정이 아니다. 원본 해시·좌표·크기를 확인하고 식별정보 행을 마스킹한다. 필요한 좌표가 없으면 이미지를 전송하지 않는다.
- `inputs.decision_context_source.preparation`에 자동 사전검사 버전, 선택 근거와 마스킹 영역을 기록한다. 사람 검토로 표시하지 않는다. 원본·OCR 필드·HR 정보는 바꾸지 않는다.
- OCR 좌표·크기·신뢰도 계약을 제공하는 Document AI main `ca067a8`에 extract 의존성을 고정했다. 별도 Document AI 수정/실험 코드는 포함하지 않는다.

검증 (#76): 관련 17 tests 및 전체 1,247 tests 통과. 개인 문서 1건 새 업로드→새 실제 OCR(Extractor 인터페이스의 subprocess 검증 어댑터)→문맥 JSON 없는 자동 준비→실제 Jev 8회→큐/DB 저장→GET 조회 확인. J4는 명시 과정 근거 부족으로 보류, J2/J10 미호출, 신청/HR 자료 부족으로 amount:null 유지. 실제 컨테이너 배포나 모델 정답률 검증과 구분한다. 개인 원본·키·전체 실행 결과는 공개하지 않는다.


### PR #77 리뷰 반영: 자동 준비와 외부 전송 검토 분리

`REVIEW_AUTOMATIC_CONTEXT`는 기본 false다. true와 일반 의미 조건 정책을 함께 선택한 경우에만 자동 준비기를 사용한다. 명시적인 기존 검토 문맥 파일이 있으면 해당 파일이 우선한다. `REVIEW_AUTO_MASKED_TEXT=true`(기본 false)를 함께 켜면 자동 선택한 텍스트를 `text_origin:"auto_masked"`, `external_text_reviewed:false`로 표시한다(#151, decision-ai #113). 사람의 문서별 승인 없이 Jev를 호출하지만 사람 검토로 표시하지 않는다. 끄면 지금처럼 `text_origin:null`이라 호출하지 않는다. decision-ai 고정 버전이 `auto_masked`를 받는 버전일 때만 켠다(이전 버전은 값을 거절해 판단 오류가 난다). 켜고 끈 상태는 자동 준비 버전(`upload-context-v5-auto-masked` / `-unreviewed`)에 들어가 재사용 키가 갈린다.

자동 범위에서 빼는 개인 필드: 학생·신청자·소유자(공동소유자 `observed_owners` 포함)·환자·배우자·보호자 등 사람 이름 칸(`*_name`, 학교·의료기관명·비용명 제외)과 생년월일·주민번호·학번·전화·계좌·주소 칸, 그리고 그 값이 들어간 줄. 줄 단위로는 성명·학번·주민·생년·주소·전화·계좌·확인번호 키워드와 전화번호 형식을 뺀다.

`auto_masked`일 때 이름 줄을 더 빼는 기준(#152 리뷰):
- **알고 있는 이름:** 신청서 학생명, 신청 직원·배우자 직원·등록 가족 이름(`employees`·`family_members`), 차량 HR 정보(`hr_profiles`)의 이름이 들어간 줄. OCR이 이름 칸을 못 읽거나 라벨 없이 문장에 들어가도 뺀다. 이름 값은 기록하지 않고 재사용 키에는 해시만 넣는다.
- **이름 라벨 위치:** `성명·이름·학생명·납부자·신청인·보호자·소유자` 등 라벨 줄과 같은 행 바로 오른쪽·바로 아래 칸(학교·기관 이름 라벨은 제외).
- **표 행:** 납부 표(J7)는 금액·날짜·납부 문구 줄만, 장학금 표(J6)는 장학 명칭·금액 줄만 보낸다.
- **남는 위험:** OCR이 이름을 틀리게 읽고 라벨도 없는 줄은 막지 못한다. 켜기 전에 저장 OCR로 누출 점검을 다시 한다. 이미지 후보는 `image_origin:null`, `external_image_reviewed:false`, `region_confirmed:false`로 감사 기록에 남긴다. 기계적 마스킹은 비식별화 보증이 아니다.

- **호출되는 조건:** 학자금 J1·J3·J4·J6·J7, J5 원문 비용명(항목 근거 줄이 자동 범위 안일 때), 차량 C1. 백엔드 J1·J4 직접 경로(`tuition_jev.py`)도 같다.
- **보류되는 조건:** 이름을 비교하거나 소유자 칸(실제 이름)을 보내는 J2, 차량 C2·C3·C4·C5의 모델 경로는 decision-ai가 `auto_masked`를 받지 않는다. 구조화 판단(정확 일치, 단독·공동명의)은 그대로 동작한다.
- **전송 직전 재검사:** decision-ai와 백엔드 J1·J4 경로가 보낼 줄에서 주민번호·휴대전화·이메일·계좌·차량번호·학번 패턴을 다시 찾고, 걸리면 그 판단만 보류한다(`AUTO_MASKED_IDENTIFIER_LEFT`).
- **결정 구분:** "마스킹이 잘 되면 실제 문서 발췌를 Jev로 보낸다"는 프로젝트 설계 결정(2026-12-09)이며 사규·학교 공지 기준이 아니다.

이미지 바이트는 이 경로에서 만들거나 전송하지 않는다.

외부 호출을 진행하려면 실제로 검토한 원본·근거 범위를 기존 v1/v2 문맥 파일로 명시해야 한다. 자동 준비만으로는 이 승인을 만들지 않는다. 위의 이전 1건 실제 호출 기록은 수정 전 구현의 역사적 검증이며, 수정 후 미검토 자동 경로가 호출된다는 증거로 해석하면 안 된다.

Document AI 고정 버전은 기존 `4d0e2cf`로 복원했다. 좌표·크기·신뢰도가 없으면 보류하며, 추출기 버전 상승과 `quality_status` 동작 변경은 이 PR에서 하지 않는다.


## 조건별 텍스트의 값·원문 연결 수정 (#80, 2026-12-02)

선행 PR #75/#77은 main에 병합됐으며, 현재 비교 기준은 main `3023a88`이다. 운영 배포와 구분한다. 관련 소비자 변경: Decision AI #72 / PR #73.

| 조건 | 이전 | 수정 후 |
| --- | --- | --- |
| J1 | 제목 등 키워드 줄만 최대 8개 | 제목과 완료/증명 본문을 함께 선택하고 title은 제목 형태의 원문에서만 설정 |
| J3 | 학교명/과정 키워드 줄 | 원본·검토가 일치하는 학교/과정 필드의 전체 근거와 관련 문구 |
| J6 | 장학/환불 머리글 위주 | 확정 장학금 열의 값·머리글 전체 근거, 명시 장학금 행의 근거와 기간 |
| J7 | 납부/수납 머리글 위주 | 확정 실납부액 전체 근거·기간·날짜, 완료 증명 문구 우선 |

필드 근거 묶음은 전부 허용 범위에 있고 개별 600자·최대 48개·총 6,000자(J1은 title 여유 300자 예약) 안에 들 때만 추가한다. 일부가 민감정보/미검토이거나 한도를 넘으면 그 묶음을 키워드 경로로 잘라 되살리지 않는다. 근처 숫자를 새 장학금/기간과 추측해 연결하지 않고 생산자의 명시 필드/행 참조만 사용한다. 값 0은 누락과 구분한다. 불확실/충돌 필드를 확정값으로 보충하지 않으며 소비자도 근거 상태를 다시 검사한다.

검토된 v2 문맥과 미검토 업로드 준비가 동일 선택기를 사용한다. 미검토 업로드는 origin:null/external_text_reviewed:false를 유지하므로 이 수정으로 모델 호출이 허용되지 않는다. 기존 문서·정책·원본 해시·제출본 검증과 이미지 게이트는 유지한다. VERSION을 갱신해 이전 입력 선택의 캐시와 구분한다.

Decision AI #72의 근거 제한 확장과 내부 정책의 verified_fields 연결을 포함한 고정 버전을 함께 설치해야 한다. 구버전에 13개 이상을 보내면 검증 오류가 난다. request/response 필드·schema_version과 확신도/unknown/원문 방어는 유지한다.

개인 로컬 20건의 외부 호출 없는 입력 준비 비교에서 비교 가능한 확정 납부액 14건의 전체 근거 연결은 0 → 14건이었다. 이는 모델 분류 정답률이나 자동 승인 수치가 아니다. 원본·전체 결과·키는 커밋하지 않는다. 실제 모델 전후 평가와 정답 검토, 선행 PR 병합·배포는 별도다.

검증: Backend 전체 1,267 tests 통과. 합성 26줄 납부액이 선택기→실제 Decision AI 라이브러리→고정 SDK까지 verified_fields로 전달되는 검사와, 미검토 자동 경로의 미호출·민감/부분/한도 초과 묶음·장학금 0원·J1 제목/본문 선택 회귀를 포함한다. 소비자 전체 401 tests 및 하위 검사 909개 통과. 실제 외부 모델을 호출한 테스트 수가 아니다.


### #80 최신 main 반영 및 병합 전 확인 (2026-12-03)

main `3023a88`을 반영해 Document AI `ca067a8` 고정과 accurate 추출 모드를 유지했다. 이 PR 때문에 과거 `4d0e2cf` 버전이나 기본 Reader 경로로 되돌리지 않는다. 선택기·전송 승인·근거 상태·원본 검증·질문/확신도·계산 처리는 추가 변경하지 않았다.

현재 고정한 Decision AI `11c9bdd`로 전체 Backend `1,274 passed`를 전용 로컬 테스트 DB에서 확인했다. 이전 `1,267 passed`는 당시 기준 기록이다. 개인 입력 원문이나 외부 OCR/Jev 호출을 사용한 검사가 아니다.

**병합 전 남은 조건:** Decision AI #73이 main에 병합되면 그 **실제 병합 커밋**으로 `pyproject.toml`과 `uv.lock`을 함께 재고정하고, lock 기준 설치·회귀 및 CI를 다시 확인한다. 아직 병합되지 않은 현재 main으로 고정을 바꾸면 48개 근거/verified_fields 수정이 빠지므로 현재 PR 커밋 고정은 그때까지 유지한다. 최신 고정 후 소비자 공동 리뷰를 받아 병합한다. #90은 그 뒤 main 기준으로 정리한다. 이번 J5 원문 항목 연결 후속은 별도 작업이며 이 PR에 포함하지 않는다.


### #80 승인 후 병합 버전 고정 (2026-12-03)

Decision AI #73이 main의 `225f6a541bb9eaa907732d35baa12cf355ea7edd`로 병합되어 `pyproject.toml`과 `uv.lock`을 해당 커밋으로 함께 갱신한다. 위의 PR 커밋 고정/미병합 설명은 이전 단계 기록이다. 형민님의 조건부 승인에 따라 lock 설치·전체 회귀와 CI를 재확인한 뒤 Backend #81을 병합한다. J1 제목은 확인서/증명서/영수증 줄을 선택하고 없으면 빈 문자열을 유지해 임의의 본문을 제목으로 전달하지 않는다. 제목 OCR 누락의 판단 한계는 남으며 이번 버전 고정에서 선택 로직을 바꾸지 않는다. 운영 배포와 실제 모델 정답 검증은 별도다.

재고정한 lock으로 새 환경에 review/dev 의존성을 설치한 뒤 Backend 전체 `1,274 passed`를 확인했다. 외부 OCR/Jev 호출 없이 전용 로컬 테스트 DB에서 검사했다. 원격 CI 확인 후 병합한다.


### #87 승인 후 정리 (2026-12-03)

형민님의 승인 코멘트에 따라 observe 허용 목록에서도 doc_seal을 제거해 readability만 유지하고, 현재 합의와 충돌하는 개선 우선순위 문장을 삭제했다. 선행 #81의 병합된 SDK 고정을 포함한 기준에서 전체 `1,275 passed`를 확인했다. 이번 변경은 날인 제외 범위이며 판독성·J5/J7·계산과 전송 승인 기준은 유지한다. 원격 CI와 main 기준 정리 후 병합하며 운영 배포는 별도다.


### 자동 연결 예제 v2: 문서 종류·학교·학기 규칙 대조 (#92)

v1에서는 문서 종류(J1)·학교(J3)·학기(J4)가 Jev 판단이 필요한 조건이라, 미검토 발췌를 보내지 않는 위 규칙 때문에 새 업로드에서 항상 보류됐다. 12/3 팀 결정에 따라 신청값·명부·문서 판독 결과로 직접 대조할 수 있는 조건은 규칙으로 판단하는 `TUITION-AUTOMATIC-v2-draft`(`policies/examples/tuition_automatic_v2_*.yaml`)를 추가한다. v1 파일과 검토 문맥 경로는 그대로 둔다.

| 조건 | v2 판단 | 확정 못 하면 |
|---|---|---|
| J1 문서 종류 | `extraction.document_type`이 지원 종류(증명서·납입표·영수증) | `unknown`이면 HR 확인(review). 납입 영수증 제출 요건(`doc_required`)은 별도 검사 그대로 |
| J3 학교 | 학교 명부의 단일 후보 종류(`registry.school_type`) | 명부에 없거나 후보가 여럿이면 HR 확인. 유사 후보·부설기관 표기의 J3 기관 유형 후보는 기존처럼 검수 기록에 보충 정보로만 남김 |
| J4 학기 | 신청 `academic_year`·`semester`와 증빙 `document.academic_year`·`document.semester`가 같음 | 다르거나 읽지 못했으면 HR 확인(OCR 오독일 수 있어 fail로 보지 않음). 계절학기 신청은 비교 값이 없어 HR 확인 |
| J5·J6·J7 | v1과 같음 | v1과 같음 |

- 입력 연결: `application.<id>`는 `app.application.rule_facts`(학년도, 정규 학기 1·2를 문서와 같은 정수로)에서, `extraction.document_type`은 document-ai 결과에서 읽는다. 학생 이름 등 개인정보는 fact로 내보내지 않는다. 고정 입력(fixture)으로 이 값들을 채울 수 없다. `INPUT_RULES_VERSION`을 `review-inputs-v4`로 올려 이전 입력의 검수 결과를 재사용하지 않는다.
- 규칙 확장: `equals`·`allowed_values` 검사에 `on_miss: review`를 지정하면 불일치가 fail이 아니라 HR 확인이 된다. 생략하면 기존처럼 fail이다. 정책 v1 형식에서는 쓸 수 없다.
- 사유 표시(#99): 조건 사유는 최종 판정을 만든 검사의 사유만 보여준다(review면 review 검사 사유). 같은 두 검사에 `miss_reason`으로 불일치 문구를 정할 수 있다. 예: 학년도는 같고 학기만 다르면 "신청 학기와 문서 학기가 달라 확인이 필요합니다."만 나온다. 근거(evidence_refs)는 모든 검사 입력을 그대로 남긴다.
- HR이 J1·J4 예외나 J6·J7을 Jev로 판단 요청하는 기능은 별도 작업이다.
- 선택: Dockerfile이 `/srv/review-policies/examples/tuition_automatic_v2.json`으로 컴파일한다. 배포 반영은 deploy 레포에서 `REVIEW_POLICY_PATH`를 바꾼다.

J7은 전송 승인된 등록 사실 확인·교육비 지출 증명 문장을 우선 선택한다. 월별 표에서는 원문 기간과 금액 셀 근거가 있는 상세 행을 사용한다. 미확정 열과 공제용 합계를 실납부액으로 승격하지 않는다.

J7 입력 선택은 전송 승인 범위에서 월별 상세 행을 보존한다. 납부월만으로 학기를 추정하지 않는다. 신청 기간 대조는 실행 정책의 학년도·학기 규칙으로 처리하며, 개별 납부 근거의 학기 연결은 Decision AI의 완료 근거 검사에서 확인한다.

J7은 날짜·금액과 함께 납부 확인 진술의 전송 승인된 원문을 우선 보존한다. ‘확인함’ 같은 종결형과, 문장 구조가 완전하지만 납입 동사 한 글자가 잘못 읽힌 후보도 원문 그대로 보존한다. OCR 문자열을 치환하거나 금액·학기 검토 상태를 승격하지 않는다.

### 자동 연동 v3의 J6 장학금 검산

`TUITION-AUTOMATIC-v3-draft`는 J6 바인딩에 `scholarship_mode: amount_only`를 명시합니다. 장학금 0원 또는 양수가 확인되면 등록금 합계에서 장학금을 뺀 금액과 실납입액을 대조합니다. 원문에서 항목 부재를 확인한 경우와 추출기가 금액을 미확보 상태로 기록한 경우는 각각 표시하고 검산을 생략합니다. 원본과 검토 결과에 장학금 필드가 전혀 없거나 어느 한쪽에 금액 후보가 남아 있으면 HR 확인 대상으로 남깁니다. 후보가 없는 금액 미확보의 검산 생략 통과는 개발 기준이며 현업 합의는 Backend #28에서 추적합니다.

워커 이미지는 v2와 v3 예제를 함께 제공합니다. v3 선택 경로는 `/srv/review-policies/examples/tuition_automatic_v3.json`입니다.

### v3 J1·J4 규칙 우선 + Jev 대체 (#157)

v3의 J1(`document_kind`)·J4(`term_regular`)는 `code+jev`, `ai_fallback_only: true`입니다. 규칙(문서 종류 허용 목록, 신청 학년도·학기 대조)이 모두 통과하면 Jev를 부르지 않고 통과합니다. 규칙이 확인 필요로 남기면 그 문서만 Jev(`tuition_jev.py`, 업로드 자동 발췌 `auto_masked` 포함)가 판단하고, Jev도 확정하지 못하면 HR 확인입니다.
- J1 통과값: `tuition_payment_certificate`·`alternative_payment_confirmation`·`receipt`.
- J4는 워커가 신청 학년도·학기(`application_term`)를 함께 넘깁니다. Jev가 신청 학기와 다른 학기를 고르면 통과로 쓰지 않고(`TERM_SEMESTER_MISMATCH`), 문서 학년도가 신청과 다르면 Jev를 부르지 않고 HR 확인입니다(`TERM_YEAR_MISMATCH`). 규칙 확인 필요를 Jev가 대신해도 신청과 다른 증빙을 통과시키지 않기 위해서입니다.
- 정책 버전명은 그대로이고 내용 해시가 바뀌어 이전 검수 결과는 재사용되지 않습니다.

## 학자금 J1·J3·J4 Jev 연동 정책

Review worker 이미지는 학자금 v3 정책을 바탕으로 `tuition_automatic_jev.json`을 추가로 빌드합니다. 이 정책에서 J1과 J4는 문서마다 Jev 판정과 기존 코드 검사를 함께 수행합니다. J3는 학교 명부를 우선 사용하고 유사 일치·부설기관 사례에서 기존 기관 유형 질문을 호출합니다. 세 판단의 결과와 근거 참조는 기존 검수 결과 계약에 저장됩니다.

- 로컬 Compose의 `.env`에서 `REVIEW_POLICY_PATH=/srv/review-policies/examples/tuition_automatic_jev.json`을 선택합니다.
- 파생 정책은 v3의 J6 금액 검산과 제14조의 신청 금액 비교(`within_eligible`)를 유지합니다. 입력 규칙 `review-inputs-v6`은 v3 차감액과 문서 종류·선택 학기 근거를 함께 반영합니다.
- `document_ai` 패키지가 없는 mock 전용 환경에서는 교육비 증명서의 신청 기간 행 선택을 생략합니다. 실제 검수 이미지는 `review` 그룹에 이 패키지를 설치합니다.
- 워커 전용 `.env.review-worker`에서 `DECISION_CLIENT=jev`와 Jev 인증 환경을 설정합니다.
- J1·J4 텍스트 호출은 `REVIEW_DECISION_CONTEXT_PATH`에 지정한 검토 승인 문맥을 사용합니다. 문맥은 원본 묶음 해시, 문서·추출 실행, 제출 및 선택 정책에 일치해야 합니다. 자동 입력 준비에서 승인되지 않은 발췌는 검토 대상으로 남습니다.
- J1·J4를 이 Jev 경로로 판단할지는 정책 버전명이 아니라 조건의 판정 방식(`method: code+jev`)으로 정합니다(`app/worker/tuition_jev.uses_tuition_jev`). 판단 호출과 전송 발췌 선택이 같은 기준을 씁니다. 그래서 HR이 이 정책을 새 버전명으로 게시해도 J1·J4 Jev 경로가 유지됩니다. 기존 v2(`code`)와 자동 연동 예제(`jev`)는 이 경로를 쓰지 않습니다.
- `python -m app.worker.compile_tuition_jev_policy --examples policies/examples --output <runtime.json> --authoring-output <authoring.yaml> --bindings-output <bindings.yaml>`로 실행 정책과 함께 파생 authoring·bindings YAML을 씁니다. 두 YAML은 `app.rule_engine.policy_review`로 다시 컴파일하면 같은 실행 정책이 되므로, HR 규정 편집의 시작 파일(`POLICY_AUTHORING_PATH`/`POLICY_BINDINGS_PATH`)로 쓸 수 있습니다. 두 옵션은 함께 지정해야 합니다.

## 자동차등록증(VEHICLE) 검수 (#127)

#122(프로그램별 정책 선택)와 같은 PR에서 차량 정책과 실행을 연결했다. `VEHICLE.policy_review=True`, `pays_out=False`(지급액 없음)다.

### 기준의 출처 구분

| 구분 | 내용 |
|---|---|
| 사규 명시 | 없음. 차량 관련 사규 원문을 확인하지 못했다. |
| 프로젝트 설계 | 조항 VH-D01~D08(decision-ai #97, `VH-DESIGN-20261207-v1-draft`, 출처 `TEAM_ASSUMPTION`): 본인 단독·본인+HR 등록 배우자 공동명의 인정, 다른 공동명의·리스·렌트·일반 법인 불인정, 상품용 표기 재제출, 이름 한 글자 차이 HR 확인. BE 설계: 등록증 아님·판독 불가 재제출, 발급일 90일(팀 가정) |
| 현업 미확정 | 차종·용도 허용 기준(Document AI도 값을 내지 않음), 리스·렌트 계약서 인정, 실제 이름의 외부(Jev) 전송(decision-ai #86) |
| 구현 상태 | 정책 `policies/examples/vehicle_registration_v1_*`, 워커 연결, 상세·목록 API의 `outcome`. 실제 Jev 호출 검증은 하지 않았다(고정 응답 테스트만). HR 기준 정보는 가상 파일(HR DB 연결 전) |

### 실행 순서와 판정

정책 조건 순서가 실행 순서다. 선행 조건이 미충족이면 그 조건은 적용 대상이 아니고(`not_applicable_condition_ids`), 아직 모르면 미실행(`pending_condition_ids`)으로 남는다.

1. C1 `document_kind`(code+jev, 규칙 우선): Document AI 문서 종류가 `vehicle_registration_certificate`이면 AI 없이 통과한다. 아니면 Decision AI C1을 부른다. 원부·리스/렌트 계약서·보험증권으로 확정되면 재제출이다. 모델이 확정하지 못하면(`other`·`unknown`) 재제출이 아니라 HR 확인이다(#155: `auto_masked`로 값 줄을 빼면 제목만 남아 보류가 잦고, 실제 등록증까지 재제출로 보낼 수 있었다). 전송 승인이 없어 C1을 실행하지 못했어도 HR 확인이다.
   - 한 장 확인(code, #135): Document AI 분류 사유가 다른 페이지 섞임(`MIXED_DOCUMENT_PAGES`)이나 등록증 여러 장(`MULTIPLE_VEHICLE_DOCUMENTS`)이면, C1 Jev가 등록증이라고 판단해도 확인 필요(HR)다. 이 조건은 `hold_outcome_on_review`라 다른 조건(발급일·소유 형태·판독)이 위반이어도 결과를 확정하지 않고 HR 확인으로 둔다(섞인 제출본에서 읽은 위반은 믿을 수 없음).
2. 발급일 기한(code): `age_days.document.issue_date`(발급일 → 그 서류의 제출일 KST)가 90일 이하. 보완 재제출 서류는 다시 올린 날 기준(#135). 넘으면 재제출. 발급일이 확정되지 않았으면(`needs_review`, 예 `IMPLICIT_ISSUE_DATE_CONTEXT`) HR 확인. 규칙 위반이 있으면 Decision AI는 부르지 않는다.
3. C3 `ownership_type`(C1 통과 후): 단독·공동은 통과, 금융회사·렌트·법인은 불인정, 사유 코드 `C3_COMMERCIAL_ANNOTATION`은 재제출.
4. C2 `owner_match`: true면 통과, false(한 글자 차이 등)·보류는 HR 확인(VH-D02, 불인정으로 닫지 않음).
5. C4 `co_owner_match`: C3이 `joint`일 때만. 요청에 같은 문서의 C3 원본 결과(`ownership_result`)를 넣는다. false는 불인정.
6. C5 `current_owner`: C1이 등록원부일 때만(등록증에는 실행하지 않음). 요청에 C1 원본 결과(`document_kind_result`)를 넣는다.
7. C6 `readability`: 차량번호·소유자·발급일 세 칸만 자른 이미지. false면 재제출, 중간 점수는 HR 확인.

C7(보완 적합성)은 이전·새 제출본 관계가 필요해 단일 문서 검수에 연결하지 않았다.

결과(`calculation_result`): 모든 조건 통과면 `status: confirmed`·`outcome: recognized`, 위반이면 `policy_violation`(재제출 요청 위반이 하나라도 있으면 `resubmit`, 아니면 `not_recognized`), 나머지는 `undetermined`·`hr_review`다. 재제출 위반 조건에는 `action: resubmit`이 붙는다. 권고일 뿐이고 화면 상태는 HR 확인이며 HR이 금액 없이 결정한다.

### 문맥과 개인정보

- Decision AI는 요청의 `policy_version`으로 차량 프로필(질문·조항)을 고른다. 그래서 차량 정책 버전은 `VH-DESIGN-20261207-v1-draft`이고, BE 주입 계획(`RuntimeConditionProvider`, 학자금 질문)을 쓰지 않는다.
- HR 기준 정보는 `REVIEW_HR_PROFILES_PATH`(가상 파일, `app/worker/hr_profiles.py`)에서 `claims.applicant_id`로 읽는다. HR DB가 생기면 같은 `HrProfileSource`를 구현해 바꾼다. 없으면 소유자 대조는 HR 확인이다.
- 생년월일 앞 6자리는 BE가 원본·검토 두 계층이 같은 확정값일 때만 비교하고, Decision AI에는 `identity_corroboration_reviewed`(boolean)만 넘긴다. 소유자 0번은 `owner_birth_date`, 1번은 `co_owner_birth_date`와 대조한다. 신청 직원 위치를 정확한 이름으로 정하지 못하면 false(HR 확인)다. `review_results.inputs.identity`에는 확인 여부와 위치만 남는다.
- 실제 문서(외부 전송 승인 없음)는 C1·C3(법인)·C2·C4의 Jev를 부르지 않는다. 정확 일치·로마자 순서 차이는 Jev 없이 구조화로 확정된다(decision-ai).
- C6 크롭 이미지는 저장하지 않고 해시만 남긴다. 영역 안의 차대번호·생년월일·주민번호 줄은 가린다.

### 배포 설정

- 워커: `REVIEW_EXTRA_POLICY_PATHS=["/srv/review-policies/examples/vehicle_registration_v1.json"]`(이미지 빌드에서 컴파일), `REVIEW_HR_PROFILES_PATH`(선택). 차량 정책 없이 VEHICLE 검수가 켜져 있으면 차량 작업은 `POLICY_PROGRAM_NOT_CONFIGURED`로 실패한다. compose는 둘 다 기본값으로 넣었고, deploy 저장소 매니페스트에도 같은 값이 필요하다.
- api: `POLICY_EXTRA_SOURCES`의 VEHICLE 편집 시작점. 게시에는 새 버전명이 필요하지만 차량 정책 버전은 decision-ai 프로필명이라, bindings의 `version_pinned: true`로 서비스 게시를 막는다(검증·게시 응답 오류 `POLICY_VERSION_PINNED`, #135). 워커도 이름이 다른 게시본은 쓰지 않는다(같은 코드 경고). 차량 기준은 decision-ai 프로필 버전과 함께 개발 배포로 바꾼다.
- AI 고정 버전: decision-ai `accf63e`(main, #114 auto_masked·#111·#115·#117·#119 의료비 포함), document-ai `0b2daa0`(main, #217 월별 행렬 짝 보류·#218 식별번호 칸 가림·#220 OCR 렌더 6MP 상한·#222 감면·납부 묶음 라벨·#224 열 머리글 금액 밀림 포함, 이전 b78ae4e 내용 포함). 발급일이 `extracted`로 확정되면 90일 규칙이 규칙으로 판정된다.

### 검증 (2026-12-08, 로컬)

- 전체 테스트 1,643 passed(review 그룹 설치, 로컬 PostgreSQL). CI와 같은 기본 그룹만: 1,540 passed, 51 skipped.
- 학자금 실행 정책 6종의 컴파일 해시가 #126 커밋(`13d6c03`)과 같다(`tests/test_vehicle_policy.py`가 고정).
- 판정 테스트 `tests/test_vehicle_decisions.py`: decision-ai 가상 차량 7건과 실제 `decision_ai.decide`, 모델만 고정 응답. 종단 `tests/test_vehicle_review_e2e.py`: 업로드 → 추출 → 워커 → `review_results` → 상세·목록 API → HR 승인.
- 실제 Jev 호출과 실제 차량 문서 평가는 이 PR에서 하지 않았다.

### 테스트 결과와 실제 서비스 기본 경로 (#129 리뷰, #135)

- 테스트의 `confirmed`·`recognized`는 **가상 문서에 검토된 문맥(문구 전송 승인, C6 크롭 승인)을 넣은 결과**다(`tests/test_vehicle_review_e2e.py`, `tests/test_vehicle_decisions.py`).
- 실제 서비스의 새 업로드는 자동 준비 문맥(`REVIEW_AUTOMATIC_CONTEXT`)이나 문맥 없이 돈다. 자동 준비 문맥과 `REVIEW_AUTO_MASKED_TEXT`를 켜면 `text_origin="auto_masked"`라 **C1 Jev는 호출된다**(#151, 소유자 이름 줄은 발췌에서 빠진다). `external_image_reviewed=False`라 **C6 Score는 호출되지 않는다.**
  - C1: `auto_masked`면 Jev 문서 종류 판단. 문맥이 없으면 Document AI가 등록증으로 분류를 확정할 때 규칙으로 통과, 아니면 확인 필요(HR)
  - C3·C2·C4: 단독·공동명의와 이름 정확 일치는 구조화로 확정, 그 밖(법인 명의, 이름 차이)은 보류(HR)
  - C6: 호출되지 않아 미실행 → 결과는 `undetermined`·`hr_review`
- 즉 현재 배포에서 차량 신청은 위반(불인정·재제출)이 규칙·구조화로 확정되는 경우를 빼면 **HR 확인**으로 간다. 자동 `recognized`가 나오려면 문서별 전송 승인 절차(또는 decision-ai #86의 실제 이름 전송 결정)가 필요하다.

### 개인정보 경계 보완 (#135)

- 검수 기록(`review_results.decision_requests`)에는 HR 이름(`applicant_reference`·`spouse_reference`)을 남기지 않고 `*_provided: true`만 남긴다.
- Decision AI에 넘기는 문서 묶음에서 생년월일 앞 6자리 값을 비운다. 필드 안의 정규화 사본(`normalization`)까지 비우고, 근거 참조는 유지해 C1 발췌에서 그 줄을 계속 뺀다. 판독 원문 줄의 숫자는 Document AI가 이미 `[IDENTIFIER_REDACTED]`로 가린다.
- 신청자(`employee`)의 상세 조회 응답에서 `owner_birth_date`·`co_owner_birth_date`를 뺀다. HR은 그대로 본다.
- C6 크롭은 세 대상 칸의 값·라벨 외에 영역 안의 모든 OCR 줄(주소·차대번호 등)을 가린다. OCR이 읽지 못한 글자는 가릴 수 없다.
  - 식별정보 줄(차대번호·생년월일 값, 주민번호 형태, Document AI가 가린 줄)은 대상 칸과 겹쳐도 항상 가리고, 위치를 모르면 이미지를 만들지 않는다.
  - 그 밖의 줄은 대상 칸과 겹치면 같은 칸의 재판독일 수 있어 남기고, 위치를 모르면 건너뛴다.
- 등록원부 C5는 소유자 칸이 없으면 승인 범위에서 소유자·소유 이력 줄만 보내고 식별정보 줄은 뺀다. 고를 줄이 없으면 보내지 않아 decision-ai가 보류한다.
- Decision AI 응답에는 HR 이름이 들어오지 않는다: 차량 C2·C4의 사유는 고정 문장이고 모델 결과는 확률(Noul)·선택지(Choice)뿐이다.

## 의료비 검수 (#153)

정책 `policies/examples/medical_receipt_v1_*`(`MED-DESIGN-20261209-v1-draft`, decision-ai 의료비 프로필과 같은 버전). 조항 MED-D01~D06은 프로젝트 설계이며 사규가 아니다. 판단 기준은 **Document AI 의료비 결과(`document-medical-receipt-v1-draft`)가 주는 값만** 쓴다.

| 조건 | 방식 | 기준 |
|---|---|---|
| `document_kind` (M1) | 규칙 | Document AI `medical_receipt`면 통과. `unknown`(다른 양식 등)은 HR 확인(재제출 아님) |
| `receipt_fields` | 규칙 | 환자명·진료일 확정 판독. 아니면 HR 확인 |
| `patient_match` (M2) | decision-ai 구조화(모델 미호출) | 환자명이 신청 직원의 HR 가구(직원·배우자 직원·등록 가족) 중 정확히 한 명과 같으면 통과. Document AI 결과에 생년월일이 없어 가구 안 유일 일치를 식별 근거로 본다. 아니면 HR 확인 |
| `payment_status` (M5) | decision-ai | 명시 실제 납부액(0원 초과)이면 구조화 `paid`. 아니면 납부 라벨 어휘·금액만 Jev(`auto_masked`일 때). 납부 예정·미수납·취소는 재제출, 그 밖은 HR 확인 |

- 지급액은 계산하지 않는 인정형이다. HR이 신청액 이내에서 사유와 함께 승인 금액을 정한다.
- M3(금액 칸 역할)은 지원 금액 기준이 없어 결과를 쓸 곳이 없어 연결하지 않았다. M8(판독 이미지)·M9(보완 적합성)는 이미지 승인·이전 제출본 관계가 필요해 연결하지 않았다.
- HR 가구 이름은 요청 문맥(`patient_reference`)에만 들어가고 검수 입력 기록에는 대조 결과(`household_matches`)만 남는다. 가구 이름 해시는 재사용 키에 들어간다.
- 배포: review-worker의 `REVIEW_EXTRA_POLICY_PATHS`에 `/srv/review-policies/examples/medical_receipt_v1.json`이 있어야 한다. 없으면 의료비 검수 작업이 `POLICY_PROGRAM_NOT_CONFIGURED`로 실패한다. compose는 차량 정책과 함께 기본값으로 넣었고(#169), api `POLICY_EXTRA_SOURCES`에도 `MEDICAL` 편집 시작 파일을 넣었다. deploy 저장소 매니페스트에도 같은 값이 필요하다.
