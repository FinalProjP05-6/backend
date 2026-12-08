# 정책 작성과 공통 검사 실행

> 아래는 #27/PR #32의 검사 단계 설명이다. 후속 작성용 v6·실행 정책 v3·컴파일·계산·승인 한도 계약은 [실행 안내](execution.md)를 기준으로 한다. 실제 BE 입력 매핑은 여전히 미합의다.

관련 이슈: #27, 상위 추적 #5. `feature/27-policy-checks`에서 기존 정책 스키마를 실행하는 공통 검사와 `engine.check()`를 추가했다. 실제 학자금 기준 확정, 금액 계산, 워커 연결, 규정 편집 화면은 포함하지 않는다.

## 현업자가 수정할 것과 개발자가 구현할 것

정책 작성자는 근거 조항, 허용 대상, 한도 등 **기존 검사 블록의 설정**을 YAML에서 관리한다. 개발자는 공통 블록의 의미와 입력 형식을 구현한다. 기존 블록으로 표현할 수 없는 새 계산식·예외·입력 연결은 개발 및 계약 검토가 필요하다. YAML에 Python 코드나 임의 수식을 넣어 실행하지 않는다.

이 단계에서 제공하는 것은 주석이 있는 작성 예시와 검증·실행 함수다. 현업용 웹 편집기, 권한, 승인·배포·이력 관리 기능을 제공하는 것은 아니다. 파일 저장만으로 실행 중인 정책이나 RAG 원문이 바뀌지 않는다. BE가 승인된 새 정책을 읽고 Resolver에 명시적으로 등록해야 적용된다.

현재 `policies/drafts/tuition_v1.yaml`은 RAG 조건 ID·출처·조항을 모은 **참조 스냅샷**이다. 실행 정책으로 자동 변환하지 않는다. 새 [common_checks.yaml](../../policies/examples/common_checks.yaml)은 작성법을 보여 주는 **가상 정책**이다. 가상 ID와 한도는 실제 학자금 기준이나 RAG의 신규 조건 ID가 아니다. 두 파일 모두 운영 정책으로 사용하지 않는다.

## YAML 읽는 순서

| 항목 | 의미와 작성 기준 |
| --- | --- |
| `schema_version` | 현재 실행 정책 형식은 `rule-policy-v1-draft`. 규정 내용의 버전과 구분한다 |
| `program_code` | 지원 종류. 새 종류를 추가해도 Python에 지원 종류별 분기를 추가하지 않는다 |
| `policy_version` | 적용 규정 버전. 학자금은 확인한 RAG 명칭·버전 규칙을 따르고 임의 ID를 만들지 않는다 |
| `approval_status`, `execution_enabled` | 실행 준비 상태. 메타데이터가 실제 사람의 승인·권한 검증을 대신하지 않는다 |
| `clauses` | 조건의 근거 조항·출처·규정 버전. 버전이 정책과 같아야 한다 |
| `conditions[].id` | 결과에도 보존되는 조건 ID. 실제 정책은 명칭 사전과 대조한다 |
| `stage` | 0·1은 계산 전, 2는 계산 후 검사 단계. 조건의 실제 단계는 해당 정책 계약을 따른다 |
| `method` | `code`, `jev`, `code+jev`. 이번 check는 0·1 단계의 `code`만 실행한다 |
| `configuration_status` | 설정 자체의 확인 상태. 미확정 조건이 하나라도 있으면 실행 활성화 불가 |
| `checks` | 아래의 공통 검사 블록을 조합한다. 한 조건 안의 모든 블록을 충족해야 한다 |

새 필드는 임의로 추가할 수 없다. 오타·미지원 블록·중복 키·잘못된 타입·없는 조항은 로더가 거부한다. 작성 설명은 현재 스키마를 바꾸지 않도록 한국어 주석으로 작성한다.

문자열 코드가 숫자·날짜·`yes`·`no`처럼 보이면 따옴표로 감싸 YAML이 다른 타입으로 해석하지 않게 한다. 금액은 원 단위 정수로 작성하고 문자열 금액을 자동 변환할 것으로 기대하지 않는다.

