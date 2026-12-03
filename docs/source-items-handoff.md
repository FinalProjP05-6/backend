# 원문 항목 → Backend → J5 최소 계약 초안

상태: 생산자/BE/Decision 소비자 검토 전. 기본 J5 입력 변경 없음.
기준: Document AI ca067a8, Backend b63c317 비교 / 구현 기준 3023a88.

1. 생산자: 기존 `extract_for_review(include_items=True)`의 선택 `item_result` (`document-items-v1-draft`). fields/tables/evidence 및 review 상태 불변.
2. 저장: `extraction_results.item_result` nullable JSONB 별도 컬럼. 기존 행은 null, 제출본 소급 변경 없음. opt-in `DOCUMENT_AI_INCLUDE_ITEMS=false` 기본값. 켜면 버전 키에 `+items-v1` 추가하여 이전 무항목 결과 재사용 방지.
3. HR: 새 GET `/claims/{claim_id}/documents/{document_id}/items` (HR 역할)에서 별도 `be-source-items-v1-draft` 봉투. 문서/실행/입력 SHA/생산자 버전, item_result, 원문 page/evidence, J5 대조 진단. 기존 GET reading 응답은 변경하지 않음.
4. 항목: item_id/page/row_id/raw_label/category/normalized_amount/raw_amount/unit/amount_role/kind/period/zone/value_evidence_refs/label_evidence_refs/evidence_refs/status/amount_status/role_status/origin/method 그대로 보존. 좌표는 evidence의 bbox와 pages의 좌표 체계를 사용. 계산은 별도 calculations에 두고 원문 항목으로 변환하지 않음.
5. 상태: extracted는 기존 원문 항목 연결 결과이지 진위·지원 승인 아님. 후보/충돌/공란/판독 불가/0원은 유지. BE 검사는 계약·참조·페이지·원문 값의 일치 여부이며 새 의미 확정을 하지 않음.
6. J5: 현재 detail 행의 item_amount/paid_amount(영수증) 또는 gross_education_amount(납입표/공제용 표)를 Decision AI prepare_item이 선택. BE 계산은 detail.cells.paid_amount를 별도로 읽음. 새 cost/reduction/direct_grant/tax_burden를 paid로 치환 금지. sidecar는 J5 대응 진단만 추가. 기존 요청 대상·라벨·금액·근거 및 지원액 계산은 불변.
7. 새 항목의 J5 요청은 `CONTRACT_PENDING`으로 표시. 후보는 `SOURCE_REVIEW_REQUIRED`, 집계는 `AGGREGATE_EXCLUDED`, 역할 불명은 `ROLE_UNCONFIRMED`, 금액 없음은 `AMOUNT_UNAVAILABLE`. 계약 합의 후 Decision에 별도 item-target 입력을 신설하는 후속 PR 필요.
8. 전체 납부액은 회사 지원 대상 금액이 아님. 학생회비/기숙사비 지원 여부는 사규/Decision/HR 책임. 합계·소계는 추가 J5 대상으로 만들지 않음.
9. 배포 순서: 양측 Draft PR 계약 검토 → DB migration → API/worker 배포(기본 off) → 가상 두 건 확인 후 팀 합의하여 opt-in. #173 의존/변경 없음. 8774 로컬 overlay를 서비스 main 성능으로 표현하지 않음.

## 계약 필드 (구현된 기존 생산자 구조)

필수 여부는 `item_result`가 존재할 때의 기준입니다. 항목별 null은 보존합니다.

| 위치 | 타입·필수 | 의미/소비자 처리 |
|---|---|---|
| item_result.schema_version | string 필수 | `document-items-v1-draft`, BE 요청 opt-in일 때만 반환 |
| document_id / source_sha256 | string 필수 | 원 extraction과 일치; extraction_run_id는 저장 레코드/HR 봉투에서 결합 |
| items / calculations / evidence | array 필수 | 관측/계산 분리, evidence는 원문 그대로 |
| items[].item_id / row_id / page | string/string/int 필수 | 안정 항목 ID, 원본 표 행 또는 OCR 행 참조, 페이지 |
| raw_label / canonical_label / category | string 또는 null / string 또는 null / string 필수 | 원문 항목명·공통 분류. 지원 여부를 뜻하지 않음 |
| raw_amount / normalized_amount / unit | string 또는 null / integer 또는 null / `KRW` 필수 | 원문/정규화 금액. 0·음수(C)·null 그대로 |
| amount_role | enum 필수 | cost/reduction/direct_grant/paid/tax_burden/loan/role_unconfirmed |
| kind | enum 필수 | detail/subtotal/total. 집계는 새 J5 대상에서 제외 |
| period | object 필수 | payment_month/academic_year/semester는 nullable, source는 명시/파생 범위, evidence_refs 보존 |
| zone | object 또는 null 필수 | zone_id/role/bbox 보존; 모르는 구역을 생성하지 않음 |
| status / amount_status / role_status | string 필수 | 생산자 판독/역할 상태. 후보를 승격하지 않음 |
| amount_state | enum 필수 | present/zero/unavailable/unreadable/blank/conflict 등 생산자 상태 유지 |
| value_evidence_refs / label_evidence_refs / evidence_refs | string[] 필수 | 값·라벨 분리, 원문 ID 참조; 좌표는 evidence[].bbox |
| origin / method / reason | string 필수 | observed와 연결 방법·확인 사유. calculated는 calculations에서만 |
| calculations[].formula | object 필수 | 연산자와 operands[].item_ids/value. HR 참고, 계산기로 자동 투입하지 않음 |
| diagnostics / notice | array/string 필수 | 생산자 참고. 개인정보 포함 가능하므로 기본 로그 금지 |

