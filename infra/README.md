# Lavcca 온라인 서비스 인프라 (dev)

> 리전은 서울(`ap-northeast-2`), dev 만. 공개 저장소라 계정·VPC 등 ID 는 적지 않는다(`aws sts get-caller-identity` 로 확인, 정책 파일은 `__ACCOUNT_ID__`). AWS CLI 프로필은 `lavcca-admin`(IAM Identity Center SSO, 권한 세트 `Lavcca-Admin`, 로그인 `aws sso login --profile lavcca-admin`).
> 장기 액세스 키(IAM 사용자)는 쓰지 않는다. 배포(CloudFormation·IAM·시크릿)는 `Lavcca-Admin` 으로만 — `AI-Dev`·`Data` 권한 세트에는 배포 권한이 없다(2026-10-22 확인).
> 담당: **PM(최민규)** AWS·Supabase 리소스 생성·시크릿 입력·배포 승인 / **이지후(JH)** AI 엔진·Docker·ECS 워커 코드 / **고균탁** 데이터 수집·라벨링.
> 리소스 생성, 시크릿 입력, DB 마이그레이션 실행은 PM 이 한다(또는 PM 승인 후 Claude Code).
> 버킷은 PM 이 만든 두 개를 쓴다(재생성 금지): 입력 `lavcca-dev-customer-uploads`, 결과 `lavcca-dev-datalake` 의 `ai-output/`.
> 계정은 **유료 플랜(크레딧 없음)**, 월 예산 $30(AWS Budgets 85%·100%·예측 100% 알림).

## 흐름 (최종 목표)

```
웹(Manus) ─ Supabase 로그인
  ① POST /jobs (api Lambda)            → jobs=uploading, S3 presigned POST(크기 제한) 발급
  ② 브라우저가 s3://lavcca-dev-customer-uploads/uploads/{id}/파일 로 직접 업로드
  ③ POST /jobs/{id}/submit             → jobs=queued, SQS lavcca-dev-jobs
  ④ dispatcher Lambda                  → 워커 수 < MAX_RUNNING 이면 ECS RunTask, 아니면 지연 재전송
  ⑤ ECS Fargate 워커(worker.py)       → jobs=running → 분석 → s3://lavcca-dev-datalake/ai-output/{id}/ → jobs=ok|partial|failed
     (워커가 죽으면 task-stopped Lambda 가 jobs=failed)
  ⑥ 웹은 Supabase 에서 jobs 상태를 읽고(RLS), 끝나면 GET /jobs/{id}/files 로 다운로드 링크
```

1차 배포(T3)는 ⑤만: PM 이 `aws ecs run-task` 로 워커를 직접 한 번 실행한다. SQS·Lambda·Supabase 없이 동작한다
(`SUPABASE_URL` 이 없으면 워커는 상태 기록을 건너뛴다).

## 파일

