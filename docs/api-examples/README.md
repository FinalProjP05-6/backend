# `GET /claims/{id}` 응답 예시

실제 API 응답을 `scripts/capture_api_examples.py`로 저장한 파일입니다. 손으로 쓰지 않았습니다.
지금 파일은 목업 추출기(`EXTRACTOR=mock`, 데이터는 document-ai `docs/examples` 4f8af6f)로 만든 것입니다. 실제 OCR 결과로 다시 저장할 예정입니다.

| 파일 | `screen_status` | 화면 |
|---|---|---|
| `claim-processing.json` | `processing` | 시스템 처리 중 |
| `claim-hr-review.json` | `hr_review` | HR 확인 필요 (판독 완료) |
| `claim-reupload-candidate.json` | `reupload_candidate` | 파일 보완 요청 후보 |
| `claim-system-failed.json` | `system_failed` | 시스템 실패 |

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
    authenticity: {status}       // 진위 확인: pending / not_available / document-ai 값(not_checked)
  }],
  policy_check: {status},        // 규정 검사: 아직 없음 → pending (처리 실패 시 not_available)
  hr_decision:  {status}         // HR 결정: 아직 없음 → pending
}
```

- 아직 하지 않은 단계는 `null`이 아니라 `{"status": "pending"}`, 앞 단계가 실패해서 진행하지 않는 단계는 `{"status": "not_available"}`입니다.
- `processing.status`: `queued` / `retry_wait` / `running` / `succeeded` / `failed`. `error`는 `{code, category}`이고 `category`는 `input`(파일 문제) 또는 `system`입니다. 둘 다 화면에서는 시스템 실패이며 신청자 반려가 아닙니다. 재시도 대기 중에도 마지막 오류가 보입니다.
- `reading`(완료 시)의 `fields`, `followup`, `document_type`, `quality_status`, `issues`, `evidence`, `pages`는 document-ai 결과를 그대로 옮깁니다. 이름을 BE가 바꾸지 않습니다.
  - `fields`는 review 결과(`document-review-v2-draft`)의 정규화된 필드입니다. `status`: `extracted`, `not_found`, `needs_review`, `conflict`, `unreadable`, `not_present`, `not_in_template`.
  - `followup.action`: `ready_for_policy_check` / `hr_review` / `reject_and_request_reupload`.
  - `evidence[].bbox`는 144 DPI로 렌더링한 페이지 이미지 픽셀 좌표 `[left, top, right, bottom]`입니다.
- `screen_status` 계산 규칙은 `app/claim_status.py`에 있습니다. 문서가 여러 개면 `system_failed` > `processing` > `reupload_candidate` > `hr_review` 순으로 우선합니다. 문서가 없으면 `no_documents`입니다.
