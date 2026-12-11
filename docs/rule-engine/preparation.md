# Rule Engine(P3) 구현 준비 — backend#5

> 아래는 2026-11-12 조사 당시 기록이다. 당시 참조 스냅샷은 `policies/references/tuition_rag_v0_2.yaml`로 보존했다. 현재 `policies/drafts/tuition_v1.yaml`은 2026-11-16 제공 원문 기반 현업 작성용 정책표다. 원문 대조는 [tuition-source-policy.md](tuition-source-policy.md), 최신 검사·계산·승인 한도 계약은 [execution.md](execution.md)를 따른다.

2026-11-12 기준. **입출력 및 연결 설계 초안**이며 공통 계약 승인이나 Rule Engine 구현 완료를 의미하지 않는다. 현재 추가한 실행 코드는 `app/rule_engine/schemas.py`의 구조 검증과 Decision 규칙 결과 투영뿐이다. `check()`, `calculate()`, 정책 로더·Resolver, 공통 검사 블록 및 승인 시 한도 재계산 함수는 다음 구현 단계다.

## 작업 기준과 충돌 범위

| 대상 | 확인 기준 | 상태 |
| --- | --- | --- |
| Backend | `3fed035` (`origin/main`) | 깨끗한 main 기준의 작업 브랜치. 협업 규칙에 맞춰 `feature/5-rule-engine`으로 이름 변경 |
| Document AI 로컬 main | `73f83b1362808b929c2dc43c69919b02c9f9116d` | 생산자 계약은 `document-result-v0-draft` |
| Document AI PR #18 | 조회 시 head `02b8aab6dec15007475073f735ef908efbed55ef` | OPEN. 추출 v1·Review v2 통합, 소비자 리뷰 필요 |
| Backend PR #6 | 조회 시 head `8140afda4c32a398a7c93cb393a17b11fad3f094` | OPEN. OCR 연동은 Document AI `4f8af6f` 고정, 추출 v1·Review v2 소비 |
| Backend PR #9 | `fix/extract-result-integrity` | OPEN. 추출 무결성 보완 |
| Decision AI 로컬 HEAD | `3d027d2` | 별도 `refactor/11-common-decision-contract` 브랜치에 미커밋 작업 있음. 수정하지 않음 |
| Decision AI PR #10·#12 | 문서 종류 판단·Review v2 호환 | OPEN. 로컬 미커밋 공통 모델은 병합된 계약으로 취급하지 않음 |
| RAG | `658dcdba09eaf89e0b3b606a8e7efb81a2ec2c0c` | 규정 `TU-REG-v0.2`, 기준표 `TU-CRIT-v0.1` |

로컬 main은 종전 `0c8bb33`에서 1커밋 뒤처져 있었다. main을 덮어쓰지 않고 fetch한 `origin/main`에서 작업 브랜치를 생성했다. 기존 BE PR은 API·jobs·worker·DB·의존성을 폭넓게 바꾸므로 이번 준비 변경은 새 `app/rule_engine/`, `policies/drafts/`, `docs/rule-engine/`, `tests/rule_engine/`로 제한한다. `.env.example`, `pyproject.toml`, `uv.lock` 및 기존 테스트 fixture도 그대로 둔다.

## 현재 작업 흐름과 책임

main의 업로드 API는 문서 저장과 `extract` 작업 등록을 같은 트랜잭션에서 한다. extract-worker는 `claim(kind=extract)` → 짧은 DB 조회 → 트랜잭션 밖 추출 → `complete(..., then=[NewJob(kind=review, ...)])` 순서로 실행한다. lease가 유효할 때만 결과 저장과 review 등록이 함께 커밋된다. review는 현재 문서 단위이며 review-worker는 없다. 여러 문서가 있는 신청의 검수 단위와 제출 버전 연결은 BE 합의가 필요하다.

| 책임 | 담당 |
| --- | --- |
| 정책 파일·스토리지 읽기 | 호출자 또는 I/O 로더. 순수 검증과 분리 |
| 전달받은 정책 검증·버전 조회·검사·금액 계산 | Rule Engine |
| OCR·정규화·재판독 | Document AI |
| 항목별 `decide()`·Jev 호출 및 오류 처리 | Decision AI |
| 최신 신청·구성원·지급 이력 조회, 다중 문서 조합, 실행 순서·재시도·저장 | review-worker |
| 승인 시 최신 한도 조회·행 잠금·트랜잭션·최종 결정 저장 | Backend/HR |

