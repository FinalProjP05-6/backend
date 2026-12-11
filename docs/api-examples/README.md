# `GET /claims/{id}` 응답 예시

실제 API 응답을 `scripts/capture_api_examples.py`로 저장한 파일입니다. 손으로 쓰지 않았습니다. 입력은 모두 가상 문서입니다(document-ai `examples/generate_sample.py`).

| 파일 | `screen_status` | 화면 | 만든 방법 (11/13) |
|---|---|---|---|
| `claim-processing.json` | `processing` | 시스템 처리 중 | 실제 OCR(document-ai main `4d0e2cf`), 텍스트 PDF 업로드 직후 |
| `claim-hr-review.json` | `hr_review` | HR 확인 필요 (판독 완료) | 실제 OCR, 텍스트 PDF |
| `claim-reupload-candidate.json` | `reupload_candidate` | 파일 보완 요청 후보 | **목업 추출기** (11/11, 다시 저장 안 함). 실제 OCR에서는 이 화면이 나오지 않음 (아래). 목업 데이터는 `4d0e2cf`의 `docs/examples`와 같음 |
| `claim-system-failed.json` | `system_failed` | 시스템 실패 | 실제 OCR, 3000×4000(12MP) PNG (`IMAGE_TOO_LARGE`, `category: input`, 재시도 안 함) |
| `claim-policy-check-completed.json` | `hr_review` | HR 확인 필요 (규정 검사 완료) | 11/17. 실제 OCR(`4d0e2cf`) + review-worker(연동 예제 정책 `TUITION-INTEGRATION-v1-draft`, Decision 목업, 가상 fixture). 입력은 `scripts/make_synthetic_payment_table.py`의 가상 실납입액 표. `--policy-check`로 저장 ([docs/review-worker.md](../review-worker.md)) |

