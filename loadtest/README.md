# DB 작업 큐 부하·동시성 측정 (`loadtest/`)

`PostgresJobQueue`(`app/jobs/postgres.py`)의 처리량·지연·동시성 안전성을 잰다. 결과 요약은 `docs/load-test.md`, 전체 결과와 해석은 팀 문서에 있다. 실행 결과(`results/`)는 git에 넣지 않는다.
앱 코드(`app/`, `migrations/`)와 의존성은 건드리지 않는다. 이 폴더는 CI(`tests/`)에서 돌지 않는다.

## 준비

부하 테스트용 Postgres는 **별도 컨테이너**로 띄운다. compose의 db·api·extract-worker는 건드리지 않는다.
`loadtest/`는 포트 25432가 아니면 실행을 거부한다(테이블을 TRUNCATE하기 때문).

```bash
docker run -d --name loadtest-db -e POSTGRES_USER=app -e POSTGRES_PASSWORD=loadtest -e POSTGRES_DB=loadtest \
  -p 127.0.0.1:25432:5432 pgvector/pgvector:pg17          # 임시 컨테이너라 비밀번호는 아무 값이나 된다
export LOADTEST_DATABASE_URL='postgresql+psycopg://app:loadtest@127.0.0.1:25432/loadtest'
DATABASE_URL=$LOADTEST_DATABASE_URL uv run alembic upgrade head
```

끝나면 `docker rm -f loadtest-db`.

## 실행

실험 하나가 명령 한 줄이다. `psutil`(호스트 CPU 기록)과 `matplotlib`(그래프)은 의존성 파일에 넣지 않고 실행할 때만 붙인다.

```bash
uv run --with psutil python -m loadtest.run e1    # 순수 큐 처리량: 워커 1,2,4,8,16,32 × 작업 5,000개
uv run --with psutil python -m loadtest.run e2    # 잠금 방식 비교: 워커 8 × 작업 2,000개
uv run --with psutil python -m loadtest.run e3    # 120건 한꺼번에: 워커 1,2,4,8 (+ 전부 이미지인 최악 경우)
uv run --with psutil python -m loadtest.run e4    # 지난 작업 0 / 10만 / 100만 건일 때 (EXPLAIN 포함)
uv run --with psutil python -m loadtest.run e5    # 워커 장애: SIGKILL 2개 + SIGTERM 1개, lease 15초
uv run --with psutil python -m loadtest.run all   # E1 → E2 → E3 → E5 → E4
uv run --with matplotlib python -m loadtest.report  # 표(results/tables.md)와 그래프(results/charts/*.png)
```

옵션 예: `e1 --workers 8,16 --jobs 2000 --reps 1 --append`(기존 CSV에 이어 붙임. 없으면 CSV를 새로 만든다).
`e4 --history "" --running-index-history 1000000 --append`는 loadtest-db에만 `status='running'` 부분 인덱스를 (있으면 지우고) 새로 추가해 보는
가정 실험이다(앱에는 없다).

맥이 잠들면 측정이 깨지므로 오래 걸리는 실행은 `caffeinate -dims uv run ...`으로 감싼다.

## 구조

| 파일 | 역할 |
|---|---|
| `run.py` | 실험 정의, 워커 프로세스 기동·종료, 정확성 확인, 결과 CSV |
| `worker.py` | 워커 프로세스 하나. 실제 워커와 같은 루프(`app.worker.loop.run_forever`)로 `claim` → (sleep으로 처리) → `complete(then=[review])` |
| `variants.py` | **실험용** claim 구현 3종 + 대조군(E2). 앱에서 쓰지 않는다 |
| `common.py` | DB 보호 장치, 시드, 200ms 샘플링, 정확성 확인 |
| `report.py` | 표와 그래프 |
| `results/` | 실행하면 생긴다(git 제외): `e1.csv`~`e5.csv`(실행마다 한 줄, `run_id`·`raw_dir` 열로 원본과 1:1 연결), `env.json`(측정 환경), `timing.log`(실험별 실행 시간), `raw/<실험>/<설정>/rep<N>-<run_id>/`(실행별 작업 단위 CSV와 샘플. `--append`로 다시 돌려도 덮어쓰지 않는다), `charts/`(그래프). 측정이 끝나면 통째로 압축해 팀 Drive에 올리고, `docs/load-test.md`에 측정 커밋·날짜·링크를 한 줄 추가한다 |

## 측정 방법

- 워커는 스레드가 아니라 **별도 프로세스**이고 각자 자기 엔진·세션을 만든다. 큐 호출은 `PostgresJobQueue`의 `claim / complete`를 그대로 쓴다.
- 작업은 문서 1개당 1개로, 실제 업로드처럼 claims·documents를 먼저 넣고 `enqueue`로 등록한다(placeholder 값만 있고 파일명·내용은 없다).
- 실행마다 `TRUNCATE`로 DB를 비우고 `VACUUM ANALYZE`와 `CHECKPOINT` 뒤에 시작한다. 설정마다 3번 반복하고 중앙값을 쓴다.
- 워커가 이벤트(claim, complete, 빈 폴링)를 한 줄씩 바로 기록하므로 SIGKILL로 죽은 워커의 기록도 남는다.
- 실행 중 200ms마다 `pg_stat_activity`에서 락 대기 세션 수(`wait_event_type='Lock'`)·활성 커넥션·전체 커넥션(워커 것만)을 센다. 데드락은 실행 전후 `pg_stat_database.deadlocks` 차이와 컨테이너 로그의 `deadlock detected` 줄 수 둘 다 센다.
- **정확성 확인(모든 실험)**: ① 모든 extract 작업이 `succeeded` ② 작업마다 `complete()=True`가 정확히 1번 ③ review 작업이 작업 수만큼, 문서마다 1개 ④ (E5 제외) 한 작업이 두 번 시작되지 않음. 하나라도 어긋나면 그 실행은 `ok=False`.
- E3·E5는 워커가 먼저 떠서 놀고 있다가 작업 전체가 한 트랜잭션으로 들어온다(운영과 같은 모양). 대기 시간은 DB 시계로 잰다(`since_enqueue_seconds`).
