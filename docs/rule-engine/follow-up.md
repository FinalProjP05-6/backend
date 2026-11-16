# Rule Engine 후속 작업 기록

PR #12의 계약 초안과 PR #13의 로더·Resolver·오류 어댑터는 main에 병합됐다. 체크한 항목은 해당 브랜치에서 구현·검증한 것이며 미완료 항목은 이전 PR의 병합으로 완료 처리하지 않는다. 관련 이슈: [Backend #5](https://github.com/FinalProjP05-6/backend/issues/5).

## 공통 검사 후속 브랜치

- PR #23은 `8d1d801`로 병합됐다. 후속 초안은 main `df81515`에서 분기했다. 2026-11-16 큰 작업별 이슈 #27~#31을 생성하면서 미커밋 작업을 보존해 `feature/27-policy-checks`로 브랜치명을 정리했다. #5는 전체 추적용으로 유지한다.
- 이 브랜치에서는 `required`·`equals`·`allowed_values`·`limit`·`no_duplicate` 실행과 stage 0·1의 code 전용 `check()`를 추가한다. YAML 설정에 따른 결과 변경을 가상 정책으로 검증한다.
- 작성 예시는 `policies/examples/common_checks.yaml`, 현업 작성·검토 절차와 호출 예시는 [policy-authoring.md](policy-authoring.md)에 기록한다. 기존 스키마와 실제 학자금 참조 스냅샷은 변경하지 않는다.
- `code+jev` 전체와 stage 2는 미실행으로 보존한다. 혼합 조건의 코드·AI 결과 결합, `calculate()`·승인 한도 함수·워커 연결·실제 학자금 실행 정책은 후속 작업이다.
- 입력 키 목록 조회는 제공하지만, 정책별 fact 선언·타입의 정적 검증과 실제 BE 입력 매핑 확정은 여전히 미완료다.
- #27 검토에서 입력 ValidationError 원문이 traceback에 표시될 수 있는 예외 연결을 제거했다. 정상·위반·보류/0/null·전체 미실행 조건 보존·입력 오류 비노출 회귀를 보강해 신규 82개·전체 Rule Engine 334개가 로컬 통과했다. 검토 전 미커밋 초안은 317개였으며, 실제 사규 정답 세트나 API/DB 통합 검증 수치와 구분한다.

## 큰 작업별 추적

| 이슈 | 범위 |
| --- | --- |
| #27 | 공통 검사·계산 전 check()·검토 및 회귀 테스트 |
| #28 | 실제 실행 정책·facts 계약·현업 작성/검토 절차 |
| #29 | calculate()·AI/혼합/계산 후 조건 결과 결합 |
| #30 | HR 승인용 순수 한도 재계산 |
| #31 | P3 통합 회귀·BE 호출 계약·중간점검 자료 |

BE의 review-worker/저장/승인 트랜잭션 구현은 기존 #7에서 담당하며 위 이슈와 중복 구현하지 않는다. #27 PR은 `Closes #27`, `관련 이슈: #5`로 연결하고 상위 #5를 닫지 않는다.

## 후속 PR #13 및 계약 확인

- [x] PR #12 병합 후 리뷰 보완 커밋과 `rule-calculate-result-v2-draft` 계약을 후속 브랜치에 반영하고 전체 Rule Engine 테스트를 실행했다. main `6884585` 위로 후속 커밋을 재배치한 뒤 176개 통과.
- [ ] BE·Decision AI 담당자가 v2 결과의 필수 조건·미실행 조건 필드를 확인한다. 기존 v1 결과에 빈 목록을 자동 주입하지 않는다.
- [x] Document AI 상태를 기존 값 모델로 변환하는 `to_rule_value()`와 실제 출력 호환성·경계 테스트 70개를 추가했다. `not_found`는 unavailable·null로 유지한다. 사용법과 계약 근거는 [document-values.md](document-values.md)에 기록했다. 실제 워커 연결은 미완료다.
- [ ] 정책에서 필요한 facts 키를 선언하고 로더·Resolver와 함께 검증한다. 실제 누락값 처리는 후속 `check()`에 연결한다.
- [ ] 준비 문서의 과거 PR·SHA 표를 최신 근거로 갱신하거나 조사 당시 기록임을 분리한다.

## 엔진 구현

- [ ] `calculate()`는 선택한 정책의 모든 적용 필수 조건에서 `required_condition_ids`를 만든다. 계산 입력이나 임의 결과의 목록을 정책의 정답으로 신뢰하지 않는다.
- [ ] 입력 `CheckResult`의 실행·미실행 조건을 인계한다. 항목별 AI·계산 후 검사까지 완료한 결과를 반영하고, 남은 필수 조건은 `pending_condition_ids`에 유지한다. 미확정이면 금액은 null이다.
- [ ] 요청의 필수 조건 누락·review·fail이 결과에서 사라지거나 잘못 pass로 바뀌지 않는지 실제 엔진 회귀 테스트를 작성한다. 현재 계약 테스트의 가상 출력은 실행 결과가 아니다.
- [ ] 정책·입력·결과를 함께 검증한다. 결과 모델만으로 실제 조건 실행이나 정책 목록의 진위를 증명하지 않는다.

## BE 워커 연결

- [ ] `submission_id`를 신청 및 검수 문서 버전 묶음에 연결하고, BE의 정수 ID를 문자열로 전달한다. 보완 제출 뒤 이전 결과를 재사용하지 않는다.
- [ ] 항목별 별도 판단 요청 ID를 만들고, 원본 Decision 결과의 `condition_id=item_class`, `target.kind=row`, 문서·추출 실행·행 ID, 규정 버전을 요청과 대조한다. `judgment.treatment`를 계산 입력으로 옮기고 원본을 보존한다. 분류 요청 ID 중복 거부만으로 대상 연결 검증을 대신하지 않는다.
- [ ] 정책 파일은 현재 `policies/` 경로를 유지한다. BE 담당자와 이미지의 `COPY policies` 또는 배포 시 정책 제공 방식을 확정한다. 이 준비 PR에서 Dockerfile을 수정하지 않는다.
- [ ] DB·큐·저장·한도 재조회·동시성 제어는 BE에서 처리한다. CI의 DB 환경에서는 루트 pytest를 실행하고, 로컬 DB 없는 계약 검증에만 `--confcutdir`를 사용한다.

## 분류 요청 ID 검토 근거

기존 `decision-ai/docs/decision-contract.md`의 요청은 단일 `item_id`를 갖는다. [Decision AI PR #15](https://github.com/FinalProjP05-6/decision-ai/pull/15)의 공통 계약은 `request_id`를 워커가 생성한 개별 판단 요청 ID로 정의하고, `decide()` 한 번에 조건 하나와 대상 하나를 처리하며 J5 대상은 단일 행이라고 명시한다. 따라서 하나의 계산 요청에서 서로 다른 행에 동일한 분류 요청 ID를 공유하는 입력은 거부한다. 확인한 원격 커밋은 `333d85942aef5482a9414c88cdd4ea5bc9605b84`다. 공통 계약 PR은 아직 OPEN이며 전체 계약의 최종 합의로 취급하지 않는다. 원본 대상과 계산 항목의 직접 연결 검증은 워커에 남긴다.
