# FastAPI 시험 구현(spike) 결과

## 실행 조건
- 도구: Claude Code, 모델 Opus 5.5, effort medium (3번 항목부터 high)
- effort 변경 기록:
  - 1번: medium
  - 2번: medium
  - 3번: high (2번 끝난 뒤 `/model`로 변경. 11:42~11:55는 변경 대기 시간이라 소요 시간에서 뺐다)
  - 4번: medium (`/effort medium`)

## 목표와 통과 기준 (실행 전 고정)
4시간 안에 아래 4개를 만들 수 있는지 확인한다. **앞의 3개 중 2개 이상을 못 만들면 실패이고, 그때는 NestJS로 간다.**

1. 파일 업로드 → 디스크 저장 → documents 행 생성
2. 신청(또는 작업) 상태 조회 API
3. 워커가 `SELECT … FOR UPDATE SKIP LOCKED`로 작업 한 건을 가져와 AI 목업 응답을 저장
4. 다른 팀원 노트북에서 `docker compose up` 한 번으로 실행

추가 30분: `JobQueue` 메모리 구현으로 바꿔 끼워 테스트가 통과하는지 확인.

## 항목별 결과
시각은 Claude Code가 작업한 시각이다. 사용자 확인·effort 변경을 기다린 시간은 소요에서 뺐다. 4번 1차 실패 뒤 수정 작업(12:04~12:11 사이, 사용자 확인 대기 포함)은 따로 재지 못해서 누적에 "+ 수정 시간"으로 남겼다. "형민 이해 시간"은 코드를 직접 읽고 이해하는 데 든 시간으로, 직접 채운다.

| 항목 | 시작 | 끝 | 소요 | 누적(1번부터) | 형민 이해 시간 | 결과 |
|---|---|---|---|---|---|---|
| 1. 업로드 → 저장 → documents | 11:34 | 11:41 | 7분 | 7분 | | 통과 |
| 2. 상태 조회 API | 11:41 | 11:42 | 1분 | 8분 | | 통과 |
| 3. 워커 SKIP LOCKED + 목업 저장 | 11:55 | 11:58 | 3분 | 11분 | | 통과 |
| 4. docker compose up 한 번 (1차) | 12:03 | 12:04 | 1분 | 12분 | | 실패: `.env` 필수(`env_file`) + 변수 기본값 없음 → `.env not found`로 컨테이너가 하나도 안 뜸 |
| 4. docker compose up 한 번 (2차) | 12:11 | 12:12 | 1분 (재확인만) | 13분 + 수정 시간 | | 로컬 재현 통과, 팀원 노트북 확인 대기. 수정: `.env` 선택화(Compose 2.24.0+), 로컬 전용 기본값, 포트 127.0.0.1 바인딩, 로컬 Postgres와 5432 충돌 → 기본 호스트 포트 15432로 변경 |
| 추가. 메모리 JobQueue 교체 | 15:08 | 15:10 | 2분 (예산 30분) | — | | 통과 (후속 3 참고) |

## 진행 중 결정
- ~~**AI 목업 응답은 확정 계약이 아니다.**~~ → 아래 "후속 작업 1"에서 실제 계약으로 교체했다. (당시 기록) `docs/INTEGRATION.md`에 필드·상태값이 아직 없어서, 그 문서의 "추출"·"오류" 항목을 옮긴 임시 형식을 썼다. `read_status`는 팀이 11/9에 합의한 이름(READ / BLANK / UNREADABLE / MISSING)을 쓰고, 0원은 `READ` + `value: 0`으로 표현한다. AI 팀 계약이 INTEGRATION.md에 올라오면 그 형식으로 바꾼다.
- **compose 위치는 레포 루트(`compose.yaml`).** INTEGRATION.md는 "배포 디렉터리에서 통합 실행 구성을 관리"한다고 하지만, 통과 기준 4번이 `docker compose up` 한 줄이라 루트에 뒀다. FE·AI까지 포함한 통합 실행 구성은 11/12(1차 통합)에 `deploy/`에 만든다.

## 후속 작업 (11/10 오후, 결정 변경 반영)
| 항목 | 시작 | 끝 | 소요 | effort | 결과 |
|---|---|---|---|---|---|
| 후속 1. 목업을 실제 계약 형식으로 교체 | 15:03 | 15:06 | 3분 | medium | 완료 |
| 후속 2. 작업 종류별 워커(A′) | 15:06 | 15:08 | 2분 | medium | 완료 |
| 후속 3. 메모리 JobQueue 교체 테스트 | 15:08 | 15:10 | 2분 (예산 30분) | medium | 통과 |
| 후속 4. CLAUDE.md 갱신 | 15:10 | 15:10 | 1분 미만 | medium | 완료 |
| 후속 5. Python 버전 확인 (dry-run) | 15:10 | 15:11 | 1분 | medium | 확인 완료, 결정은 형민 |

