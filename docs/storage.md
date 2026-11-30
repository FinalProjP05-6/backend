# 업로드 파일 저장소 (로컬 디스크 / S3)

관련 이슈: #38

클러스터(EKS)에서는 api와 extract-worker가 서로 다른 Pod라 디스크를 공유할 수 없습니다(EFS 없음). 업로드 파일 저장소는 `STORAGE_BACKEND`로 고릅니다. 버킷이 있는지 보고 자동으로 바꾸지 않습니다. 설정이 빠졌을 때 조용히 local로 떨어지는 것을 막기 위해서입니다.

| 설정 | 기본값 | 의미 |
|---|---|---|
| `STORAGE_BACKEND` | `local` | `local`: `UPLOAD_DIR` 아래 파일(로컬 compose·CI·테스트). `s3`: S3 버킷 |
| `S3_BUCKET` | 없음 | `s3`일 때 필수 |
| `S3_PREFIX` | `uploads/` | 객체 키 앞에 붙는 접두사. 키는 `<S3_PREFIX><claim_id>/<uuid>` |
| `AWS_REGION` | 없음 | boto3 클라이언트 리전 |
| `ALLOW_LOCAL_STORAGE_IN_CLUSTER` | `false` | Kubernetes 안에서 `local`을 의도적으로 허용할 때만 `true` |
| `UPLOAD_DIR` | `data/uploads` | `local`일 때만 사용 |

- `Document.storage_path`에는 두 저장소 모두 같은 상대 키(`<claim_id>/<uuid>`)를 저장합니다. 마이그레이션은 필요 없습니다.
- 자격 증명: boto3 기본 자격 증명 체인을 그대로 씁니다. 클러스터에서는 ServiceAccount `s3-access`(IRSA)가 Pod에 넣어 줍니다. 코드·설정·예제 어디에도 액세스 키가 없습니다.

## 시작 단계에서 멈추는 조합
api(시작 시)와 extract-worker(첫 작업을 가져가기 전)가 확인하고, `STORAGE_CONFIG_ERROR`를 남기고 멈춥니다.
- `STORAGE_BACKEND=s3`인데 `S3_BUCKET`이 없음
- Kubernetes 안(`KUBERNETES_SERVICE_HOST`가 있음)인데 `local`. Pod 디스크는 Pod끼리 공유되지 않고 재시작하면 사라져서, 업로드가 조용히 유실됩니다. `ALLOW_LOCAL_STORAGE_IN_CLUSTER=true`일 때만 허용합니다.

review-worker는 원본 파일을 읽지 않으므로 이 확인을 하지 않습니다.

## 흐름
- 업로드(api): 요청 본문을 임시 파일에 받으며 크기 제한(12MiB)·sha256 계산 → `check_document(임시 파일)` → 저장소에 올림 → DB 트랜잭션(Document + extract 작업). 파일·S3 I/O 중에는 DB 세션·트랜잭션을 열어 두지 않습니다. 올리기나 DB 저장이 실패하면 객체를 지웁니다. S3는 객체를 저장한 뒤 응답만 끊길 수 있어서, 올리기가 실패해도 객체가 남아 있을 수 있기 때문입니다. 이 삭제마저 실패하면 무시하고 원래 오류를 돌려주며, 로그에는 `upload cleanup failed ... key=<claim_id>/<uuid>`처럼 객체 키만 남깁니다. 임시 파일은 어떤 경우에도 지웁니다.
- 읽기(extract-worker): `local`은 저장된 파일을 그대로 쓰고, `s3`는 임시 파일로 받은 뒤 처리가 끝나면 지웁니다. 두 경우 모두 sha256을 확인한 뒤 document-ai에 넘깁니다.

