# AWS dev 배포 전 P0 최종 감사 (2026-12-02, 읽기 전용)

**결론: 배포 진행 불가(NO-GO) — P0 5건이 해결되어야 한다.** 코드·DB·템플릿 계약은 준비됐고, 막는 것은 워커 이미지·시크릿·워커 스택 변경(CS-1b)·API 스택 미배포다.

- 기준: main `90ea025`(PR #55 병합), Supabase dev 0006 적용(`20261202071949`), 리전 `ap-northeast-2`.
- 인증: `aws sts get-caller-identity --profile lavcca-admin` → `assumed-role/AWSReservedSSO_Lavcca-Admin_…/ChoiMingyu`(계정 번호는 문서에서 `<acct>`).
- 이 감사가 실행한 것: 조회 API 만(describe/list/get, `validate-template`, Budgets·Service Quotas 조회) + **`detect-stack-drift` 1회**
  (최근 24시간 CloudTrail 에 진행 중·완료된 탐지가 없음을 먼저 확인 — 리소스는 바꾸지 않는다). 시크릿 값은 `check_worker_secret.py` 로 키별 `set/EMPTY/MISSING` 만 확인(값 미출력).
- 하지 않은 것: 스택·change set 생성/실행, Lambda 배포, ECS RunTask/StopTask, ECR 푸시·승격, 환경 승인, 워크플로 취소, 시크릿·Supabase 변경, 유료 E2E.

## 1. 판정표

| # | 항목 | 판정 | 근거(실제 조회) |
|---|---|---|---|
| A1 | 배포된 스택 | PASS | `lavcca-worker-dev` UPDATE_COMPLETE(2026-12-01 10:47Z), `lavcca-security-alerts`·`lavcca-audit-cloudtrail`. `lavcca-api-dev`·`lavcca-artifacts-dev`·`lavcca-ml-dev` 없음 |
| A2 | 배포 템플릿 = GitHub main | PASS | `get-template lavcca-worker-dev` 와 main `infra/aws/cloudformation/lavcca-worker-dev.yaml` 바이트 동일(CR 제외) |
| A3 | 드리프트 | PASS | 탐지 `a013dbe0-ee26-…` 2026-12-02 08:01:48Z: IN_SYNC, 11/11 리소스 IN_SYNC |
| A4 | 워커 태스크 정의 실행 가능 | **FAIL (P0-3)** | 최신·유일 `lavcca-worker:1`, 이미지 `…/lavcca-worker:bootstrap` — 그 태그가 ECR 에 없음(운영 리포지토리 이미지 1개뿐, 아래 C2). Supabase 시크릿 없음, StopTimeout 30 |
| A5 | 새 API 스택 리소스·이름 충돌 | PASS | 템플릿 리소스 28개(§4). `validate-template` 통과(CAPABILITY_NAMED_IAM). 같은 이름 없음: Lambda 4·IAM 역할 4·SQS(`lavcca` 접두 0)·로그 그룹·시크릿 `lavcca/dev/lambda`·EventBridge 규칙(`lavcca-sec-*` 5개만)·HTTP API·버킷 `lavcca-dev-artifacts`(404) |
| A6 | 아티팩트 스택 | PASS | 리소스 2개, `validate-template` 통과, 버킷 이름 미사용 |
| B1 | Lambda 동시 실행 할당량 | PASS | Service Quotas `L-B99A9384` = 1000, 계정 Concurrent 1000 / Unreserved 1000 → dispatcher 예약 1 가능 |
| B2 | SQS 가시성·DLQ | PASS(템플릿) / 미배포 | VisibilityTimeout 180 = dispatcher 30초×6, `maxReceiveCount = MAX_RECEIVES = MaxReceives(3)`, DLQ 14일(계약 테스트). 큐는 아직 없음 |
| B3 | EventBridge STOPPED → task_stopped | PASS(템플릿) / **BLOCKED(실환경)** | 규칙은 `lastStatus=STOPPED` + 클러스터 ARN. 이벤트의 `overrides.containerOverrides[].command` 에 `--attempt-id` 가 실려 오는지는 배포 후에만 확인 가능 |
| B4 | dispatcher·reconciler IAM 최소 권한 | PASS(정적) | 테스트 `test_api_stack_roles_least_privilege`·`test_template_env_is_enough_for_each_handler`(main CI 통과). `Resource:"*"` 3곳 모두 조건부 |
| B5 | 중복 실행·재시도 방어 | PASS(코드·모의) | #50·#52(ListTasks 필터, 결과 불명 RunTask 재시도 안 함, 상한 = max(ECS, DB)), #54·#55(시도 uuid). 실환경 미검증 |
| B6 | Lambda 코드 ↔ Supabase 0006 | PASS | dispatcher 가 잡을 때 `attempt_id` 를 쓰고 워커·task_stopped 가 조건으로 사용. dev 에 `jobs.attempt_id uuid` 있음(0006 적용 검증 12/12) |
| C1 | 실행 중 ECS 태스크 | PASS | 클러스터 `lavcca-dev` ACTIVE, RUNNING 0 / PENDING 0, STOPPED 목록 0, 용량 공급자 FARGATE |
| C2 | 운영 ECR 이미지 | **FAIL (P0-1)** | `lavcca-worker`(IMMUTABLE·scanOnPush·AES256): 이미지 1개 `eec0d29…`(2026-10-24, 분리 전) — main 워커 아님 |
| C3 | 최신 빌드 이미지 ↔ main 실행 계약 | **FAIL (P0-1)** | 최신 staging `81d64b7…` digest `sha256:88684c83…c8c8`(2026-12-01). 그 `worker.py` 에 `--attempt-id` 없음 → 현재 dispatcher 커맨드를 argparse 가 거부(종료 2) → 모든 작업 실패. 더 오래된 staging `d9dd327`(OCI index) 도 마찬가지 |
| C4 | 이미지 게시 승인 경로 | **BLOCKED (P0-1)** | OIDC 신뢰 sub = `…:environment:lavcca-dev:ref:refs/heads/main`(정상). main publish 실행 2건 대기: `46787525382`(`15d86fc`, 01:28Z 부터 `lavcca-dev` 승인 대기 — #54 전 코드), `46828231621`(`90ea025`, pending). 동시성 그룹 `worker-image-refs/heads/main` 을 앞 실행이 잡고 있어 **90ea025 빌드는 앞 실행이 끝나야(취소) 시작** |
| C5 | 워커 Supabase 시크릿 | **FAIL (P0-2)** | `lavcca/dev/worker`: 현재 템플릿 키 `GEMINI_API_KEY`·`GOOGLE_API_KEY`·`YOUTUBE_API_KEY` = set. #44 템플릿 키로 확인하면 `SUPABASE_URL`·`SUPABASE_SERVICE_ROLE_KEY` = **MISSING**. 시크릿 마지막 변경 2026-10-24 |
| C6 | 워커가 상태 기록 가능 | **FAIL (P0-2·P0-3)** | #54/#55 이후 ECS(s3 입력) 워커는 Supabase 기록 + `--attempt-id` 가 없으면 시작 거부. 현재 태스크 정의에는 Supabase 시크릿 주입 없음 → #44(CS-1b) + P0-2 필요 |
| C7 | 워커 실행 역할 시크릿 권한 | PASS | `LavccaWorkerExecutionRole` `GetSecretValue` → `lavcca/dev/worker-wq4i6j` 만, ECR pull 은 운영 리포지토리만 |
| C8 | S3 `attempts/{attempt_id}/` 쓰기 | PASS | `LavccaWorkerTaskRole` `s3:PutObject` → `lavcca-dev-datalake/ai-output/*`(하위 `attempts/` 포함). API 역할도 `ai-output/*` 읽기·목록 |
| C9 | 노출된 Google 키 교체(P4) | **FAIL (P0-4)** | 워커 시크릿 마지막 변경 2026-10-24 — `docs/AWS_P0_AUDIT.md` §1 의 노출 키 교체가 시크릿에 반영된 흔적 없음(키 값은 보지 않음; 교체 여부는 Google Cloud 콘솔에서 PM 확인) |
| D1 | 동시 실행 상한 | PASS | `MaxRunning` 기본 2, AllowedValues 1~4, 코드 상한 4, 예약 동시성 1 |
| D2 | Fargate 크기·실행 시간 | PASS | 4 vCPU / 16 GiB / 임시 40 GiB(x86_64). 워커 기본 제한 3600초(+300 강제 종료), reconciler 7200초 StopTask(API 스택 배포 후) |
| D3 | 로그 보존 | PASS | `/lavcca/dev/worker` 14일(저장 0 B). Lambda·API 로그 그룹 5개는 템플릿에서 14일 |
| D4 | Budgets | PASS | `Lavcca 월별 예산` $30/월: 실제 85%·100%, 예측 100% 알림, 이메일 구독 3개씩. 12월 실제 $0.009, 예측 $1.178. **자동 차단 없음**(알림만) |
| D5 | 실패 작업 중복 과금 | PASS(코드) | 시도별 소유권·결과 격리(#55), 재투입 1회, 시간 초과 작업 재투입 금지(#52 D4). 남은 위험 §7 |
| E1 | Draft PR #44 ↔ 최신 main | **FAIL (P1-1)** | 충돌 없이 병합되지만 병합본 테스트 252 통과 / **1 실패**: `test_tools.py::test_check_worker_secret_live_template_unchanged_rule`(#47 에서 추가, "main 템플릿에 Supabase 키 없음"을 단언) — #44 와 함께 그 테스트를 고쳐야 CI 통과 |
| E2 | API Lambda 시크릿 `lavcca/dev/lambda` | **BLOCKED (P0-5)** | 스택이 빈 시크릿을 만들고 PM 이 값 입력(P5) — 스택 미배포 |

## 2. 코드와 AWS 의 차이

| 영역 | main 코드·템플릿 | 실제 AWS | 영향 |
|---|---|---|---|
| 워커 이미지 | `worker.py` 가 `--attempt-id`·Supabase 필수(ECS) | 태스크 정의 `:bootstrap`(없는 태그), 운영 ECR 은 10/24 이미지뿐, staging 최신 `81d64b7`(시도 인자 없음) | 첫 작업부터 실패 |
| 워커 태스크 정의 | main 템플릿 = 배포본(Supabase 키 없음). #44 가 Supabase 키 2개·digest 고정·StopTimeout 120·`WORKER_TIMEOUT_SEC` 추가 | `lavcca-worker:1` | CS-1b 필요 |
| 워커 시크릿 | #44 가 `SUPABASE_URL`·`SUPABASE_SERVICE_ROLE_KEY` 요구 | 두 키 없음 | CS-1b 전에 값 입력, 없으면 태스크가 컨테이너 시작 전 실패 |
| API·dispatcher·reconciler | `lavcca-api-dev.yaml` | 없음(새 스택) | 배포 필요 |
| Supabase | 0006 사용 | 0006 적용됨 | 일치 |
| OIDC 빌드 신뢰 | `GitHubBranch=main` | sub `ref:refs/heads/main` | 일치(CS-1a 완료) |

## 3. P0·P1 항목

| ID | 내용 | 해결 | 누가 |
|---|---|---|---|
| **P0-1** | main 실행 계약을 따르는 워커 이미지 없음 | ① 대기 실행 `46787525382`(`15d86fc`) **승인하지 말고 취소** → ② `46828231621`(`90ea025`) 시작 → `lavcca-dev` 승인 → staging 푸시·Trivy·ECR 스캔 확인 → ③ PromoterRole 로 운영 `lavcca-worker:<sha>` 승격(digest 일치 확인) | PM |
| **P0-2** | `lavcca/dev/worker` 에 `SUPABASE_URL`·`SUPABASE_SERVICE_ROLE_KEY` 없음 | 콘솔에서 두 키 추가(Supabase dev URL·secret 키) → `python infra/aws/tools/check_worker_secret.py <#44 템플릿>` = `OK` | PM |
| **P0-3** | 태스크 정의가 없는 이미지·Supabase 미주입 | P1-1 반영한 #44 템플릿 + `ImageDigest=<P0-1 digest>` 로 CS-1b change set → 기대 `[Modify, WorkerTaskDefinition, True]`·`[Modify, WorkerCluster, False]` 만 → 실행 | PM 승인 |
| **P0-4** | 노출된 Google 키 교체 미반영 | Google Cloud 에서 키 교체·제한 → `GOOGLE_API_KEY`(필요 시 `GEMINI_API_KEY`) 시크릿 갱신. 첫 워커 실행 전 | PM |
| **P0-5** | API 스택(큐·dispatcher·reconciler·task_stopped) 없음 | 아티팩트 스택 → Lambda zip 업로드 → API 스택(28개) → `lavcca/dev/lambda` 값 입력 → 무료 스모크 | PM 승인 |
| P1-1 | #44 병합본 테스트 1 실패 | #44 에서 `test_tools.py` 의 해당 테스트를 "#44 템플릿에는 Supabase 키 필수" 규칙으로 바꾸고 main 기준으로 갱신(#44 수정 권한 필요) | PM 지시 |
| P1-2 | staging 이미지 취약점(CRITICAL 1·HIGH 13, 2026-12-01 검토) | 새 이미지(P0-1) 스캔 결과로 다시 판정, 위험 수용 기록 | PM |
| P1-3 | 예산 초과 자동 차단 없음 | E2E 동안 `MaxRunning=1`, 테스트 계정만, 건수 상한(§6) — 자동 차단은 Budgets action(IAM 필요)으로 별도 결정 | PM |
| P1-4 | 실환경 미검증: STOPPED 이벤트의 커맨드 전달, ListTasks 필터 거부, 조회 지연, PostgREST uuid 필터·Content-Range | 단계 H 에서 확인(§6) | — |
| P1-5 | 공개되지 않은 시도 폴더 정리 정책 없음 | 수명 주기 규칙 여부 결정(비용 작음) | PM |

## 4. 예상 배포 리소스와 비용

- `lavcca-artifacts-dev`: S3 버킷 1 + 버킷 정책 1(≈ $0).
- `lavcca-api-dev`: **28개** — Lambda 4(api·dispatcher·task-stopped·reconciler), IAM 역할 4, SQS 2(본 큐·DLQ), 이벤트 소스 매핑 1, EventBridge 규칙 2(STOPPED·10분 일정),
  Lambda 권한 3, HTTP API 1·통합 1·경로 3·스테이지 1, 로그 그룹 5(14일), 시크릿 1(`lavcca/dev/lambda`, 보존). 기존 리소스 변경 0.
- CS-1b(`lavcca-worker-dev`): 태스크 정의 교체(`:1`→`:2`), 클러스터 용량 공급자 + FARGATE_SPOT. 추가·삭제 0.

| 항목 | 추정(서울 목록가) |
|---|---|
| 고정(시크릿 2개 중 새 1개 $0.40, SQS·Lambda·EventBridge·로그) | ≈ $0.5~0.8/월 |
| ECR 저장(새 이미지 ≈ 2.1 GB 압축 × 운영·staging) | $0.10/GB·월 → ≈ $0.4/월 추가 |
| 작업 1건(4 vCPU/16 GiB ≈ $0.276/시간 × 10~20분 + Gemini ≈ $0.11) | ≈ $0.16~0.20 |
| 작업 1건 최악(2시간 상한) | ≈ $0.55 + Gemini |
| 동시 최악(MaxRunning 2 / 4) | ≈ $0.55 / $1.10 per 시간 |

예산 $30/월, 현재 실제 $0.009·예측 $1.18.

## 5. 배포 순서(각 단계 PM 승인, change set 은 `describe-change-set` 이 기대와 같을 때만 실행)

1. **P0-4** Google 키 교체·시크릿 반영, **P0-2** 워커 시크릿에 Supabase 키 2개 → `check_worker_secret.py <#44 템플릿>` = OK.
2. **P1-1** #44 테스트 수정(최신 main 기준, CI 통과). 병합은 CS-1b 실행 뒤.
3. **P0-1** `46787525382` 취소 → `46828231621`(main `90ea025`) 승인 → staging digest·스캔 기록 → 운영 승격(digest 일치).
4. **P0-3** CS-1b: #44 템플릿 + `ImageDigest` → 사후 `describe-task-definition`: image `@sha256:<digest>`, stopTimeout 120, secrets 5개(이름만), `WORKER_TIMEOUT_SEC` 3600.
5. **P0-5** 아티팩트 스택 → `lambdas/<main sha>.zip`(supa·jobmsg·api·dispatcher) 업로드 → API 스택(`MaxRunning=1` 권장) → `lavcca/dev/lambda` 값 → 무료 스모크(토큰 없이 401, 없는 경로 404, reconciler `{"requeued": 0, ...}`, 큐·DLQ 0).
6. #44 병합(저장소 템플릿 = 배포본) → 드리프트 탐지 IN_SYNC 확인.
7. (별도 승인) 유료 E2E §6.

## 6. 롤백

| 단계 | 방법 | 주의 |
|---|---|---|
| 3 | 승격 안 함(운영 ECR 은 IMMUTABLE, 지울 권한 없음 — 태그만 남음) | — |
| 4 | 표준 템플릿(main)으로 change set → 새 revision(이전 정의 내용) | 실행 중 태스크 0 확인 후 |
| 5 | 진행 중 작업 0(`jobs` queued·running 0, 큐·DLQ 비었음) 확인 → `delete-stack lavcca-api-dev`, 생성 실패면 자동 롤백 → `ROLLBACK_COMPLETE` 삭제 | 시크릿·아티팩트 버킷은 보존(Retain) |
| 공통 | `UPDATE_ROLLBACK_FAILED` 면 즉시 중단·보고 | continue-update-rollback 은 원인 확인 뒤 |
| Supabase | 0006 되돌리기는 코드 롤백 뒤 `rollback/0006_jobs_attempt_id_down.sql`(백업 `~/lavcca-db-backup/20261202-161658-pre0006/`) | — |

## 7. 유료 E2E 전 승인 항목·중단 조건

승인 항목: 비고객 테스트 영상 1건(5분 이내), Supabase 테스트 사용자 1명(P8), `MaxRunning=1`, 건수 상한 3건, 총 비용 상한 $2.
실행: `python infra/aws/tools/e2e_smoke.py <영상>` → 401·201·업로드·202·409·`queued→running→ok|partial`·리포트 2개(`attempts/<uuid>/`) PASS.
함께 확인(P1-4): STOPPED 이벤트 커맨드에 `--attempt-id`, `jobs.attempt_id` = 결과 폴더 이름 = `report_prefix`, 중복 메시지 1건 → 태스크 1개, DLQ 0.

**즉시 중단 조건:** 태스크 2개 이상 동시(MaxRunning=1 위반) · 같은 작업 태스크 2개 · 작업 1건 30분 초과 · DLQ 메시지 발생 · Budgets 85% 알림 ·
`jobs` 가 `failed` 로 끝남(원인 확인 전 재시도 금지). 중단 = 큐 매핑 비활성화(`update-event-source-mapping --no-enabled`, 승인 범위에 포함) + 실행 중 태스크 StopTask.

남은 위험: 중지 중 태스크(StopTimeout 동안) 상한 +1 가능, 아주 늦은 task_stopped 이벤트, `job_steps` 시도 조건 없음, 0006 전 이미지·수동 실행은 조건 없이 씀 — 배포 순서로 막는다.
