# 실제 OCR 연결 (document-ai)

extract-worker가 목업 대신 document-ai `extract_for_review`로 추출합니다. 이 문서는 연결 방식, 측정값, 확인이 필요한 항목을 기록합니다.

- document-ai: PR #18, 커밋 `4f8af6fb52673417c18bb918af2beecab47b7dca` 고정 (아직 미병합. 머지되면 main SHA로 교체)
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
- clone의 현재 브랜치는 상관없습니다. 빌드가 clone에서 `uv.lock`에 고정된 커밋을 가져옵니다. 단, clone에 그 커밋이 있어야 합니다(지금은 원격 브랜치 `feature/15-port-document-reading`에 있어 새 clone에 포함됨).
- clone이 없으면 빌드가 `additional privileges requested: pass "--allow=fs.read=.." to grant requested privileges`로 실패합니다(Docker Compose v5.7.0에서 확인). 권한 문제가 아니라 clone이 없다는 뜻입니다.
- 새 clone, `.env`·`data/`·볼륨 없음, `--no-cache` 빌드로 업로드 → 실제 OCR → 조회까지 확인했습니다(11/12, 아래 표). 단 BuildKit의 uv 캐시는 남아 있었으므로, 패키지를 처음 받는 팀원 노트북의 첫 빌드는 이보다 오래 걸립니다(측정 안 함).

## 이미지 분리

| 이미지 | target | 플랫폼 | 디스크 사용량 | 압축 크기 | 들어 있는 것 |
|---|---|---|---|---|---|
| api | `api` | 호스트 (맥: arm64) | 425MB | 98.4MB | 기본 의존성만. document-ai·Paddle 없음(이미지 안에서 import 불가 확인) |
| extract-worker | `extract-worker` | linux/amd64 | 2.51GB | 578MB | + `extract` 그룹(document-ai, paddleocr 3.3.2, paddlepaddle 3.3.1, OpenCV), 모델 18MB |

`docker image ls --tree` 값입니다(11/12, 맥북 Apple Silicon, Docker Desktop 29.9.3). 컨테이너 안 `du -sxh /`는 api 308M, extract-worker 1.8G였습니다. `/opt/venv`만 1.5G입니다.

- `docker compose build --no-cache`(api + extract-worker): 57초. uv 캐시가 남아 있는 상태입니다.
- 모델은 빌드 때 `python -m document_ai.download_models --output /opt/models`로 받아 이미지에 넣습니다. 실행 중에는 내려받지 않습니다. PaddleX의 모델 서버 접속 확인도 `PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True`로 끕니다.
- extract-worker 이미지에는 `EXTRACTOR=document_ai`, `DOCUMENT_AI_MODEL_DIR=/opt/models`가 기본으로 들어 있습니다. `.env`에 `EXTRACTOR=mock`을 쓰면 목업으로 돌릴 수 있습니다.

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

`scripts/measure_document_ai.py`로 모드마다 **새 프로세스**에서 같은 파일을 연속 3번 처리했습니다. DB·큐 없이 `DocumentAiExtractor.extract`만 호출합니다. 워커의 예열(`warm_up`)은 하지 않은 상태라 1번째에 Paddle 로딩이 포함됩니다.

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

### 태관 님께 전달할 요약

1. 에뮬레이션(맥, amd64)에서 OCR 문서 1건은 첫 문서 9.6~11.5초, 이후 6.1~8.9초입니다.
2. 문서마다 Reader를 새로 만드는 비용은 2번째부터 약 0.3초입니다. 대부분은 OCR 추론 시간입니다. Reader 주입이 생기면 BE는 `DocumentAiExtractor._reader_options()` 한 곳만 바꿉니다.
3. 워커는 시작할 때 Reader를 한 번 만들어 둡니다(예열 2.7~3.3초). 모델 파일 누락 같은 배포 문제를 작업을 받기 전에 잡기 위해서입니다. 지금은 document-ai가 이 Reader를 받지 못하므로, 메모리에 Reader가 하나 더 올라가 있습니다.
4. 이미지 입력의 `evidence[].bbox`는 업로드한 이미지 픽셀이 아니라 렌더링 크기(`pages[].width/height`, 위 예에서 1785×2526) 기준입니다. FE에 함께 알려야 합니다.

## compose 실행 결과 (업로드 → 실제 OCR → 조회)

| 날짜 | 환경 | 입력 | 예열 | 처리 (`process_ms`) | 결과 |
|---|---|---|---|---|---|
| 11/12 | 개발 스택(기존 볼륨) | `sample.pdf` | 2.74초 | 256ms | `hr_review` 화면, followup `ready_for_policy_check` |
| 11/12 | 개발 스택(기존 볼륨) | `sample.png` | 〃 | 9,484ms | `hr_review` 화면, followup `hr_review` |
| 11/12 | 새 clone·새 볼륨·`.env` 없음 | `sample.png` | 3.26초 | 8.76초(`total_seconds`) | `hr_review` 화면, followup `hr_review` |

PNG(OCR)에서는 `student_name`, `payment_month`, `gross_education_amount` 등이 `not_found`, `academic_year`, `education_burden_amount`가 `needs_review`였습니다. 텍스트 PDF에서는 모두 `extracted`였습니다(서식에 없는 `applicant_name`, `student_relationship`, `use_purpose`는 `not_found`). OCR 품질 판단은 document-ai 쪽 일이고, BE는 결과를 그대로 저장합니다.

## 확인 필요

- **실제 OCR에서 `reject_and_request_reupload`가 나오지 않음.** document-ai `4f8af6f`의 `review_extraction`은 호출자가 `document_quality="unreadable"`을 넘길 때만 이 followup을 냅니다(허용 값 `None`/`readable`/`unreadable`, 근거 `basis: caller_quality_assessment`). docstring에는 이 값이 OCR이나 신청값이 아니라 이미지를 따로 읽어 판단한 결과여야 한다고 적혀 있습니다. BE는 지금 `document_quality=None`으로 호출하므로, 판독이 나빠도 `hr_review`까지만 나옵니다. 누가(BE·document-ai) 어떤 값을 만들어 넘길지 태관 님과 정해야 합니다. 정하기 전까지 코드는 바꾸지 않습니다. 그동안 "보완 요청 후보" 화면 예시는 목업 추출기로 만든 것만 있습니다.
- **Reader 주입 인터페이스**: document-ai에 추가되면 `_reader_options()`를 바꾸고 위 표를 다시 잽니다.
- **#18 머지 후 SHA 교체**: squash 머지면 커밋이 바뀌고 `feature/15-port-document-reading` 브랜치가 지워질 수 있습니다. 그러면 새 clone에 `4f8af6f`가 없어 빌드가 실패하므로, 머지 직후 `pyproject.toml`의 `rev`와 lock을 main SHA로 바꿔야 합니다.