모듈 내부에서 DB·Queue·환경변수·네트워크·AI 패키지를 읽지 않는다. 승인 시 계산 함수는 BE가 같은 트랜잭션 안에서 조회한 최신 이력 스냅샷을 전달받아 계산한다. 해당 함수만으로 동시 지급을 막는다고 주장하지 않는다.

## 계약 대조와 확인할 차이

1. Document AI v0의 `not_found`는 미기재·판독 실패·매핑 실패를 구분하지 않는다. 이를 `unavailable`로 전달한다. `extracted`는 추출 후보이며 사람이 확정한 정답이나 HR 승인 상태가 아니다. `needs_review`·`conflict`에 금액 후보가 남아 있어도 계산에 쓰지 않는다.
2. PR #18의 Review v2에는 `not_present`, `unreadable`, `not_in_template` 상태와 `followup`이 추가된다. 생산자가 명시적으로 확인한 상태만 보존한다. `not_in_template`는 양식에 없는 값이며 0원이 아니다. `ready_for_policy_check`도 규정 통과가 아니고, `reject_and_request_reupload`는 HR 검토 대상 권고다. 시스템 실패는 별도 실행 오류로 취급한다.
3. 기존 J5는 `DecisionRequest`로 상세 행 하나를 받아 `DecisionResult.treatment: support/exclude/null`을 반환한다. 합계 행과 가짜 비용 행을 만들지 않는다. `execution_status`, `condition_status`, 문서·실행·행 ID와 규정 버전을 함께 확인한다.
4. Decision `RuleResult`는 추가 필드를 금지하며 `condition_id`, `status: pass/fail/review`, `reason`만 허용한다. `RuleResult.to_decision_rule()`로 세 필드를 전달하고 규정·증빙 근거는 원래 `CheckResult`에 보존한다. 검사 결과가 비어 있어도 전체 통과로 보지 않는다.
5. Decision AI의 공통 요청·결과는 현재 로컬 작업 중이다. `target.kind=row/document/relation`, `judgment.treatment` 및 복수 문서 근거가 제안·구현 중이므로 이번 초안은 기존 J5 경계를 기준으로 한다. 새로운 공통 결과를 연결할 때는 별도 worker 어댑터로 정규화한다. 기존 결과를 조용히 새 형식으로 해석하지 않는다.
6. J1의 `document_kind`는 문서 종류 분류이고 RAG의 `doc_required`는 제출 목적상 서류 충족 검사다. 자동으로 같은 조건 ID로 바꾸지 않는다. J6 장학금·J7 납입 상태 결과와 실제 납입액 계약이 없으면 금액을 확정하지 않는다.
7. RAG `NAMING.md`의 v0.1 버전·조항 예시는 최신 규정 참조가 아니다. 조건 ID는 유지하되 조항 참조는 v0.2 기준표와 `clauses.jsonl`을 함께 대조했다. 기준표가 참조한 조항의 존재와 버전은 모두 확인했다.

## 값과 금액 의미

| 원본 또는 확인 내용 | 내부 `Value.state` | `value`와 처리 |
| --- | --- | --- |
| `extracted`, 사용 가능한 입력 후보 | `available` | 0도 유지. 타입·근거·의미 검증 후에만 계산 가능 |
| 생산자가 문서상 미기재 확인 | `not_present` | null. 보완 필요 여부를 규정으로 검사 |
| 생산자/검토자가 판독 불가 확인 | `unreadable` | null 또는 불확실 후보 보존. 계산 보류 |
| `not_found`, 조회 미완료, 필수 입력 없음 | `unavailable` | null. 0원으로 대체하지 않음 |
| 양식 자체에 칸이 없음 | `not_in_template` | null. 미기재와 구분 |
| 확인 필요 또는 후보 충돌 | `needs_review` / `conflict` | 후보를 보존하되 확정 계산에서 제외 |

`available`은 사용 가능 후보 상태이며 OCR 품질·회사 자격·정책 통과를 대신하지 않는다. 원본 상태와 후보는 worker의 원본 결과 저장소에 보존한다. `Money`는 KRW 비음수 정수만 허용한다. 문자열·소수·불리언을 금액으로 자동 변환하지 않는다. 음수가 허용될 수 있는 공제용 `education_burden_amount` 원본은 이 모델로 덮어쓰지 않으며, 지원 계산 입력으로 바꾸지 않는다. 환불 등 차감은 명시적 비음수 차감액으로 별도 표현하고 의미가 합의되지 않으면 보류한다.