**`extracted`가 검증하는 범위:** 현재 생산자의 텍스트·라벨/값 연결 조건을 통과한 관측입니다.
BE의 `validate_item_result`는 스키마·문서 SHA·근거 ID·페이지·참조 무결성 검사이며,
독립적인 행/열 의미 증명이나 정답 검증이 아닙니다. #173의 기하·범위 검증을 적용하지 않습니다.
`needs_review`는 읽힌 금액을 계속 보여주되 역할 확정을 보류합니다. 금액 판독/역할 상태를 따로 표시해야 합니다.
미확보는 실제 공란 증명이 아니고, 마스킹/미기재와 판독 실패를 추측으로 동일시하지 않습니다.

## HR 전용 조회 계약

`GET /claims/{claim_id}/documents/{document_id}/items`

기존 역할 의존성 `allow("hr")`와 신청/문서 소속 검사를 사용합니다. 정식 인증은 기존 BE와 동일하게 별도 과제입니다.
기존 `GET /claims/{id}` reading 필드를 조용히 확장하지 않았습니다.

| 필드 | 타입/필수 | 설명 |
|---|---|---|
| schema_version | string 필수 | `be-source-items-v1-draft` |
| status / reason | string / string 또는 null 필수 | available/not_available. 미완료 EXTRACTION_NOT_COMPLETED, 과거 무항목 NO_SAVED_ITEM_PROJECTION |
| extraction_result_id | integer, 완료 시 필수 | 저장본 식별자 |
| document_id / extraction_run_id / source_sha256 / document_ai_version | string, 완료 시 필수 | 실제 생산한 문서/실행의 식별자. 재사용 시 원 생산자 ID 유지 |
| item_result | object 또는 null 필수 | 생산자 결과 그대로; 요청하지 않은 과거 결과는 null |
| projection_sha256 | string 또는 null, 완료 시 필수 | 조회 투영본 내용 해시. 전자서명·변조 방지 수단은 아님 |
| pages | array, 완료 시 필수 | 원문 좌표계와 페이지 크기 |
| j5_alignment | object 또는 null, 완료 시 필수 | 기존 J5 행과의 대응 진단. 실행 성공·승인 여부 아님 |

`j5_alignment.legacy_targets`는 현재 detail 행 ID/원문 라벨/J5 금액 셀과 계산용 금액 키를 분리하여 보여줍니다.
`items[]`에는 item_id, code, legacy_row_ids, new_j5_target=false, calculation_eligible=false를 둡니다.
원문 항목 라벨과 기존 J5 라벨이 달라지거나 행/기간/값 근거가 다르면 숫자가 같아도 연결 확정하지 않습니다.
`LEGACY_TARGET_CORRESPONDENCE`도 실제 Decision prepare_item의 추가 상태 검사를 대체하지 않습니다.

## 생산자/소비자 합의가 필요한 후속 사항

- BE/FE: 선택 sidecar와 새 HR endpoint/상태/좌표 표시 계약 검토. 마이그레이션 후에만 worker 배포.
- Decision: 새 원문 항목 target은 현 RowTarget이 원 extraction.tables.detail 소속을 강제해 받지 못합니다.
  별도 source-item target/version을 정의하고 라벨/금액/범위 근거를 검증해야 합니다. 가짜 table 행을 붙이거나 문서 유형을 바꿔 우회하지 않습니다.
