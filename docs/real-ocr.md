# 실제 OCR 연결 (document-ai)

extract-worker가 목업 대신 document-ai `extract_for_review`로 추출합니다. 이 문서는 연결 방식, 측정값, 확인이 필요한 항목을 기록합니다.

- document-ai: main 커밋 `4d0e2cf178baf12cbfaf9b15147d36cc058135c6` 고정 (#18·#27 머지 후, 11/13. 이슈 #25). ~~PR #18, 커밋 `4f8af6fb52673417c18bb918af2beecab47b7dca` 고정 (아직 미병합)~~ — #18은 squash 머지되어 `4f8af6f`는 main 이력에 없음
- 계약: 추출 `document-result-v1-draft`, 검토 `document-review-v2-draft` (11/11 합의)
- OCR 모델: `PP-OCRv5_mobile_det` + `korean_PP-OCRv5_mobile_rec`, CPU. 이미지 보완 판독(VLM)은 끔(`image_reader=None`)
- 문서는 모두 document-ai `examples/generate_sample.py`로 만든 가상 문서입니다. 실제 증빙은 쓰지 않았습니다.

## 실행 방법

```bash
# backend 옆에 document-ai를 clone (본인 GitHub 계정으로. 토큰을 따로 만들 필요 없음)
cd ..  && git clone https://github.com/FinalProjP05-6/document-ai.git
cd backend && docker compose up
```

- 폴더 구조는 `<상위>/backend`, `<상위>/document-ai`입니다. 다른 위치면 `DOCUMENT_AI_DIR=<경로>`를 지정합니다.
- clone의 현재 브랜치는 상관없습니다. 빌드가 clone에서 `uv.lock`에 고정된 커밋을 가져옵니다. 단, clone에 그 커밋이 있어야 합니다(지금은 main 커밋이라 새 clone에 포함됨. 오래된 clone이면 `git fetch` 필요).
- clone이 없으면 빌드가 `additional privileges requested: pass "--allow=fs.read=.." to grant requested privileges`로 실패합니다(Docker Compose v5.7.0에서 확인). 권한 문제가 아니라 clone이 없다는 뜻입니다.
- 새 clone, `.env`·`data/`·볼륨 없음, `--no-cache` 빌드로 업로드 → 실제 OCR → 조회까지 확인했습니다(11/12, 아래 표). 단 BuildKit의 uv 캐시는 남아 있었으므로, 패키지를 처음 받는 팀원 노트북의 첫 빌드는 이보다 오래 걸립니다(측정 안 함).

## 이미지 분리

| 이미지 | target | 플랫폼 | 디스크 사용량 | 압축 크기 | 들어 있는 것 |
|---|---|---|---|---|---|
| api | `api` | 호스트 (맥: arm64) | ~~425MB~~ → 457MB | ~~98.4MB~~ → 105MB | 기본 의존성만. document-ai·Paddle 없음(이미지 안에서 import 불가 확인). 11/12 업로드 이미지 검사용 Pillow 12.3.0 추가로 늘어남(`PIL` 8.7MB + `pillow.libs` 16MB) |
| extract-worker | `extract-worker` | linux/amd64 | 2.51GB | 578MB | + `extract` 그룹(document-ai, paddleocr 3.3.2, paddlepaddle 3.3.1, OpenCV), 모델 18MB |

`docker image ls --tree` 값입니다(11/12, 맥북 Apple Silicon, Docker Desktop 29.9.3). 11/13 `4d0e2cf`로 다시 빌드한 뒤에도 api 457MB/105MB, extract-worker 2.51GB(`docker images`)/578MB, 컨테이너 안 `du` 1.8G로 같았습니다(빌드 65초, uv 캐시 있음). 컨테이너 안 `du -sxh /`는 api 308M(Pillow 추가 후 332M), extract-worker 1.8G였습니다. `/opt/venv`만 1.5G입니다.

- `docker compose build --no-cache`(api + extract-worker): 57초. uv 캐시가 남아 있는 상태입니다.
- 모델은 빌드 때 `python -m document_ai.download_models --output /opt/models`로 받아 이미지에 넣습니다. 실행 중에는 내려받지 않습니다. PaddleX의 모델 서버 접속 확인도 `PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True`로 끕니다.
- extract-worker 이미지에는 `EXTRACTOR=document_ai`, `DOCUMENT_AI_MODEL_DIR=/opt/models`가 기본으로 들어 있습니다. `.env`에 `EXTRACTOR=mock`을 쓰면 목업으로 돌릴 수 있습니다.
- 판독 모드는 `DOCUMENT_AI_MODE`(`auto` 기본, `paddle`, `accurate`). `accurate`는 기울기·회전 보정, PDF 대조, 제한된 확대 재판독, 누락값 복구를 더 하며 외부 모델은 부르지 않습니다(`preprocess` extra 필요, extract 그룹에 포함). 클러스터는 deploy의 extract-worker 환경변수로 켭니다(#85).
- 추출 결과 재사용 키는 `input_sha256` + `document_ai_version`입니다. `auto`가 아닌 모드는 `document_ai_version`에 `<커밋>+<모드>`로 표시해 다른 모드의 결과를 재사용하지 않습니다. `auto`는 커밋만 써서 이전 결과와 호환됩니다.
- 문서 시나리오(#95): 신청의 `program_code`로 서버가 시나리오를 고르고(`app/worker/scenarios.py`), 시나리오별로 허용하는 계약 버전이 따로 있습니다. 신청값이 없는 신청은 학자금입니다. 학자금이 아닌 시나리오는 `document_ai_version`에 `+scenario=<id>`를 붙여, 같은 파일이라도 학자금 결과를 재사용하지 않습니다. 학자금 호출은 이전과 같아서(document-ai에 `scenario_id`를 넘기지 않음) 기존 결과도 그대로 재사용됩니다. 원문 항목(`+items-v1`)은 학자금에서만 요청하므로 다른 시나리오의 버전에서는 뺍니다. 표시가 길어져 `document_ai_version`을 128자로 늘렸습니다(마이그레이션 0012). 등록된 지원 종류는 학자금(`TUITION`), 자동차등록증(`VEHICLE` → `vehicle_registration`), 진료비 계산서·영수증(`MEDICAL` → `medical`)입니다. document-ai가 accurate를 지원하지 않는 시나리오(`accurate=False`, 지금은 의료비)는 워커가 accurate로 설정돼 있어도 auto로 읽고, 재사용 키에서도 `+accurate`를 뺍니다(실제로 실행한 모드를 남김). followup 허용 값도 시나리오별입니다(의료비는 `hr_review`/`none`). 정책이 없는 시나리오(`policy_review=False`, 지금은 차량·의료비)는 판독 결과를 저장한 뒤 review 작업을 등록하지 않고 바로 HR 확인으로 둡니다. 학자금 정책·J5·금액 산정으로 가지 않습니다.

## 비공개 레포 의존성: 토큰 대신 옆 폴더 clone

`pyproject.toml`의 `extract` 그룹(기본 그룹 아님)에 git 의존성으로 커밋을 고정했고, `uv.lock`에는 GitHub URL과 커밋이 그대로 기록됩니다. Docker 빌드에서는 그 URL을 `git config url.<로컬 clone>.insteadOf`로 바꿔, GitHub 대신 옆 폴더 clone에서 같은 커밋을 가져옵니다.

| 방법 | 판단 | 이유 |
|---|---|---|
| **lock은 git URL + 커밋, 빌드 때 로컬 clone으로 대체** | 채택 | 토큰이 어디에도 필요 없음. 팀원은 평소처럼 clone만 하면 됨. uv가 lock의 커밋을 체크아웃하므로 clone의 현재 브랜치와 무관하게 고정 커밋이 들어감 |
| BuildKit secret으로 GitHub 토큰 전달 | 버림 | 이미지에는 안 남지만, 팀원마다 토큰을 만들어 넘겨야 함. 토큰 관리 대상이 늘어남 |
| path 의존성(`../document-ai`)으로 그 폴더를 그대로 설치 | 버림 | 커밋 고정이 안 됨. clone의 브랜치가 바뀌면 다른 코드가 들어감 |
| document-ai 소스를 backend에 복사(vendoring) | 버림 | 커밋 추적이 사라지고, 바꿀 때마다 복사본 동기화가 필요함 |

- api 이미지와 테스트는 `extract` 그룹을 설치하지 않으므로 document-ai 접근이 필요 없습니다. 토큰과 git 설정이 없는 환경에서 `uv lock --check`, `uv sync --frozen`, `pytest`가 되는 것을 확인했습니다. (backend에는 아직 CI workflow가 없습니다. 만들 때도 이 그룹을 설치하지 않고 목업 추출기로 테스트합니다.)
- 로컬에서 lock을 다시 만들 때도 토큰 없이 로컬 clone을 씁니다:
  ```bash
  GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0="url.file://$(cd ../document-ai && pwd).insteadOf" \
  GIT_CONFIG_VALUE_0=https://github.com/FinalProjP05-6/document-ai uv lock
  ```
- `docker history`에 clone 경로·git 설정이 남지 않는 것을 확인했습니다. 대체 설정은 빌드 단계(`extract-build`)의 한 `RUN` 안에서만 쓰이고, 최종 이미지에는 git도 없습니다.
- lock 갱신 부작용: paddlex가 `pyyaml==6.0.2`를 고정해서 기본 의존성의 pyyaml도 6.0.3 → 6.0.2로 내려갔습니다(lock은 한 버전만 고름). 테스트는 통과합니다.

## Apple Silicon: amd64 에뮬레이션

paddlepaddle 3.3.1은 linux aarch64 wheel이 없어서 extract-worker는 linux/amd64로 빌드하고 맥에서는 에뮬레이션으로 돕니다. 에뮬레이션 안에서 CPU 플래그에 `avx`, `avx2`가 보였고, Paddle이 정상 실행됐습니다. 문서당 처리 시간이 30초 안이라(아래 표), Docker 밖 macOS 네이티브 실행으로 바꿀 필요는 없다고 판단했습니다. 네이티브 실행 시간은 측정하지 않았습니다.

## 처리 시간 측정 (태관 님 요청)

`scripts/measure_document_ai.py`(`python -m scripts.measure_document_ai`로 실행. 명령은 파일 맨 위 설명)로 모드마다 **새 프로세스**에서 같은 파일을 연속 3번 처리했습니다. DB·큐 없이 `DocumentAiExtractor.extract`만 호출합니다. 워커의 예열(`warm_up`)은 하지 않은 상태라 1번째에 Paddle 로딩이 포함됩니다.

- 환경: 맥북 Apple Silicon, Docker Desktop(CPU 10, 메모리 7.75GiB), extract-worker 이미지(linux/amd64 에뮬레이션), document-ai `4f8af6f`
- 입력: `sample.pdf`(generate_sample.py, 텍스트 PDF 1쪽), `sample.png`(같은 PDF를 2배로 렌더링한 1190×1684 PNG)
- 시간은 `extract()` 호출 전체(벽시계)입니다. 괄호는 그중 `timing.extraction_seconds`입니다. review 단계는 모두 0.01초 안팎입니다.

| 모드 | 입력 | 페이지 처리 | 1번째 (초기화 포함) | 2번째 | 3번째 | 최대 RSS (1→3번째) | followup |
|---|---|---|---|---|---|---|---|
| `auto` | 텍스트 PDF | `pymupdf` (OCR 안 탐) | 0.176초 (0.167) | 0.017초 | 0.016초 | 103MB → 103MB | `ready_for_policy_check` |
| `paddle` | 같은 PDF | `paddleocr` (렌더링 후 OCR) | 9.633초 (9.624) | 6.135초 | 6.165초 | 1,323MB → 1,463MB | `hr_review` |
| `auto` | PNG | `paddleocr` | 11.530초 (11.519) | 8.588초 | 8.858초 | 2,029MB → 2,240MB | `hr_review` |

추가 측정:

- **PaddleReader 생성만** 새 프로세스에서 3번: 2.491초 → 0.298초 → 0.323초. 1번째는 Paddle 라이브러리 로딩이 포함됩니다. 지금 document-ai는 OCR이 필요한 문서마다 Reader를 새로 만들므로, 2번째 문서부터 문서당 약 0.3초가 Reader 재생성에 쓰입니다(측정값). 1번째와 2번째 처리 시간 차이(약 3초)가 Reader 생성 차이(약 2.2초)보다 큰데, 나머지는 첫 추론의 준비 비용으로 추정합니다(따로 재지 않음).
- **PNG 10번 연속**: 처리 시간 7.8~11.4초. 최대 RSS는 2,008MB → 2,271MB(3번째) → 2,304MB(8~10번째)로 3번째 이후 거의 늘지 않았습니다. 10번 이상은 재지 않았습니다.
- **PNG가 PDF(paddle)보다 느린 이유**: PNG는 document-ai 안에서 PDF로 바뀐 뒤 2배 렌더링되어 1785×2526으로 OCR됩니다(PDF는 1190×1684). 픽셀 수가 약 2.25배라서 느린 것으로 추정합니다.
- `document_ai` 모듈 import: 0.27~0.29초.

### 2차 측정: document-ai `4d0e2cf` (11/13)

같은 환경·같은 입력 파일·같은 스크립트로 다시 쟀습니다(이미지만 `4d0e2cf`로 다시 빌드). 1회씩만 쟀으므로 차이가 버전 때문인지 실행마다 생기는 편차인지는 구분하지 못합니다.

| 모드 | 입력 | 1번째 (초기화 포함) | 2번째 | 3번째 | 최대 RSS (1→3번째) | followup | 1차(`4f8af6f`) 1/2/3번째 |
|---|---|---|---|---|---|---|---|
| `auto` | 텍스트 PDF | 0.134초 (0.125) | 0.017초 | 0.016초 | 103MB → 103MB | `ready_for_policy_check` | 0.176 / 0.017 / 0.016초 |
| `paddle` | 같은 PDF | 10.219초 (10.209) | 5.445초 | 5.223초 | 1,310MB → 1,438MB | `hr_review` | 9.633 / 6.135 / 6.165초 |
| `auto` | PNG | 11.393초 (11.382) | 7.077초 | 8.467초 | 2,023MB → 2,263MB | `hr_review` | 11.530 / 8.588 / 8.858초 |

- PaddleReader 생성만 3번: 3.218초 → 0.314초 → 0.332초(1차 2.491 → 0.298 → 0.323초).
- `document_ai` 모듈 import: 0.28~0.37초(1차 0.27~0.29초).
- compose 실행(워커 예열 3.72초)에서 문서당 `process_ms`: 텍스트 PDF 247ms, PNG 9,410ms(1차 256ms, 9,484ms).
- 페이지 처리 방식(`pymupdf`/`paddleocr`)과 followup은 1차와 같았습니다.

### 태관 님께 전달할 요약

1. 에뮬레이션(맥, amd64)에서 OCR 문서 1건은 첫 문서 9.6~11.5초, 이후 6.1~8.9초입니다.
2. 문서마다 Reader를 새로 만드는 비용은 2번째부터 약 0.3초입니다. 대부분은 OCR 추론 시간입니다. document-ai #21에서 Reader 주입(`ocr_reader`)이 생겨 BE는 `DocumentAiExtractor._reader_options()`에서 예열한 Reader를 넘깁니다(#85).
3. 워커는 시작할 때 Reader를 한 번 만들어 둡니다(예열 2.7~3.3초). 모델 파일 누락 같은 배포 문제를 작업을 받기 전에 잡기 위해서입니다. #85부터 이 Reader를 모든 문서에 재사용합니다(이전에는 문서마다 하나 더 만들었음).
4. 이미지 입력의 `evidence[].bbox`는 업로드한 이미지 픽셀이 아니라 렌더링 크기(`pages[].width/height`, 위 예에서 1785×2526) 기준입니다. FE에 함께 알려야 합니다.

## compose 실행 결과 (업로드 → 실제 OCR → 조회)

| 날짜 | 환경 | 입력 | 예열 | 처리 (`process_ms`) | 결과 |
|---|---|---|---|---|---|
| 11/12 | 개발 스택(기존 볼륨) | `sample.pdf` | 2.74초 | 256ms | `hr_review` 화면, followup `ready_for_policy_check` |
| 11/12 | 개발 스택(기존 볼륨) | `sample.png` | 〃 | 9,484ms | `hr_review` 화면, followup `hr_review` |
| 11/12 | 새 clone·새 볼륨·`.env` 없음 | `sample.png` | 3.26초 | 8.76초(`total_seconds`) | `hr_review` 화면, followup `hr_review` |

PNG(OCR)에서는 `student_name`, `payment_month`, `gross_education_amount` 등이 `not_found`, `academic_year`, `education_burden_amount`가 `needs_review`였습니다. 텍스트 PDF에서는 모두 `extracted`였습니다(서식에 없는 `applicant_name`, `student_relationship`, `use_purpose`는 `not_found`). OCR 품질 판단은 document-ai 쪽 일이고, BE는 결과를 그대로 저장합니다.

## 실행 기록 (4단계: 문서별 대기·처리 시간)

extract-worker는 문서(작업 시도)마다 JSON 한 줄을 남깁니다(`app/worker/job_log.py`). id·코드·시간만 들어가고 파일명·필드 값·오류 메시지는 넣지 않습니다. 처리 시간이 `EXTRACT_SLOW_SECONDS`(기본 30초)를 넘으면 같은 줄이 `"level":"WARNING"`, `"slow":true`로 나옵니다. 강제 중단은 하지 않습니다(멈춘 작업은 lease가 만료되면 다시 가져감).

```json
{"ts":"2026-11-12T00:39:...","level":"INFO","event":"extract_job","job_id":3,"document_id":2,"run_id":"…","attempt":1,"max_attempts":3,"outcome":"succeeded","error_code":null,"document_ai_version":"4f8af6fb…","reused":false,"followup_action":"hr_review","queue_wait_ms":861,"since_enqueue_ms":861,"claim_ms":5.6,"process_ms":9294,"extraction_ms":9258,"review_ms":13,"document_ai_total_ms":9271,"slow":false,"slow_threshold_s":30.0}
```

- `queue_wait_ms`: 실행할 수 있게 된 때(처음 등록, 재시도 대기가 끝난 때, lease 만료)부터 claim까지. `since_enqueue_ms`: 작업 등록부터 이번 claim까지(이전 시도와 재시도 대기 포함). 둘 다 DB 시계로 claim 쿼리 안에서 계산합니다.
- `process_ms`: 워커가 잰 처리 전체(파일 읽기 + document-ai + 저장). `extraction_ms`/`review_ms`/`document_ai_total_ms`: document-ai `timing`. 이전 결과를 재사용하면(`reused: true`) document-ai를 돌리지 않았으므로 `null`입니다.

### 사례별 결과

11/12 09:39~09:52, 새 DB(재사용 없음), 개발 스택과 분리한 compose 프로젝트, extract-worker 1개, 맥 에뮬레이션. 예열(Reader 생성) 2.81초. 입력은 "큰 이미지" 행(3000×4000)을 빼면 모두 1190×1684 가상 문서입니다.

| 사례 | 입력 | 시도 | 대기 (`queue_wait_ms`) | 처리 (`process_ms`) | 그중 추출 / 검토 | followup | 필드 상태 | 화면 |
|---|---|---|---|---|---|---|---|---|
| 정상 | 텍스트 PDF | 1 | 842ms | 170ms | 119 / 9ms | `ready_for_policy_check` | extracted 10, not_found 3 | `hr_review` |
| 정상(OCR) | 같은 PDF를 렌더링한 PNG | 1 | 861ms | 9,294ms | 9,258 / 13ms | `hr_review` | extracted 3, not_found 8, needs_review 2 | `hr_review` |
| 판독 불가 | 저해상도·흐림 처리 PNG | 1 | 751ms | 6,581ms | 6,541 / 10ms | `hr_review` (`READING_REVIEW_REQUIRED`) | not_found 9 | `hr_review` |
| 파일 손상 (1차, 09:39) | 뒷부분을 자른 PNG (2,000바이트) | 3 | 612 / 44 / 93ms | 19 / 11 / 21ms | – | – | – | `system_failed` (`EXTRACTION_FAILED`, `category: system`) |
| 파일 손상 (2차, 09:51, 업로드 검사 추가 후) | 같은 파일 | – | – | – | – | – | – | 업로드가 422 `INVALID_DOCUMENT`로 거절됨. 문서·작업이 등록되지 않고 워커 로그도 없음 |
| 큰 이미지 (09:52) | 같은 PNG를 3000×4000(12MP)으로 키운 PNG | 1 | 546ms | 469ms | – | – | – | `system_failed` (`IMAGE_TOO_LARGE`, `category: input`, 재시도 안 함) |

동시에 3건(서로 다른 PNG)을 올렸을 때:

| 순서 | 대기 | 처리 |
|---|---|---|
| 1 | 756ms | 8,970ms |
| 2 | 9,695ms | 9,464ms |
| 3 | 19,132ms | 9,660ms |

- 혼자 올린 문서의 대기 0.6~0.9초는 워커가 할 일이 없을 때 1초마다 확인하기 때문입니다(`WORKER_POLL_SECONDS=1.0`).
- 워커가 1개라 동시에 올린 문서는 하나씩 처리되고, 뒤 문서의 대기가 앞 문서 처리 시간만큼 늘었습니다. 업무량(회차당 약 120건)에서 몰리면 어떻게 될지는 재지 않았습니다.
- 30초를 넘은 문서는 없어 경고 로그는 나오지 않았습니다. 경고 동작은 테스트(`tests/test_job_log.py`)로 확인했습니다.
- 호출당 모델 초기화 시간: 지금 document-ai는 OCR 문서마다 Reader를 새로 만들고, 그 비용은 2번째 호출부터 약 0.3초입니다(위 "PaddleReader 생성만" 측정).
- 예열 시간은 실행마다 2.74 / 3.26 / 3.30 / 2.81초였습니다.

### `4d0e2cf`로 교체 후 다시 확인한 사례 (11/13)

11/13 개발 스택(기존 볼륨. 11/12에 `4f8af6f`로 같은 파일을 처리한 결과 13행이 남아 있음), extract-worker 1개, 맥 에뮬레이션, 예열 3.72초.

| 사례 | 입력 | 시도 | 처리 (`process_ms`) | 결과 | 화면 |
|---|---|---|---|---|---|
| 정상 | 텍스트 PDF(`sample.pdf`) | 1 | 247ms | 저장됨. followup `ready_for_policy_check`, extracted 10 / not_found 3. `reused: false`: 같은 파일의 `4f8af6f` 결과가 DB에 있지만 버전이 달라 재사용하지 않고 새로 추출 | `hr_review` |
| 정상(OCR) | PNG(`sample.png`) | 1 | 9,410ms | 저장됨. followup `hr_review`, extracted 3 / not_found 8 / needs_review 2(1차와 같음) | `hr_review` |
| NUL 포함 | `sample.pdf`에 `SYNTHETIC\000NUL LINE` 텍스트를 덧붙인 가상 PDF. PyMuPDF `get_text()`에 `\x00`이 나오는 것을 확인 | 1 | 58ms | **저장됨**(#27 효과). 저장된 결과에 `\u0000`이 없고 해당 줄은 `SYNTHETICNUL LINE`. 필드는 정상 PDF와 같음 | `hr_review` |
| PNG 압축 데이터 손상 | `sample.png`의 IDAT 일부를 뒤집고 CRC를 다시 계산한 PNG. Pillow `verify()` 통과, `load()` 실패 | 1 | 25ms | 업로드 검사 통과 → document-ai **`INVALID_DOCUMENT`**(#18 효과). 재시도 없이 `failed` | `system_failed` (`INVALID_DOCUMENT`, `category: input`) |
| 재사용 | `sample.pdf` 다시 업로드 | 1 | 14ms | `reused: true`, `reused_from_id`는 위 정상 행(`4d0e2cf` 결과). document-ai 실행 안 함 | `hr_review` |

- NUL 사례를 `4f8af6f`로 다시 돌려 보지는 않았습니다. 이전에는 `tests/test_save_failure.py`(NUL을 넣은 목업 결과)로 `RESULT_SAVE_FAILED`(SQLSTATE `22P05`)를 확인했고, `4f8af6f`의 `pipeline.py`에는 NUL 제거가 없었습니다(코드 확인).
- 뒷부분을 자른 PNG는 지금도 업로드 단계에서 422로 거절되므로 document-ai까지 가지 않습니다(11/12 2차 행).

### 손상된 이미지가 시스템 실패로 3번 재시도됨 → 업로드 단계에서 거절 (11/12)

1차 실행에서 뒷부분이 잘린 PNG를 document-ai가 `INVALID_DOCUMENT`(입력 문제, 재시도 안 함)가 아니라 `EXTRACTION_FAILED`(시스템 오류, 재시도)로 돌려줬습니다. 그래서 같은 실패를 3번 반복하고(약 16초) 화면에 `category: system`으로 나왔습니다. 파일을 다시 올리면 해결되는 문제인데 시스템 장애처럼 보였습니다. 당시 업로드 API는 PDF만 열어 확인하고 PNG·JPEG는 앞 8바이트만 봤습니다.

- ~~방법 후보: document-ai가 `INVALID_DOCUMENT`로 분류 / BE 업로드 검사에서 거절~~ → BE 업로드 검사로 막기로 함(11/12). document-ai 분류는 고치지 않고 태관 님께 요청합니다("남은 일").
- `app/upload_rules.py`가 PNG·JPEG를 Pillow로 열어 확인하고, 실패하면 PDF 손상과 같은 422 `INVALID_DOCUMENT`로 거절합니다. 2차 실행에서 같은 파일이 업로드 단계에서 거절되는 것을 확인했습니다.
  - PNG는 `verify()`를 씁니다. 모든 chunk를 읽고 CRC를 확인하며 픽셀은 풀지 않습니다.
  - JPEG는 `verify()`가 압축 데이터를 읽지 않아서, 절반을 자른 JPEG도 통과했습니다(확인함). 그래서 JPEG는 1/8 크기로 디코딩(`draft` + `load`)해서 확인합니다. 잘린 JPEG가 이 방식으로 잡히는 것과, 4000×5660 JPEG 확인에 5ms 걸리는 것을 확인했습니다.
  - Pillow는 api 기본 의존성으로 추가했습니다(이미지 크기 변화는 위 "이미지 분리" 표).

### 확인 필요: 12MP 사진이 `IMAGE_TOO_LARGE`로 실패함

3000×4000(12MP) PNG를 올리면 document-ai가 `IMAGE_TOO_LARGE`로 실패합니다(측정값, 위 표). 휴대폰으로 증빙을 찍으면 흔히 나오는 크기입니다. 업로드 API(12MiB 제한)는 통과하므로 신청자에게는 "시스템 실패"로 보입니다.

- 원인(코드 기준 계산): document-ai `pipeline.py`는 이미지를 PDF로 바꾼 뒤(1px → 0.75pt) 2배로 렌더링한 픽셀 수가 `max_pixels`(기본 24,000,000)를 넘으면 거절합니다. 렌더링 픽셀 수는 원본의 약 2.25배이므로, 원본이 약 1,070만 화소를 넘으면 실패합니다. 12MP 한 점만 실제로 확인했고 경계값은 재지 않았습니다.
- BE에서 정할 수 있는 것(아직 안 함): 업로드 때 화소 수를 확인해 미리 `IMAGE_TOO_LARGE`(422)로 안내하거나, 서버에서 줄여서 넘기는 방법이 있습니다. 어느 쪽이든 document-ai의 제한·렌더링 배율과 맞춰야 하므로 태관 님과 정합니다.

## 결정

- **`document_quality`는 `None`으로 유지 (11/12 태관 님과 합의).** OCR에서 값이 빠졌다는 이유만으로 `unreadable`을 넣지 않습니다. 보완 요청은 HR이 확정합니다.
  - 근거: document-ai `4f8af6f`의 `review_extraction`은 호출자가 `document_quality="unreadable"`을 넘길 때만 `reject_and_request_reupload`를 냅니다(허용 값 `None`/`readable`/`unreadable`, 근거 `basis: caller_quality_assessment`). docstring에는 이 값이 OCR이나 신청값이 아니라 이미지를 따로 읽어 판단한 결과여야 한다고 적혀 있습니다. OCR 누락은 흐린 사진 말고도 서식 차이 등으로 생기므로, 그것만으로 판독 불가라고 정하면 신청자 잘못처럼 보일 수 있습니다.
  - 결과: 실제 OCR에서는 판독이 나빠도 followup이 `hr_review`까지만 나옵니다(아래 판독 불가 사례). 화면의 `reupload_candidate`(파일 보완 요청 후보)는 document-ai가 이 followup을 낼 때만 나오므로 지금 실제 OCR에서는 나오지 않습니다. 보완 요청은 HR 결정 단계(`hr_decision`)에서 다룹니다. `docs/api-examples/claim-reupload-candidate.json`은 목업 추출기로 만든 예시로 남겨 둡니다.
  - ~~확인 필요: 누가(BE·document-ai) 어떤 `document_quality` 값을 만들어 넘길지 태관 님과 정해야 함~~ → 위 결정으로 닫음(11/12).

## 남은 일

- ~~**태관 님께 `EXTRACTION_FAILED` → `INVALID_DOCUMENT` 분류 요청**~~ → **해결 (document-ai #18, 11/13 확인)**: PyMuPDF 디코딩 오류는 `INVALID_DOCUMENT`, 그 밖의 열기 실패는 `EXTRACTION_FAILED`로 나뉘었습니다. 아래는 당시 기록: 잘린 이미지를 열거나 렌더링하다 실패하면 지금은 `EXTRACTION_FAILED`(재시도 대상)가 나옵니다. BE 업로드 검사로 막았지만, document-ai를 직접 쓰는 다른 곳에서도 입력 문제로 분류되도록 요청합니다. BE는 document-ai를 고치지 않습니다.
- **PNG 압축 데이터 손상은 아직 업로드에서 못 막음 (11/12 확인)** → **document-ai가 `INVALID_DOCUMENT`로 분류 (11/13 확인)**: 업로드는 여전히 통과하지만, 작업이 재시도 없이 `failed`(`category: input`)로 끝납니다(위 11/13 표). BE 업로드 검사에서 디코딩까지 할지는 정하지 않았습니다. 아래는 당시 기록: chunk 구조·CRC는 맞고 압축 데이터(IDAT)만 깨진 PNG는 Pillow `verify()`를 통과합니다(`verify()`는 압축을 풀지 않음. 같은 파일을 `load()`하면 `broken data stream`으로 실패). 그래서 업로드 검사를 통과해 작업이 등록됩니다. document-ai에서 어떤 코드로 실패하는지는 돌려 보지 않았습니다(잘린 PNG처럼 `EXTRACTION_FAILED`일 것으로 추정). 위 `INVALID_DOCUMENT` 분류 수정과 맞춰서 처리하기로 했습니다(BE에서 디코딩까지 할지, document-ai 분류만 고칠지 그때 정함).
- **조회 쪽 방어 (안 함)**: 검사 추가 전에 이미 저장된 잘못된 `extraction_results` 행은 그 문서의 `GET /claims/{id}`를 500으로 깨뜨립니다(테스트로 확인, 11/12 개발 DB 16행 중 0건). 저장·재사용은 `_check`가 막고, 조회 쪽 방어는 필요해지면 추가합니다.
- ~~**저장 실패 로그의 남은 노출 경로 (11/12 확인, 안 고침)**~~ → **고침 (11/12, PR #6)**: `hide_parameters=True`(app/db.py)는 SQLAlchemy가 붙이는 매개변수 값만 숨깁니다. Postgres 오류 메시지 자체에 값이 들어가는 경우(예: `invalid input syntax for type integer: "…"`, JSON 오류의 `CONTEXT: JSON data, line 1: …` 앞부분)는 그대로 남습니다. 실제로 OCR 텍스트에 NUL 문자(`\x00`)가 있으면 `extraction_results` 저장이 JSONB 오류(SQLSTATE `22P05`)로 실패하고, 그 CONTEXT에 NUL 앞 텍스트 일부가 들어갑니다. ~~이 예외가 `run_once` 밖으로 나가 작업이 `running`으로 남음(재현), lease 만료 후 `LEASE_EXPIRED`로 끝날 것으로 추정. 처리 방식은 따로 정함~~
  - 지금: 결과 저장(`complete`) 중 DB 예외를 잡습니다(트랜잭션은 롤백되어 아무것도 저장되지 않음). 로그에는 `RESULT_SAVE_FAILED`와 SQLSTATE만 남기고 메시지·값은 남기지 않습니다. SQLSTATE `22xxx`(데이터 오류, NUL 포함)는 다시 해도 같으므로 재시도 없이 바로 `failed`(`category: system`), 연결 끊김 같은 그 밖의 DB 오류는 재시도합니다.
  - 워커 루프는 예상 못 한 예외의 메시지를 남기지 않고 예외 종류와 job id만 남깁니다. 전체 traceback은 `LOG_TRACEBACKS=true`일 때만 남깁니다(디버그용. 메시지에 값이 들어갈 수 있음).
  - NUL 처리는 두 단계입니다.
    - document-ai #27 이후: PDF 텍스트와 OCR 줄의 NUL은 document-ai가 지우므로, NUL이 든 문서도 저장에 성공합니다(위 11/13 표).
    - BE: 그래도 결과에 NUL이 남아 있으면 BE는 값을 바꾸지 않고, 저장하지 않은 채 `RESULT_SAVE_FAILED`(SQLSTATE 22xxx, 재시도 없음)로 끝냅니다. 이 경로는 `tests/test_save_failure.py`(목업 결과)로 확인했습니다.
- ~~**태관 님 확인: document-ai에서 NUL을 걸러야 하는지**~~ → **document-ai #27에서 NUL 제거 (11/13 확인)**: PDF 텍스트와 OCR 줄에서 NUL만 지우고 파서·근거에 넘깁니다. NUL이 든 가상 PDF가 저장에 성공했습니다(위 11/13 표). BE의 저장 실패 처리(`RESULT_SAVE_FAILED`)는 그대로 둡니다. 아래는 당시 기록: OCR·PDF 텍스트에 NUL 문자가 들어가면 BE는 그 결과를 저장하지 못하고 시스템 실패로 끝냅니다(위). document-ai가 결과를 만들 때 NUL을 걸러야 하는지, 걸러야 한다면 원문 보존(근거 텍스트) 규칙과 어떻게 맞출지 확인이 필요합니다. 실제 문서에서 NUL이 나온 적은 아직 없습니다(테스트로 넣어 본 경우만).
- **태관 님과 12MP 사진 처리 방식 결정**: 위 "확인 필요" 참고.
- **Reader 주입 인터페이스**: document-ai에 추가되면 `_reader_options()`를 바꾸고 위 표를 다시 잽니다.
- ~~**#18 머지 후 SHA 교체**~~ → **교체함 (11/13, 이슈 #25, main `4d0e2cf`)**. 당시 기록: #18이 머지되고 main SHA를 받을 때까지 `4f8af6f`를 유지합니다(11/12). squash 머지면 커밋이 바뀌고 `feature/15-port-document-reading` 브랜치가 지워질 수 있습니다. 그러면 새 clone에 `4f8af6f`가 없어 빌드가 실패하므로, SHA를 받으면 바로 `pyproject.toml`의 `rev`와 lock을 바꿔야 합니다.

### 원문 항목 선택적 저장 (계약 검토용)

`DOCUMENT_AI_INCLUDE_ITEMS=false`가 기본입니다. 켜면 `include_items=True`로 받은
원문 항목을 `extraction_results.item_result`에 별도 저장합니다(마이그레이션 0011 선행).
HR 전용 `GET /claims/{claim_id}/documents/{document_id}/items`로 조회할 수 있으며,
기존 reading·J5·금액 계산에는 섞지 않습니다. 계약 검토와 전후 검증은
[source-items-handoff.md](source-items-handoff.md),
[문서별 결과](source-items-evaluation.md)를 참조하세요.
