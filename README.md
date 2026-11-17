# Backend — 증빙 검수 서비스

신청·파일·권한·검수 작업·HR 결정·이력을 관리하는 업무 API 저장소입니다.

## 담당 범위

- 신청·문서 ID, 제출 버전, 파일 저장, 권한
- 검수 작업 접수·진행 상태·타임아웃·재시도·중복 실행 방지
- 신청값 비교·금액 계산·조건별 결과 종합
- 적용 규정·버전·지원 종류 설정 저장
- HR 결정·정정·보완·감사 이력
- DB 설계·마이그레이션·통합 실행·BE 배포·기본 인프라 설정

## 연결 구조

`frontend → backend → ai 모듈(패키지 또는 서비스)`

- [frontend](https://github.com/FinalProjP05-6/frontend)에는 안정적인 업무 응답을 제공합니다.
- [ai](https://github.com/FinalProjP05-6/ai)와 공통 입력/출력·실패 형식을 합의합니다.
- AI를 별도 HTTP 서버로 띄울지 버전 고정 패키지로 연결할지는 팀이 결정합니다. 저장소 분리와 실행 서버 분리는 별개입니다.
- 작업 실패와 신청 반려, 시스템 권고와 HR 최종 결정을 각각 분리합니다.

## 첫 작업

1. 공통 사례·규정·필드·상태를 합의합니다.
2. API 초안과 DB 초안을 함께 작성합니다.
3. 파일 접수→가상 AI 응답→HR 결정·이력 저장을 먼저 연결합니다.
4. 실제 AI 모듈로 교체하고 실패·재시도·권한을 확인합니다.

[연동 협의 항목](docs/INTEGRATION.md)

## 로컬 실행 (시험 구현 단계)

요구사항: Docker, **Docker Compose 2.24.0 이상** (`docker compose version`으로 확인. `env_file`의 `required: false`를 씁니다)

```bash
# 처음 한 번: backend 옆 폴더에 document-ai clone (extract-worker 빌드에 필요. GitHub 토큰은 필요 없음)
git clone https://github.com/FinalProjP05-6/document-ai.git ../document-ai
docker compose up
```

- review-worker는 연동 검증용 예제 정책(`TUITION-INTEGRATION-v1-draft`, 실제 사규 검사 아님)과 Decision 목업으로 규정 검사 결과를 저장합니다. 키가 필요 없습니다. 자세한 내용은 [docs/review-worker.md](docs/review-worker.md)에 있습니다.
- extract-worker는 실제 OCR(document-ai, Paddle)로 추출하며 linux/amd64 이미지입니다. Apple Silicon에서는 에뮬레이션으로 돌고, OCR 문서 1건에 약 6~12초 걸립니다. 자세한 내용과 측정값은 [docs/real-ocr.md](docs/real-ocr.md)에 있습니다.
- document-ai clone이 없으면 빌드가 `additional privileges requested: pass "--allow=fs.read=.."`로 실패합니다. clone 위치가 다르면 `DOCUMENT_AI_DIR`로 지정합니다.
- 업로드 파일은 기본으로 로컬 디스크(`data/uploads`)에 저장합니다. 클러스터에서는 `STORAGE_BACKEND=s3`로 S3를 씁니다([docs/storage.md](docs/storage.md)).
- `.env` 없이도 실행됩니다. compose에 로컬 컨테이너 DB 전용 기본값이 있고, 바꾸려면 `.env.example`을 `.env`로 복사해 고칩니다.
- 포트는 `127.0.0.1`에만 열립니다. API `http://localhost:8000/docs`, DB `localhost:15432`.
- DB 호스트 포트가 5432가 아니라 15432인 이유: 로컬에 설치한 Postgres가 5432를 쓰면 충돌하기 때문입니다. 바꾸려면 `.env`의 `DB_PORT`를 고칩니다. 컨테이너끼리는 `db:5432`로 접속합니다.

### 로컬 실행 문제 해결

- **브랜치를 바꾸거나 pull한 뒤에도 `docker compose up`만 하면 됩니다.** api·extract-worker·review-worker에 `pull_policy: build`가 있어 `up`할 때마다 이미지를 다시 빌드합니다. 예전 이미지를 직접 지울 필요가 없습니다.
- **`POSTGRES_PASSWORD`를 바꿨더니 DB 접속이 실패하는 경우:** Postgres 비밀번호는 DB 볼륨을 처음 만들 때만 적용됩니다. `docker compose down -v`로 볼륨을 지운 뒤 다시 `docker compose up` 합니다. 로컬 DB 데이터도 함께 지워집니다.

## 협업

- `main`은 함께 실행 가능한 상태로 유지하고 `feat/...`, `fix/...`, `docs/...` 브랜치에서 작업한 뒤 PR을 만듭니다.
- PR에는 변경 목적·확인한 결과·연결 저장소 변경 여부를 적습니다. 가능한 경우 팀원 리뷰 후 병합합니다.
- 새 작업은 노션 작업 보드와 연결합니다. 규정·기능·기술은 팀 합의 전에 확정 사항으로 표현하지 않습니다.
- API 키·실제 구성원의 증빙·민감정보는 커밋하지 않습니다. `.env.example`에는 실제 키 대신 빈 값/예시만 둡니다.
- 기존 개인 목업은 참고자료이며 팀 공통 데이터나 실제 AI 검수 결과로 취급하지 않습니다.

## 현재 상태

저장소 생성과 역할 안내만 준비됐습니다. 프레임워크·실행 명령·상태 계약·모델은 아직 확정되지 않았습니다. 소스 코드가 연결되면 실행 방법과 환경변수를 이 README에 추가합니다.
