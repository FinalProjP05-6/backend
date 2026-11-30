# CLAUDE.md — HR 증빙 검수 AI 플랫폼 (BE)

SKALA 4기 판교 5반 6조 Final Project. 이 레포는 BE(API + 워커)다. BE/DevOps 담당은 P1이다.

## 서비스 한 줄 요약
직원이 올린 증빙(학자금 납입증명서부터 시작)을 OCR로 읽고, YAML 규정으로 검사하고, Jev(결정 모델)로 모호한 항목을 판단해서, HR 담당자가 최종 승인·반려·보완을 결정하도록 근거를 정리해 주는 플랫폼이다. 1차 적용은 학자금이고, 처음부터 범용 구조로 만든다. `if program == "TUITION"` 같은 분기를 쓰지 않고, 지원 종류별 설정(YAML)을 로딩해 공통 검사 블록을 실행한다.

## 구성
```
FE (P5) ──HTTP──▶ api (이 레포, FastAPI) ──▶ PostgreSQL (RDS, pgvector: jobs 포함) / S3(원본 파일)
                                                   ▲
                       ┌───────────────────────────┴───────────────────────────┐
                extract-worker (kind=extract)                      review-worker (kind=review)
                └─ document-ai import (OCR·추출)                   └─ Rule Engine + decision-ai import ─▶ Jev API
```
- api, extract-worker, review-worker는 이 레포의 별도 프로세스(컨테이너)다. 워커는 jobs 테이블에서 자기 종류(kind)의 작업만 가져간다. 추출이 성공하면 같은 트랜잭션에서 review 작업을 등록한다.
- AI 레포 두 개(document-ai, decision-ai)는 HTTP 서버가 없는 Python 라이브러리다. 워커가 import해서 함수로 호출한다. 호출 지점은 `Extractor`, `DecisionClient` 인터페이스 뒤에 둬서 나중에 HTTP 클라이언트로 바꿀 수 있게 한다. 워커가 import하므로 BE와 같은 Python 버전에서 돌아야 한다.
- AI 결과 계약은 document-ai 레포의 `docs/contract.md`(현재 `document-result-v0-draft`)를 따른다. BE가 따로 형식을 정하지 않는다.
- Rule Engine(YAML 로더, 검사 블록, 금액 산정)은 P3 담당이고, BE 내부 모듈로 들어올 수 있다.
- 사용자 역할: 신청자(직원), HR 검수 담당자, 규정 관리자, 시스템 운영자.

## 기술 결정 (상태 포함)
| 항목 | 결정 | 상태 |
|---|---|---|
| BE | Python + FastAPI | 확정 |
| ORM·마이그레이션 | SQLAlchemy 2 (동기) + Alembic | 제안 |
| DB | PostgreSQL + pgvector (RDS) | 확정 |
| 작업 큐 | PostgreSQL 테이블 큐 (SKIP LOCKED + lease) | 1주차 확정, 측정 결과로 재검토 |
| 파일 | S3 (로컬은 디스크 또는 MinIO) | 확정 |
| 실행 환경 | 로컬 docker compose → 11/16부터 EKS | 확정 |
| CI | GitHub Actions + ~~CodeRabbit~~ (구독이 끊겨 자동 리뷰가 돌지 않음. PR에 "Review limit reached"가 뜸) | 확정 |

메시지 브로커(Redis, RabbitMQ, SQS)는 지금 쓰지 않는다. 현업 업무량은 회차당 약 120건이라 몰려도 초당 0.03건이다. 부하 측정에서 DB 큐가 한계에 닿거나 한 이벤트를 여러 소비자가 받아야 할 때만 "DB가 원본, 브로커는 알림 전달" 하이브리드로 붙인다.

