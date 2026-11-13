# DB 작업 큐 부하·동시성 측정 (요약)

`jobs` 테이블 큐(`PostgresJobQueue`)가 브로커 없이 업무량을 감당하는지, `FOR UPDATE SKIP LOCKED`에서 데드락·중복 처리가 생기는지를 잰 기록의 요약이다. 전체 결과·해석·그래프는 팀 문서, 원본 결과는 팀 Drive에 있다. 실행 방법은 `loadtest/README.md`.

## 측정 기록

| 날짜 | 측정 커밋 | 환경 | 전체 결과 | 원본 |
|---|---|---|---|---|
| 2026-11-12~13 | `dcdce7b` (PR #19) | 맥 M5 10코어·16GiB, Docker 로컬 PostgreSQL 17.11 기본 설정, 워커·DB 같은 호스트 | [팀 문서](https://claude.ai/artifact/UWBf2rFCPhJubEQ3CZt32a) | 팀 Drive `queue-load-test-results-20261112-dcdce7b.zip` |

다시 재면 같은 형식으로 한 줄을 추가한다(EKS·RDS 측정 등).

## 핵심 숫자 (2026-11-12, 3회 중앙값)

- 처리량: 워커 1개 336건/초, 8개 1,436건/초, 32개 1,877건/초. 업무량(회차당 약 120건, 약 0.033건/초)의 약 1만 배(계산값).
- 데드락: 62회 실행에서 0건(`pg_stat_database.deadlocks`, DB 로그 둘 다).
- 중복 반영: 0건. 상태 조건을 일부러 뺀 대조군에서 1,817개 작업이 두 번 이상 시작돼도 `lease_token` 확인으로 결과는 작업당 1번.
- 120건이 한꺼번에: 워커 4개 약 2.8분, 8개 약 1.5분(처리 시간을 `sleep`으로 흉냄). 시간은 거의 전부 처리 시간이다.
- 워커 장애: SIGKILL 2개 + SIGTERM 1개 6회 모두 유실·중복 없이 완료.

## 찾은 문제 (고칠 대상)

1. **지난 작업이 쌓이면 claim이 느려진다.** `_REAP_EXHAUSTED`·`_CLAIM_EXPIRED`가 쓸 `status='running'` 인덱스가 없어 `jobs` 전체를 읽는다. 지난 작업 0건 1,525건/초 → 10만 건 707건/초 → 100만 건 84건/초. 부분 인덱스 `ON jobs (kind, lease_expires_at) WHERE status = 'running'`를 loadtest-db에만 넣은 가정 실험에서 100만 건 1,534건/초. 앱에는 아직 없다.
2. **죽은 워커의 작업이 대기 작업 뒤로 밀린다.** `claim()`이 대기 작업을 먼저 고르고, 없을 때만 lease가 만료된 작업을 본다. 대기 작업이 약 105건일 때 죽은 워커의 작업은 kill 후 573~589초에 다시 시작됐다(lease 15초).

## 한계

맥 한 대에서 워커·DB를 같이 돌린 값이다. 네트워크 지연, RDS 설정, 실제 OCR의 CPU·메모리 경합은 반영되지 않았다. EKS·RDS에서 다시 잰다.
