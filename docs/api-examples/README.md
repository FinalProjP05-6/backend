# `GET /claims/{id}` 응답 예시

실제 API 응답을 `scripts/capture_api_examples.py`로 저장한 파일입니다. 손으로 쓰지 않았습니다. 입력은 모두 가상 문서입니다(document-ai `examples/generate_sample.py`).

| 파일 | `screen_status` | 화면 | 만든 방법 (11/13) |
|---|---|---|---|
| `claim-processing.json` | `processing` | 시스템 처리 중 | 실제 OCR(document-ai main `4d0e2cf`), 텍스트 PDF 업로드 직후 |
| `claim-hr-review.json` | `hr_review` | HR 확인 필요 (판독 완료) | 실제 OCR, 텍스트 PDF |
| `claim-reupload-candidate.json` | `reupload_candidate` | 파일 보완 요청 후보 | **목업 추출기** (11/11, 다시 저장 안 함). 실제 OCR에서는 이 화면이 나오지 않음 (아래). 목업 데이터는 `4d0e2cf`의 `docs/examples`와 같음 |
| `claim-system-failed.json` | `system_failed` | 시스템 실패 | 실제 OCR, 3000×4000(12MP) PNG (`IMAGE_TOO_LARGE`, `category: input`, 재시도 안 함) |
| `claim-policy-check-completed.json` | `hr_review` | HR 확인 필요 (규정 검사 완료) | 11/17. 실제 OCR(`4d0e2cf`) + review-worker(연동 예제 정책 `TUITION-INTEGRATION-v1-draft`, Decision 목업, 가상 fixture). 입력은 `scripts/make_synthetic_payment_table.py`의 가상 실납입액 표. `--policy-check`로 저장 ([docs/review-worker.md](../review-worker.md)) |

- 위의 11/13 파일 4개는 review-worker 이전에 저장한 것이라 `documents[].policy_check`가 없습니다. 지금 응답에는 이 키가 있습니다.

- 11/13 `4f8af6f` → `4d0e2cf`로 다시 저장. 응답 구조(키)는 바뀌지 않았고 값만 바뀜:
  - `reading.document_ai_version`: `4d0e2cf…`
  - 필드의 정규화 버전 `normalize-20261110-v2-draft` → `v3-draft`(연도 1900~2100 범위 검사 추가)
- 파일이 손상된 PDF·PNG·JPEG는 대부분 이 화면까지 오지 않고 업로드 API가 422 `INVALID_DOCUMENT`로 거절합니다(문서·작업 등록 안 됨). 압축 데이터(IDAT)만 깨진 PNG는 업로드 검사를 통과하고, document-ai가 `INVALID_DOCUMENT`(`category: input`, 재시도 안 함)로 실패해 `system_failed`가 됩니다(11/13 확인).
- `reupload_candidate`는 document-ai가 followup `reject_and_request_reupload`를 낼 때만 나옵니다. 11/12 합의로 BE는 `document_quality`를 넘기지 않으므로 실제 OCR에서는 나오지 않고, 보완 요청은 HR이 확정합니다([docs/real-ocr.md](../real-ocr.md)). 화면 상태 값은 남겨 둡니다.

## 구조

```
{
  id, created_at,
  screen_status,                 // 화면 상태. FE는 이 값만으로 4가지 화면을 고른다
  documents: [{
    id, original_filename, size_bytes, created_at,
    screen_status,               // 문서별 화면 상태
    processing:   {status, job_id, attempt_count, max_attempts, updated_at, error},  // 시스템 처리 상태
    reading:      {status: "pending" | "not_available"} | {status: "completed", ...}, // 판독 결과
    authenticity: {status},      // 진위 확인: pending / not_available / document-ai 값(not_checked)
    policy_check: {status, ...}  // 규정 검사(review-worker): pending / running / failed / completed / not_available
  }],
  policy_check: {status},        // 문서들의 규정 검사 상태를 모은 값 (docs/review-worker.md)
  hr_decision:  {status}         // HR 결정: 아직 없음 → pending
}
```

- 아직 하지 않은 단계는 `null`이 아니라 `{"status": "pending"}`, 앞 단계가 실패해서 진행하지 않는 단계는 `{"status": "not_available"}`입니다.
- `processing.status`: `queued` / `retry_wait` / `running` / `succeeded` / `failed`. `error`는 `{code, category}`이고 `category`는 `input`(파일 문제) 또는 `system`입니다. 둘 다 화면에서는 시스템 실패이며 신청자 반려가 아닙니다. 재시도 대기 중에도 마지막 오류가 보입니다.
- `reading`(완료 시)의 `fields`, `followup`, `document_type`, `quality_status`, `issues`, `evidence`, `pages`, `tables`는 저장된 document-ai 결과를 그대로 옮깁니다. 상세/합계 행과 셀 근거를 포함하며 이름·금액 의미를 BE가 바꾸지 않습니다. 기존 mock 문서는 `tables: []`입니다.
  - `fields`는 review 결과(`document-review-v2-draft`)의 정규화된 필드입니다. `status`: `extracted`, `not_found`, `needs_review`, `conflict`, `unreadable`, `not_present`, `not_in_template`.
  - `followup.action`: `ready_for_policy_check` / `hr_review` / `reject_and_request_reupload`.
  - `evidence[].bbox`는 document-ai가 렌더링한 페이지 이미지의 픽셀 좌표 `[left, top, right, bottom]`이고, 그 이미지 크기는 `pages[].width/height`입니다. PDF는 144 DPI(1190×1684 등)입니다. **PNG·JPEG는 업로드한 이미지 픽셀과 다릅니다**(1190×1684 PNG → 1785×2526). 화면에 그릴 때는 항상 `pages[].width/height` 기준으로 비율을 맞춥니다.
- `screen_status` 계산 규칙은 `app/claim_status.py`에 있습니다. 문서가 여러 개면 `system_failed` > `processing` > `reupload_candidate` > `hr_review` 순으로 우선합니다. 문서가 없으면 `no_documents`입니다.