- 계산: J5의 비용 분류와 납부액 기준 계산은 다른 입력입니다. gross cost를 paid로 치환하면 장학금 중복 차감/합계 중복 문제가 생깁니다.
- 원문 항목에 대한 지원/제외, 기숙사비·학생회비 인정, 직접지급/대출 처리, HR 승인 금액은 별도 사규 계약입니다.
- sidecar가 계산에 참여하지 않으므로 기존 extraction/review bundle hash와 review 재사용 키는 그대로 둡니다.
  후속 PR에서 계산 입력으로 편입한다면 sidecar hash를 bundle/review 재사용 키에 함께 포함하는 새 계약이 필요합니다.
- 기존 저장본을 소급 보정하지 않습니다. opt-in profile로 재실행하면 새 저장본이 생기고 이전 제출본은 보존됩니다.

## 검증 범위와 결과

- 현재 main ca067a8의 항목 생성 규칙을 변경하지 않았습니다. 정확도 향상 PR이 아닌 전달 경로 PR입니다.
- 같은 저장 OCR 30건에서 313항목을 JSON 직렬화/복원·BE 계약 검사로 비교했습니다. 전 항목 라벨·값·근거·상태 불변, 새 승격 0건입니다.
- 항목 상태: extracted 143 / needs_review 141 / not_found 19 / unreadable 10. 숫자 자체 null은 33(미확보 계열 23, 판독 불가 10)이며 확인 후보 일부와 겹칩니다.
- 고정 행·역할 근거 주석 170개: 확정 정답 53→53 / 확정 오답 0→0 / 정답 후보 40→40 / 오답 후보 0→0 / 판독 불가 8→8 / 평가 불가 69→69 / 미확보·실행 실패 0→0.
  170개에는 기존 출력 기반 회귀 주석이 포함돼 있어 독립 정답 170개 또는 전체 정확도라고 부르지 않습니다.
  원문 전체 항목의 정답 보장도 아닙니다. 새로운 양식 성능은 미측정입니다.
- 기존 J5 대상 detail 행 31→31, 원문 라벨·선택 금액 셀·근거 ID/기간 불변. 이는 후보 대상 수이며 실제 모델 호출 성공 수가 아닙니다.
- 새 J5 입력은 0개. 집계 제외 73 / 기존 대응 30 / 계약 미합의 81 / 원문 확인 85 / 금액 미확보 19 / 비용 외 역할 16 / 판독 불가 9.
  진단은 집계 제외가 먼저 적용되므로 원문 상태별 집계와 수가 다를 수 있습니다.
- 30건 후처리 약 0.56초, 새 OCR/LLM/Jev 호출 0. 파일 업로드 전체 시간과 섞지 않습니다.
- 가상 원본 PDF 2건: 실제 upload API → 실제 extract_for_review(auto, include_items) → PostgreSQL JSONB → HR 조회 → 실제 CommonDecisionRequest/prepare_item/decide → 고정 SDK 응답 저장 통과.
  수업료 원금 5,000,000/감면 1,000,000/실납입액 4,000,000, 다른 건 원금 2,900,000/감면 0/실납입액 2,900,000.
  J5는 각각 1행(수업료)만 받으며 집계는 제외됩니다. 직접지급 0원 보존, 문서 원문 불변. PDF 저장 텍스트 경로이므로 OCR 호출 0.
  테스트는 명시적 가상 정책 선택/HR fixture를 사용합니다. 실제 HR 증명이나 최종 지원액 검증, 외부 Jev 실호출, 클러스터 E2E 완료를 뜻하지 않습니다.
- 직접 실행: Backend 전체 1,290 passed(가상 실제 파일 2건 포함). Document AI main 738 tests OK. 최초의 저장 누락 실패 검사가 수정 후 통과했습니다.
- 8774 서버/로컬 overlay는 수정하지 않았습니다. 새 BE 분기 PR이 병합·배포되기 전에는 8774에 보이는 개선이 클러스터 BE에 들어갔다고 말할 수 없습니다.

## 재현 명령

BE 독립 checkout과 전용 테스트 DB에서 실행합니다. DB URL은 환경변수로만 설정하고 기존 운영 DB를 사용하지 않습니다.
BE 기본 dev/review 의존성과 document-ai ca067a8을 준비합니다(네트워크 모델 호출 불필요).

```sh
# Backend checkout. DOC_AI_PATH는 ca067a8 checkout의 절대 경로.
PYTHONPATH="$DOC_AI_PATH" python -m pytest -q tests/test_source_items.py tests/test_source_items_e2e.py tests/test_document_ai_extractor.py
PYTHONPATH="$DOC_AI_PATH" python -m scripts.compare_source_items --manifest "$PRIVATE_MANIFEST" --output "$NEW_PRIVATE_OUTPUT"
# 문서별 item_result before/after와 J5 원문 라벨/금액/근거 대조는 NEW_PRIVATE_OUTPUT/details.json
python "$DOC_AI_PATH/examples/evaluate_grounded_items_private.py" --targets "$PRIVATE_TARGETS" --before "$NEW_PRIVATE_OUTPUT/before.json" --after "$NEW_PRIVATE_OUTPUT/after.json" --output "$NEW_PRIVATE_SCORE_OUTPUT"
```