`gross_education_amount`, `education_burden_amount`, `paid_amount`를 서로 치환하지 않는다. 총교육비로 J5 분류가 성공하더라도 실제 납입액이 확보됐다는 뜻은 아니다. 장학금·감면이 이미 실납입액에 반영되었는지와 지원 항목별 차감 배분을 확인해야 하며 같은 차감을 두 번 하지 않는다. 이 의미와 입력 완전성이 미확정이면 `amount: null`이다.

## 입출력 초안

`app/rule_engine/schemas.py`는 Pydantic v2의 구조 검증 초안이다. 계약명은 `rule-*-v1-draft`이며 생산자·소비자의 합의를 대체하지 않는다. AI 전체 계약을 복제하지 않고 worker가 전달할 내부 값과 참조를 정의한다.

```python
# 다음 단계에 구현할 함수 서명. 현재 import 가능한 함수가 아니다.
check(policy: ValidatedPolicy, request: CheckRequest) -> CheckResult
calculate(policy: ValidatedPolicy, request: CalculationRequest) -> CalculationResult
revalidate_limits(policy: ValidatedPolicy, candidate, latest_history) -> LimitResult
```

- `PolicyRef`: `program_code`, `policy_version`, `policy_sha256`. 버전명과 파일명 및 내용 해시를 구분한다. 현재 날짜로 최신 정책을 자동 선택하지 않는다.
- `CheckRequest`: 요청·제출 ID, 정책 참조, 문서/추출 실행 참조, 신청·구성원·이력의 상태 있는 `facts`.
- `CheckResult`: 실제 실행한 조건별 결과와 `pending_condition_ids`. stage 1의 AI 판단 및 stage 2 계산 조건을 stage 0 통과로 위장하지 않는다. 기존 J5에는 실행한 결과만 투영한다.
- `CalculationRequest`: 같은 제출·정책의 `CheckResult`, 문서/실행/행별 금액 의미와 분류 결과, 신청액·차감액·실납입액, `items_complete`, stage 2용 이력·자격 facts. 상세 행별 중복과 항목 간 분류 `request_id` 공유를 거부한다. 교차 문서의 같은 비용 중복 제거는 BE에서 명시적인 비용 식별 계약이 필요하다.
- `CalculationResult`: `status`, `amount`, `eligible_amount`, `result_code`, 사유·조건별 근거·정책 참조와 필수 `required_condition_ids`·`pending_condition_ids`. `calculated/NORMAL`도 HR 검토용 후보이며 `route=hr_review`로 유지한다. `undetermined/REVIEW_REQUIRED`, `policy_violation/POLICY_VIOLATION`은 `amount: null`. 계산 가능한 상한 후보가 있으면 `eligible_amount`에 별도로 기록할 수 있다. 금액 전제는 통과했지만 다른 조건 때문에 확정하지 않은 지급 후보는 `candidate_amount`에 참고로 남긴다(#202, 승인 근거 아님).

PR #12의 추가 리뷰 보완에서 계산 결과만 `rule-calculate-result-v2-draft`로 갱신했다. 새 필수 필드를 생략하거나 v1을 입력하면 거부하며 빈 목록으로 자동 보충하지 않는다. 나머지 요청·결과 버전은 유지한다. 필수 조건 목록은 비어 있으면 안 되고, 각 필수 조건은 실행 결과 또는 미실행 목록에 반드시 존재해야 한다. 두 목록의 ID 중복과 실행·미실행 겹침을 거부한다. `calculated`는 미실행 목록이 비어 있고 모든 필수 조건을 포함한 전달 결과가 전부 `pass`일 때만 허용한다.

스키마 검증은 ID·타입·버전 연결과 잘못된 상태 조합, 선언된 필수 조건의 결과 누락을 확인한다. 필수 조건 목록 자체가 선택 정책과 일치하는지, 실제 조건이 실행됐는지, facts의 실제 근거가 맞는지, 입력 목록이 완전한지 또는 계산식이 사규를 충족하는지는 아직 구현하지 않은 엔진/어댑터 책임이다. `CalculationResult`를 직접 구성하는 것만으로 정책 검사를 실행했다고 볼 수 없다. 후속 엔진은 선택 정책의 모든 적용 조건을 확정하고, 입력 `CheckResult`의 실행·미실행 조건을 인계해 계산 뒤에도 누락된 조건을 미실행으로 유지해야 한다. 후속 작업은 [follow-up.md](follow-up.md)에 기록한다.

## 정책 초안과 출처

`policies/drafts/tuition_v1.yaml`은 실행 정책이 아닌 **조건·근거 참조 스냅샷**이다. `status: draft`, `execution_enabled: false`를 명시했고 검사식·자동 승인 기준을 넣지 않았다. 다음 단계의 정책 로더는 이 참조용 스키마를 실행 정책으로 수용하면 안 된다. 조건 ID 19개, stage/method, 원래 조건의 `sources`·`clause_sources`, 조항별 출처와 버전 및 원본 파일 SHA-256을 보존했다. 실행 설정을 만들 때 이 자료에서 확인된 근거만 가져온다.

| 구분 | 확인한 내용 | 적용 시 제한 |
| --- | --- | --- |
| 실제 규정 표시 | 구성원 자격 `TU-A04-P1/P2`, 사내부부 `TU-A06-P1`, 장학금 `TU-A13-P1` | 회사 HR 데이터의 값·기준일·관계 계약 필요 |
| 실제 규정 표시 | 국내 4년제 8학기·2년제 4학기·3년제 6학기 `TU-A16-P1` | 같은 학기 반복 지급·편입 이력 집계는 팀 가정과 구분 |
| 실제 규정 표시 | 해외 대학 학기당 500만 원·최대 8학기 `TU-A17-P1` | 국내 공통 한도로 확대 금지. 해외 적용 범위·외화 환산은 후속 확인 |
| 실제 규정 표시 | 자녀별 입학금 1회 `TU-A18-P1`, 당해 연도 납부·전년도 예외 `TU-A20-P1/P2` | 이력 범위, 전년도 품의 승인 사실 필요 |
| PPT·팀 가정 포함 | 필수 항목, 납입 상태, 날인, 지원 가능액과 신청액 관계 | 실제 규정으로 표시하거나 운영 기준으로 자동 확정하지 않음 |
| 미확정 | 국내 공통 금액 상한·정책 시행일·외화 환산·과소 신청 처리·차감 배분 | 값은 null/확인 필요. 무한 한도·0원·현재 날짜를 기본값으로 넣지 않음 |

여기서 실제 규정이란 RAG 데이터에 `REAL_POLICY`로 표시되었다는 뜻이다. 현업 원본 사규를 직접 재검증한 것은 아니다. 조항에 실제 규정과 가정이 함께 있으면 목록을 유지하고 호 단위 출처도 실행 설정 작성 시 추가 확인한다. 사전에 없는 항목을 임의로 분류하거나 confidence 예시 0.9를 운영 임계값으로 고정하지 않는다.

## Worker 호출 예시

아래는 **미구현 함수와 worker 어댑터를 포함한 의사 코드**다. 실제 worker 파일에 연결하지 않았다. 기존 J5의 공개 호출 형태를 사용하며 공통 Decision 계약 전환은 후속 작업이다.

```python
# 1. worker의 짧은 읽기 트랜잭션
snapshot = read_submission_employee_history_and_saved_documents(job)
# 세션 종료. snapshot에 추출 원본/검토 묶음과 이력 조회 상태를 보존.

# 2. I/O 로더와 순수 정책 검증/조회 분리
policy_data = policy_repository.read(snapshot.policy_version)
policy = validate_policy(policy_data)
check_input = build_check_request(snapshot, policy)
checked = check(policy, check_input)

# 3. 트랜잭션 밖에서, 검증된 상세 행마다 기존 Decision AI 호출
decisions = []
for row in snapshot.detail_rows:  # 합계 행을 포함하거나 가짜 행을 생성하지 않음
    request = DecisionRequest.model_validate({
        "schema_version": snapshot.decision_request_schema_version,
        "request_id": new_request_id(),
        "document": snapshot.document_payload_for(row),
        "item_id": row.item_id,
        "policy_version": checked.policy.policy_version,
        "rule_results": [r.to_decision_rule() for r in checked.results],
    })
    decisions.append(decide(request, provider, client))

# 4. 원본 Decision 결과와 요청의 문서/실행/행/버전 연결을 검증하는 worker 어댑터
# J6/J7·실납입액이 없으면 unavailable 유지. 실행 오류를 정책 위반으로 변환하지 않음.
calculation_input = build_calculation_request(snapshot, checked, decisions)
calculated = calculate(policy, calculation_input)

# 5. lease/입력 해시를 재확인하는 짧은 쓰기 트랜잭션
save_review_result(job, checked, decisions, calculated)
# HR 승인 시에는 최신 이력을 잠금 아래 다시 읽고 revalidate_limits() 후 저장.
```

필수 규칙 위반 시 AI 호출을 생략하는 기존 Decision 동작을 유지한다. worker가 사전 생략하더라도 실행하지 않은 항목을 제외나 통과로 채우지 않는다. 제출 버전이 바뀌면 이전 분류와 계산을 재사용하지 않는다. 실제 `review` 작업 ID와 `submission_id` 연결, 여러 문서에서 동일 비용의 중복 처리, 승인 시 이력 범위는 BE 계약 확인 항목이다.

## 테스트 준비와 다음 단계

`tests/rule_engine/fixtures/calculation_cases.json`은 가상 지원 정책으로 작성한 정상·0원·위반·미확보·불확실 분류·검사 보류·항목 누락의 기대 결과다. 실제 학자금 정답이나 엔진 실행 결과가 아니다. 현재 pytest는 **모델 제약과 예시 형식 및 정책 참조의 내부 일관성**을 검증한다. 검사·계산 알고리즘과 실제 AI 정확도는 검증하지 않았다.

DB 없이 저장소 루트에서 실행:

```bash
python -m pytest --confcutdir=tests/rule_engine tests/rule_engine -q
```

상위 `tests/conftest.py`는 import 즉시 DB에 접속하므로 격리 옵션이 필요하다. 준비 변경 검증에서는 Python 3.11의 `/tmp` 독립 환경에 Pydantic·pytest·PyYAML만 설치했다. PyYAML은 현재 uvicorn의 간접 의존성이다. 실행 로더 구현 시 직접 의존성 선언과 OCR의 `pyyaml==6.0.2` 제약을 함께 해결한다. 이번에는 BE의 진행 중인 의존성 변경을 피하고 lock을 수정하지 않았다.

다음 구현에서 확인할 사례:

| 범주 | 기대 동작 |
| --- | --- |
| 정상·확정 0원 | 순수 계산 결과와 항목별 내역 일치, 0을 null로 바꾸지 않음 |
| 자격·한도·중복 위반 | 조건별 fail와 근거 보존, 후보 지급액 null, HR 최종 반려와 구분 |
| 미기재·판독 불가·미확보·충돌 | 서로 다른 사유 유지, 필수 값이면 확정 불가 |
| 누락/중복 분류·미지원 버전·총액/상세 중복 | 정상 금액 산출 금지, 계약 오류와 업무 위반 구분 |
| 총교육비·공제용 C만 존재 | 실납입액 추정 및 0원 보정 금지 |
| 장학금·분할 납입·재신청 | 차감 중복 및 지급 이력 중복 방지, 미합의 기준은 보류 |
| 승인 동시성 | 순수 한도 함수는 최신 이력으로 재계산. 행 잠금/원자적 저장은 BE 통합 테스트 |

남은 구현 순서: 계약 확인 → 실행 정책 스키마·검증/Resolver → 공통 검사 → 금액·한도 계산 → 위 사례로 알고리즘 테스트 → `viixix` 리뷰용 PR. 준비만으로 이슈 #5를 종료하지 않는다.

## 이번 준비 변경의 검증 기록

- Python 3.11.15, Pydantic 2.14.3, pytest 9.2.0, PyYAML 6.0.3의 별도 `/tmp` 환경에서 위 명령 실행.
- 최초 계약·스냅샷 테스트 45개 통과. 첫 리뷰 보완 후 59개, 추가 리뷰 보완 후 72개 통과. 가상 입력/기대 출력 15쌍은 JSON 직렬화까지 확인했으며 계산 실행 결과가 아님.
- 리뷰 보완: 계산 결과의 조건 ID 중복을 거부하고, `classified`에는 실행 완료와 처리 결과를 요구한다. 정책의 전체 조항 참조 49회와 고유 조항 47개를 구분해 검증한다. 필드·타입·필수 여부·상태값은 유지하며 초안의 잘못된 조합 검증을 강화했으므로 기존 `schema_version` 식별자를 유지한다.
- 추가 리뷰 보완: 항목 간 분류 요청 ID 공유를 거부한다. 계산 결과의 필수·미실행 조건 필드를 추가해 결과 버전을 v2로 갱신했다. 회귀 테스트는 조건 누락·미실행·중복·v1 입력 거부 및 보류 결과의 null과 JSON 왕복을 검증한다. PyYAML 6.0.2의 별도 환경에서 재검증했으며 실제 계산은 실행하지 않았다.
- RAG 원본과 초안의 19개 조건 ID·stage·method·출처·조항 목록 및 참조 조항 47개의 레이블·버전·출처를 대조. 누락/버전 혼합 없음. NAMING 조건 ID 집합 일치.
- 새 파일의 공백 오류 검사와 기존 추적 파일 미변경 확인. API·DB 통합 테스트 및 OCR·Jev 호출은 실행하지 않음.