## 실행 환경·배포
- 11/24부터 클러스터는 `skala-pg`이고 네임스페이스는 `p5-6`이다. 이전 `skala-2026`은 삭제됐다.
- 11/19 학교 조치로 ArgoCD를 쓸 수 없다. 배포는 deploy 레포 main 기준으로 사람이 캠퍼스에서 kubectl로 반영한다. kubeconfig 토큰은 매일 바뀌어 CI는 클러스터에 접속하지 않는다.
- Harbor는 없어졌다. 이미지는 학교 ECR `teams/p5-6/app` 한 저장소에 `backend-<target>-<SHA>` 태그로 올린다. GitHub Actions는 OIDC 역할(`vars.AWS_ROLE_ARN`)로 push한다. Release는 main에서 수동 실행만 한다(#45, #46).
- 도메인은 `p5-6.skala-ai.com/api`이고 Ingress가 `/api`를 뗀다. 캠퍼스 IP에서만 열린다.

## 코드 규칙
- 엔드포인트는 `async def`가 아니라 `def`로 쓰고 동기 SQLAlchemy를 쓴다(FastAPI가 스레드풀에서 실행).
- `BackgroundTasks`를 쓰지 않는다. 오래 걸리는 일은 jobs 테이블에 등록하고 워커가 처리한다.
- 스키마 변경은 Alembic 마이그레이션으로만 한다.
- 느린 I/O(S3 업로드, AI 호출) 중에는 DB 세션·트랜잭션을 열어 두지 않는다.
- 큐는 `enqueue / claim / complete / fail` 인터페이스 뒤에 둔다. 업무 코드에 큐 SQL이 나오면 안 된다.
- 작업 메시지에는 ID만 담는다. 내용은 DB와 S3에서 읽는다.
- 작업 등록은 신청 저장과 같은 트랜잭션에서 한다(jobs 테이블 = 아웃박스).
- 같은 작업이 두 번 실행돼도 결과는 한 번만 반영한다(`lease_token` 확인, `input_sha256`으로 재사용).
- 워커 처리 순서: 짧은 트랜잭션으로 가져오기 → 트랜잭션 밖에서 처리 → 짧은 트랜잭션으로 저장.
- 감시 지표를 처음부터 남긴다: 대기 작업 수, claim 쿼리 시간, 작업당 처리 시간(OCR과 Jev 따로).
- 값 상태는 0원, 미기재, 판독 불가, 값 미확보를 서로 다르게 다룬다. 확인 못 한 값을 추정해서 금액을 확정하지 않는다.
- 제출본은 수정하지 않고 새 버전으로 남긴다. 검수에 쓴 규정 버전을 결과에 고정해 저장한다.
- 승인할 때 지원 한도를 다시 확인하고, 동시 승인은 행 잠금(`SELECT … FOR UPDATE`)으로 막는다.
- 권한: 신청자는 본인 신청만 본다. 권한 확인은 의존성 하나와 조회 계층 한 곳에 모으고 테스트로 고정한다.

## 보안 (반드시)
- API 키는 하드코딩하지 않고 `.env`에만 둔다. `.env`는 `.gitignore`에 넣고 `.env.example`만 커밋한다.
- 키 값을 출력, 로그, 커밋, 이슈, PR 어디에도 남기지 않는다. 외부(GitHub, Notion 등)에 올리면 즉시 폐기 대상이다.
- Jev 키는 review-worker 컨테이너에만 넣는다. api와 extract-worker에는 넣지 않는다. CI는 목업을 쓴다.
- compose의 `env_file`은 그 파일에 든 변수 전체를 컨테이너에 넘긴다. 그래서 공통 `.env`(api·extract-worker가 설정값 덮어쓰기에 씀)에는 키를 넣지 않고, Jev 키는 review-worker만 읽는 전용 env 파일로만 전달한다. 필요 없는 서비스(db 등)에는 `env_file`을 붙이지 않는다.
- 로그에 개인정보(이름, 생년월일, 계좌 등)를 그대로 남기지 않는다.

## 관련 레포 (FinalProjP05-6)
- frontend: FE (P5)
- document-ai: 문서 추출 라이브러리. 결과 계약은 `docs/contract.md`
- decision-ai: Jev 판단 라이브러리
- rag: 규정 조항·판정 사례에서 근거를 찾는 라이브러리. backend가 import하는 구성이지만(deploy README) 아직 의존성에는 없다
- deploy: 배포 설정, 수동 반영 절차

## Git
- 작업 흐름: Issue 작성(Assignees·유형 라벨 지정) → 최신 `main`에서 브랜치 → 커밋 → PR → 사람 1명 이상 승인 → squash 머지. 팀 규칙 원본은 Slack 캔버스 "Github 협업 규칙"이다.
- 이슈·PR 제목: `유형: 작업 내용` (이슈 번호는 넣지 않고 PR 본문에 `Closes #N` 또는 `관련 이슈: #N`). 유형: feature, fix, hotfix, refactor, perf, style, design, test, docs, build, ci, chore, revert.
- 커밋 메시지: `유형: 변경 내용 (#이슈번호)`. squash 머지하면 PR 제목이 main 커밋 제목이 된다.
- 브랜치명: `유형/이슈번호-영문-작업명` (예: `feature/12-document-extraction`).
- AI 동작을 바꾸는 PR은 태관 님이 최종 확인한다.
- 이슈와 PR을 만들 때는 유형 라벨(예: `feature`, `chore`)과 담당자 라벨(`형민`)을 달고 Assignees에 `viixix`를 지정한다. 해당 유형 라벨이 없으면 담당자 라벨만 단다.
- 기본 브랜치에 바로 push하지 않고 브랜치 → PR로 올린다. 다른 레포 이슈는 `Closes FinalProjP05-6/<repo>#N`로 연결한다.

## 일정
- 11/11(수) 공통 DB·신청 API, 11/12(목) 1차 통합, 11/13(금) 학자금 E2E 시연
- 11/16 EKS 네임스페이스 수령, 11/19 13:00 중간점검 자료 제출, 11/20 중간점검
- 12/2 시연: 신청 → 검수 → HR 결정까지 학교 도메인에서 시연
- 12/16 최종평가 예선, 12/17~18 본선. 쓰지 않는 시간에는 포털 자원 관리에서 끈다(비용은 requests 기준). 포털에서 끄면 Deployment가 0개가 되고, 다음 kubectl apply에서 Git의 replicas로 다시 올라간다.
