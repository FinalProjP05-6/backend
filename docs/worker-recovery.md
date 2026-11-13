# extract-worker 복구 경로 (DB 장애 중 저장·실패 기록이 모두 실패할 때)

테스트: `tests/test_fail_recovery.py`, `tests/test_save_failure.py`. 이슈 #14.

## 무슨 일이 일어나는가
결과를 저장하다 DB 오류가 나면 워커는 `queue.fail()`로 실패 상태를 남긴다. DB가 죽어 있으면 `fail()`도 실패한다. 이때는 DB에 아무것도 쓸 수 없으니 코드로 막을 방법이 없다. 그래서 복구 경로를 고정해 둔다.

1. `fail()`의 예외는 `run_once`에서 `JobCrashed(job_id)`로 올라가고, 워커 루프(`run_step`)가 `job error job_id=… type=OperationalError` 한 줄만 남긴 뒤 다음 반복으로 넘어간다. 프로세스는 죽지 않는다. 예외 메시지와 값은 로그에 없다(`LOG_TRACEBACKS=true`일 때만 traceback).
2. 작업은 `running`으로 남는다. lease(`EXTRACT_LEASE_SECONDS`, 기본 300초)가 유효한 동안 다른 워커는 가져가지 못한다.
3. lease가 만료되면 `claim`이 `_CLAIM_EXPIRED`로 같은 작업을 다시 가져간다(`attempt_count` +1). `claim`은 lease가 만료된 작업을 실행 가능한 `queued` 작업보다 먼저 고르므로, 대기 작업이 쌓여 있어도 밀리지 않는다. DB가 돌아왔다면 이번 시도가 정상 처리된다. 먼저 간 워커가 뒤늦게 저장하려 해도 `lease_token`이 달라서 반영되지 않는다.
4. 시도 횟수(`max_attempts`, 기본 3)를 다 쓴 뒤 lease가 또 만료되면 `claim` 시작 때 `_REAP_EXHAUSTED`가 `status=dead`, `last_error_code=LEASE_EXPIRED`로 닫는다. 화면에는 `system_failed`(`category: system`)로 보인다.

## 복구까지 걸리는 예상 시간
아래 수치는 상한이 아니라 **워커가 떠 있고 놀고 있는 워커가 있을 때의 예상 시간**이다. `claim()`은 lease가 만료된 작업을 먼저 고르고, 없을 때만 `queued` 작업을 가져간다. 두 경우로 나눠서 본다.

**1. DB가 계속 죽어 있다가 돌아오는 경우 (대부분의 장애)**
- DB가 죽은 동안에는 `claim`도 실패한다. 워커가 새 작업을 못 가져가니 `attempt_count`가 늘지 않는다. 이미 `running`이던 작업도 시도 횟수를 쓰지 않는다.
- DB가 돌아온 뒤 `running`으로 남은 작업은 lease가 만료된 시점에 다시 처리된다. lease(`EXTRACT_LEASE_SECONDS`, 기본 300초)보다 장애가 길었다면 복구 직후, 짧았다면 남은 lease 시간 뒤다. 즉 예상은 **DB 복구 후 약 300초 안**이다.
- 장애로 시도 횟수가 더 소모되지는 않는다. 다만 장애가 난 시도가 이미 마지막 시도(`attempt_count == max_attempts`)였다면, DB 복구 후 lease가 만료된 뒤 첫 `claim`에서 `_REAP_EXHAUSTED`가 `dead`(`LEASE_EXPIRED`)로 닫는다. 종료 처리는 만료 작업·`queued` 선택보다 먼저 실행된다.

**2. claim은 되는데 저장과 `fail()`이 반복해서 실패하는 경우**
- 워커가 작업을 가져간 뒤 매번 저장과 `fail()`이 모두 실패하고 lease만 만료되는 일이 반복될 때만 시도 횟수가 소모된다(DB가 `claim`과 `fail()` 사이에 끊기는 불안정한 상태 등).
- 이때 `dead`로 닫힐 때까지 lease 길이 × `max_attempts` = 약 **300초 × 3 = 15분**이 예상이다.
- 닫는 일은 extract-worker가 `claim`을 부를 때 일어나므로, 워커가 하나도 떠 있지 않으면 그 시간이 더 늘어난다.

**두 경우 모두 다음이 더해진다.**
- 만료된 작업은 대기 작업보다 먼저 가져가므로 대기 작업 수와 상관없이, 다음 `claim`을 부르는 워커(작업을 끝냈거나 놀고 있는 워커)가 가져간다. 워커가 전부 다른 작업을 처리 중이면 그중 하나가 끝날 때까지 기다린다(문서당 OCR 약 6~12초).
- DB 장애 시간은 위 수치와 별도로 더해진다.

그동안 화면에는 `processing`으로 보인다.

## 운영자가 볼 지표
- **오래 `running`으로 남은 extract 작업 수**: `status='running' AND kind='extract' AND lease_expires_at < now()`. 정상이면 0에 가깝고, 계속 늘면 DB 장애나 워커 정지다.
- `status='dead' AND last_error_code='LEASE_EXPIRED'` 건수. 늘면 워커가 작업 중에 반복해서 죽었거나 DB가 오래 불안정했다는 뜻이다.
- 로그의 `job error job_id=… type=…` 줄(종류만 보인다).

```sql
SELECT count(*) FROM jobs
WHERE kind = 'extract' AND status = 'running' AND lease_expires_at < now();
```

## 저장 준비 단계 실패 (같은 이슈)
결과의 레코드·요약·해시를 만들다 예외가 나면(짝 없는 서로게이트 → `UnicodeEncodeError`, 계약 밖 구조 → `KeyError` 등) `RESULT_SAVE_FAILED`로 바로 `failed` 처리한다. 입력이 같으면 매번 같게 실패하므로 재시도하지 않는다. 결과 값은 고치지 않고(서로게이트·NUL 제거는 document-ai 몫), 로그에는 job id, 코드, 예외 종류만 남는다.