## 오류
| 상황 | 업로드(api) | extract 작업 |
|---|---|---|
| 객체 없음(`NoSuchKey`) | — | `INPUT_FILE_MISSING`, 재시도 안 함 |
| 해시 불일치 | — | `INPUT_SHA256_MISMATCH`, 재시도 안 함 |
| 일시 오류(연결·타임아웃·응답 본문 읽기 중단·전송 중 체크섬 불일치(`FlexibleChecksumError`), `SlowDown`·`Throttling`·`RequestTimeout`·5xx·429) | 503 `STORAGE_UNAVAILABLE`(DB에 아무것도 남지 않음) | `STORAGE_UNAVAILABLE`, 큐가 재시도 |
| 거부·설정 문제(AccessDenied, NoSuchBucket, 자격 증명 없음) | 500 `STORAGE_CONFIG_ERROR` | `STORAGE_CONFIG_ERROR`, 재시도 안 함 |

S3 호출은 `put_object`/`get_object`를 직접 씁니다. 파일이 최대 12MiB라 한 번의 요청으로 충분하고, `upload_file`/`download_file`(s3transfer)은 오류를 `S3UploadFailedError`·`RetriesExceededError`로 감싸 종류를 가려 버리기 때문입니다. 그래서 분류는 botocore의 원래 예외(`ClientError` 오류 코드, 연결·타임아웃·스트림 읽기 예외)로 합니다.

요청 재시도는 botocore `retries={"mode": "standard", "total_max_attempts": 3}`에 맡깁니다. 시도 횟수를 코드에 고정해서, 환경변수 `AWS_MAX_ATTEMPTS`가 있어도 바뀌지 않습니다. 그래도 실패하면 위 분류를 따릅니다. `get_object` 응답을 받은 뒤 본문을 읽다 끊긴 경우는 botocore가 다시 시도하지 않고, 바로 `STORAGE_UNAVAILABLE`로 큐 재시도에 넘깁니다.

IRSA 정책에 `s3:ListBucket`이 없으면 S3는 없는 객체에 `NoSuchKey` 대신 403 `AccessDenied`를 돌려줍니다. 이때는 `INPUT_FILE_MISSING`이 아니라 `STORAGE_CONFIG_ERROR`로 보입니다.

전송 중 체크섬 불일치는 받은 바이트가 S3가 보낸 체크섬과 다르다는 뜻이라(전송 중 손상) 재시도합니다. 저장된 객체 자체가 바뀐 경우는 체크섬도 함께 바뀌므로 이 오류가 나지 않고, sha256 확인에서 `INPUT_SHA256_MISMATCH`로 잡힙니다. 로그에는 객체 키·크기·오류 코드·예외 클래스만 남기고, 파일 이름·서명 URL·자격 증명·S3 오류 메시지는 남기지 않습니다.

## 로그
- 파일 하나를 저장할 때마다 INFO 한 줄이 남습니다: `storage put backend=<local|s3> key=<객체 키> size=<바이트> ms=<저장에 걸린 시간>`. 키는 `local`이면 상대 키(`<claim_id>/<uuid>`), `s3`이면 접두사가 붙은 객체 키입니다.
- api도 워커와 같은 설정(`app/logging_config.py`: INFO, `%(asctime)s %(levelname)s %(name)s %(message)s`)으로 로그를 남깁니다. 시작 시 `lifespan`에서 설정하며, 이게 없으면 root 로거가 WARNING 이상만 내보내서 위 줄이 클러스터 로그에 보이지 않습니다. uvicorn 접근 로그는 uvicorn 자신의 핸들러로만 나가므로 두 번 찍히지 않습니다.

## 클러스터에서 넣을 환경변수 (deploy 레포, api와 extract-worker)
`STORAGE_BACKEND`(`s3`), `S3_BUCKET`, `S3_PREFIX`(기본값을 쓰면 생략 가능), `AWS_REGION`, 그리고 `serviceAccountName: s3-access`. 액세스 키 환경변수는 넣지 않습니다(IRSA가 주입).

## 테스트
`tests/test_s3_storage.py`는 moto로 S3를 흉내 냅니다. 요청이 프로세스 밖으로 나가지 않습니다. moto가 요구하는 자격 증명은 moto 문서의 자리표시 값(`testing`)이고 실제 키가 아닙니다. 테스트 안에서는 개발자의 `~/.aws` 설정도 읽지 않게 막습니다. 실제 S3 연결은 클러스터에서 따로 확인합니다.