### 후속 1. 목업을 실제 계약 형식으로 교체
- **READ/BLANK 목업은 잘못된 가정이었고 실제 계약으로 교체했다.** 기준은 document-ai 레포의 `docs/contract.md`(`document-result-v0-draft`)다. 오전 목업은 INTEGRATION.md에 계약이 없어서 만든 임시 형식이었고, `read_status`(READ/BLANK/UNREADABLE/MISSING)는 실제 계약에 없다.
- 바뀐 형식:
  - `schema_version`은 `"document-result-v0-draft"`다.
  - `document_id`와 `extraction_run_id`는 BE가 발급하는 문자열이다. `document_id`는 documents.id를, `extraction_run_id`는 claim할 때 발급하는 `run_id`(UUID, `jobs.run_id`에 저장)를 쓴다. (PR 전 수정 1에서 lease_token → run_id로 바꿈)
  - `document_type`은 `education_tax_certificate` 또는 `unknown`이다.
  - `fields`는 필드 ID를 키로 하는 객체다(`school_name` 등 13개, document-ai `schemas/education_tax_certificate.yaml` 기준). 각 필드는 `raw_value`, `normalized_value`, `value_type`, `unit`, `status`, `method`, `evidence_refs`, `reason`을 가진다.
  - 필드 `status`는 `extracted` / `not_found` / `needs_review` / `conflict` 중 하나다.
  - `extraction_status`는 `completed`, `quality_status`는 `extracted` 또는 `needs_review`이고, `issues`는 배열이다.
- 실패 처리:
  - `ExtractionError(code, message)`를 흉내 낸다.
  - 입력 문제 코드(`FILE_TOO_LARGE`, `UNSUPPORTED_FILE`, `INVALID_DOCUMENT`, `ENCRYPTED_DOCUMENT`, `PAGE_LIMIT_EXCEEDED`, `IMAGE_TOO_LARGE`, `INVALID_*`)는 재시도하지 않고 `failed`로 둔다.
  - 그 외 시스템 오류(`EXTRACTION_FAILED`, `INPUT_UNAVAILABLE` 등)는 재시도한다.
  - `not_found` 필드가 있어도 정상 추출이면 `succeeded`다(재시도 안 함).
  - 결과의 `schema_version`이 다르거나 `extraction_status`가 `completed`가 아니면 재시도 없이 `failed`로 둔다.
- 업로드 검증(계약의 입력 제한):
  - 12MiB를 넘으면 413 `FILE_TOO_LARGE`로 거절한다.
  - PDF·PNG·JPEG가 아니면 415 `UNSUPPORTED_FILE`로 거절한다.
  - PDF가 1~3페이지가 아니면 422 `PAGE_LIMIT_EXCEEDED`, 손상되었으면 422 `INVALID_DOCUMENT`, 암호화되었으면 422 `ENCRYPTED_DOCUMENT`로 거절한다.
  - 오류 코드 이름은 document-ai와 맞췄다.
- 페이지 수 검사에는 `pypdf`(BSD)를 썼다. 버린 대안은 PyMuPDF다. document-ai가 이미 쓰지만 AGPL이고, api 이미지에 렌더링 엔진까지 넣을 이유가 없다.
- 렌더링 픽셀 제한(페이지당 2,400만 픽셀)은 업로드 때 검사하지 않는다. 렌더링해야 알 수 있으니 document-ai의 `IMAGE_TOO_LARGE`에 맡긴다.
- **AI 팀과 논의할 항목:** `not_found`가 미기재(원문에 값이 없음)와 판독 불가(값이 있지만 못 읽음)를 구분하지 않는다. 계약은 "원문 미기재·판독 실패·매핑 실패를 아직 단정하지 않음"이라고 되어 있다. 반면 CLAUDE.md는 "0원, 미기재, 판독 불가, 값 미확보를 서로 다르게 다룬다"이다. 보완 요청 문구(다시 찍어 주세요 / 값이 없는 서류입니다)가 달라지므로, `reason`이나 별도 코드로 구분할 수 있는지 AI 팀과 정해야 한다.

