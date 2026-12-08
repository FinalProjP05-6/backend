# 정책 YAML 작성 원칙

정책은 개발자가 아닌 **현업 담당자가 내용을 이해하고 기준 값을 수정할 수 있게** 작성한다. 기술적인 검사 코드만 나열하거나 의미가 불분명한 숫자를 넣지 않는다.

## 학자금 담당자가 열 파일

- [현업용 학자금 정책표](drafts/tuition_v1.yaml): 제공받은 `사규.html`의 4.4.를 기준으로 작성했다. 영문 키에 한국어 항목명·값·설명·주석을 붙인다.
- [학자금 정책표 작성 안내](../docs/rule-engine/tuition-source-policy.md): 수정 예시, 실제 원문과 이전 RAG의 차이, 확인할 내용을 설명한다.
- [이전 RAG 참조 스냅샷](references/tuition_rag_v0_2.yaml): 과거 조사 기록을 재현하기 위한 보존 자료다. 이번 원문 정책표와 혼합하거나 수정 대상으로 삼지 않는다.

## 모든 새 정책에 적용할 작성 기준

1. **키와 조건 ID는 영문으로 고정**한다. 현업 가독성은 한국어 항목명·설명·주석으로 제공하며 별도의 한국어 키나 Python 별칭을 만들지 않는다.
2. 값만 적지 않고 **무엇의 값인지·단위·적용 대상/주기·근거·확인 상태**를 명시한다.
3. 지급액·기간은 `benefits`, 조건별 기준과 선택지는 `conditions`, 경과조치·예외는 `provisions`에서 관리한다. `label`은 표시명, `clause(s)`는 근거다. 분류는 `support`(지원)·`exclude`(제외)·`review`(담당자 확인)에 한 번씩 적는다. 전체 `options`는 코드에서 자동 생성한다. 같은 금액을 별도 실행 파일에 수작업으로 중복 입력하지 않는다.
4. 0은 실제 0이고 `null`은 미확정이다. 제한이 없다는 명시적 기준은 별도 여부·문구로 표현한다.
5. 실제 원문·프로젝트 운영 기준·팀 가정을 구분한다. 원문에 없는 예외·기간·한도를 자동으로 추가하지 않는다.
6. 근거가 바뀌면 원문 식별 정보와 규정 버전·조건 연결을 검토한다. 기존 정책 버전은 보존한다.
7. 담당자 수정 → 형식/단위 검증 → 변경 전후 사례 비교 → 현업/개발 검토 → 버전 확정/배포 순서를 따른다.
8. `criteria`(사규 요약)와 `notes`(작성 안내·미확정 메모)를 구분한다. 입학금 최대 횟수·연속 휴학 일수처럼 처리에 필요한 수치는 별도 필드로 관리한다.
9. `id`는 표시명과 별도로 고정한다. `inputs`·`selector`의 미합의 연결은 null로 둔다. 주기는 지원하는 고정 표현만 사용한다. 조건 ID·입출력 계약·새 검사 방식은 개발자와 협의한다. 작성용 정책표를 저장했다고 실행 중 규정이나 RAG 원문이 자동 변경되지는 않는다.

작성용 최신 형식은 `rule-policy-authoring-v6-draft`, 실행 확장 형식은 `rule-policy-v3-draft`다. v6에서는 정수 입력의 단위(`KRW`, `count`, `days`, `years`, `age`, `count_per_year`)를 선언한다. v5는 검토·미리보기만 지원하며 실행하려면 단위를 검토해 v6로 이행한다. 실행 정책 v1의 읽기 호환성은 유지한다. `criteria`는 사람이 읽는 문장이며 실행식이 아니다.

현업 표와 **개발자가 검토한 별도 실행 연결**을 컴파일하면 YAML의 값이 검사·계산에 적용된다. 연결은 금액·분류 목록을 원본 경로로 참조하며 중복 입력하지 않는다. 변경된 원본 해시가 재검토된 연결과 일치해야 한다. 작성용 YAML 저장만으로 실행 중 규정이나 RAG가 갱신되지는 않는다.

[가상 작성 예제](examples/execution_authoring.yaml)와 [개발자 연결 예제](examples/execution_bindings.yaml)는 실제 사규가 아니다. 컴파일 명령·전체 호출 순서·버전 계약은 [실행 안내](../docs/rule-engine/execution.md)를 따른다. 실제 학자금 표는 버전·입력 연결·미확정 기준 때문에 여전히 비활성이며 직접 실행 로더로 읽을 수 없다. 검증 성공은 원문 진위·현업 승인·운영 배포 완료를 뜻하지 않는다.

[사규 기반 학자금 연동 작성표](examples/tuition_integration_authoring.yaml)와 [연동 연결 설정](examples/tuition_integration_bindings.yaml)은 **국내 일반 4년제 대학 실비 일부 기준**의 개발용 예제다. 원문의 지원/제외 항목·최대 8학기를 보존하고, 생략한 자동 검사·미합의 내용은 필수 연동 전제 검토로 구분한다. 사규 전체를 구현한 운영 정책이 아니다. 공식 버전·RAG 조항 ID를 대신하지 않는 `TUITION-INTEGRATION-v2-draft`를 사용한다. 운영 `policies/runtime/`에는 넣지 않으며 경로를 직접 지정해 컴파일한다. 입력 연결 제안·컴파일 명령·검증 범위는 [학자금 연동 예제 안내](../docs/rule-engine/execution.md#사규-기반-학자금-연동-예제)를 따른다.


[자동차등록증 작성표](examples/vehicle_registration_v1_authoring.yaml)와 [실행 연결](examples/vehicle_registration_v1_bindings.yaml)(#127)은 지급액이 없는 인정형(`kind: confirmation`) 정책이다. 조항 VH-D01~D08은 **프로젝트 설계(decision-ai #97, `TEAM_ASSUMPTION`)이며 사규 원문이 아니다**. 발급일 90일은 팀 가정, 차종·용도 허용 기준은 현업 미확정이라 실행 조건이 아니다(`provisions`에 기록). 규정 버전은 decision-ai 차량 프로필과 같은 `VH-DESIGN-20261207-v1-draft`다. 판정 흐름은 [review-worker 문서](../docs/review-worker.md#자동차등록증vehicle-검수-127)를 따른다.

검증·미리보기 명령: `uv run python -m app.rule_engine.policy_review policies/drafts/tuition_v1.yaml`.
작성 형식 검증과 실행 보류를 구분하고, `--previous`로 동일 형식의 이전 정책과 비교한다. 명령 성공은 실제 실행 준비나 승인을 뜻하지 않는다. 상세 사용법은 작성 안내를 따른다.