`PRIVATE_MANIFEST`의 형식은 replay 스크립트 설명에 정의합니다. 정답표는 평가기에만 전달하며 생산자와 BE 매핑 입력에 넣지 않습니다.
원본·OCR·정답·전체 결과 JSON은 Git 밖에 보관합니다. 현재 로컬 상세 결과는 프로젝트 `.secrets/item_backend_handoff_261202/`입니다.

## 반영 상태

| 구분 | 상태 |
|---|---|
| Document AI 생산자 | ca067a8 기존 opt-in 사용. 이번 변경은 계약 문서만 |
| Backend | 분리 작업 공간에 opt-in 저장/조회/대응 진단 구현, Draft PR 검토 대상 |
| 기존 J5 | 원 extraction.tables만 사용, 기존 계약 유지 |
| 새 원문 항목 J5 | 계약 미합의로 자동 연결 안 함 |
| main/클러스터 | 이번 변경 미반영, DB migration/소비자 합의 후 순차 적용 |
| 8774 | 변경 없음. 로컬 #173 overlay와 서비스 main을 구분 |

## Decision 소비자 리뷰 후 계약 검사 보완 (2026-12-02)

Backend #89의 리뷰에서 기간/라벨 근거가 달라도 기존 대응으로 표시되는 문제와 필수 키 누락을 허용하는 문제를 재현했다.
초기 11개 실패 검사를 추가하고 다음을 보완했다.

- `LEGACY_TARGET_CORRESPONDENCE`는 행 ID/원문 라벨/금액/역할/값 ID 외에 라벨 근거의 원본 행 소속과 원문 텍스트 대응을 검사한다.
- 행 납부월이 없으면 원 extraction의 추출 완료 학년도/학기/납부월과 비교하며, 해당 기간 근거 ID도 그 필드의 근거 범위 안에 있어야 한다.
- 행 납부월이 있으면 그 행의 실제 납부월 원문 ID를 요구한다. 문서 기간/학기와 행별 기간을 조용히 섞지 않는다.
- 필수 envelope/item/calculation/period 키와 타입·nullable·enum을 검사한다. 누락/잘못된 타입을 보정하지 않고 거부한다.
- item.category: tuition/student_fee/other/scholarship/loan/role_unconfirmed.
- item.amount_state: present/zero/unavailable/unreadable/blank/conflict.
- period.source: row/document/unknown/derived_from_row_month/document_term. academic_year는 null 또는1900~2100 정수,
  semester는 null 또는1/2 정수, payment_month는 null 또는YYYY-MM이다.
- zone은 null 또는 zone_id/role/bbox 객체. breakdown_status는 not_applicable/not_available,
  aggregation은 not_automatically_summed다. 계산식은 sum/subtract, 원 관측과 별도다.
- 어댑터와 워커가 +items-v1 접미사 상수를 공유한다. 기존 버전 문자열/캐시 결과는 바꾸지 않는다.

이는 전달 구조/기존 근거의 대응 검사이며 #173의 독립 기하·역할 증명이나 새 J5 target 채택이 아니다.
재평가에서도 생산자313항목/상태/원값/근거는 불변이고 기존 J5 대상은31→31이다.
소비자가 승인/동의한 것은 기본 off/분리 저장/기존 J5 유지 방향이며, 새 target의 실행 계약은 아직 합의 전이다.

### 기간 근거 일부 누락 후속 (#88, 2026-12-03)

문서의 학년도·학기·납부월 값을 비교할 때는 각 추출 완료 필드의 원문 근거가 항목의
`period.evidence_refs`에 모두 포함되어야 기존 J5 대응으로 표시한다. 값이 같아도 학기 등
일부 필드의 근거가 빠지거나 원 필드의 근거 자체가 비어 있으면 `CONTRACT_PENDING`으로 남긴다.
같은 원문 한 줄이 여러 기간 필드를 함께 뒷받침하는 경우는 그대로 수용한다.
행 납부월에서 학년도·학기를 파생하는 기존 경로는 해당 행의 납부월 근거로 판단한다.
이번 보완은 HR 대응 진단의 범위이며 원본·항목 상태·J5 호출·지원액 계산은 변경하지 않는다.