### 후속 2. 작업 종류별 워커 (A′ 구조)
- `claim(kind=…)`은 자기 종류의 작업만 가져간다. 부분 인덱스를 `ix_jobs_queued_kind (kind, next_retry_at, id) WHERE status = 'queued'`로 바꿨다. 새 revision `0002`에서 처리했고, 기존 `document.extract` 행은 `extract`로 바꿨다. EXPLAIN에서 `Index Scan using ix_jobs_queued_kind`, `Index Cond: kind = 'review' AND next_retry_at <= now()`를 확인했다.
- 워커는 `extract-worker`(compose 서비스 이름 포함, `python -m app.worker.extract`)로 바꿨고, `kind=extract`만 처리한다. 반복 실행·신호 처리는 `app/worker/loop.py`로 분리했다. review-worker는 아직 만들지 않았다.
- **추출 성공 시 같은 트랜잭션에서 `kind=review`를 등록한다.** `complete(..., then=[NewJob(...)])`로 넘긴다. lease가 맞을 때만 결과 저장과 review 등록이 함께 커밋되므로, lease를 잃은 늦은 워커는 review를 만들지 못한다. review의 `input_sha256`은 추출 결과 JSON(키 정렬)의 해시다.
  - 버린 대안: `complete`가 호출자 세션을 받는 방식. 업무 코드가 트랜잭션을 직접 다뤄야 하고, 메모리 구현과 맞추기 어렵다.
- 상태 조회 응답은 문서별 최신 작업 하나(`job`)에서 종류별 최신 작업(`jobs: {extract, review}`)으로 바꿨다. 하나만 보여 주면 extract 결과가 review에 가려진다.
- 실행 확인:
  - 1페이지 PDF는 202다. extract는 attempt 1에서 `succeeded`(claim 5ms, 처리 1.1초)이고, review는 `queued`(attempt 0)로 남는다.
  - 4페이지 PDF는 422 `PAGE_LIMIT_EXCEEDED`, 손상된 PDF는 422 `INVALID_DOCUMENT`다.
  - 실패한 extract는 review를 만들지 않는다(테스트로 확인).

### 후속 3. 메모리 JobQueue 교체 테스트 (추가 항목)
- `app/jobs/memory.py`의 `MemoryJobQueue`는 SQL 없이 같은 계약을 구현한다. claim은 kind별이고 lease와 만료 재획득을 지원한다. complete는 lease를 확인하고 후속 작업을 등록한다. fail은 백오프 후 queued, 또는 dead/failed로 보낸다.
- **업무 코드를 고치지 않고 바꿔 끼웠다.** 업로드 API는 `app.dependency_overrides[get_job_queue]`로, extract-worker는 `run_once(queue, ...)`의 인자로 바꿨다. 후속 2 커밋 이후 `app/api`, `app/worker`, `app/deps.py`의 diff는 0줄이다.
- 결과: 테스트 41개가 통과했다. 그중 교체 관련은 아래 12개다.
  - `tests/test_queue_contract.py`: 같은 계약 테스트 4개를 Postgres와 메모리 양쪽에 돌렸다(8개). 내용은 kind별 claim, lease 불일치 거부와 후속 등록, 만료 lease 재획득, 백오프 → dead / failed다.
  - `tests/test_memory_swap.py`(4개): 업로드 → extract → review 등록, 업로드 거절 시 작업이 없는 것, DB 커밋 실패 시 작업이 없는 것, 추출 실패 시 재시도와 review 미등록을 확인한다.
- 메모리 구현도 업로드 트랜잭션을 따른다. `enqueue`가 세션의 `after_commit`/`after_rollback` 이벤트에 걸려서, DB 커밋이 실패하면 작업도 사라진다(아웃박스와 같은 동작).
- 한계:
  - SKIP LOCKED(다른 트랜잭션이 잠근 행 건너뛰기)는 메모리 구현에 대응 개념이 없다. 그래서 `tests/test_pg_queue.py`에만 남겼다.
  - 작업 상태의 원본은 DB(jobs 테이블)라서 상태 조회는 DB를 직접 읽는다(의도된 설계). `JobQueue`는 작업을 넘겨주고 받는 통로이지 상태의 원본이 아니다. 메모리 구현은 큐 동작을 검증하는 테스트용이라 상태 조회 대상이 아니다.
  - 운영에서 큐 구현을 설정으로 바꾸는 기능은 만들지 않았다(하지 않을 것 목록).

### 후속 5. Python 버전 확인 (설치 없이 dry-run)
backend는 3.12, document-ai CI와 decision-ai는 3.11이다. 워커가 import하려면 같은 인터프리터에서 돌아야 해서, document-ai를 OCR extra 포함으로 해석해 봤다. 도구는 `uv pip compile --extra ocr --python-version … --python-platform …`(해석만, 설치 없음)이다.

| 조건 | Python 3.12 | Python 3.11 |
|---|---|---|
| document-ai[ocr], Linux x86_64 | 해석됨 (64개, 모두 wheel) | 해석됨 (64개, 모두 wheel) |
| document-ai[ocr], macOS arm64 | 해석됨 | 해석됨 |
| document-ai[ocr], **Linux aarch64** | **실패** | **실패** |
| backend 현재 lock + document-ai[ocr] | 실패 (`pyyaml` 6.0.3 vs 6.0.2) | (같은 원인) |
| backend 직접 의존성 + document-ai[ocr] | 해석됨 (84개) | 해석됨 (84개) |

