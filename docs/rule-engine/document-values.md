# Document AI 필드의 Rule Engine 값 변환

관련 이슈: #5. `app.rule_engine.document_values.to_rule_value()`는 이미 추출하거나 검토한 필드 하나를 기존 `Value[Scalar]` 모델로 옮기는 순수 함수다. DB·파일·Queue·OCR·AI 패키지를 사용하지 않는다. 실제 `check()`·`calculate()`와 워커 호출은 아직 연결하지 않았다.

## 확인한 입력 계약

- Backend의 `pyproject.toml`이 고정한 Document AI 커밋 `4f8af6fb52673417c18bb918af2beecab47b7dca`의 [추출 v1 계약](https://github.com/FinalProjP05-6/document-ai/blob/4f8af6fb52673417c18bb918af2beecab47b7dca/docs/contract.md), [Review v2 계약](https://github.com/FinalProjP05-6/document-ai/blob/4f8af6fb52673417c18bb918af2beecab47b7dca/docs/review.md), `review.py`를 대조했다. Document AI PR #18은 아직 미병합 초안이므로 계약 전체 합의로 취급하지 않는다.
- 추출 v0의 필드도 동일한 다섯 입력 키를 사용한다. 필드 변환 함수는 최상위 결과의 버전을 판별하지 않으므로, 워커가 지원 계약과 실행 성공 여부를 먼저 확인해야 한다.
- 입력은 `extraction.fields[field_id]` 또는 호출자가 선택한 `review.fields[field_id]`의 필드 객체다. Review의 `derived_fields`, 이미지 후보, 문서 followup을 자동으로 선택·채택하지 않는다.

필수 입력은 `status`, `normalized_value`, `reason`, `method`, `evidence_refs`다. 상태·방법·근거 참조는 엄격하게 검증하고 필수 키 누락을 기본값으로 채우지 않는다. 실제 Document AI는 정상 추출의 reason을 빈 문자열로 반환하므로, extracted 상태의 명시적 빈 문자열만 어댑터의 고정 설명으로 변환한다. `value_type`, `unit`, `raw_value`, `candidates`, `image_candidate` 등의 추가 필드는 변환 결과에 넣지 않는다. 원본 전체는 호출자가 보관한다. 이는 Document AI 전체 결과를 재검증하거나 대체하는 모델이 아니라 필요한 필드를 투영하는 경계다.

## 상태와 값

| 원본 status | 결과 state | 값 처리 |
| --- | --- | --- |
| extracted | available | 0·문자열·정수·불리언의 타입과 값을 그대로 유지. null은 거부 |
| not_found | unavailable | null 유지. 후보값이 동시에 있으면 거부 |
| not_present | not_present | 생산자가 명시한 미기재. null만 허용 |
| not_in_template | not_in_template | 생산자가 명시한 양식 비대상. null만 허용 |
| unreadable | unreadable | null 또는 원래 후보값 유지. 자동 계산 허용을 뜻하지 않음 |
| needs_review | needs_review | null·0·후보값 모두 상태와 함께 유지 |
| conflict | conflict | null·0·후보값 모두 상태와 함께 유지 |

알 수 없는 상태, 잘못된 타입, 누락된 키와 모순된 상태·값 조합은 `DocumentValueError`로 거부한다. 입력 오류를 미기재·불가 판독·규정 위반으로 바꾸지 않는다. 예외 문구는 고정되어 입력 원문이나 Pydantic 검증 원문을 노출하지 않는다. 기존 BE 어댑터로 전달하면 기존 `RULE_ENGINE_ERROR`·internal·재시도 없음으로 분류되며 신규 공유 오류 코드는 추가하지 않는다.

### 정상 추출의 빈 사유

실제 고정 SHA의 `docs/examples/integrated_receipt.json`과 Backend의 `docs/api-examples/claim-hr-review.json`에서 `extracted`의 `reason`은 빈 문자열이다. 기존 `Value.reason`의 비어 있지 않은 문자열 계약을 유지하기 위해 이 조합에만 `Document AI 추출 후보입니다. 원본 필드의 reason은 비어 있습니다.`라는 고정 변환 설명을 넣는다. 이 문구는 문서에서 관찰한 사실·판정 근거를 만들어낸 것이 아니며 승인이나 검증 성공을 뜻하지 않는다. 원본 필드·빈 reason은 변경하지 않는다.

명시된 비어 있지 않은 사유는 그대로 보존한다. reason 키 누락·null·공백 문자열은 계속 거부하고, 불확실·미확보 상태의 빈 사유도 자동 보충하지 않는다. `method`·`evidence_refs`는 원본을 유지하며 실제 근거는 호출자가 원본과 대조한다. 기존 공통 Value 모델이나 Document AI 생산자 코드는 변경하지 않았다.

`normalized_value`만 사용한다. 문자열을 숫자·날짜로 다시 정규화하거나, raw/image 후보에서 값을 채우지 않는다. `Value[Scalar]`에는 부호 있는 원값을 보존할 수 있으나, 지원 후보 금액용 `Money`는 음수를 거부한다. 금액 의미·단위·형식 확인과 Money 변환은 호출자·후속 엔진 책임이다. `available`은 근거의 진위나 HR 승인 상태가 아니다.

## 사용 예시

```python
from app.rule_engine.document_values import to_rule_value
from app.rule_engine.schemas import DocumentRef

document = DocumentRef(document_id="synthetic-doc", extraction_run_id="synthetic-run")
value = to_rule_value(
    {
        "status": "extracted",
        "normalized_value": 0,
        "reason": "가상 원문에 0원이 명시됨",
        "method": "synthetic_fixture",
        "evidence_refs": ["L1"],
    },
    document=document,
)
assert value.state == "available" and value.value == 0
assert value.evidence_refs[0].evidence_id == "L1"
assert value.evidence_refs[0].extraction_run_id == "synthetic-run"
```

근거의 문서·실행 참조는 전달받은 `DocumentRef`로 확장한다. 원본 필드와 참조가 같은 문서·실행에 속하는지, evidence ID가 실제 원본에 존재하는지는 조회하지 않는다. 워커가 대조해야 하며 BE의 정수 ID는 호출 경계에서 명시적으로 문자열로 변환한다. 입력 객체는 변경하지 않고 결과의 근거 목록도 별도로 생성한다.

## 검증 및 후속 책임

```bash
python -m pytest --confcutdir=tests/rule_engine tests/rule_engine -q
```

상태 변환 70개 테스트는 상태 7종, 0·null·음수·불확실 후보, 상태 불일치, 누락·잘못된 타입, 문자열 비정규화, 원본 불변성, 문서·실행별 근거 분리, JSON 왕복과 독립 import를 검증한다. 기존 182개와 합해 전체 252개다. 실제 Backend OCR 예시 JSON 13개 필드를 읽는 회귀 테스트와, 고정 Document AI 예시에서 값·근거 ID를 가상화한 추출/검토 각 9개 필드 구조 회귀 테스트를 포함한다. 가상화 fixture에 원본 경로·커밋·SHA-256을 기록했으며 실제 개인정보·원문은 새로 추가하지 않았다. 실제 OCR·AI 정확도·계산 알고리즘의 평가가 아니다.

이번 변경은 기존 `Value`와 외부 JSON·YAML 필드를 변경하지 않으므로 `schema_version`을 갱신하지 않는다. BE와 Document AI 담당자는 상태 선택과 원본 보존 책임을 확인해야 한다. 실행 실패·문서 수준 품질·followup은 이 필드 함수에 전달하지 말고 기존 워커 오류·검토 흐름에서 처리한다. 아직 없는 필수 필드를 `unavailable`로 만드는 작업은 정책의 필수 facts 선언과 후속 `check()`에서 추적한다.
