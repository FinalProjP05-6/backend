# FastAPI 시험 구현(spike) 결과

## 실행 조건
- 도구: Claude Code, 모델 Opus 5.5, effort medium (3번 항목은 high로 올릴 예정)
- effort 변경 기록:
  - 1번: medium
  - 2번: medium

## 목표와 통과 기준 (실행 전 고정)
4시간 안에 아래 4개를 만들 수 있는지 확인한다. **앞의 3개 중 2개 이상을 못 만들면 실패이고, 그때는 NestJS로 간다.**

1. 파일 업로드 → 디스크 저장 → documents 행 생성
2. 신청(또는 작업) 상태 조회 API
3. 워커가 `SELECT … FOR UPDATE SKIP LOCKED`로 작업 한 건을 가져와 AI 목업 응답을 저장
4. 다른 팀원 노트북에서 `docker compose up` 한 번으로 실행

추가 30분: `JobQueue` 메모리 구현으로 바꿔 끼워 테스트가 통과하는지 확인.

## 항목별 결과
| 항목 | 시작 | 끝 | 소요 | 결과 |
|---|---|---|---|---|
| 1. 업로드 → 저장 → documents | 11:34 | 11:41 | 7분 | 통과 |
| 2. 상태 조회 API | 11:41 | 11:42 | 1분 | 통과 |
| 3. 워커 SKIP LOCKED + 목업 저장 | | | | |
| 4. docker compose up 한 번 | | | | |
| 추가. 메모리 JobQueue 교체 | | | | |

## 진행 중 결정
- **AI 목업 응답은 확정 계약이 아니다.** `docs/INTEGRATION.md`에 필드·상태값이 아직 없어서, 그 문서의 "추출"·"오류" 항목을 옮긴 임시 형식을 썼다. `read_status`는 팀이 11/9에 합의한 이름(READ / BLANK / UNREADABLE / MISSING)을 쓰고, 0원은 `READ` + `value: 0`으로 표현한다. AI 팀 계약이 INTEGRATION.md에 올라오면 그 형식으로 바꾼다.
- **compose 위치는 레포 루트(`compose.yaml`).** INTEGRATION.md는 "배포 디렉터리에서 통합 실행 구성을 관리"한다고 하지만, 통과 기준 4번이 `docker compose up` 한 줄이라 루트에 뒀다. FE·AI까지 포함한 통합 실행 구성은 11/12(1차 통합)에 `deploy/`에 만든다.

## 막혔던 점과 해결
- **(1번) Docker 데몬이 꺼져 있었다.** `docker compose up`이 소켓 없음으로 실패했다. Docker Desktop을 켜고 다시 실행했다.
- **(1번) 로컬 Postgres와 5432 포트 충돌.** 호스트에 Homebrew Postgres가 5432를 쓰고 있어서, 테스트가 compose db 대신 그쪽에 붙어 `role "app" does not exist`가 났다. compose db의 호스트 포트를 `${DB_HOST_PORT:-5433}`으로 바꿨다. 팀원 노트북에서도 생길 수 있는 문제라 기본값을 5433으로 뒀다.
- **(2번) SQLAlchemy 2.1 deprecation 경고.** `select().distinct(컬럼)`으로 DISTINCT ON을 쓰면 경고가 난다. `postgresql.distinct_on`을 `.ext()`로 붙이는 방식으로 바꿨다.

## NestJS와 비교한 체감
- **(1번)** 업로드는 `UploadFile` 인자 하나로 끝나서 Nest의 `FileInterceptor` + Multer 설정보다 짧다. 다만 multipart 처리에 `python-multipart`를 따로 설치해야 하는 걸 미리 알아야 한다.
- **(1번)** `Depends(get_session)`가 Nest의 요청 스코프 provider와 비슷하다. 테스트에서 `app.dependency_overrides`로 큐를 바꿔 끼우는 게 Nest의 `overrideProvider`보다 간단했다.
- **(1번)** Alembic은 TypeORM migration처럼 직접 쓰는 방식이다. autogenerate도 있지만 DB가 떠 있어야 해서 첫 리비전은 손으로 썼다.
- **(2번)** 응답 모델(Pydantic)을 선언하면 OpenAPI 문서가 바로 생긴다. Nest는 `@ApiProperty`를 DTO마다 붙여야 하는데 그 작업이 없다. `model_validate(obj, from_attributes=True)`가 ORM 객체를 DTO로 옮기는 부분이고, Nest의 `class-transformer` `plainToInstance`에 해당한다.

## 다음 작업(11/11 공통 DB·신청 API)으로 이어 쓸 부분
- **업로드 흐름:** 파일을 먼저 디스크에 쓰고(트랜잭션 밖), documents 삽입과 enqueue를 한 트랜잭션에서 커밋한다. 커밋이 실패하면 파일을 지운다. `tests/test_upload.py`가 이 동작을 고정한다. S3로 바꿀 때 `app/storage.py`만 교체하면 된다.
- **AI 결과 저장 위치:** 테이블을 3개로 제한해서 `jobs.result`(JSONB)에 뒀다. 11/11에는 추출 결과를 별도 테이블로 분리하는 걸 검토한다.
- **상태 조회:** `GET /claims/{id}`는 문서별 최신 job 하나를 `DISTINCT ON`으로 가져온다. 큐 상태를 읽는 조회라 `JobQueue` 인터페이스 밖에 뒀다. 권한(본인 신청만)은 아직 없으니, 11/11에 조회 계층 한 곳에서 신청자 조건을 거는 의존성을 붙인다.
- **api 시작 시 마이그레이션(`alembic upgrade head`)은 시험 구현 한정이다.** api를 여러 개 띄우면 마이그레이션이 겹칠 수 있다. EKS에서는 마이그레이션을 Kubernetes Job으로 분리한다.