| 경로 | 내용 | 검증 |
|---|---|---|
| `apps/worker/worker.py` | 작업 1개 실행. 로컬 파일 또는 s3:// 입력, `--output-s3` 업로드, Supabase 상태 기록(선택) | 로컬 실제 영상 1개 실행, 단위 테스트 |
| `apps/worker/Dockerfile` | 워커 이미지(Python 3.11) | GitHub Actions `worker-image` 빌드·스모크 |
| `infra/aws/cloudformation/lavcca-worker-dev.yaml` | **1차 배포 스택**: ECR, ECS 클러스터·태스크 정의, 로그 그룹, 워커 IAM 역할 2개, GitHub OIDC 푸시 역할, 보안 그룹, 빈 시크릿 | cfn-lint, Access Analyzer |
| `.github/workflows/worker-image.yml` | PR: 빌드·스모크·Trivy 보고 / main: 승인 후 OIDC 로 ECR 푸시(태그 = Git SHA) | actionlint |
| `infra/supabase/migrations/0001_jobs.sql` | jobs·job_steps·feedback·copyright_matches·labels + RLS + anon/authenticated 최소 권한 | **dev 적용됨**(2026-10-21) |
| `infra/supabase/migrations/0002_service_role_grants.sql` | service_role 에 5개 테이블 SELECT/INSERT/UPDATE/DELETE | **dev 적용됨**(2026-10-21) |
| `infra/supabase/tests/`, `rollback/` | 카탈로그 검증(읽기 전용)·RLS 동작 테스트(ROLLBACK)·PostgREST 점검(`api_smoke.py`)·되돌리기 | dev 실행: 검증 8/8, RLS PASS, API 17/17 |
| `infra/supabase/migrations/0003_rls_auto_enable_revoke.sql` | `public.rls_auto_enable()`(저장소 밖에서 생긴 이벤트 트리거 함수) 의 PUBLIC·anon·authenticated EXECUTE 철회 | **dev 적용됨**(2026-11-30) |
| `infra/supabase/migrations/0004_versions_agent_runs.sql` | model_versions·dataset_versions·model_status_history·agent_runs·agent_artifacts + jobs 버전 FK 2개 | **dev 적용됨**(2026-11-30). 설계·절차: `docs/SUPABASE_*.md` |
| `infra/supabase/migrations/0005_jobs_daily_limit_submitted_at.sql` | 원자적 일일 한도 함수 `lavcca_create_job` + `jobs.submitted_at`(트리거·백필) — API·dispatcher 가 사용 | **dev 적용됨**(0006 의 전제 — 0006 가드가 `jobs.submitted_at` 을 요구). `docs/SUPABASE_DB_CONTRACT_0005.md` |
| `infra/supabase/migrations/0006_jobs_attempt_id.sql` | `jobs.attempt_id`(실행 시도 소유권) | **dev 적용됨**(`20261202071949`, `docs/AWS_PREDEPLOY_P0_AUDIT.md` 검증 12/12) |
| `infra/supabase/migrations/0007_data_team_roles.sql` | 데이터팀 그룹 역할 `lavcca_data_reader`·`lavcca_data_writer`(DataGrip·datainfra 용, 고객 테이블·auth 접근 없음) | **dev 적용 2026-12-07**(아래 적용 기록). 사전·사후 상태 `tests/0007_precheck.sql`(읽기 전용), 검증 `tests/0007_test.sql`, 되돌리기 `rollback/0007_…_down.sql`. 절차: data 저장소 `docs/data-infra/supabase-roles.md`. 0008 은 위험 엔진 v2(`0008_risk_standard_v2.sql`, docs#20)에 예약 |
| `infra/supabase/migrations/0009_internal_principals.sql` | 내부 팀원(AWS SSO) 신원 `internal_principals`(service_role 전용, 시드 3명) + `jobs.owner_principal`(고객 `user_id` 와 정확히 하나) | **dev 적용 2026-12-07**(백업 복원 판정 14/14, verify 8/8, test PASS, 전후 스냅숏 동일, 접근 점검 11/11). 검증 `tests/0009_verify.sql`(상시)·`0009_verify_post_apply.sql`(적용 직후 전용)·`0009_test.sql`, 되돌리기 `rollback/0009_…_down.sql`(내부 작업 있으면 거부), `run_isolated.sh` 5d 단계. 0008 은 건너뜀(예약) |
| `infra/supabase/migrations/0010_internal_create_job.sql` | 내부 작업 생성 함수 `lavcca_create_internal_job`(1인 하루 3건·KST, 한도는 함수 안 상수, service_role 전용). 테이블 변경 없음 | **dev 적용 2026-12-07**(실 DB 확인 9/9). 검증 `tests/0010_verify.sql`·`0010_test.sql`, 되돌리기 `rollback/0010_…_down.sql`, 격리 `tests/run_isolated_0010.sh`(dev 상태 0001~0007·0009 위) |
| `infra/supabase/migrations/0011_cost_ledger.sql` | 비용 예약·정산 원장(Phase 5): 버킷·풀·프로그램 한도, 중단·보류 플래그, 추정 파라미터, 추가 전용 원장·외부 청구 스냅숏, RPC 7개(SECURITY DEFINER, service_role 전용) | **미적용**(P5-5 PM 승인 필요). 검증 `tests/0011_verify.sql`·`0011_test.sql`, 되돌리기 `rollback/0011_…_down.sql`(원장 CSV 보관 뒤), 격리 `tests/run_isolated_0011.sh`(25 검사, 복원·체크섬 포함). 운영 `docs/COST_CONTROL_RUNBOOK.md` |
| `infra/supabase/tests/run_isolated.sh` | 일회용 `supabase/postgres` 컨테이너에서 0001~0004 적용·재실행·데이터 보존·RLS·되돌리기·백업/복원 검증(원격 접속 없음) | 44/44 PASS(2026-11-30, 실제 dev `rls_auto_enable` 정의) |
| `infra/supabase/tests/verify_backup.sh` | dev 논리 백업(`pg_dump`)을 일회용 컨테이너에 복원해 판정(함수 md5·post_restore·검증 8/8·RLS) | 실제 dev 백업 7/7 PASS(2026-11-30), 21/0(2026-12-22 백업, 함수 권한 허용 목록 검사 포함) |
| `apps/lambdas/api.py` | 업로드·제출·다운로드 API (T5) | 단위 테스트(가짜 S3/SQS/Supabase) |
| `apps/lambdas/dispatcher.py` | SQS → ECS RunTask, 동시 실행 제한, 죽은 태스크 처리 (T5) | 단위 테스트(가짜 ECS/SQS) |
| `apps/lambdas/internal_auth.py` | 내부 팀원 API(`/internal/v1/*`) 신원 확인: API GW AWS_IAM 문맥의 SSO 역할 ARN → `internal_principals` (헤더·본문 사용자 정보 무시) | 단위·보안 회귀 테스트 `tests/test_internal_auth.py` |
| `apps/lambdas/supa.py` | Lambda 용 Supabase REST(표준 라이브러리만) | 단위 테스트 |
| `infra/aws/iam/*.json` | Lambda 역할 2개(api·dispatcher) 정책 + Lambda 신뢰 정책 (T5) | Access Analyzer |
| `infra/aws/cloudformation/lavcca-ml-dev.yaml` | SageMaker 학습 실행 역할 `LavccaSageMakerExecutionRole`(학습 컴퓨트는 만들지 않음) | cfn-lint, Access Analyzer |
| `infra/aws/iam/identity-center/*-inline-policy.json` | 권한 세트 AI-Dev·Data 인라인 정책(PM 이 `sso-admin put-inline-policy-to-permission-set` + `provision-permission-set` 로 적용). **AI-Dev 는 2026-12-15 적용본과 동일** — 12-13 적용본에 `ReadSandboxWorkerLogs`(`/lavcca/dev/sandbox-worker` 읽기·검색만, PM 이 내부 Sandbox 시험 메타데이터 노출 위험 수용) 1개 추가. 12-15 직전 = `ai-dev-inline-policy.applied-20261213.json`(되돌리기). 12-13 내용(Phase 1 안 A: Sandbox Lambda·Proxy 로그, CloudWatch 지표 읽기, Sandbox 태스크·태스크 정의 조회, ECR lavcca-worker·lavcca-sandbox-worker pull. 2026-12-07 적용된 `InvokeInternalTeamApi` 도 이제 파일에 있음) — `simulate_aidev_policy.py`. 되돌리기 = `phase1-proposed/ai-dev-inline-policy.json`(12-13 변경 직전 라이브와 같음, `__ACCOUNT_ID__` 치환 후 put-inline-policy + provision). 12-06 적용본은 `ai-dev-inline-policy.applied-20261206.json`. **Data 는 2026-12-07 적용본과 동일**(`data-inline-policy.json`) — 아래 「Data 권한 세트 (2026-12-07 적용)」, `simulate_data_policy.py`, 테스트 `apps/lambdas/tests/test_data_permission_set.py` | Access Analyzer |
| `infra/aws/s3/customer-uploads-lifecycle.json` | 업로드 버킷 수명 주기 전체본(기존 2개 + `transcribe-tmp/` 1일) | — |
| `infra/aws/cloudformation/lavcca-ops-alarms-dev.yaml` | 최소 장애 알람 스택 `lavcca-ops-alarms-dev` — **배포본과 동일**(2026-12-13 Change Set `create-20261213`). 새 SNS `lavcca-dev-ops-alerts`(수신: 회사 메일 — 2026-12-13 Change Set `alertemail-company-20261213` 으로 `AlertEmail` 만 변경, 보안 알림 스택은 기존 주소 유지. 메일 구독 PM 확인 필요) + 기존 로그 그룹에 로그 지표 8개(Lavcca/Ops: RetryLater·LongWait·Gemini429) + 알람 10개(DLQ 2·큐 정체 2·장기 대기·retry_later·Gemini 429·dispatcher 오류 2·Proxy 오류/스로틀). 무료 범위 안, 무료분 소진 시 월 약 $1.90. 감시 대상 큐·함수·로그 그룹·예산은 바꾸지 않는다. `get-template` 의 한글이 `?` 로 보이는 것은 CloudFormation 저장본 표시 문제(실제 지표·알람 설명은 한글 그대로) — 갱신은 항상 이 파일로 | `test_ops_alarms.py`, `set-alarm-state` 알림 1회 |
| `infra/aws/cloudformation/lavcca-audit-cloudtrail.yaml` | 감사 트레일 스택 — **배포본과 동일**(2026-12-06 Change Set `datalake-write-data-events-20261206` 적용). 관리 이벤트 전체 + `lavcca-dev-datalake` 객체 쓰기 데이터 이벤트(읽기 제외) | validate-template |
| `infra/aws/cloudformation/lavcca-datalake-dev.yaml` | `lavcca-dev-datalake` 를 스택으로 **가져오기(IMPORT)** 위한 템플릿 — 현재 설정 그대로(버전 관리는 2026-12-06 API로 켬, 템플릿도 Enabled). **IMPORT 미적용** | validate-template |

테스트: `cd "apps/worker" && python -m pytest tests -q` · `cd apps/lambdas && python -m pytest tests -q`

## T3. 1차 워커 배포 (PM)

아래 명령은 모두 `--profile lavcca-admin --region ap-northeast-2` 를 붙인다(생략 표기). `aws sso login --profile lavcca-admin` 먼저.

### 0. 사전 준비 (스택 밖, 기존 버킷 설정 변경 — PM 승인 후)
두 버킷은 SSE-S3(AES256, SSE-C 차단)·버킷 정책 없음·퍼블릭 차단 4종·BucketOwnerEnforced 다(2026-10-22 확인). KMS 를 쓰지 않으므로
워커 역할에 `kms:*` 권한은 필요 없다. SSE-KMS 로 바꾸면 태스크 역할에 해당 키의 `kms:Decrypt`(읽기)·`kms:GenerateDataKey`(쓰기)와
키 정책 허용이 함께 필요하다.
- 업로드 버킷 수명 주기에 `transcribe-tmp/` 1일 삭제 규칙 추가(기존 규칙 2개 유지). 워커가 끝나면 지우지만 실패 대비.
- 테스트 영상은 **고객 데이터가 아닌** 것을 `s3://lavcca-dev-customer-uploads/uploads/test-001/<파일>` 로 올린다.

### 1. 스택 생성 (ImageTag=bootstrap)
```
cfn-lint infra/aws/cloudformation/lavcca-worker-dev.yaml
aws cloudformation create-change-set --stack-name lavcca-worker-dev --change-set-name init \
  --change-set-type CREATE --capabilities CAPABILITY_NAMED_IAM \
  --template-body file://infra/aws/cloudformation/lavcca-worker-dev.yaml \
  --parameters ParameterKey=VpcId,ParameterValue=<기본 VPC id> ParameterKey=ImageTag,ParameterValue=bootstrap \
               ParameterKey=GitHubBranch,ParameterValue=chore/lavcca-worker-deploy ParameterKey=CreateGitHubOidcProvider,ParameterValue=true \
  --tags Key=Project,Value=lavcca Key=Env,Value=dev
# GitHubBranch: main 병합 전 1차 배포는 chore/lavcca-worker-deploy, 병합 뒤 main 으로 스택 업데이트.
aws cloudformation describe-change-set --stack-name lavcca-worker-dev --change-set-name init   # 리소스 10개(Add) 확인 — OIDC 공급자를 이미 갖고 있으면 9개
aws cloudformation execute-change-set  --stack-name lavcca-worker-dev --change-set-name init
```
GitHub OIDC 공급자가 이미 계정에 있으면 `CreateGitHubOidcProvider=false`.
과거 실패(2026-10-21): 새 계정에서 ECS 서비스 연결 역할이 클러스터 생성과 동시에 만들어져 `WorkerCluster` 가
"Unable to assume the service linked role" 로 실패했다. 새 계정이면 먼저 `aws iam create-service-linked-role --aws-service-name ecs.amazonaws.com`
후 1~2분 기다린다(이 계정은 `AWSServiceRoleForECS` 가 이미 있음).

### 2. 시크릿 값 입력 (CloudFormation 밖)
스택은 값 없는 시크릿 `lavcca/dev/worker` 만 만든다(삭제 시에도 보존). 값은 **콘솔**(Secrets Manager → lavcca/dev/worker
→ Retrieve secret value → Set secret value → Key/value)에서 아래 3개를 넣는 것을 권장한다. 터미널·채팅·커밋에 붙여 넣지 않는다.

| 키 | 용도 | 비어 있으면 |
|---|---|---|
| `GEMINI_API_KEY` | 전사·교정·위기 판정(필수) | 분석 실패 |
| `GOOGLE_API_KEY` | 저작권: Google Vision 역검색(REST) | 해당 검색 생략 |
| `YOUTUBE_API_KEY` | 저작권: YouTube 유사 영상 대조 | 해당 검색 생략 |

키 이름은 태스크 정의 `Secrets` 와 정확히 같아야 한다(하나라도 없으면 태스크 시작 실패, 값은 빈 문자열 가능).
CLI 로 넣어야 하면 OneDrive 밖 임시 폴더의 파일로 `aws secretsmanager put-secret-value --secret-id lavcca/dev/worker --secret-string file://<파일>` 후 파일을 지운다.
Naver·ACRCloud·Supabase 키는 1차 배포에서 쓰지 않는다(확산 신호·음악 분석 꺼짐, Supabase 기록 생략). 켤 때 태스크 정의 `Secrets` 와 함께 추가한다.

워커 비밀 키 전체(11개, 코드 `os.getenv` 기준). 1차는 앞의 3개만 태스크 정의에 연결한다 — 연결한 키가 시크릿 JSON 에 없으면 태스크가 시작 전에 실패하므로 기능을 켤 때 함께 추가한다.

| 키 | 쓰는 곳 | 켜는 조건 | 단계 |
|---|---|---|---|
| `GEMINI_API_KEY` | 전사·분석 | 항상(필수) | 1차 |
| `GOOGLE_API_KEY` | 저작권 Google Vision | 항상(없으면 생략) | 1차 |
| `YOUTUBE_API_KEY` | 저작권 YouTube 대조 | 항상(없으면 생략) | 1차 |
| `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` | jobs 상태 기록(`worker.py`) | 둘 다 있을 때 | T5 |
| `NAVER_CLIENT_ID`, `NAVER_CLIENT_SECRET` | 확산 신호(`spread_signals.py`) | `SPREAD_SIGNALS_ENABLED=1` | 후속 |
| `ACRCLOUD_ACCESS_KEY`, `ACRCLOUD_ACCESS_SECRET` | 음악 인식(+비밀 아닌 `ACRCLOUD_HOST` 는 `Environment`) | `MUSIC_ENABLED=true` | 후속 |
| `AUDD_API_TOKEN` | 음악 인식 백업 | `MUSIC_ENABLED=true` | 후속 |
| `SERPAPI_KEY` | 밈 역이미지 검색(Yandex) | `YANDEX_PUBLIC_UPLOAD_ENABLED=true` | 후속 |

`AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY` 는 넣지 않는다(태스크 역할 사용). `CLOVA_*` 는 `TRANSCRIBE_ENGINE=clova` 전용이라 컨테이너에서 쓰지 않는다.

### 3. GitHub 설정
- Settings → Environments → `lavcca-dev`: Deployment branches = `main` + 1차 배포 동안 `chore/lavcca-worker-deploy`, Required reviewers = PM.
  (2026-10-22 확인: 두 브랜치 정책·Required reviewers 적용됨. OIDC sub 사용자 지정은 2026-10-22 12:33 UTC 적용됨: `use_default=false`, `include_claim_keys=["repo","context","ref"]`, `use_immutable_subject=false` 유지.
  되돌리기: `gh api -X PUT repos/NATAM-KESSOKUBAND/MVP/actions/oidc/customization/sub -F use_default=true`.)
- Environment 변수 `LAVCCA_ECR_PUSH_ROLE_ARN` = 스택 출력 `GitHubEcrPushRoleArn`(비밀값 아님).
- **OIDC sub 에 브랜치 포함**(저장소 관리자, 한 번): `gh api -X PUT repos/NATAM-KESSOKUBAND/MVP/actions/oidc/customization/sub -F use_default=false -f "include_claim_keys[]=repo" -f "include_claim_keys[]=context" -f "include_claim_keys[]=ref"`
  → 토큰 sub = `repo:NATAM-KESSOKUBAND/MVP:environment:lavcca-dev:ref:refs/heads/<GitHubBranch>`. 역할 신뢰 정책은 이 값만 받는다
  (Environment 설정이 빠져도 다른 브랜치·워크플로는 AWS 에서 거부). 이 설정 전에는 푸시가 실패한다(fail closed).
  이 저장소의 다른 OIDC 사용처가 생기면 그쪽 신뢰 정책도 새 sub 형식에 맞춰야 한다.

### 4. 이미지 푸시
main 에 병합되면(병합 전 1차 배포는 `chore/lavcca-worker-deploy` 에서 `workflow_dispatch` 수동 실행) `worker-image` 의 `publish` 잡이 승인을 기다린다 → 승인 → 빌드·스모크·Trivy(fixable CRITICAL 이면 중단) → ECR `lavcca-worker:<Git SHA>` 푸시
→ ECR 스캔 결과를 잡 요약에 남긴다. 태그는 변경 불가(IMMUTABLE), 최근 5개만 보관.

### 4-1. 실행 전 점검 (값은 출력하지 않는다)
```
python infra/aws/tools/check_worker_secret.py
# 기대: GEMINI_API_KEY: set / GOOGLE_API_KEY: set|EMPTY / YOUTUBE_API_KEY: set|EMPTY / OK
# 값은 스크립트 프로세스 안에서만 다룬다(파이프·셸 변수·화면에 안 남김). 키 목록은 템플릿 Secrets 에서 읽는다.
```
- 값이 한 번도 안 들어간 시크릿 → 태스크가 컨테이너 시작 전에 실패(ResourceInitializationError), 비용 거의 없음.
- 키는 있고 `GEMINI_API_KEY` 가 빈 값 → 워커가 다운로드·분석 전에 `failed`(종료 코드 1)로 끝난다(`worker.require_env`).
- `ImageTag=bootstrap` 동안은 이미지가 없어 실행 자체가 안 된다. 5단계는 점검 통과 뒤에만.

### 5. 태스크 정의에 이미지 반영
```
aws cloudformation create-change-set --stack-name lavcca-worker-dev --change-set-name image-<sha7> \
  --use-previous-template --capabilities CAPABILITY_NAMED_IAM \
  --parameters ParameterKey=ImageTag,ParameterValue=<Git SHA> ParameterKey=ImageDigest,ParameterValue=<승격한 sha256:…> \
    ParameterKey=VpcId,UsePreviousValue=true ParameterKey=TaskCpu,UsePreviousValue=true \
    ParameterKey=TaskMemory,UsePreviousValue=true ParameterKey=UploadBucket,UsePreviousValue=true \
    ParameterKey=UploadPrefix,UsePreviousValue=true ParameterKey=OutputBucket,UsePreviousValue=true \
    ParameterKey=OutputPrefix,UsePreviousValue=true ParameterKey=GitHubOrg,UsePreviousValue=true \
    ParameterKey=GitHubRepo,UsePreviousValue=true ParameterKey=GitHubEnvironment,UsePreviousValue=true \
    ParameterKey=GitHubBranch,UsePreviousValue=true ParameterKey=CreateGitHubOidcProvider,UsePreviousValue=true \
    ParameterKey=StagingRepositoryName,UsePreviousValue=true ParameterKey=PromoterPrincipalArn,UsePreviousValue=true \
    ParameterKey=LlmSingleSend,UsePreviousValue=true ParameterKey=PublicLlmProxy,UsePreviousValue=true \
    ParameterKey=ProxyCodeBucket,UsePreviousValue=true ParameterKey=ProxyCodeKey,UsePreviousValue=true \
    ParameterKey=PublicProxySecretArn,UsePreviousValue=true ParameterKey=LlmPricesPer1M,UsePreviousValue=true \
    ParameterKey=EmbedPricesPer1M,UsePreviousValue=true ParameterKey=PublicLlmLengthBudget,UsePreviousValue=true \
    ParameterKey=PublicVisionProxy,UsePreviousValue=true ParameterKey=LlmMaxOutputTokens,UsePreviousValue=true \
    ParameterKey=LlmOutputReserveFactor,UsePreviousValue=true ParameterKey=PricePer1kIn,UsePreviousValue=true \
    ParameterKey=PricePer1kOut,UsePreviousValue=true
aws cloudformation describe-change-set --stack-name lavcca-worker-dev --change-set-name image-<sha7> \
  --query '[Status,Parameters[?ParameterKey==`ImageTag`||ParameterKey==`GitHubBranch`].[ParameterKey,ParameterValue],Changes[].ResourceChange.[Action,LogicalResourceId,Replacement]]'
# 기대: CREATE_COMPLETE, ImageTag=<Git SHA>, GitHubBranch=스택의 현재 값, 변경은 [Modify, WorkerTaskDefinition, True] 하나뿐 → execute-change-set
# 그 외 변경(특히 GitHubEcrPushRole·WorkerExecutionRole)이 보이면 실행하지 말고 delete-change-set
```
`--parameters` 에 빠진 파라미터는 기존 값이 아니라 **템플릿 기본값**으로 돌아간다(예: `GitHubBranch` 기본값 `main` →
푸시 역할 신뢰 정책이 바뀌어 다음 이미지 푸시가 거부됨). 그래서 `ImageTag`·`ImageDigest` 외 파라미터를 전부 `UsePreviousValue=true` 로 넘긴다. `ImageDigest` 가 있으면 태그가 아니라 digest 로 이미지를 고른다 — 되돌릴 때도 이전 digest 를 넘긴다(승격·검증 절차는 `docs/AWS_DEPLOY_PLAN.md` 8절). `PricePer1k*` 를 빠뜨리면 단가가 엔진 기본값(2026년)으로 돌아간다. 2027-01-01 단가 변경은 `docs/PRICE_CHANGE_20270101.md`.
템플릿에 파라미터를 추가하면 이 목록에도 추가한다.

### 6. 실행 (영상 1개)
```
aws ecs run-task --cluster lavcca-dev --launch-type FARGATE --task-definition lavcca-worker \
  --network-configuration "awsvpcConfiguration={subnets=[<기본 VPC 퍼블릭 서브넷>],securityGroups=[<SecurityGroupId>],assignPublicIp=ENABLED}" \
  --overrides '{"containerOverrides":[{"name":"worker","command":["--job-id","test-001",
     "--input","s3://lavcca-dev-customer-uploads/uploads/test-001/<파일>",
     "--output-dir","/tmp/out","--output-s3","s3://lavcca-dev-datalake/ai-output/test-001/"]}]}'
```
퍼블릭 IP 는 외부 API(Gemini·Google·ECR·S3) 접근용이다. 보안 그룹은 인바운드 없음·아웃바운드 443 만이라 외부에서 태스크로 들어올 수 없다.
기본 VPC 서브넷 4개(2a·2b·2c·2d)는 모두 기본 라우팅 테이블(`0.0.0.0/0 → 인터넷 게이트웨이`)을 쓰는 퍼블릭 서브넷이다.
플랫폼 버전은 지정하지 않으면 `LATEST`(=1.4.0)이고, 임시 저장소 40 GiB 는 1.4.0 이상에서만 된다.
Fargate On-Demand vCPU 할당량은 30(2026-10-22) → 4 vCPU 태스크 최대 7개, T5 의 `MAX_RUNNING=2`(8 vCPU)는 여유 있음.
S3 Gateway 엔드포인트는 두지 않는다: 같은 리전 S3 전송은 원래 무료라 절감이 없고, Gemini 등 외부 API 때문에 퍼블릭 IP 는 어차피 필요하며,
기본 VPC 라우팅 테이블(기존 리소스)을 바꿔야 한다. NAT 를 도입할 때 함께 다시 본다.

### 7. 검증
1. `aws ecs describe-tasks` → `containers[0].exitCode` 0(ok·partial), 75 면 과금 없는 일시 장애·중지(retry_later), 1 이면 실패.
2. `aws s3 ls s3://lavcca-dev-datalake/ai-output/test-001/ --recursive` → `report.pdf`, `report.md`, `_internal/report.json`, `_internal/job_result.json`.
3. `job_result.json` 의 `status`, 단계별 소요·메모리(`steps`), `llm_cost`.
4. CloudWatch Logs `/lavcca/dev/worker` 에 키 형태 문자열(`AIza`, 새 Gemini Auth Key `AQ.` 등)이 없는지 검색.
5. PDF 한글 렌더링 확인. 메모리 최고치를 보고 4 vCPU / 16 GB 를 줄일 수 있는지 판단.

### 롤백
- 실행 중 태스크: `aws ecs stop-task --cluster lavcca-dev --task <arn>`.
- 잘못된 이미지: 5단계를 이전 SHA 와 이전 digest(`ImageDigest`)로 다시(태스크 정의 새 리비전). ECR 이미지는 남는다.
- 전체 철거: `aws cloudformation delete-stack --stack-name lavcca-worker-dev`
  — ECR 이미지는 **복구 불가로 삭제**(`EmptyOnDelete`; Git SHA 로 다시 빌드 가능), IAM 역할·OIDC 공급자(스택이 만든 경우)·
  보안 그룹·클러스터·로그 그룹도 삭제, 태스크 정의는 INACTIVE.
  (ECR 은 이미지째 삭제, 로그 그룹 삭제. **시크릿은 보존**됨 → 필요하면 `aws secretsmanager delete-secret --secret-id lavcca/dev/worker --recovery-window-in-days 7`.
  시크릿을 남긴 채 스택을 다시 만들면 이름 충돌 → 먼저 시크릿을 지우거나 복구 기간이 끝나야 한다.)
- 테스트 결과물: `ai-output/test-*` 만 삭제. 고객 경로는 건드리지 않는다.

### 비용 감 (서울 온디맨드 단가, Pricing API 2026-10-22)
- 고정: Secrets Manager $0.40/월, ECR 보관 이미지 5~8 GB × 최대 10개 × $0.10/GB·월, 로그·S3 소량. NAT·ECS Service 없음.
- 태스크 1개 시간당 약 $0.276 = vCPU 4 × $0.04656 + 메모리 16 GB × $0.00511 + 임시 저장소 초과분 20 GB × $0.000127 + 퍼블릭 IPv4 $0.005 (초 단위, 최소 1분).
- 영상 1개(5분 내외): 10~20분 실행 ≈ $0.05~0.09.
- AWS 밖(예산 $30 에 안 잡힘): Gemini 약 $0.11/영상(2026-10-13 실측), Google Vision 작업당 최대 40회.

## T4. Supabase (dev 프로젝트)

**적용 기록 (dev, ref `vbfurkpxfudyksfuzusw`)** — SQL Editor(postgres)로 실행해 Supabase 쪽 마이그레이션 이력(`supabase_migrations`)은 없다. 이 표가 기록이다.

| 날짜 | 실행 | 결과 |
|---|---|---|
| 2026-10-21 | `0001_jobs.sql` | 성공. 검증 7/8 — service_role 에 SELECT/INSERT/UPDATE/DELETE 없음(이 프로젝트의 postgres 소유 테이블 기본 권한은 MAINTAIN·REFERENCES·TRIGGER·TRUNCATE 뿐) |
| 2026-10-21 | `0002_service_role_grants.sql` | 성공. 검증 **8/8** (시퀀스 GRANT 불필요: id 는 IDENTITY) |
| 2026-10-21 | `tests/0001_jobs_rls_test.sql` | `PASS`, 남은 테스트 데이터 0 (auth.users·5개 테이블 0행 확인, MCP 읽기 전용) |
| 2026-10-21 | `tests/api_smoke.py` (PostgREST, 새 sb_ 키를 apikey 헤더로만) | **17/17 PASS** — publishable: 5개 테이블 HTTP 401 / secret: 5개 테이블 HTTP 200·`count=exact` 0행 / 없는 id PATCH: 204·`*/0` / jobs 전후 0→0 (MCP 로 재확인) |
| 2026-11-30 | 백업 `pg_dump`(public + auth.users) → `tests/verify_backup.sh` | 실제 dev 백업 복원 **7/7 PASS**(함수 md5 `846ec2fb…` 일치, auth.users 0행). 파일은 PM WSL 홈 700 폴더 |
| 2026-11-30 | `0003_rls_auto_enable_revoke.sql` → `0004_versions_agent_runs.sql` (ChatGPT 의 Supabase 연결, PM 승인) | 성공. 0003_0004_verify **14/14**, 0001_jobs_verify **8/8**, RLS 테스트 2종 PASS, public 테이블 10, jobs 컬럼 18, 기존 데이터 변동 없음, 테스트 잔여 0, Security Advisor SECURITY DEFINER 경고 해소. **`supabase_migrations.schema_migrations` 에 이력 2행 생김**(0003·0004 — 0001·0002 는 이 표만) |
| 2026-11-30 | `tests/api_smoke.py` (10개 테이블, PM 창에서 키 숨김 입력) | **32/32 PASS** — publishable: 10개 HTTP 401(42501) / secret: 10개 HTTP 200·`count=exact` 0행 / 없는 id PATCH 204·`*/0` / jobs 0→0 |
| 2026-12-07 | `0007_data_team_roles.sql` (PM 터미널, data 저장소 supabase-roles.md 실행 스크립트: 백업 → 복원 판정 → precheck → 지문 → 적용(한 트랜잭션) → 테스트) | 성공. 백업 복원 **10/10 PASS**(#89, auth.users 2행), `0007_test`·`0005_test`·`0006_test` `PASS\|0`(#88), 지문 차이 = data_team 정책 4개 추가·삭제 0. 개인 역할 `minkyu_data`·`gyuntak_data`(writer, ~2027-06-30) SSL 로그인·권한 확인 |
| 2026-12-07 | `tests/api_smoke.py` (0007 적용 후) | **32/32 PASS** — Data API·고객 경로 불변 |

`api_smoke.py` 는 PM 터미널에서 `python infra/supabase/tests/api_smoke.py` 로 실행한다. 키는 숨김 입력(getpass)으로만 받고, 대상이 dev 가 아니면 키를 묻기 전에 중단한다.
쓰기는 무작위 없는 id 에 대한 PATCH 1건뿐이다(0행). 출력은 HTTP 코드·행 수·Content-Range 만.

Supabase MCP 는 `read_only=true` 로 둔다. 다음 마이그레이션도 새 테이블마다 권한을 명시적으로 GRANT 한다.

1. dev 프로젝트 생성(리전: 서울 권장). **마이그레이션 실행 전 확인**: `0001_jobs.sql` 의 테이블·RLS.
2. SQL Editor 에서 `0001_jobs.sql` → `0002_service_role_grants.sql` 순서로 실행(파일 전체가 한 트랜잭션, 0001 재실행은 가드가 막음).
   이 프로젝트는 postgres 가 만든 테이블에 SELECT/INSERT/UPDATE/DELETE 기본 권한을 주지 않는다 → 0002 없으면 서버 쓰기 42501.
   검증: `tests/0001_jobs_verify.sql`(읽기 전용, 전부 ok=true) → `tests/0001_jobs_rls_test.sql`(끝에서 ROLLBACK, `PASS`).
   되돌리기: `rollback/0001_jobs_down.sql`(테이블이 비어 있을 때만).
3. `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` → 시크릿 `lavcca/dev/worker`(+ 태스크 정의 `Secrets`)와 Lambda 환경변수. `SUPABASE_ANON_KEY` → api Lambda 만.
   값은 새 키를 쓴다: `SUPABASE_SERVICE_ROLE_KEY` = secret 키(`sb_secret_…`), `SUPABASE_ANON_KEY` = publishable 키(`sb_publishable_…`).
   레거시 JWT 키는 2026년 말 종료. 새 sb_ 키는 `apikey` 헤더로만 보낸다(`supa.py`·`worker.py` 가 키 형식을 보고 처리).
   service_role 키는 RLS 를 우회한다 — 웹(프런트) 코드에 절대 넣지 않는다.
4. `copyright_db.sqlite` → Postgres 이전은 별도 작업(먼저 SQLite 백업).

## T5. 큐·Lambda

1. SQS: DLQ `lavcca-dev-jobs-dlq` → 본 큐 `lavcca-dev-jobs` (redrive 최대 3회, 가시성 타임아웃 ≥ dispatcher 제한시간 × 6).
2. IAM 역할(`infra/aws/iam/`, 신뢰 정책 `lambda-trust-policy.json`):
   - `LavccaApiLambdaRole` ← `api-lambda-policy.json`
   - `LavccaDispatcherLambdaRole` ← `dispatcher-lambda-policy.json` (워커 역할 2개 PassRole, `lavcca-worker` RunTask)
3. Lambda 3개 (Python 3.12, 같은 zip: `cd apps/lambdas && zip ../lambdas.zip supa.py jobmsg.py internal_auth.py jobtoken.py customer_result.py api.py dispatcher.py ip_ranges_updater.py` (P3-3 부터 dispatcher 가 jobtoken 을 import — 빠지면 공용 dispatcher 도 시작 실패)):
   - `lavcca-dev-dispatcher` 핸들러 `dispatcher.dispatch` — **예약 동시성 1**, SQS 트리거 배치 크기 1, `ReportBatchItemFailures` 켬
   - `lavcca-dev-task-stopped` 핸들러 `dispatcher.task_stopped` — EventBridge 규칙: source `aws.ecs`, detail-type `ECS Task State Change`, `lastStatus=STOPPED`, `clusterArn=lavcca-dev`
   - `lavcca-dev-api` 핸들러 `api.handler` — Function URL(인증 NONE, 인증은 Supabase 토큰으로 코드에서) + CORS(웹 도메인만)
   환경변수는 각 파일 맨 위 설명 참조. `MAX_RUNNING` 은 2 로 시작. `TASK_DEFINITION=lavcca-worker`, `CLUSTER=lavcca-dev`.
   api·dispatcher 공통: `UPLOAD_BUCKET=lavcca-dev-customer-uploads`, `OUTPUT_BUCKET=lavcca-dev-datalake`
   (`UPLOAD_PREFIX` 기본 `uploads/`, `OUTPUT_PREFIX` 기본 `ai-output/`).
4. 완료 기준: 영상 10개 연속 처리, 일부러 실패시킨 작업이 DLQ·failed 로 가는지 확인.

## T6. 웹 연결 (Manus)

웹이 할 일: Supabase 로그인 → `POST /jobs` → 받은 `upload.url`/`upload.fields` 로 multipart POST 업로드
→ `POST /jobs/{id}/submit` → `GET /jobs/{id}` 폴링 → `GET /jobs/{id}/result`(P0-03, 2026-12-20). 고객 파일 다운로드(`/files`)는 비어 있다(PM A2).
고객 경로는 `app_metadata.lavcca_beta=true` 사용자만(P0-02, 부여·회수는 PM — service_role).

CORS(P0-04, **파일만 — 적용은 별도 PM 승인**):
- API: 스택 파라미터 `CorsAllowOrigins`(기본 빈 값 = CORS 없음). dev 웹은 `http://localhost:5173` 한 개. 와일드카드·자격 증명 허용 금지, `http://` 는 `localhost`·`127.0.0.1` 만(그 밖은 `https://`)
  (템플릿 `AllowedPattern`·테스트가 막는다). 적용은 change set(파라미터만 바뀜) 검토 후.
- 업로드 버킷: `infra/aws/s3/customer-uploads-cors.json`(origin `http://localhost:5173`, `POST` 만).
  적용(승인 후): `aws s3api put-bucket-cors --bucket lavcca-dev-customer-uploads --cors-configuration file://infra/aws/s3/customer-uploads-cors.json`.
  먼저 `aws s3api get-bucket-cors` 로 현재 값을 백업(없으면 NoSuchCORSConfiguration). 되돌리기: 백업 값으로 put 또는 `delete-bucket-cors`.
- 운영 도메인은 확정 후 두 곳 모두에 추가(별도 승인).

## Gemini 장애 대응 순서 (워커)

Gemini 가 429·5xx·네트워크 오류를 내면 아래 순서로 넘어간다. 설정은 태스크 정의 `Environment`.

1. 같은 모델로 최대 `GEMINI_RETRIES`(기본 4)번, 3·6·12초 × 지터. 429 가 대기 시간을 주면 그만큼.
2. `GEN_MODEL_FALLBACK`(기본 `models/gemini-3.6-flash`)으로 같은 횟수. 쓰였는지는 `job_result.json` 의 `llm_cost.by_model`.
3. 유료 AWS Transcribe 는 쓰지 않는다(PM 89차 — 원장 밖 비용). 태스크 정의·워커가 모두 `TRANSCRIBE_FALLBACK=off` 로 두고, 태스크 역할에 권한도 없다.
   어떤 엔진이 받아썼는지는 전사 결과 `video_info.asr_engine`(gemini | whisper, 옛 결과는 aws_transcribe).
4. 그래도 실패하면 `failed`(과금 여부 모름), 보내기 전 실패가 확실할 때만 `retry_later`(종료 코드 75). 컨테이너는 로컬 Whisper 를 쓰지 않는다(`WHISPER_FALLBACK=0`).

## 워커 제한 시간·중지

Fargate 는 태스크 실행 시간 제한이 없다. 멈춘 작업이 계속 과금되지 않게 워커가 스스로 끝낸다.

- `WORKER_TIMEOUT_SEC`(워커 기본값 3600, 0=끔 — 배포된 태스크 정의에는 이 환경변수가 없어 기본값으로 동작): 넘으면 분석을 끊고 `failed`("제한 시간 … 초과")를 남기고 올린다.
  그래도 300초 안에 안 끝나면 강제 종료(종료 코드 124) → task-stopped Lambda 가 `failed` 로 표시.
- SIGTERM(ECS 중지, Fargate Spot 회수): 분석을 끊고 `failed`(보낸 호출의 과금 여부 모름, PM 61차). 엔진 시작 전이면 `retry_later`(75). 업로드·상태 기록 중에는 무시한다.
  ECS 는 SIGTERM 뒤 `stopTimeout` 후 SIGKILL — **배포값 30초**(120초로 올리는 변경은 미배포, `docs/AWS_P0_AUDIT.md` §2).
- Fargate Spot(선택, dev 비용 절감): **클러스터에 아직 연결 안 됨**(배포 용량 공급자 `FARGATE` 만, 연결은 미배포 변경 — `docs/AWS_P0_AUDIT.md` §2).
  쓰려면 dispatcher 환경변수 `CAPACITY_PROVIDER=FARGATE_SPOT`. 비우면 온디맨드. 회수된 작업은 `failed` 로 남고 자동으로 다시 돌지 않는다.

## 이미지 받는 시간 (미해결)

Fargate 는 이미지를 캐시하지 않아 작업마다 약 5GB 를 ECR 에서 받는다(시작 시간 실측 없음).
줄이는 방법은 ECR 에 올린 뒤에야 할 수 있다:
- SOCI 인덱스(지연 로딩, 플랫폼 1.4.0) — 이미지 푸시 뒤 인덱스를 만들어 같은 저장소에 올린다.
  CI 에서 한다면 `worker-image.yml` publish 단계(OIDC 역할 `GitHubEcrPushRole`)에 추가 — 그 역할에 인덱스 푸시 권한도 필요.
- 이미지 자체 줄이기(T9 lazy import, 모델 가중치 분리).
첫 배포 후 `job_result.json` 의 단계 시간과 ECS 태스크의 `pullStartedAt`~`pullStoppedAt` 으로 먼저 잰다.

## 아직 안 한 것 (코드)

- `retry_later` 재투입: 워커는 과금 없음이 확실한 일시 장애(Proxy 사전 거절, 연결 전 실패)와 엔진 시작 전 태스크 중지면
  `jobs.status=retry_later`·종료 코드 75 로 끝낸다(`job_result.json` 에 `retry_after_sec`·`quality`).
  그 작업을 언제·몇 번까지 큐에 다시 넣을지는 아직 없다(T5).
- W0 영상 해시 캐시(`video_sha256` 컬럼만 준비).
- 리포트 JSON → `copyright_matches` 적재, 피드백 야간 export(T7).
- 사례 인덱스(`casedb/`)를 S3 에서 받아오기 — 인덱스 자체가 아직 없다(빌드는 유료 임베딩 ~10만 건, 승인 대기).
- lazy import 로 이미지 줄이기(T9).
- Python 3.12 통합(`chore/py312-reproducible-env`, 해시 고정 lock)은 워커 1차 배포 뒤 별도 PR.

## S3 감사 추적 0단계 (준비만, AWS 변경 없음)

계획: docs `s3-audit-trail-plan.md`. 이 저장소에는 0단계(템플릿 원본 확보)만 있다. 1~3단계(IMPORT → 버전 관리 → datalake 쓰기 데이터 이벤트)는 **PM 의 단계별 별도 승인** 후 Change Set 으로 실행한다.

- `lavcca-audit-cloudtrail.yaml`: 지금까지 어느 저장소에도 없던 배포 템플릿. 이후 변경은 이 파일의 diff 로 리뷰한다.
- `lavcca-datalake-dev.yaml`: 라이브 버킷 설정(SSE-S3·퍼블릭 차단 4개·BucketOwnerEnforced·미완료 멀티파트 7일)을 그대로 옮긴 IMPORT 용. `DeletionPolicy: Retain`. 라이브의 SSE-C 차단은 `BlockedEncryptionTypes: [SSE-C]` 로 템플릿에 넣었다(2026-12-04, CloudFormation 레지스트리 스키마·공식 문서 확인). IMPORT 는 템플릿과 실제 설정이 같은지 검사하지 않으므로, 빠뜨리면 이후 업데이트에서 차단이 풀릴 수 있다. `Outputs` 는 IMPORT 문서에 언급이 없어 빼 두고 IMPORT 후 일반 업데이트로 추가한다.

```
# 1단계 (승인 후에만) — Change Set 생성 → 검토 → 실행 → drift 확인
aws cloudformation create-change-set --change-set-type IMPORT --stack-name lavcca-datalake-dev \
  --change-set-name import-datalake --template-body file://infra/aws/cloudformation/lavcca-datalake-dev.yaml \
  --resources-to-import '[{"ResourceType":"AWS::S3::Bucket","LogicalResourceId":"DataLakeBucket","ResourceIdentifier":{"BucketName":"lavcca-dev-datalake"}}]' \
  --profile lavcca-admin
```

## dev E2E 실행 환경 (`infra/aws/tools/e2e_smoke.py`, 2026-12-06)

**유료다.** 실행은 PM 이 승인한 범위(건수·비용 상한)에서만, 큐 매핑 활성화·비활성화는 PM(Lavcca-Admin)이 한다.

- 테스트 계정: Supabase dev 의 **PM 검수 전용 E2E 일반 사용자 1개**(`role=authenticated`, app_metadata 역할 없음, 2026-12-06 생성). **다른 사람(AI-Dev 포함)에게 인증 정보를 넘기지 않는다** — AI-Dev 가 E2E 를 직접 돌리려면 PM 이 그 사람 전용 일반 사용자를 따로 만든다(미정). 관리자·service_role 이 아니다 — RLS 로 자기 작업만 보이고 Auth 관리자 API 는 403. 하루 작업 수는 API `DAILY_JOB_LIMIT`(5) 이 사용자 단위로 제한한다.
- 설정 파일: 저장소 **밖** `~/.config/lavcca/e2e-dev.env`(폴더 700, 파일 600). 키 5개 — `E2E_API_URL`(스택 `lavcca-api-dev` 출력 `ApiEndpoint`), `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`(`sb_publishable_…`), `E2E_EMAIL`, `E2E_PASSWORD`. `sb_secret_`·service_role·AWS 자격증명은 넣지 않는다.
- 이 파일은 PM 워크스테이션에만 둔다. 다른 사람용 계정을 만들면 같은 형식의 파일을 그 사람 PC 에 따로 두고(`chmod 700 ~/.config/lavcca && chmod 600 ~/.config/lavcca/e2e-dev.env`), 값은 채팅·Discord·Notion·GitHub·이메일 본문에 붙이지 않는다.
- 실행(값이 셸 기록·출력에 남지 않게 하위 셸에서 읽는다):

      ( set -a; . ~/.config/lavcca/e2e-dev.env; set +a
        python infra/aws/tools/e2e_smoke.py <비고객 테스트 영상, 5분 이내> )

  `e2e_smoke.py` 는 토큰·키·서명 URL 을 출력하지 않는다. 결과 조회(AI-Dev): `s3://lavcca-dev-datalake/ai-output/{job_id}/attempts/{attempt_id}/`, 로그 `/lavcca/dev/worker`·`/aws/lambda/lavcca-dev-*`.
- 비밀번호 교체·계정 폐기: PM 이 Supabase 대시보드(Authentication → Users)에서 한다. 파일이 새면 즉시 비밀번호를 바꾼다.

## 내부 팀원 분석 API — Phase 1: SSO 신원 (2026-12-07 dev 적용 — 0009, API change set, AI-Dev·Data Permission Set)

새 로그인 계정 없이 기존 IAM Identity Center 세션(최민규 `Lavcca-Admin` · 이지후 `AI-Dev` · 고균탁 `Data` — Permission Set 이름이며
그룹 이름 `Lavcca-AI-Devs`·`Lavcca-Data` 와 다르다)으로 내부 API 를 부른다. Phase 1 은 신원 확인 `GET /internal/v1/me` 만.

- 인증: 라우트 `AuthorizationType: AWS_IAM`(SigV4). Lambda 는 `requestContext.authorizer.iam.userArn` 만 믿는다 →
  `arn:aws:sts::<계정>:assumed-role/AWSReservedSSO_<PermissionSet>_<해시>/<SSO UserName>` 형식·계정·`userId` 세션 일치 확인 →
  `internal_principals` 에서 SSO 사용자명 정확 일치 + 활성 + Permission Set 허용 목록. 역할 해시는 비교하지 않는다(재생성에 안전).
- SSO 역할 실물 확인: `iam:GetRole`(ApiRole 에 `role/aws-reserved/sso.amazonaws.com/*` 한정)로 역할 Path 가 SSO 예약 경로이고
  RoleId 가 `userId` 앞부분과 같을 때만 통과(통과 결과만 5분 캐시). 같은 이름의 일반 역할·위조 문맥 → 403, IAM 오류 → 503 `IAM_UNAVAILABLE`.
- 관리자 = `role=admin` **그리고** 요청 세션이 `Lavcca-Admin`. 헤더·본문·쿼리의 사용자명·owner 는 신원에 쓰지 않는다.
- 고객 경로(Supabase JWT 3개 라우트)는 그대로. 고객 토큰으로 `/internal/*` 불가(401), SSO 문맥으로 고객 라우트 불가(401).
- 작업 소유권: `jobs.owner_principal`(내부) / `jobs.user_id`(고객) 중 정확히 하나. 기존 행은 모두 고객 행 → 데이터 변경 없음.
- 적용 순서(각 단계 PM 승인): ① Supabase 0009 ② Lambda zip(`internal_auth.py` 포함) + `lavcca-api-dev` change set
  (예상 변경: `RouteInternalMe` Add, `ApiFunction` Modify(환경변수), `ApiStage` Modify(접근 로그에 `caller`), `ApiRole` Modify(`iam:GetRole` SSO 역할 한정)) ③ Permission Set:
  `identity-center/phase1-proposed/{ai-dev,data}-inline-policy.json`(= 현재 적용본 + `execute-api:Invoke` `…/internal/v1/*` 1개,
  테스트로 보장) put + provision. Lavcca-Admin 은 AdministratorAccess 라 변경 없음.
- 확인: 팀원 각자 `aws sso login` 후 서명 호출 → 200 본인 정보. 미서명 403(API GW), 미등록 403.
- 되돌리기: ③ 이전 적용본 put + provision → ② 이전 템플릿 change set·이전 Lambda 버전 → ① `rollback/0009_…_down.sql`.

## 내부 팀원 분석 API — Phase 2: 공용 분석 작업 (미적용 — PM 승인 후 적용)

같은 SSO 신원으로 작업 생성·업로드·제출·상태·목록·결과를 쓴다. CLI `tools/lavcca_cli/`(사용법 그 폴더 README). 계약: `docs/AWS_BACKEND_CONTRACTS.md` §1-1.
- 라우트: `ANY /internal/v1/{proxy+}`(AWS_IAM) 1개 추가. 경로·메서드 판정은 `api.py` — 정의 안 된 것은 인증 뒤 404. Permission Set 변경 없음(이미 `internal/v1/*`).
- 소유권: 모든 작업 경로가 `owner_principal = 서명자` 로 조회(남의 작업·고객 작업 404). 관리자 전체 목록(`?all=1`)만 예외이며 고객 작업은 제외.
- 업로드 키는 고객과 같은 `uploads/{id}/` → dispatcher·워커·API 역할 IAM·S3 수명주기 변경 없음.
- 한도: 0010 `lavcca_create_internal_job` — PM 포함 1인 하루 3건(KST). 예상 비용·예산 예약은 Phase 5.
- **제출 차단**: `POST …/submit` 은 `QUEUE_MAPPING_ENABLED`(스택 `QueueMappingEnabled`)와 `INTERNAL_SUBMIT_ENABLED`(새 파라미터 `InternalSubmitEnabled`, 기본 false)가
  둘 다 `true` 일 때만. 아니면 403 `SUBMIT_DISABLED` 이고 DB·S3·큐를 건드리지 않는다 — 매핑이 꺼진 동안 메시지가 쌓였다가 나중에 유료 실행되는 것을 막는다.
- 적용 순서(각 단계 PM 승인): ① Supabase 0010 ② Lambda zip + change set(예상: `RouteInternalProxy` Add, Lambda 4개 Modify(코드), `ApiFunction` 환경변수 2개,
  새 파라미터 `InternalSubmitEnabled=false`) ③ 무료 확인(제출 제외) ④ 유료 확인은 별도 승인(매핑·스위치 켜기 → 분석 → 끄기).
- 되돌리기: ② 이전 템플릿·이전 zip change set → ① `rollback/0010_…_down.sql`.

## Phase 5 비용 통제 (미적용 — P5-5 PM 승인 후 적용)

설계 `PHASE5_COST_CONTROL_DESIGN.md` v2(PM 승인 2026-12-07), 운영 `docs/COST_CONTROL_RUNBOOK.md`.
- 월 $75 = 분석 변동비 $60(PM $10 · AI 개발 $25 · 데이터 $20 · 예비 $5) + 인프라 고정비 $15(원장 밖, AWS Budgets $30 경보 유지). 고객 베타 전 $0.
- 코드: 0011(원장) · Lambda 4개(제출 예약, 실행 직전 확인·묶기, 모든 종료 정산, 10분 정리) · 워커 영상 길이 30분 상한 · CLI `budget`.
- 적용 순서(각 단계 PM 승인): ① 백업 → 복원 리허설 ② Supabase 0011 → verify·test ③ Lambda zip + change set(`RUNNING_MAX_SEC` 4200, 라우트·IAM 변경 없음)
  ④ 워커 이미지(0eee7c2 + P5-3 커밋 — main 으로 빌드하면 미배포 #85 가 함께 들어감, PM 결정 필요) ⑤ 무료 확인(`budget`, 제출 거부 코드) ⑥ 유료 1건은 별도 승인.
- 새 Lambda 는 RPC 가 없으면 제출·디스패치가 전부 503·실행 거부라 ②·③ 순서가 바뀌어도 분석은 돌지 않는다.
- 되돌리기: ④ 이전 이미지 → ③ 이전 zip·템플릿 → ② `rollback/0011_…_down.sql`.

## Phase 3 AI Sandbox · LLM Proxy (미적용 — P3-5 PM 승인 후 적용)

스택 `lavcca-sandbox-dev.yaml`(새 스택, 기존 스택 변경 없음) + `lavcca-api-dev.yaml` 파라미터 3개(`SandboxQueueArn`·`SandboxQueueUrl`·`SandboxSubmitEnabled`, 기본 빈 값/false).
- 네트워크: Sandbox 전용 VPC(IPv4 만, IPv6 없음) · 공용 서브넷 1개(태스크마다 공용 IPv4, $0.005/h — 하루 3건 기준 월 ≤ $0.45) · S3 게이트웨이 엔드포인트(정책: 그 팀원
  `internal/`·`sandbox-output/` 접두사 + ECR 레이어 버킷만) · 송신 TCP 443 만, 대상은 서울 AMAZON IPv4 전체(94 대역 — ECR·Logs·Lambda 엔드포인트가 EC2 대역이라 EC2 를 뺄 수 없음, P3-0)를 담은 관리형 접두사 목록 2개(Lambda 가 SNS
  `AmazonIpSpaceChanged` 로 갱신) · Route 53 Resolver DNS Firewall(정확한 이름 허용 목록, 나머지 NXDOMAIN — 차단 질의는 밖으로 나가지 않음).
- 잔여 위험(완전한 유출 차단 아님): 서울 EC2(누구나 빌릴 수 있음)·다른 AWS 서비스 주소로 IP 직접 연결(이름 조회 없이) — 막으려면 옵션 C
  (NAT·IGW 없는 private 서브넷 + 인터페이스 엔드포인트, 작업 1건 ≈ $0.08). 태스크 역할 자체는 그 팀원 S3 접두사 읽기·쓰기 + Proxy URL 호출 외 전부 명시 거부.
- Lambda: Proxy(예약 동시성 4) · sandbox dispatcher(1)·task-stopped·reconciler(`LANE=sandbox`) · IP 갱신(1). 계정 Lambda 동시성 한도 ≥ 10 + 공용 1 + 6 필요.
- 비밀: Proxy 시크릿(PM 생성: Gemini 키 + `lavcca_llm_proxy` 접속 — service_role 아님) · 작업 토큰 키(CFN 생성, dispatcher 발급·Proxy 검증). 태스크 정의에는 비밀 없음.
- 적용 순서(각 단계 PM 승인): ① Supabase 0012 → verify·test, `lavcca_llm_proxy` LOGIN·비밀번호(PM) ② Proxy 시크릿(PM) ③ zip 2개(공용 Lambda zip에 `jobtoken.py`·`ip_ranges_updater.py`,
  Proxy zip = `llm_proxy.py`·`jobtoken.py`·`jobmsg.py` + `requirements-proxy.txt`) ④ `lavcca-sandbox-dev` change set(`QueueMappingEnabled=false`) ⑤ 이미지 승격(sandbox ECR)
  ⑥ `lavcca-api-dev` change set(새 Lambda 코드 — 공용 내부 경로가 `lane=public` 을 거르므로 ①이 먼저) ⑦ 무료 확인 → 유료 1건은 별도 승인(P3-6).
- 되돌리기: ⑥ 이전 템플릿·zip → ④ 스택 삭제(시크릿·로그 제외) → ① `rollback/0012_…_down.sql`(Sandbox 작업·계량 행이 있으면 거부).
- Proxy zip 만들기(arm64·Python 3.12, 의존성은 해시 고정. `jobmsg.py` 를 빼면 import 단계에서 멈춘다 — `tests/test_lambda_zip.py` 가 막는다):
  `cd apps/lambdas && rm -rf ../proxy-pkg && pip install --require-hashes --no-deps -r requirements-proxy.txt --target ../proxy-pkg --platform manylinux2014_aarch64 --only-binary=:all: --python-version 3.12 --implementation cp && cp llm_proxy.py jobtoken.py jobmsg.py ../proxy-pkg/ && (cd ../proxy-pkg && zip -qr ../llm-proxy.zip .)`

## 권한·데이터 경계 (설계, PM 승인 후 적용)

사람(Identity Center 권한 세트)과 서비스 실행 역할(CloudFormation)을 분리한다. 고객 데이터(`uploads/`, `ai-output/`, `raw/`)의
학습 재사용은 동의·익명화 검토 전까지 SageMaker 역할과 AI-Dev 에서 **명시적으로 거부(Deny)** 한다.

| 주체 | 읽기 | 쓰기 | 그 밖 |
|---|---|---|---|
| AI-Dev (이지후) | processed·labeled·datasets·experiments, `ai-output/*`(dev E2E 결과 `ai-output/{job_id}/attempts/` 포함, 2026-12-06 적용) | experiments/ 만 (ai-output/ 쓰기 회수 2026-12-06) | 워커·Lambda 4개(api·dispatcher·task-stopped·reconciler) 로그 읽기, **Sandbox Lambda 4개·LLM Proxy 로그 읽기, CloudWatch 지표·알람 조회, ECS lavcca-sandbox 태스크·태스크 정의 조회, ECR lavcca-worker·lavcca-sandbox-worker pull(2026-12-13)** — push·삭제·RunTask·RegisterTaskDefinition·ExecuteCommand·시크릿 없음, SQS lavcca-dev-jobs·DLQ 속성 조회(수신·삭제·전송 없음), 내부 API `/internal/v1/*`. **Sandbox 워커 로그(`/lavcca/dev/sandbox-worker`)는 제외**(영상 제목·자막이 찍히고 PM 작업과 같은 그룹 — 분리 후 별도 승인). raw/·고객 업로드 버킷 명시 거부. SageMaker 학습·PassRole·Transcribe·ECR push 는 미적용(별도 승인) |
| Data (고균탁) | datalake **전체** 목록·읽기 — `ai-output/*` 고객 분석 결과 읽기·다운로드 포함(**PM 공식 승인 업무 권한**, 2026-12-07) | raw·processed·labeled·datasets 쓰기 + **일반 삭제**(`s3:DeleteObject`, `raw/archive/*`·`raw/news/genspark/*` 포함). 버전 관리가 켜져 있어 삭제 = 삭제 마커(원본 버전은 남음) | 영구 삭제(`DeleteObjectVersion`)·버킷 삭제·Versioning·Lifecycle·버킷 정책·IAM 권한 없음(허용 없음 = 암묵 거부). `ai-output/` 쓰기·삭제 없음. 고객 업로드 버킷 허용 없음. 내부 API `execute-api:Invoke` `/internal/v1/*` |
| ECS 워커 태스크 | uploads/ | ai-output/ | Rekognition DetectLabels(기본 꺼짐) |
| ECS 실행 역할 | — | — | ECR pull, 로그, 시크릿 `lavcca/dev/worker` 하나 |
| SageMaker 실행 역할 | datasets/controversy/ | models/, experiments/ | 학습 로그·지표, `lavcca-*` ECR pull |

### Data 권한 세트 (2026-12-07 적용, PM 승인)

- 왜: 고균탁이 잘못 올린 파일을 스스로 지우지 못했다(삭제 허용 없음). PM 결정: 데이터 엔지니어는 데이터 업무를 개별 승인 없이 할 수 있어야 한다 → 데이터 4개 영역 일반 삭제 추가, 읽기는 datalake 전체.
- **`ai-output/*`(고객 분석 결과·`_internal/` 전사 포함) 읽기·다운로드는 PM 이 공식 승인한 고균탁의 업무 권한이다.** 2026-12-06 변경안(ai-output 명시 거부·`experiments/` 읽기·아카이브 덮어쓰기 거부·고객 업로드 명시 거부)은 적용하지 않고 이 적용본으로 대체됐다(내용은 git 이력 `ae9ff34e`).
- 정책: `data-inline-policy.json`(= 라이브, 계정 ID 만 `__ACCOUNT_ID__`). 명시 Deny 문은 두지 않는다(PM 지시) — 영구 삭제·인프라 동작은 허용이 없어 거부된다.
- 삭제 = 삭제 마커: datalake 는 버전 관리 Enabled 라 `DeleteObject` 는 원본 버전을 남긴다. 영구 삭제(특정 버전)는 PM(`lavcca-admin`) 만.
- 검증(2026-12-07): Access Analyzer `validate-policy` 지적 0건, `check-access-not-granted` 4건 PASS(영구 삭제·버킷 설정 / IAM·SSO / ai-output 쓰기·삭제 / 고객 업로드). IAM 시뮬레이터 47개 경우를 적용 전(사용자 정의 정책)·적용 후(실제 역할) 모두 기대값. 재프로비저닝 요청 `52986cf1-442c-48d0-8a0c-884601b86f2b` SUCCEEDED, 역할 `AWSReservedSSO_Data_*` 인라인 = 이 파일. 역할 이름·RoleId 그대로 → 내부 API 신원 확인 영향 없음.
- 되돌리기: `phase1-proposed/data-inline-policy.json` 이 변경 직전 라이브와 같다(계정 ID 치환 후 확인).
  ```bash
  # 모든 명령에 --profile lavcca-admin --region ap-northeast-2
  INST=$(aws sso-admin list-instances --query 'Instances[0].InstanceArn' --output text)
  PS=$(aws sso-admin list-permission-sets --instance-arn $INST --query 'PermissionSets[]' --output text | tr '	' '
' | grep 7230264ac8d1298c)
  ACC=$(aws sts get-caller-identity --query Account --output text)
  sed "s/__ACCOUNT_ID__/$ACC/" infra/aws/iam/identity-center/phase1-proposed/data-inline-policy.json > /tmp/data-rollback.json
  aws sso-admin put-inline-policy-to-permission-set --instance-arn $INST --permission-set-arn $PS --inline-policy file:///tmp/data-rollback.json
  aws sso-admin provision-permission-set --instance-arn $INST --permission-set-arn $PS --target-type ALL_PROVISIONED_ACCOUNTS
  ```
- 역할 인라인 정책은 요청 때마다 평가되므로 기존 세션에도 곧 반영된다(재로그인 불필요, 전파에 수 초~수 분).

S3 경로: 입력 `uploads/{job_id}/파일`(30일), Transcribe 임시 `transcribe-tmp/{job_id}/`(1일, 워커가 job_id 를 붙인다),
결과 `ai-output/{job_id}/report.*` + `_internal/`, 학습 `raw/ processed/ labeled/ datasets/controversy/{version}/ models/ experiments/`.
`ai-output/` 보관 기간은 미적용(제안: 고객용 report.* 1년, `_internal/` 90일 — 접두사가 같아 객체 태그 기반 규칙과 워커 태깅이 필요).