## 공통 검사 블록의 정확한 의미

| 종류 | YAML에서 설정할 값 | 이번 구현의 의미 |
| --- | --- | --- |
| `required` | `fields` | 전부 available이어야 pass. 명시적 not_present는 fail. 미확보·판독 불가·불확실 후보·키 누락은 review |
| `equals` | `left`, `right` | 둘 다 available이고 타입·값이 정확히 같으면 pass. 같은 타입의 다른 값은 fail. 타입이 다르면 review |
| `allowed_values` | `field`, `values` | 같은 타입의 허용값과 일치하면 pass. 같은 타입의 허용값이 있지만 불일치하면 fail. 비교 가능한 타입 자체가 없으면 review |
| `limit` | `field`, `maximum` | available인 비음수 정수만 비교. 한도 이하는 pass, 초과는 fail. 0 한도는 유효. null 한도는 미확정 |
| `no_duplicate` | `flag_field` | BE가 조회해 준 available 불리언. false는 pass, true는 fail. 숫자 0·1이나 문자열은 review |

확보된 0과 false는 누락으로 처리하지 않는다. 공백뿐인 문자열은 review다. 문자열을 숫자로 변환하거나 앞뒤 공백을 제거해 일치시키지 않는다. 이름·날짜·금액 정규화는 이 모듈의 책임이 아니다. `needs_review`, `conflict`에 후보값이 있어도 검사에 사용하지 않는다.

한 조건에 여러 블록이 있으면 **fail → review → pass** 순서로 집계한다. 확정적인 위반이 하나라도 있으면 다른 값이 미확보여도 fail을 보존한다. 위반이 없고 확인 필요가 있으면 review다. 결과에는 모든 블록의 고정 사유와 관련 증빙 참조를 보존하며 원본 값·자유 입력 사유는 문구에 삽입하지 않는다.

`fail`은 규정 조건 불충족이며 신청 반려 결정이 아니다. 미기재 등은 HR 확인·보완 요청 후보로 전달하고, 최종 승인·반려·보완 결정은 HR이 한다.

## 입력 키와 BE의 연결

`claim.amount` 같은 문자열은 중첩 객체 경로가 아니라 `CheckRequest.facts`의 **키 전체**다. 예시에서는 다음처럼 전달한다.

```python
facts = {
    "claim.amount": {
        "state": "available", "value": 100,
        "reason": "가상 입력", "method": "synthetic", "evidence_refs": [],
    }
}
```

`referenced_fact_keys(policy.definition)`으로 전체 코드 블록이 참조하는 키를 조회할 수 있다. 이 목록은 계산 후 조건까지 포함하며, 전부를 check의 필수 입력으로 강제하지 않는다. 키가 없어도 0으로 채우지 않고 해당 검사에서 review를 반환한다.

실제 학자금 입력 키·타입·단위·출처·중복 조회 범위·이력 기간은 BE/P3가 확정해야 한다. 현재 예시 키를 BE의 DB 필드나 Document AI 출력 키로 확정한 것이 아니다. 정책에 별도 fact 선언을 넣고 참조·타입을 정적으로 검증하는 스키마 확장은 후속 계약 작업으로 남긴다. 이번 PR은 기존 입출력·정책 schema_version을 변경하지 않는다.

## 실행과 미실행 조건

`check(request, resolver=resolver)`는 다음 순서로 동작한다.

1. 요청 모델을 다시 검증·복사한다. 호출자가 모델 생성 후 잘못 바꾼 값도 거부한다.
2. 지원 종류와 **명시적 규정 버전**으로 실행 가능한 정책을 선택한다.
3. 요청의 정책 원본 SHA-256까지 일치하는지 확인한다. 최신 버전으로 자동 대체하지 않는다.
4. stage 0·1의 `method: code` 조건을 실행하고 조건별 pass/fail/review·조항·증빙 참조를 반환한다.
5. `jev`, `code+jev`, stage 2 조건은 `pending_condition_ids`에 그대로 남긴다.