- **wheel 유무 (PyPI):**
  - paddlepaddle 3.3.1은 cp39~cp313 wheel이 있다. 플랫폼은 `manylinux1_x86_64`, `macosx_11_0_arm64`, `win_amd64` 세 가지다. **cp312 wheel이 있다.**
  - paddleocr 3.3.2는 `py3-none-any`(순수 Python, `requires_python >=3.8`)라 버전과 무관하다.
- **3.12 자체는 막히지 않는다.** 3.11과 3.12의 해석 결과는 같다.
- **Linux aarch64 wheel이 없다(Python 버전과 무관).** 영향은 두 가지다.
  - Apple Silicon Mac에서 `docker compose`로 extract-worker 이미지를 만들면 paddlepaddle을 설치할 수 없다. 그 노트북에서는 `platform: linux/amd64`(에뮬레이션이라 느림)를 쓰거나, 로컬에서는 목업으로 돌려야 한다.
  - EKS 노드가 Graviton(arm64)이면 같은 문제가 생기니 노드 아키텍처를 확인해야 한다.
- **pyyaml 고정 충돌:** paddlex 3.3.x가 `pyyaml==6.0.2`로 정확히 고정한다. backend lock의 6.0.3은 `uvicorn[standard]`이 간접으로 끌어온 것이다. 그래서 document-ai를 의존성에 넣고 lock을 다시 만들면 6.0.2로 풀린다. backend lock에서 버전이 바뀌는 건 이것 하나다. 앞으로 pyyaml 6.0.3 이상을 요구하는 패키지가 들어오면 다시 충돌한다.
- 해석된 주요 버전(3.12, x86_64): paddlepaddle 3.3.1, paddleocr 3.3.2, paddlex 3.3.13, numpy 2.5.4, pymupdf 1.28.2, pyyaml 6.0.2, fastapi 0.162.2, pydantic 2.14.3, sqlalchemy 2.1.8.
- 확인하지 않은 것:
  - document-ai 테스트를 3.12에서 실제로 돌리는 것(설치 금지).
  - decision-ai의 의존성. 이번 지시 범위가 document-ai였다.

## PR 전 수정 (11/10 오후)
| 수정 | 시작 | 끝 | 결과 |
|---|---|---|---|
| 1. extraction_run_id를 run_id로 분리 | 15:15 | 15:16 | 완료 |
| 2. 신청 단위 status + detail | 15:16 | 15:17 | 완료 (FE 공유 필요) |
| 3. 상태 조회 기록 수정 | 15:17 | 15:17 | 완료 |
| 4. Python 3.11 통일 + decision-ai dry-run | 15:17 | 15:18 | 완료 |
| 5. extract-worker `platform: linux/amd64` | 15:18 | 15:18 | 완료 |
| 6. 새 clone에서 compose up 재확인 | 15:18 | 15:20 | 통과 (2차) |
| 7. `pull_policy: build` 추가 | 15:23 | 15:24 | 완료 |

### 수정 1. `extraction_run_id`는 `run_id`로, `lease_token`은 동시성 제어 전용
- claim할 때 `lease_token`과 별개로 `run_id`(UUID)를 새로 발급해 `jobs.run_id`에 저장한다(revision `0003`). `extraction_run_id`와 워커 로그에는 `run_id`를 쓴다.
- `lease_token`은 "이 워커가 아직 작업을 가지고 있다"는 증명으로만 쓴다. 실패하거나 lease를 잃으면 지워진다. `run_id`는 그 시도가 끝나도 남아서, 결과 JSON의 `extraction_run_id`로 어느 시도의 결과인지 DB에서 거꾸로 찾을 수 있다.
- 두 값을 섞어 쓰면 생기는 문제: 실행 ID가 로그·결과·AI 쪽에 퍼지는데, 그 값이 곧 소유권 증명이라 그 값만 알면 complete/fail을 흉내 낼 수 있다. 또 lease 연장(heartbeat)으로 토큰을 바꾸는 설계가 실행 ID까지 바꿔 버린다.

### 수정 2. `GET /claims/{id}` 최상위에 신청 단위 `status`, 작업 정보는 `detail` 아래로 (FE 공유 필요)
- 응답 형식:
  ```json
  {"id": 1, "status": "analyzing", "created_at": "...",
   "detail": {"documents": [{"id": 1, "original_filename": "...", "size_bytes": 431, "created_at": "...",
                             "jobs": {"extract": {...}, "review": {...}}}]}}
  ```