- 위의 11/13 파일 4개는 review-worker 이전에 저장한 것이라 `documents[].policy_check`가 없습니다. 지금 응답에는 이 키가 있습니다. `documents[].superseded`(#60)도 같은 이유로 예시 파일에는 없습니다.

- 11/13 `4f8af6f` → `4d0e2cf`로 다시 저장. 응답 구조(키)는 바뀌지 않았고 값만 바뀜:
  - `reading.document_ai_version`: `4d0e2cf…`
  - 필드의 정규화 버전 `normalize-20261110-v2-draft` → `v3-draft`(연도 1900~2100 범위 검사 추가)
- 파일이 손상된 PDF·PNG·JPEG는 대부분 이 화면까지 오지 않고 업로드 API가 422 `INVALID_DOCUMENT`로 거절합니다(문서·작업 등록 안 됨). 압축 데이터(IDAT)만 깨진 PNG는 업로드 검사를 통과하고, document-ai가 `INVALID_DOCUMENT`(`category: input`, 재시도 안 함)로 실패해 `system_failed`가 됩니다(11/13 확인).
- `reupload_candidate`는 document-ai가 followup `reject_and_request_reupload`를 낼 때만 나옵니다. 11/12 합의로 BE는 `document_quality`를 넘기지 않으므로 실제 OCR에서는 나오지 않고, 보완 요청은 HR이 확정합니다([docs/real-ocr.md](../real-ocr.md)). 화면 상태 값은 남겨 둡니다.

## 시연용 역할 헤더 (#60) — FE 공유 필요

12/2 시연용이다. 첫 화면에서 가상 신청자/HR을 고르면 FE가 요청마다 아래 헤더를 붙이고, BE는 그 값으로 역할별 동작만 나눈다(11/27 팀 합의). **헤더는 누구나 바꿀 수 있어 사용자를 확인하지 않는다.** 정식 로그인은 시연 후 과제다. 헤더 이름은 `app/api/demo_actor.py`의 상수 한 곳에 있다.

| 헤더 | 값 |
|---|---|
| `X-Demo-Role` | `employee`, `hr`, `policy_admin` 중 하나 (소문자 그대로). `policy_admin`은 규정 편집만 한다(#120) |
| `X-Demo-User` | 가상 사용자 ID, 영문·숫자·`._-` 1~64자(예: `1001`). employee는 필수, hr은 선택(결정자 이름으로 쓴다). 브라우저는 헤더에 한글을 넣지 못하므로 한글 이름은 결정 본문의 `decided_by`로 보낸다 |

| API | employee | hr |
|---|---|---|
| `POST /claims` | 허용. `X-Demo-User`를 신청자로 저장 | 403 |
| `POST /claims/{id}/documents` | 본인 신청만 | 403 |
| `GET /claims/{id}` | 본인 신청만 | 허용 |
| `GET /claims` | 본인 신청만("내 신청 내역") | 전체 |
| `GET /claims/{id}/documents/{doc}/file` | 본인 신청만 | 허용 |
| `POST /claims/{id}/decisions` | 403 | 허용. 본문 `decided_by`가 없으면 `X-Demo-User` |
| `POST /claims/{id}/documents/{doc}/corrections`, `GET .../review-history` (#138) | 403 | 허용. 본문 `corrected_by`가 없으면 `X-Demo-User` |
| `GET·POST /policies/...` (#120) | 403 | 허용 (`policy_admin`도 허용, 신청 API는 403) |
| `GET /me` (#140) | 본인(`X-Demo-User`로 찾음) | 403 |
| `GET /employees/{no}`, `GET /employees/{no}/benefit-history` (#140) | 403 | 허용 |
| `GET /claims/{id}/verification` (#140) | 본인 신청만 | 허용 |
| `GET /health` | 헤더 불필요 | 헤더 불필요 |

- 헤더가 없거나 값이 틀리면 401 `DEMO_ROLE_REQUIRED`, 역할은 맞지만 그 역할로 할 수 없는 요청이면 403 `DEMO_ROLE_FORBIDDEN`. 본문은 다른 오류와 같은 `{"detail": {"code", "message"}}`다.
- 다른 신청자의 신청은 403이 아니라 없는 신청과 같은 404다(있는지 드러내지 않는다).
- 신청자 ID(`applicant_id`, 시연용 `X-Demo-User` 값)는 `GET /claims`·`GET /claims/{id}` 응답에 나온다(#70). 사번이 아니라 시연용 ID다. #60 이전에 만든 신청은 `null`이라 employee 화면에는 보이지 않고 HR 화면에만 보인다.
- 설정 `DEMO_ROLE_CHECK`(기본 `true`). `false`면 헤더 없이 전부 열린다(로컬 개발·기존 테스트용).
- 헤더 값은 로그에 남기지 않는다.

FE 예시(모든 API 호출을 거치는 `src/common/api/client.js`의 `request`에 한 번 붙인다):

```js
fetch(`/api${path}`, { ...options, headers: { ...options.headers, 'X-Demo-Role': role, 'X-Demo-User': userId } })
```

## 신청 만들기 (`POST /claims`, #50)

신청 내용을 JSON으로 보내면 `claims.application`에 그대로 저장한다. 수정 API는 없다(고칠 때는 새 신청). 본문 없이 보내면 신청 내용 없는 신청이 만들어진다(기존 호출 호환).

```json
POST /claims
{ "program_code": "TUITION", "beneficiary": "child", "student_name": "홍길동",
  "academic_year": 2026, "semester": "2", "requested_amount": 2630750 }
→ 201 { "id": 12, "status": "submitted" }
```

| 필드 | 값 |
|---|---|
| `program_code` | `TUITION` |
| `beneficiary` | `self`(직원 본인) / `child`(자녀) |
| `student_name` | 1~50자 |
| `academic_year` | 2000~2100 |
| `semester` | `"1"`, `"2"`, `"summer"`, `"winter"` |
| `requested_amount` | 0 이상 정수(원). review-worker가 신청 금액으로 쓴다(`source: application`) |

모르는 필드, 문자열 숫자, 범위 밖 값은 422로 거절한다. 그 뒤 `POST /claims/{id}/documents`로 파일을 올린다.

자동차등록증(차량 보유 비과세 확인)은 지원 종류만 보낸다: `{ "program_code": "VEHICLE" }`. 소유자·차량번호·날짜는 문서에서 읽고, 다른 필드는 422다. `application`은 `{}`로 저장된다. 차량 문서는 document-ai `vehicle_registration` 시나리오로 읽고(서버가 고른다), 자동차등록증 정책(#127, `VH-DESIGN-20261207-v1-draft`, 프로젝트 설계)으로 규정 검사를 한다. 결과는 `documents[].policy_check`(`outcome`: `recognized`·`not_recognized`·`resubmit`·`hr_review`)로 오고, `policy_amount`는 늘 `null`이다. 조건과 판정은 [review-worker 문서](../review-worker.md#자동차등록증vehicle-검수-127)에 있다. `reading.fields`는 document-ai 차량 계약(`document-vehicle-review-v2-draft`)의 필드를 그대로 준다(`owner_name`의 `observed_owners`·`name_completeness`·`reason_codes`, 확인 후보 상태 포함). 소유자 대조(C2·C4)는 정책이 하되 권고일 뿐이고, 비과세 대상인지는 HR이 결정한다. 지급 금액이 없으므로 HR 승인은 `approved_amount` 없이 한다(`{ "decision": "approved" }`, 사유 선택).

진료비 계산서·영수증(의료비)은 신청 금액만 보낸다: `{ "program_code": "MEDICAL", "requested_amount": 70000 }`. 의료기관·환자·진료일·금액은 문서에서 읽고, 다른 필드는 422다. 문서는 document-ai `medical` 시나리오로 읽고(서버가 고른다), 의료비 정책(#153, `MED-DESIGN-20261209-v1-draft`, 프로젝트 설계)으로 규정 검사를 한다(문서 종류·환자명과 진료일·환자가 HR 가구인지·납부 여부). 결과는 `documents[].policy_check`로 오고, 정책은 금액을 계산하지 않아 `policy_amount`는 늘 `null`이다. 조건은 [review-worker 문서](../review-worker.md#의료비-검수-153)에 있다. `reading.fields`는 document-ai 의료비 계약(`document-medical-review-v1-draft`)의 8개 필드(`provider_name`, `patient_name`, `service_start_date`, `gross_medical_amount`, `insurer_burden_amount`, `patient_burden_amount`, `noncovered_amount`, `paid_amount`)를 그대로 준다. 영수증이 여러 장이면 값은 `null`/`needs_review`이고 각 영수증의 값은 `candidates[]`에 남는다(같은 금액이어도 합치지 않음). `followup.action`은 `hr_review` 또는 `none`(모든 필드 판독)이며 어느 쪽이든 HR이 결정한다. 승인 금액은 `requested_amount`를 넘을 수 없고, 비교할 규정 금액이 없으므로 승인에도 사유가 필요하다. 어느 금액을 지원하는지는 판단하지 않는다.

두 종류 모두 판독이 `hr_review`·`none`으로 끝나면 규정 검사를 기다리지 않고 `screen_status=hr_review`로 보인다. 검사가 진행 중이거나 실패했는지는 `screen_status`가 아니라 `documents[].policy_check.status`로 본다(학자금의 `ready_for_policy_check`만 검사를 기다린다, `app/claim_status.py`).

## HR 신청 목록 (`GET /claims`, #52)

최근 신청부터. HR은 전체, 신청자는 본인 신청만 본다(시연용 역할 헤더, 위 절). 한 페이지는 `before_id`보다 작은 신청 `limit`개(기본 50, 최대 100)를 보고 그중 `screen_status`가 맞는 것만 돌려준다. 그래서 거른 페이지는 `limit`보다 짧을 수 있고, `next_before_id`로 이어서 본다(null이면 끝).

`program_code=TUITION|MEDICAL|VEHICLE`(#170)로 지원 종류를 거를 수 있다. 이 필터는 저장된 값이라 조회에서 바로 걸러, 다른 종류 신청 때문에 페이지가 짧아지지 않는다(`screen_status`와 함께 쓰면 `screen_status` 쪽만 페이지를 줄인다). 신청 내용 없이 만든 신청(`program_code` null)은 학자금으로 본다. 다른 값은 422다.

```json
GET /claims?screen_status=hr_review&limit=50
{ "items": [{ "id": 12, "created_at": "...", "applicant_id": "1001", "program_code": "TUITION",
              "application": { "beneficiary": "child", "student_name": "홍길동", "academic_year": 2026,
                               "semester": "2", "requested_amount": 2630750 },
              "screen_status": "hr_review", "policy_check": { "status": "completed" }, "policy_amount": 2630750,
              "hr_decision": { "status": "pending" },
              "documents": [{ "id": 31, "original_filename": "납입증명서.pdf", "screen_status": "hr_review",
                              "superseded": false,
                              "policy_check": { "status": "completed", "calculation_status": "calculated",
                                                "result_code": "NORMAL", "amount": 2630750,
                                                "eligible_amount": 2630750, "reasons": [] } }] }],
  "next_before_id": null }
```

- `documents[].policy_check`(#70): 규정 검사가 끝난 문서는 요약(`status`, `calculation_status`, `result_code`, `amount`, `eligible_amount`, `candidate_amount`, `reasons`)이 오고, 진행 중·실패면 상세와 같은 진행 상태(`pending`/`running`/`failed` + `job_id` 등), 아직 없거나 진행 안 함이면 `{"status": "pending"}`/`{"status": "not_available"}`이다. 조건별 결과·항목·입력 같은 전체 결과는 `GET /claims/{id}`에 있다.
- 문서 요약의 서류 종류·문제 칸·검토 사유(#108): `documents[].document_type`은 판독이 끝난 문서의 document-ai 서류 종류(모르면 `"unknown"`, 판독 전 `null`)이다. `documents[].attention_fields`는 판독이 확정하지 못한 칸 `[{field, status}]`이고 status는 `needs_review`·`conflict`·`unreadable`·`not_found`이다(`not_present`·`not_in_template`는 문제 칸이 아니다). 규정 검사가 끝난 문서의 `policy_check.review_codes`(목록 요약과 상세 `GET /claims/{id}`의 `documents[].policy_check` 둘 다)는 HR이 볼 이유를 고정 순서의 코드로 준다: `POLICY_VIOLATION`(fail 조건), `DOC_TYPE_UNKNOWN`(서류 종류 미인식), `APPLICATION_MISMATCH`(신청 학기·학년도 또는 학교 명부와 대조 확인 필요), `AMOUNT_MISMATCH`(금액 대조 불일치), `AMOUNT_UNREADABLE`(금액 확정 불가), `FIELD_UNREADABLE`(필수 칸 확정 불가), `AI_PENDING`(Jev 판단 보류·호출 오류), `OTHER_REVIEW`(그 밖의 확인 필요 조건). 빈 목록이면 볼 이유가 없다는 뜻이다. 코드는 조건 결과 요약일 뿐 판정·금액을 바꾸지 않는다(`app/api/review_codes.py`).
- `policy_amount`(#70, 목록·상세 둘 다): 결정 API가 승인 금액과 비교하는 신청 단위 규정 금액이다. 유효 문서가 1개이고 그 계산이 `calculated`일 때만 그 금액, 아니면 `null`이다(문서가 여럿이면 합산하지 않는다). 이 값과 다른 금액으로 승인하면 사유가 필요하다.

## 서류 원본 (`GET /claims/{claim_id}/documents/{document_id}/file`, #52)

올린 파일을 그대로 내려준다(`Content-Disposition: inline`이라 브라우저가 PDF·이미지를 바로 연다). `Content-Type`은 업로드 때 브라우저가 보낸 값이 아니라 파일 내용으로 정한다(`application/pdf`, `image/png`, `image/jpeg`). 다른 신청의 문서 ID는 404, 저장소에 원본이 없으면 404 `STORED_FILE_MISSING`, 제출 당시와 내용이 다르면 500 `STORED_FILE_MISMATCH`.

> 신청자는 본인 신청의 원본만, HR은 전부 볼 수 있다(시연용 역할 헤더, 위 절). 정식 로그인 전까지 시연은 캠퍼스 IP에서만 열린 상태로 한다.

## HR 결정 (`POST /claims/{id}/decisions`, #54)

결정은 덮어쓰지 않고 쌓는다. `GET /claims/{id}`의 `hr_decision`은 마지막 결정, `decisions`는 전체 이력(오래된 것부터)이다.

```json
POST /claims/12/decisions
{ "decision": "approved", "approved_amount": 3000000, "decided_by": "HR 담당자" }
→ 201 { "id": 5, "claim_id": 12, "decision": "approved", "approved_amount": 3000000, "reason": null,
        "decided_by": "HR 담당자", "created_at": "...",
        "basis": { "screen_status": "hr_review",
                   "documents": [{ "document_id": 31, "screen_status": "hr_review", "policy_check_status": "completed",
                                   "review_result_id": 7, "calculation_status": "calculated", "amount": 3000000,
                                   "eligible_amount": 3000000, "policy": { "policy_version": "...", ... } }] } }
```

| `decision` | 의미 | 규칙 | 결정 뒤 `screen_status` |
|---|---|---|---|
| `approved` | 승인 (최종) | `approved_amount` 필수, 신청 금액 이하. 규정 검사 금액과 다르면 `reason` 필수. 지급 금액이 없는 지원 종류(차량 `VEHICLE`)는 금액 없이 승인하고, 금액을 넣으면 422 `APPROVED_AMOUNT_NOT_ALLOWED`(사유는 선택). 증빙이 있고 처리 중인 증빙이 없어야 함 | `approved`. 이후 결정·서류 업로드는 409 `CLAIM_CLOSED` |
| `rejected` | 반려 (최종) | `reason` 필수 | `rejected`. 이후 결정·서류 업로드는 409 `CLAIM_CLOSED` |
| `supplement_requested` | 보완 요청 | `reason` 필수(신청자에게 보여 줄 내용). 이후 다시 결정 가능 | `supplement_requested`. 이 결정 뒤에 서류를 다시 올리면 새 서류의 상태로 돌아감(`processing` → `hr_review`) |
| `policy_inquiry` | 규정 문의 | `reason` 필수. 신청자에게는 아무것도 결정되지 않은 상태 | 그대로(`hr_review` 등) |

- **보완 요청 뒤 올린 서류가 이전 서류를 대신한다.** 보완 요청 뒤에 서류가 올라오면 그 요청 전에 올린 서류는 `superseded: true`가 되고, 신청의 `screen_status`·`policy_check`, 승인 때 비교하는 규정 검사 금액, 결정 `basis`는 그 뒤에 올린 서류들만으로 계산한다.
  - 화면 상태는 새 서류가 처리 중이면 `processing`, 검수가 끝나면 `hr_review`다. 이전 서류가 `reupload_candidate`·`system_failed`였어도 남지 않는다.
  - 대신된 서류도 `documents[]`에 그대로 있다(제출본은 지우지 않는다). 화면은 `superseded`로 흐리게 보이거나 접으면 된다.
  - `decisions`·`hr_decision`은 그대로 보완 요청을 보여 주고, HR은 다시 결정한다. 다시 보완 요청을 하거나 규정 문의를 해도 이미 대신된 서류는 되살아나지 않는다.
  - 보완 요청이 없으면 서류를 여러 개 올려도 전부 유효하다(`superseded: false`).
- 최종 결정(승인·반려) 뒤에는 409 `CLAIM_CLOSED`. 신청 행을 잠그고 검사·저장하므로 두 화면에서 동시에 결정해도 하나만 저장된다.
- 서류 업로드(`POST /claims/{id}/documents`)도 최종 결정 뒤에는 409 `CLAIM_CLOSED`다. 파일을 받기 전에 한 번, 파일을 저장한 뒤 문서를 등록할 때 신청 행을 잠그고 한 번 더 확인한다. 그 사이 닫혔으면 저장한 파일을 지우고 409를 준다. 그래서 업로드와 승인이 동시에 오면 하나만 성공한다(업로드가 먼저면 승인은 409 `REVIEW_IN_PROGRESS`). 보완 요청·규정 문의 뒤에는 올릴 수 있다.
- 오류 코드: `APPROVED_AMOUNT_REQUIRED`, `APPROVED_AMOUNT_NOT_ALLOWED`, `APPROVED_AMOUNT_EXCEEDS_REQUEST`, `DECISION_REASON_REQUIRED`(422), `NO_DOCUMENTS`, `REVIEW_IN_PROGRESS`, `CLAIM_CLOSED`(409). 업로드: `CLAIM_CLOSED`(409, 최종 결정 뒤).
- 승인 때 비교하는 규정 검사 금액은 유효 문서(`superseded`가 아닌 문서)가 1개이고 그 문서가 `calculated`일 때만 그 금액이다. 유효 문서가 2개 이상이면 합산하지 않고 미확정으로 본다(같은 납부 건의 증명서·영수증이 각각 계산돼 중복 합산되므로). 그래서 문서가 여럿인 신청의 승인에는 `reason`이 필요하다.
- `basis`는 결정 당시의 규정 검사 결과를 문서별로 고정한 것이다. 나중에 재검수가 돌아도 이 결정이 무엇을 보고 내려졌는지 바뀌지 않는다.
- `decided_by`는 화면이 보내는 이름표일 뿐 확인된 값이 아니다. 본문에 없으면 시연용 역할 헤더의 `X-Demo-User`를 쓴다(#60).

## HR 판독 수정과 재검사 (`/claims/{id}/documents/{doc}/corrections`, #138) — FE 공유 필요

HR이 판독 표에서 값을 고치거나(수정) 확인 필요 값을 맞다고 확인하면(✓ 맞음), 그 값으로 **규정 검사와 Jev 판단을 다시 돌린다**. 판독 결과(`reading`)는 고치지 않는다. 수정은 새 행으로 쌓이고, review-worker가 판독 값 위에 얹어 검사한다.

```json
POST /claims/12/documents/31/corrections
{ "fields": { "paid_amount": 3000000, "payment_date": "2026-08-25" }, "corrected_by": "HR 담당자" }
→ 201 { "id": 4, "fields": { "paid_amount": 3000000, "payment_date": "2026-08-25" },
        "changes": [{ "field": "paid_amount", "before": 3000000, "after": 3000000, "action": "confirmed" },
                    { "field": "payment_date", "before": "2026-08-24", "after": "2026-08-25", "action": "corrected" }],
        "created_by": "HR 담당자", "created_at": "...", "review_job_id": 57 }
```

- `fields`: `reading.fields`의 칸 이름과 값. 값은 칸의 `value_type`에 맞춘다: `money`·`year`는 정수(원 단위, 쉼표 없이), `semester`는 1~4 정수, `date`는 `YYYY-MM-DD`, 그 밖(text, name, school_name)은 200자 이하 문자열. **`null`은 그 칸의 수정을 취소**하고 판독 값으로 되돌린다.
- 수정은 누적된다. 응답과 `GET /claims/{id}`의 `documents[].correction.fields`는 지금까지 고친 칸 전체, `changes`는 이번에 바뀐 것만(`corrected` 수정 / `confirmed` 판독 값 그대로 확인 / `reverted` 취소)이다.
- 저장과 같은 트랜잭션에서 규정 검사 작업이 다시 등록된다. 그동안 `documents[].policy_check.status`는 `pending` → `running` → `completed`이고, 보통 몇 초 안에 끝난다. 화면은 1~2초 간격으로 `GET /claims/{id}`를 다시 불러 `policy_check.job_id == review_job_id`가 되고 `completed`면 새 결과를 보여 주면 된다.
- 재검사가 끝나기 전에는 승인이 409 `REVIEW_IN_PROGRESS`다(고친 값으로 계산되기 전 결과로 승인되지 않게). 재검사가 실패하면 409 `CORRECTION_REVIEW_FAILED`다. 값을 다시 저장하거나 수정을 취소(`null`)하면 다시 검사한다.
- 판독이 재업로드 권고(`followup.action: reject_and_request_reupload`)인 서류는 값을 고쳐도 Jev 판단을 다시 받지 않으므로 409 `DOCUMENT_REUPLOAD_REQUIRED`다. 보완 요청을 쓴다.
- 신청자 조회(`X-Demo-Role: employee`)의 `documents[].correction`에는 HR 대조 전용 칸(차량 소유자·공동소유자 생년월일)이 빠진다. 남는 칸이 없으면 `null`이다.
- 같은 값으로 다시 고치면 작업 없이 409 `CORRECTION_NO_CHANGE`. 고친 칸을 모두 취소하면 원래 판독 결과로 계산했던 결과를 다시 쓴다(`policy_check.reused: true`, Jev를 다시 부르지 않음).
- 결정 `basis.documents[].correction_id`에 승인 당시 반영된 수정이 남는다.
- **Jev 판단 범위**: 재검사는 규칙(Rule Engine)과 Jev 조건을 모두 HR 값을 얹은 판독으로 다시 실행한다. 정정은 검토 값만 바꾸고 원문 근거는 그대로라, 외부 전송 승인·검토 문맥은 정정 전 판독의 것을 그대로 찾는다(decision-ai #101). 외부로 나가는 원문 범위는 승인된 그대로다.
  - **고정 버전 decision-ai `328157b`(#102) 기준**: 최초 추출값이 확정이었고 근거 연결·값 타입이 같은 정정은, 판단 발췌에 그 칸의 원문 줄을 넣고(외부 전송 승인 범위 안에서만) Jev에 HR 값을 OCR 값과 구분해(`source: hr_correction`, `ocr_value`) 보낸다. 대상은 납입 상태(금액·학년도·학기·납부일), 정규 학기(학년도·학기), 장학금 분류(장학금 두 칸·학년도·학기)다. 학교명·과정 구분처럼 Decision AI가 HR 값을 받지 않는 칸은 고친 칸의 줄을 필드 근거로 넣지 않는다. 원래 확인 필요였던 값을 채운 경우는 판단 문맥에서 빠진다.
  - 이 발췌 선택은 문서 단위 외부 전송 승인에서 발췌를 만드는 경로(업로드 신청)에 해당한다. 조건별로 검토해 저장한 문맥이 있으면 그 근거 목록을 그대로 쓰므로, 고친 칸의 줄이 그 문맥에 이미 있어야 HR 값이 함께 간다.
  - HR이 실납입액을 0원 이하로 고치면 원문에 완료 문구가 있어도 납입 상태(`payment_status`)를 `paid`로 확정하지 않고 보류한다(`HR_CORRECTED_AMOUNT_NOT_PAID`). 학년도·학기를 고친 경우도 원문 납부 근거로 `paid`를 확정하지 않는다(`HR_CORRECTED_TERM_UNVERIFIED`).
  - 항목 분류는 행의 OCR 금액을 쓰므로, 고친 칸이 그 행과 연결되면 보류된다.
  - 고친 값이 원문의 다른 값과 맞지 않으면 규칙이 확인 필요로 남긴다. 예: 실납입액만 고치면 원문 항목 합계와 달라 `amount_match`가 `review`, 결과는 `undetermined`.
  - 화면에서는 `policy_check.inputs[*].value.method == "hr_correction"`인 입력을 "HR 수정"으로 구분해 보여 준다.
- 표(상세 행) 셀과 문서 종류는 고칠 수 없다. 규정 검사가 없는 지원 종류(의료비)는 409 `POLICY_CHECK_NOT_AVAILABLE`.
- 오류 코드: `CORRECTION_EMPTY`, `CORRECTION_TOO_MANY`, `CORRECTION_FIELD_UNKNOWN`, `CORRECTION_VALUE_INVALID`(422), `CORRECTION_NO_CHANGE`, `READING_NOT_READY`, `DOCUMENT_SUPERSEDED`, `DOCUMENT_REUPLOAD_REQUIRED`, `POLICY_CHECK_NOT_AVAILABLE`, `CLAIM_CLOSED`(409), 승인 시 `REVIEW_IN_PROGRESS`·`CORRECTION_REVIEW_FAILED`(409), `DOCUMENT_NOT_FOUND`(404).

**검수 이력** `GET /claims/12/documents/31/review-history` (HR): 원래 판독으로 한 검사, 그다음 수정마다 그 수정으로 한 검사를 오래된 순서로 준다. 지난 결과도 지우지 않는다.

```json
{ "document_id": 31, "reading_result_id": 20,
  "runs": [ { "correction": null, "job_id": 40, "status": "completed", "calculation_status": "undetermined", "amount": null,
              "conditions": [{ "condition_id": "amount_match", "status": "review" }, ...], ... },
            { "correction": { "id": 4, "changes": [...], ... }, "job_id": 57, "status": "completed",
              "calculation_status": "calculated", "amount": 3000000, ... } ] }
```

## 인사 정보와 신청 단계 확인 (#140)

직원·가족·지급 이력은 인사 마스터(myHR)의 사본이다. 지금은 **가상 시드**(`source: demo_seed`, FE 시연 사용자 1001·1002·9001과 같은 사람·자녀)로 채워 두고, 넣거나 고치는 API는 없다. 주민번호는 저장하지 않는다(이름 + 생년월일로 대조).

- `POST /claims` 때 **① 신청 단계 확인**을 한다. 막지는 않고 결과만 남긴다(최종 판단은 HR).
  - `employee_registered`: `X-Demo-User`가 인사 정보에 있는지
  - `employee_eligible`: 재직 중인지(학자금은 재직 임원·정사원)
  - `beneficiary_registered`(학자금): 자녀 신청이면 입력한 학생 이름이 등록 자녀 중 한 명과 같은지(띄어쓰기만 무시), 본인 신청이면 직원 이름과 같은지
  - `applied_by_deadline`(#171): HR이 그 지원 종류의 신청 마감일을 정해 둔 경우에만. 마감일 당일(KST)까지는 `passed`, 지나면 `needs_review`(신청은 받는다)
- `GET /claims/{id}/verification` → `{ "status": "passed" | "needs_review" | "not_available", "employee_registered", "beneficiary_registered", "verifications": [{ "stage": "application", "status", "checks": [{ "check", "status", "reason" }] }] }`. 기록에는 이름·생년월일이 없고 코드·상태·사유만 있다. 역할 헤더 없이 만든 신청은 `not_available`.
- 학자금 승인 때 지급 이력(`benefit_history`)에 한 줄이 같은 트랜잭션에서 추가된다. 다음 신청의 학기 수(사규 제16조)가 여기서 나온다.
  - 같은 직원의 등록 자녀에 같은 학년도·학기의 학자금 이력이 이미 있으면 승인 요청은 409 `DUPLICATE_TUITION_APPROVAL`이다. 기존 지급 이력과 서비스 승인 이력을 모두 확인한다. 반려된 신청은 지급 이력을 남기지 않아 다시 신청해 승인받을 수 있다.
  - 신청 단계에서 대상 자녀가 정해지지 않은 신청(`beneficiary_registered: false`)은 승인 요청에 `beneficiary_id`(신청자의 등록 자녀 id, `GET /employees/{no}`의 `family[].id`)를 넣어 HR이 지정할 수 있다. 다른 사람의 자녀면 422 `BENEFICIARY_INVALID`.
  - 지정 없이 승인하면 자녀 미지정 행으로 남고 `benefit-history`의 `unassigned_tuition_terms`로 따로 센다. 계절학기(`summer`·`winter`)는 학기 수에 넣지 않는다.
- `GET /me`(신청자): 내 정보와 가족 목록. 신청 화면에서 대상을 고르는 용도라 생년월일은 연도만 준다. 가족마다 지금까지 받은 학자금 정규 학기 수(`family[].tuition_terms`, 서비스 이전 지급분 포함·계절학기 제외)와 자녀 미지정 학기 수(`unassigned_tuition_terms`)를 준다(#173, 직원 홈 '우리 자녀' 카드의 "지금까지 N번"). 신청자는 `benefit-history`를 볼 수 없어 이 값을 쓴다. 학교·학년은 인사 정보에 없어 주지 않는다.
- `GET /employees/1001`, `GET /employees/1001/benefit-history`(HR): 전체 인사·가족 정보, 지급 이력과 자녀별 학자금 학기 수(`tuition_terms`).
- 아직 안 한 것(동결 후): ② 증빙의 이름·생년월일을 등록 대상과 대조, 규정 검사 입력(`hr.employee_status`, `history.*`)을 고정 입력에서 인사 정보로 교체, 신청 화면의 대상 선택을 가족 목록으로 바꾸기.

## 일정: 신청 마감일·급여 마감일·지급일 (`/schedule`, #171) — FE 공유 필요

HR이 화면에 보일 날짜를 정한다. 지금은 FE 코드(`CURRENT_TERM.deadline`)와 브라우저 저장소에만 있는 값을 BE로 옮기는 용도다(frontend #35 2단계).

| `kind` | 뜻 | `program_code` |
|---|---|---|
| `apply_deadline` | 직원 신청 마감일 | 필수 (`TUITION`·`MEDICAL`·`VEHICLE`) |
| `payroll_cutoff` | HR 급여 마감일 (#16: 신청 마감일과 따로) | 선택 (없으면 모든 종류) |
| `payment_date` | 지급일 | 선택 |

```json
GET /schedule            (직원·HR·규정 관리자)
{ "items": [{ "kind": "apply_deadline", "program_code": "TUITION", "due_date": "2026-12-11", "updated_at": "..." },
            { "kind": "payroll_cutoff", "program_code": null, "due_date": "2026-12-20", "updated_at": "..." }] }

PUT /schedule/apply_deadline   (HR)
{ "program_code": "TUITION", "due_date": "2026-12-18" }
→ 200 { "id": 3, "kind": "apply_deadline", "program_code": "TUITION", "due_date": "2026-12-18", "set_by": "9001", "created_at": "..." }

GET /schedule/history?kind=apply_deadline&program_code=TUITION   (HR, 최신순, limit 기본 100)
```

- 처음에는 `items: []`다(시드 없음). 없는 날짜는 FE 기본값을 그대로 쓰면 된다.
- 바꿀 때마다 한 줄이 쌓이고(누가·언제), `GET /schedule`은 각 (`kind`, `program_code`)의 최신 값만 준다. `"due_date": null`로 보내면 날짜를 지운다(`GET /schedule`에서 빠지고 이력에는 남는다).
- 마감 후 신청은 **막지 않는다**. 신청 단계 확인에 `applied_by_deadline: needs_review`로 남아 HR이 본다(위 절).
- 오류: `apply_deadline`에 `program_code`가 없으면 422 `PROGRAM_CODE_REQUIRED`. 모르는 `kind`·`program_code`·날짜 형식, 다른 필드는 422. 직원이 바꾸거나 이력을 보면 403.
- 어느 날짜가 사규에 정해져 있는지는 아직 확인하지 않았다. 서비스는 HR이 넣은 값을 그대로 저장한다.

## HR 달력 일정 (`/calendar/events`, #189) — FE 공유 필요

HR 대시보드 달력의 할 일·전달 일정(급여 반영 전달, 가족 자료 정비 요청, 직원 안내, 직원 요청 …)을 저장한다. HR 전용. 신청 마감일·급여 마감일·지급일은 위 `/schedule`에 있으니 달력은 **두 API를 합쳐** 그린다.

```json
GET /calendar/events?from=2026-12-01&to=2026-12-31            // 모든 지원 종류 (기간 최대 400일)
GET /calendar/events?from=2026-12-01&to=2026-12-31&program_code=VEHICLE   // 차량 + 공통 일정만
{ "items": [{ "id": 1, "event_date": "2026-12-08", "kind": "send", "status": "plan", "title": "12월 급여 반영",
              "program_code": null, "memo": null,
              "details": { "to": "급여 담당 (인사팀)", "period": "12/1~12/7", "short": "급여 반영" },
              "created_by": "9001", "updated_by": "9001", "created_at": "...", "updated_at": "..." }] }

POST /calendar/events          → 201 (위 항목 하나)
{ "event_date": "2026-12-18", "kind": "todo", "title": "학자금 지급일 · 결과 안내", "program_code": "TUITION", "memo": "..." }

PATCH /calendar/events/1       → 200   보낸 필드만 바뀐다
{ "status": "done", "details": { "last": "12/8 전달 완료" } }

DELETE /calendar/events/1      → 204   목록에서 빠진다(기록은 남는다)
```

- `kind`: `todo`(할 일) · `send`(전달). `status`: `todo` · `plan`(전달 예정) · `done`(기본 `todo`).
- `program_code` 없음(null) = 모든 지원 종류 공통. 목록에 `program_code`를 주지 않으면 **전체 일정**이 와서, 학자금 대시보드에서도 의료비·차량 일정을 같이 보여 줄 수 있다.
- `details`는 화면 전용 값(짧은 이름, 대상 기간 문구, 전달 대상, 직원 요청 정보 등)을 그대로 저장한다(JSON 8KB까지). 서버는 읽지 않는다.
- 처음에는 비어 있다(시드 없음). 지금 화면의 시연 일정은 화면에 두거나 HR이 등록하면 된다.
- 오류: 모르는 `kind`·`status`·`program_code`, 빈 제목, 다른 필드는 422. 기간이 거꾸로이거나 400일을 넘으면 422 `CALENDAR_RANGE_INVALID`. 지운 일정을 고치면 404 `CALENDAR_EVENT_NOT_FOUND`. 직원은 403.

## 규정 YAML 편집 (`/policies/{program_code}`, #120) — FE 공유 필요

HR·규정 관리자가 작성용(authoring) YAML을 고쳐 게시하면 **재배포 없이 다음 검수부터** 그 버전으로 검사·산정한다. 검사 연결(bindings)은 개발자 검토본을 그대로 쓰므로 고칠 수 있는 것은 authoring뿐이다.

> **시연 전용(PoC).** 역할은 클라이언트가 보내는 `X-Demo-Role` 헤더라 인증이 아니다. 그래서 게시·되돌리기는 `POLICY_EDIT_ENABLED=true`인 배포에서만 열리고(기본 꺼짐, 403 `POLICY_EDIT_DISABLED`), 조회·검증은 항상 된다. 서비스 게시본은 개발자 검토를 거치지 않았으므로 검수 결과의 `policy_ref`에 `source: "service_edit"`와 기준 이미지 정책 해시(`image_policy_sha256`)가 붙는다. 운영에는 인증된 관리자 권한이 필요하다.

| 요청 | 동작 |
|---|---|
| `GET /policies/TUITION` | 현재 규정. `source`: `database`(게시본) / `image`(이미지 기준 규정). `authoring_yaml` 원문, `history`(최신순, `current_image`: 지금 기준 규정에서 고친 버전인지), `edit_enabled`, `stale_published_version`(배포로 기준 규정이 바뀌어 적용되지 않는 예전 게시본), `last_review_policy`(가장 최근 검수가 실제로 쓴 규정) |
| `POST /policies/TUITION/validate` | 본문 `{"authoring_yaml": "..."}`. 저장하지 않고 검증만. `valid`, `policy_version`, `based_on`, `changed_fields`, `errors[{code, message}]`, `policy_sha256` |
| `POST /policies/TUITION` | 본문 `{"authoring_yaml": "...", "note": "바꾼 이유(선택)"}`. 통과하면 201로 새 버전을 저장하고 바로 활성화. 막히면 422 `POLICY_REFUSED`(`detail.errors`) |
| `POST /policies/TUITION/versions/{policy_version}/activate` | 되돌리기. 이전 게시 버전을 다시 활성화. 이미지 기준 규정의 버전명을 주면 게시본을 모두 내리고 기준 규정으로 돌아간다. 없는 버전 404, 예전 기준 규정에서 고친 버전 409 `POLICY_BASE_CHANGED` |

- 고친 규정에는 **새 `policy_version` 이름**이 필요하다(기준 규정·이전 게시본과 같으면 `POLICY_VERSION_EXISTS`). `program_code`는 경로와 같아야 한다. 256KB 이하.
- 검증 범위: 조건 id·입력·참조가 개발자 검토 bindings로 그대로 해석돼야 통과한다. 수치·문구·상태값과 지원/제외 항목 목록·비교값 변경은 허용되고(이 PoC의 편집 범위), 조건 추가·삭제나 입력 이름 변경은 막힌다.
- 배포로 기준 규정(이미지 정책)이 바뀌면 예전 기준에서 고친 게시본은 적용되지 않는다(워커가 건너뛰고 조회는 `source: image`). 새 기준에서 다시 고쳐 게시한다.
- 이미 끝난 검수 결과는 그때의 규정 버전·해시(`policy_ref`)를 그대로 갖는다.
- 편집 기준 파일이 설정되지 않은 지원 종류는 404 `POLICY_NOT_CONFIGURED`.

```bash
curl -s -H 'X-Demo-Role: policy_admin' -H 'X-Demo-User: admin-1' $API/policies/TUITION | jq '.policy_version, .source, .edit_enabled'
jq -Rs '{authoring_yaml: .}' edited.yaml | curl -s -X POST -H 'Content-Type: application/json' \
  -H 'X-Demo-Role: policy_admin' -H 'X-Demo-User: admin-1' -d @- $API/policies/TUITION/validate | jq '.valid, .errors'
```

## 구조

```
{
  id, created_at,
  applicant_id,                  // 시연용 신청자 ID(X-Demo-User, #70). #60 이전 신청은 null
  program_code, application,     // 신청 내용(#50). 본문 없이 만든 신청은 둘 다 null. 아래 예시 파일들은 #50 이전이라 이 키가 없다
  screen_status,                 // 화면 상태. FE는 이 값만으로 4가지 화면을 고른다
  documents: [{
    id, original_filename, size_bytes, created_at,
    screen_status,               // 문서별 화면 상태
    superseded,                  // 보완 요청 뒤 올린 서류로 대신됐으면 true. 신청 단위 계산에서 빠진다(#60)
    processing:   {status, job_id, attempt_count, max_attempts, updated_at, error},  // 시스템 처리 상태
    reading:      {status: "pending" | "not_available"} | {status: "completed", ...}, // 판독 결과
    authenticity: {status},      // 진위 확인: pending / not_available / document-ai 값(not_checked)
    policy_check: {status, ...}  // 규정 검사(review-worker): pending / running / failed / completed / not_available
  }],
  policy_check: {status},        // 문서들의 규정 검사 상태를 모은 값 (docs/review-worker.md)
  policy_amount,                 // 신청 단위 규정 금액(#70). 유효 문서 1개 + calculated일 때만, 아니면 null
  hr_decision:  {status}         // HR 결정: 아직 없음 → pending
}
```

- 아직 하지 않은 단계는 `null`이 아니라 `{"status": "pending"}`, 앞 단계가 실패해서 진행하지 않는 단계는 `{"status": "not_available"}`입니다.
- `processing.status`: `queued` / `retry_wait` / `running` / `succeeded` / `failed`. `error`는 `{code, category}`이고 `category`는 `input`(파일 문제) 또는 `system`입니다. 둘 다 화면에서는 시스템 실패이며 신청자 반려가 아닙니다. 재시도 대기 중에도 마지막 오류가 보입니다.
- `reading`(완료 시)의 `fields`, `followup`, `document_type`, `quality_status`, `issues`, `evidence`, `pages`, `tables`는 저장된 document-ai 결과를 그대로 옮깁니다. 상세/합계 행과 셀 근거를 포함하며 이름·금액 의미를 BE가 바꾸지 않습니다. 기존 mock 문서는 `tables: []`입니다.
  - `fields`는 review 결과(`document-review-v2-draft`)의 정규화된 필드입니다. `status`: `extracted`, `not_found`, `needs_review`, `conflict`, `unreadable`, `not_present`, `not_in_template`.
  - `followup.action`: `ready_for_policy_check` / `hr_review` / `reject_and_request_reupload`. 의료비는 `hr_review` / `none`.
  - `evidence[].bbox`는 document-ai가 렌더링한 페이지 이미지의 픽셀 좌표 `[left, top, right, bottom]`이고, 그 이미지 크기는 `pages[].width/height`입니다. PDF는 144 DPI(1190×1684 등)입니다. **PNG·JPEG는 업로드한 이미지 픽셀과 다릅니다**(1190×1684 PNG → 1785×2526). 화면에 그릴 때는 항상 `pages[].width/height` 기준으로 비율을 맞춥니다.
- `screen_status` 계산 규칙은 `app/claim_status.py`에 있습니다. 문서가 여러 개면 `system_failed` > `processing` > `reupload_candidate` > `hr_review` 순으로 우선합니다. 문서가 없으면 `no_documents`입니다.