혼합 조건은 AI 부분이 끝나지 않았으므로 코드 부분만으로 전체 pass를 만들지 않는다. 이번 단계에서는 혼합 조건 전체를 미실행으로 남기고 코드 부분도 실행하지 않는다. 후속 AI·계산 연결에서 이 조건의 코드 검사와 AI 결과를 함께 반영하는 방법을 정해야 한다. pending을 빈 배열로 덮어쓰면 안 된다. `check()`는 금액을 계산하거나 HR 승인 여부를 반환하지 않는다.

### 인정형 정책과 조건 간 연결 (#127)

자동차등록증처럼 **지급액이 없는** 지원은 작성표 `benefits[].kind: confirmation`(금액·지급 기준 없음, `period`는 null 가능)과 연결 `calculations[].kind: confirmation`(금액 필드 생략)으로 둔다. 지급 표가 인정형 하나뿐이면 `selector` 없이 단일 계획으로 실행한다. 결과는 금액 없이 `confirmed` 또는 위반·확인 필요이고 `outcome`(인정·불인정·재제출·HR 확인) 권고가 붙는다.

연결 파일에서만 쓰는 실행 설정(현업 작성표에는 없음):

| 필드 | 위치 | 의미 |
|---|---|---|
| `fail_action: resubmit` | 조건 | 이 조건의 위반은 불인정이 아니라 새 문서 재제출 요청 |
| `hold_outcome_on_review: true` | 조건 | 이 조건이 확인 필요면 다른 조건의 위반이 있어도 전체 결과를 확인 필요로 둠(#135) |
| `decision.requires` | AI 조건 | 앞선 조건의 통과(값 생략) 또는 특정 판단값이 전제. 미충족이면 적용 대상 아님, 미확인이면 미실행 |
| `decision.inputs_from` | AI 조건 | 같은 문서의 앞선 조건 원본 판단을 요청 문맥 키로 전달(예: C3 → C4 `ownership_result`) |
| `decision.hold: resubmit` | AI 조건 | 모델이 실행됐지만 확정하지 못한 보류를 재제출로 처리(미실행 보류는 항상 확인 필요) |
| `decision.resubmit_reason_codes` | AI 조건 | 확정 판단의 사유 코드(예: `C3_COMMERCIAL_ANNOTATION`)가 있으면 재제출 요청 위반 |
| `decision.ai_fallback_only` | code+jev 조건 | 코드 검사가 모두 통과하면 AI 없이 통과(규칙 우선) |

작성표 조건의 `day_limit: {input_id, maximum_days}`는 일 단위 상한이다(`unit: days` 정수 입력, `limit` 검사의 `maximum_ref`로 참조). 위 필드는 기본값이면 컴파일 결과에 직렬화하지 않아 기존 정책의 원본 해시가 바뀌지 않는다.

비활성 정책·정책 참조 불일치 등은 실행 오류이며 규정 위반 결과로 바꾸지 않는다. 입력 계약 위반은 `CheckInputError`이며 기존 `RULE_ENGINE_ERROR`로 분류한다. 정상적인 fail/review는 예외가 아니다. 코어는 DB·파일·큐·Jev를 호출하지 않는다.

## 현업 수정·검토 절차

1. 확인된 사규에서 변경 내용과 적용 범위를 확인하고 출처를 기록한다. 팀 가정을 사규로 확정하지 않는다.
2. 기존 정책을 보존한 채 새 규정 버전의 초안을 작성한다. 조항 버전도 맞춘다.
3. 허용값·한도 등 필요한 설정만 수정하고 로더로 검증한다. 실제 조건 ID는 RAG 명칭 사전과 대조한다.
4. 가상 신청으로 변경 전후의 예상 결과를 비교한다. 정상·위반·보류와 경계값을 포함한다.
5. 정책 작성자와 BE/P3가 검토한 뒤 승인·배포 절차를 거쳐 활성화한다. 이번 모듈은 이 승인 절차를 자동화하지 않는다.
6. 새 원본 바이트를 읽어 Resolver에 새 버전을 등록한다. 진행 중인 요청의 버전·해시를 조용히 교체하지 않는다.

한도 등 실제 기준이 미확정이면 null과 미확정 상태로 유지하고 실행하지 않는다. 원본 SHA-256은 주석 변경에도 달라지므로 BE가 요청·결과를 같은 원본에 연결해야 한다.

## 가상 정책으로 직접 실행해 보기

아래 코드는 **가상 정책만 테스트 안에서 활성화**한다. 실제 초안을 자동 승인하는 운영 코드가 아니다. 저장소 루트에서 의존성이 설치된 Python으로 실행한다.

```python
from pathlib import Path
import yaml
from app.rule_engine.engine import check
from app.rule_engine.policy_loader import load_policy_bytes, PolicyResolver
from app.rule_engine.schemas import CheckRequest

data = yaml.safe_load(Path("policies/examples/common_checks.yaml").read_bytes())
data.update(approval_status="confirmed", execution_enabled=True)
policy = load_policy_bytes(yaml.safe_dump(data, allow_unicode=True).encode())

raw = {
    "claim.amount": 100, "employee.role": "demo_employee",
    "claim.year": 2026, "document.year": 2026, "history.duplicate_exists": False,
}
request = CheckRequest.model_validate({
    "request_id": "demo-request", "submission_id": "demo-submission",
    "policy": policy.ref.model_dump(), "documents": [],
    "facts": {key: {
        "state": "available", "value": value, "reason": "가상 입력",
        "method": "synthetic", "evidence_refs": [],
    } for key, value in raw.items()},
})
result = check(request, resolver=PolicyResolver([policy]))
print(result.model_dump_json(indent=2))
```

기본 결과는 코드 조건 5개 pass, AI·계산 후 조건 2개 pending이다. 예시 YAML의 `demo_limit.maximum`을 100에서 99로 변경해 같은 입력으로 다시 읽고 실행하면 `demo_limit`이 fail로 바뀐다. 이는 가상 규정의 동작 검증이며 실제 인정 금액 계산은 아니다.

## 검증

```bash
python -m pytest --confcutdir=tests/rule_engine tests/rule_engine -q
```

기존 main에는 실행 함수가 없어서 동일 알고리즘의 변경 전 점수는 없다. 이번 회귀 세트는 명시적 기대 상태와 비교한다. YAML 한도 100→99 변경 시 같은 100 입력의 pass→fail, 허용 대상 변경 시 pass→fail, 새 지원 종류 재사용, 0·불확실 후보·타입 불일치·경계값·미실행 조건·버전/해시 불일치를 검증한다. 실제 사규 정답 세트 평가와 API·워커 통합은 아직 수행하지 않는다.

2026-11-16 검토 결과: 공통 검사·엔진 테스트 82개, 기존 252개를 합쳐 **334개 통과**. 검토 전 미커밋 초안의 317개에서 엔진 전체 시나리오와 오류 검증 17개를 보강했다. main에는 check 실행 함수가 아직 없으므로 317개를 main의 검증 수치로 사용하지 않는다.

입력 재검증의 ValidationError를 원인 예외로 연결하면 traceback에 원본 입력값이 표시되는 문제를 회귀 테스트로 재현했다. `DocumentValueError`와 같은 방식으로 안전한 고정 문구의 CheckInputError만 표시하도록 수정했다. 표시되는 예외 체인과 오류 JSON에서 합성 식별자가 노출되지 않음을 검증했다. 임의의 디버거가 메모리나 예외 컨텍스트 객체에 접근하는 것까지 차단하는 기능은 아니다.

기존 코어 의존성 검사에 engine import도 포함해 DB·큐·API·AI 라이브러리가 로드되지 않음을 확인한다. 전체 API/DB 통합 테스트와 CI·이미지 빌드는 이번 로컬 검증 수치에 포함하지 않는다. 실제 학자금 실행 정책·facts 계약은 #28, 계산/혼합 조건 결합은 #29, 승인 한도는 #30, BE 호출 통합 검증은 #31로 추적한다.