- `status`는 작업 상태에서 계산한다(`app/claim_status.py`, 순수 함수).
  - 문서가 없으면 `submitted`다.
  - 최신 작업 중 하나라도 `failed`/`dead`면 `failed`다.
  - 모든 문서의 review가 `succeeded`면 `hr_review`다.
  - 그 외(대기, 처리 중, 재시도 대기, review 미생성)는 `analyzing`이다.
- 의도: FE가 작업 종류(`extract`, `review`)를 몰라도 화면을 그릴 수 있게 한다. 워커 구성이 바뀌어도(예: OCR과 Jev 분리, 작업 종류 추가) FE는 그대로다. `detail`은 디버깅·관리 화면용이고 형식이 바뀔 수 있다.
- 신청 상태의 `failed`는 처리 실패이지 HR 반려가 아니다. 계약의 "시스템 장애 때문에 신청자를 반려하지 않아야 한다"와 같은 구분이다.
- `claims.status` 컬럼(저장값 `submitted`)은 응답에 쓰지 않는다. HR 결정(승인·반려·보완) 같은, 작업에서 계산할 수 없는 상태를 11/11에 이 컬럼에 둘지 정한다. 그때 계산 상태와 저장 상태의 우선순위도 정한다.

### 수정 4. Python 3.11로 통일
- `.python-version`은 `3.11`, `pyproject.toml`은 `requires-python = ">=3.11,<3.12"`, Dockerfile은 `python:3.11-slim`으로 바꿨고, `uv.lock`도 다시 만들었다. 3.11.15에서 테스트 53개가 통과했다.
- **이유: AI 레포 두 개가 3.11로 검증·개발한다.** 워커가 두 레포를 import하므로 같은 인터프리터여야 한다.
  - document-ai는 CI(`.github/workflows/test.yml`)가 `python-version: '3.11'`로 검증한다.
  - decision-ai는 CI 워크플로가 아직 없다. README의 "Python 3.11을 기준으로 개발합니다"가 근거다. decision-ai에 CI가 생기면 3.11로 맞춰 달라고 요청한다.
- 후속 5의 3.12 확인 결과(3.12도 해석은 됨)와 별개로, 검증된 버전에 맞추는 쪽을 골랐다. 3.12의 이점(성능, 문법)보다 AI 레포 CI와 같은 버전에서 돌리는 쪽이 통합 문제를 줄인다.
- **decision-ai `requirements.txt` dry-run (3.11, 설치 없음):**

| 조합 | Linux x86_64 | macOS arm64 |
|---|---|---|
| backend 직접 의존성 + decision-ai requirements | 해석됨 (35개) | 해석됨 |
| backend 현재 lock + decision-ai requirements | 해석됨 (35개) | 해석됨 |
| backend 직접 + decision-ai + document-ai[ocr] | 해석됨 (86개) | 해석됨 |

  - 겹치는 9개 패키지(pydantic 2.14.3, pydantic-core 2.50.4, anyio 4.16.0, h11 0.16.0, idna 3.20, python-dotenv 1.2.4, typing-extensions 4.16.0, typing-inspection 0.4.5, annotated-types 0.8.0)는 backend lock과 버전까지 같다.
  - 주의할 점:
    - decision-ai `requirements.txt`는 모든 패키지를 `==`로 고정한다. backend가 pydantic 등을 올리면 충돌한다. 라이브러리로 import할 거라면 decision-ai 쪽은 범위 지정(`>=`)이 맞다.
    - decision-ai에는 `pyproject.toml`과 실행 코드가 아직 없어서 pip으로 설치할 수 있는 패키지가 아니다. review-worker가 import하려면 document-ai처럼 패키지 구조가 필요하다. AI 팀에 요청할 항목이다.

### 수정 6. 새 clone에서 `docker compose up` 한 번으로 재확인
- **1차(15:19) 실패.** 오전 4번 재현 때 만든 `backend-fresh-api` 이미지가 남아 있었고, `docker compose up`이 그 옛 이미지를 다시 빌드하지 않고 썼다. 그래서 마이그레이션이 0001까지만 돌았다. 새로 빌드된 extract-worker는 `column j.run_id does not exist`로 반복 실패했다.
- **2차(15:19~15:20) 통과.** 이미지를 지운 진짜 새 노트북 조건(`.env`, `data/`, `.venv`, 이미지, 볼륨 없음)에서 Homebrew Postgres를 켠 채 `docker compose up`을 한 번 실행했다.
  - 마이그레이션은 0001 → 0002 → 0003 순서로 돌았다.
  - 이미지 아키텍처는 api가 arm64, extract-worker가 amd64(에뮬레이션)다. extract-worker 빌드를 포함해 기동까지 약 17초 걸렸다.
  - 업로드는 202였고, 직후 `status: analyzing`이었다.
  - extract는 attempt 1에서 `succeeded`였다(claim 5.8ms, 처리 1.8초, 에뮬레이션 포함).
  - review는 `queued`(attempt 0)였고, 신청 `status`는 `analyzing`이었다.
  - DB에서 `jobs.run_id`, 결과의 `extraction_run_id`, `lease_token`을 확인했다. `run_id`와 `extraction_run_id`는 같고(`7ecb91dd…`), `lease_token`은 다르다(`71af6188…`).
- 1차 실패의 원인과 수정은 아래 "새 환경 재현으로 찾은 문제"에 정리했다.

## 새 환경 재현으로 찾은 문제
새로 clone한 레포에서 `docker compose up` 한 번으로 띄워 보는 재현에서 찾은 문제다. 개발 중인 레포에서는 이미 만들어 둔 파일·이미지·포트 설정 때문에 드러나지 않았다.

| 발견 | 증상 | 원인 | 수정 |
|---|---|---|---|
| 4번 1차 (12:03) | `.env not found`로 컨테이너가 하나도 안 뜸 | `env_file: .env`가 필수이고 변수 기본값이 없었다 | `env_file` `required: false`(Compose 2.24.0+), 로컬 전용 기본값, 포트 127.0.0.1 바인딩 |
| 4번 2차 준비 | db 포트 바인딩 충돌 가능 | 로컬 Postgres가 5432를 쓰고 있었다 | DB 호스트 포트 기본값 15432 |
| PR 전 수정 6번 1차 (15:19) | 마이그레이션이 0001까지만 돌고 extract-worker가 `column j.run_id does not exist`로 반복 실패 | `docker compose up`은 같은 이름의 이미지가 있으면 다시 빌드하지 않는다. 남아 있던 옛 api 이미지(옛 마이그레이션)와 새로 빌드된 extract-worker(새 코드)가 섞였다 | api·extract-worker에 `pull_policy: build`를 넣었다(아래) |

- **옛 이미지 문제는 팀원에게도 그대로 생긴다.** 브랜치를 pull한 뒤 `docker compose up`만 하면 이전에 만든 이미지로 뜬다. api와 워커의 코드 버전이 다르면 마이그레이션과 코드가 어긋난다.
- **수정: api·extract-worker에 `pull_policy: build`.** `up`할 때마다 빌드한다. 레이어 캐시가 있어서 코드만 바뀌면 빠르다(의존성 레이어 재사용).
  - 버린 대안: README에 "코드를 받은 뒤에는 `docker compose up --build`"라고 적기. 통과 기준이 "`docker compose up` 한 번"이라 명령을 늘리지 않는 쪽을 골랐다.

## 막혔던 점과 해결
- **(1번) Docker 데몬이 꺼져 있었다.** `docker compose up`이 소켓 없음으로 실패했다. Docker Desktop을 켜고 다시 실행했다.
- **(1번) 로컬 Postgres와 5432 포트 충돌.** 호스트에 Homebrew Postgres가 5432를 쓰고 있어서, 테스트가 compose db 대신 그쪽에 붙어 `role "app" does not exist`가 났다. compose db의 호스트 포트를 `${DB_HOST_PORT:-5433}`으로 바꿨다. 팀원 노트북에서도 생길 수 있는 문제라 기본값을 5433으로 뒀다. (4번에서 기본값을 15432로 다시 바꿨다)
- **(2번) SQLAlchemy 2.1 deprecation 경고.** `select().distinct(컬럼)`으로 DISTINCT ON을 쓰면 경고가 난다. `postgresql.distinct_on`을 `.ext()`로 붙이는 방식으로 바꿨다.
- **(3번) 1·2번 테스트가 개발 DB에 데이터를 남겼다.** 워커를 처음 띄웠을 때 그 테스트들이 남긴 작업 8건(job 2~9)을 가져갔다. 파일은 pytest 임시 디렉터리에 있어서 이미 지워진 상태였고, 그래서 `file not found`로 재시도 없이 `failed`가 됐다(의도한 동작). 테스트는 이제 `<db>_test` DB를 따로 만들고, 테스트마다 TRUNCATE하도록 바꿨다(`tests/conftest.py`).
- **(3번) claim을 OR 한 쿼리로 쓰면 부분 인덱스를 못 탈 수 있다.** `queued` 조회(부분 인덱스 사용)와 lease가 만료된 `running` 조회를 두 쿼리로 나눴다. 둘은 같은 짧은 트랜잭션 안에서 실행된다. EXPLAIN으로 `Index Scan using ix_jobs_queued`를 확인했다(행이 적어 `enable_seqscan=off`로 확인).
- **(4번) 새로 clone한 상태에서 `docker compose up`이 실패했다(12:03).** `env_file: .env`가 필수라 `.env not found`로 바로 멈추고, `${POSTGRES_USER}` 등도 빈 값으로 치환됐다. 고친 내용:
  - `env_file`을 `required: false`로 바꿨다. **Docker Compose 2.24.0 이상이 필요하다**(Docker 문서 "Set environment variables": "As of Docker Compose version 2.24.0, … `required` field").
  - compose에 로컬 컨테이너 DB 전용 기본값(`${POSTGRES_USER:-app}` 등)을 넣었다. `.env`가 있으면 그 값이 우선한다. RDS에는 쓰지 않는다.
  - 기본 비밀번호가 코드에 있으니 db·api 포트를 `127.0.0.1`에만 바인딩했다(`127.0.0.1:${DB_PORT:-15432}:5432`, `127.0.0.1:${API_PORT:-8000}:8000`). 같은 네트워크의 다른 기기에서는 접속할 수 없다.
  - 버린 대안: README에 `cp .env.example .env`를 먼저 하라고 적기(명령 두 개), `.env` 커밋(보안 규칙 위반), Makefile·스크립트로 감싸기(`docker compose up` 한 번이 아님).
  - **로컬 Postgres와 5432 충돌 → 기본 호스트 포트 15432로 변경.** 이 노트북처럼 Homebrew Postgres가 `127.0.0.1:5432`를 쓰면 db 포트 바인딩이 실패한다. 1번 때 임시로 쓴 5433 대신 일반 Postgres 설치와 겹칠 일이 적은 15432를 기본값으로 했고, 변수 이름을 `DB_PORT`로 바꿨다. 호스트용 `DATABASE_URL`과 테스트 DB(`<db>_test`)도 15432를 쓰고, 컨테이너 내부 접속(`db:5432`)은 그대로다.
- **(4번) 2차 재확인 방법:** 새로 clone한 레포(`.env`, `data/`, `.venv` 없음)에서 Homebrew Postgres를 켜 둔 채 `docker compose up`을 한 번 실행했다. 경고 없이 db → api(마이그레이션) → worker 순서로 떴다. 업로드 1건이 attempt 1에서 `succeeded`가 됐다(claim 5ms, 처리 1.35초). 같은 노트북의 LAN 주소(`<LAN IP>:8000`, `:15432`)로는 연결이 거부되는 것도 확인했다. 실제 다른 팀원 노트북에서의 확인은 아직이다.

## NestJS와 비교한 체감
- **(1번)** 업로드는 `UploadFile` 인자 하나로 끝나서 Nest의 `FileInterceptor` + Multer 설정보다 짧다. 다만 multipart 처리에 `python-multipart`를 따로 설치해야 하는 걸 미리 알아야 한다.
- **(1번)** `Depends(get_session)`가 Nest의 요청 스코프 provider와 비슷하다. 테스트에서 `app.dependency_overrides`로 큐를 바꿔 끼우는 게 Nest의 `overrideProvider`보다 간단했다.
- **(1번)** Alembic은 TypeORM migration처럼 직접 쓰는 방식이다. autogenerate도 있지만 DB가 떠 있어야 해서 첫 리비전은 손으로 썼다.
- **(2번)** 응답 모델(Pydantic)을 선언하면 OpenAPI 문서가 바로 생긴다. Nest는 `@ApiProperty`를 DTO마다 붙여야 하는데 그 작업이 없다. `model_validate(obj, from_attributes=True)`가 ORM 객체를 DTO로 옮기는 부분이고, Nest의 `class-transformer` `plainToInstance`에 해당한다.
- **(3번)** 큐 SQL은 `text()`로 원문 그대로 썼다. TypeORM의 `query()`와 같다. `FOR UPDATE SKIP LOCKED`와 CTE + `UPDATE … RETURNING`이 그대로 들어가서 ORM 추상화와 싸울 일이 없었다. TypeORM QueryBuilder의 `setLock('pessimistic_write')` + `setOnLocked('skip_locked')`보다 읽기 쉽다.
- **(3번)** 워커는 FastAPI와 무관한 일반 Python 프로세스다(`python -m app.worker.main`, 후속 2에서 `python -m app.worker.extract`로 바뀜). Nest라면 `createApplicationContext`로 DI 컨테이너만 띄우는 부분인데, 여기서는 모듈을 그냥 import하면 된다. 대신 DI가 없어서 의존성(queue, ai)을 함수 인자로 직접 넘긴다.

## 다음 작업(11/11 공통 DB·신청 API)으로 이어 쓸 부분
- **실행 요구사항:** Docker Compose 2.24.0 이상(`env_file`의 `required: false`). `docker compose version`으로 확인한다.
- **업로드 흐름:** 파일을 먼저 디스크에 쓰고(트랜잭션 밖), documents 삽입과 enqueue를 한 트랜잭션에서 커밋한다. 커밋이 실패하면 파일을 지운다. `tests/test_upload.py`가 이 동작을 고정한다. S3로 바꿀 때 `app/storage.py`만 교체하면 된다.
- **AI 결과 저장 위치:** 테이블을 3개로 제한해서 `jobs.result`(JSONB)에 뒀다. 11/11에는 추출 결과를 별도 테이블로 분리하는 걸 검토한다.
- **상태 조회:** `GET /claims/{id}`는 문서·종류별 최신 job을 `DISTINCT ON`으로 가져와 신청 단위 `status`를 계산한다. 작업 상태의 원본은 DB라서 상태 조회는 DB를 직접 읽는다(의도된 설계). `JobQueue`는 enqueue/claim/complete/fail만 맡는다. 나중에 브로커를 "알림 전달"용으로 붙여도 상태 조회는 그대로 DB를 읽는다. 권한(본인 신청만)은 아직 없으니, 11/11에 조회 계층 한 곳에서 신청자 조건을 거는 의존성을 붙인다.
- **작업 상태:** `failed`는 재시도해도 소용없는 오류(파일 없음, 입력 해시 불일치)이고, `dead`는 재시도를 다 쓴 경우다. AI 오류 형식의 `retryable`과 맞추려는 구분이다.
- **아직 안 한 것 (3번 범위 밖)**
  - `input_sha256` 재사용: 같은 입력이 이미 `succeeded`면 AI를 다시 부르지 않는 것.
  - 대기 작업 수 지표: claim 시간(`claim_ms`)과 처리 시간(`process_ms`)은 로그에 남긴다. OCR과 Jev 처리 시간은 실제 AI를 붙일 때 나눈다.
- **lease 시간은 설정값이다(`EXTRACT_LEASE_SECONDS`, 기본 300초).** 실제 OCR·Jev 최대 처리 시간보다 길게 잡아야 한다. 짧으면 아직 처리 중인 작업을 다른 워커가 다시 가져간다. 결과는 lease_token 확인으로 한 번만 반영되지만, 연산은 중복된다. 처리 시간 편차가 크면 heartbeat(처리 중 lease 연장)를 붙인다. review-worker를 만들 때 `REVIEW_LEASE_SECONDS`를 따로 둔다.
- **Python 버전:** 3.11로 통일했다(수정 4). document-ai를 backend 의존성에 넣을 때 `pyyaml==6.0.2`로 내려간다.
- **extract-worker는 `platform: linux/amd64`로 고정했다.** paddlepaddle 3.3.1에 Linux arm64(aarch64) wheel이 없어서(Python 버전과 무관), arm64 이미지에는 OCR 의존성을 설치할 수 없다. Apple Silicon Mac에서는 amd64 에뮬레이션으로 돌아서 빌드·실행이 느리다. api는 OCR 의존성이 없어서 고정하지 않았다(호스트 아키텍처 그대로).
- **EKS 노드 아키텍처를 11/16(네임스페이스 수령일)에 확인한다.** Graviton(arm64) 노드라면 extract-worker를 x86_64 노드 그룹에 배치하거나(nodeSelector `kubernetes.io/arch: amd64`), paddle을 소스 빌드해야 한다.
- **`running` 상태 조회용 인덱스(CodeRabbit nitpick, 보류):** claim마다 `_REAP_EXHAUSTED`와 `_CLAIM_EXPIRED`가 `status = 'running'`을 조회한다. jobs 행을 지우지 않아서 행이 늘면 전체 스캔이 된다. 회차당 약 120건에서는 영향이 작아 부하 측정 때 `ix_jobs_running_kind (kind, lease_expires_at) WHERE status = 'running'`을 새 revision으로 추가한다. 완료 작업 보관·정리 정책도 그때 정한다.
- **review 작업 단위:** jobs가 `document_id`를 필수로 가져서 review도 문서 단위로 등록했다. 신청 하나에 문서가 여러 개이면 review는 신청 단위가 맞을 수 있으니, 11/11 공통 DB에서 jobs에 `claim_id`를 넣을지 정한다.
- **작업 SQL은 `app/jobs/postgres.py` 한 곳에만 있다.** 업무 코드(업로드 API, 워커 runner)는 `JobQueue` 메서드만 부른다.
- **api 시작 시 마이그레이션(`alembic upgrade head`)은 시험 구현 한정이다.** api를 여러 개 띄우면 마이그레이션이 겹칠 수 있다. EKS에서는 마이그레이션을 Kubernetes Job으로 분리한다.
