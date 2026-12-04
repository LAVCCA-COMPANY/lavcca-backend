# AWS dev 배포 체크리스트 (2026-12-02)

근거: `docs/AWS_PREDEPLOY_P0_AUDIT.md`(P0-1~5). 각 단계는 **표시된 승인을 받은 뒤에만** 한다. 이 문서를 만드는 동안 실행한 변경은 없다.
명령은 `--profile lavcca-admin --region ap-northeast-2`(Git Bash 는 `MSYS_NO_PATHCONV=1`).

## 진행 현황 (2026-12-03)

S4·S5 대상 이미지가 `90ea025` 에서 `89f1c3c`(#59, ai 엔진 `645bcb3` — FFmpeg 입력 제한)로 바뀌었다. `90ea025` 이미지(staging `sha256:498b12d5…`)는 승격하지 않는다.

| # | 상태 | 기록 |
|---|---|---|
| S2 | 완료 12-02 | `lavcca/dev/worker` AWSCURRENT `5f66850a…`, 5개 키 |
| S3 | 완료 | `46787525382`·`46921140478`(`eabe414`, 구 엔진) 취소 |
| S4 | 완료 12-03 | 실행 `47045624477`(`89f1c3c`), smoke ok, Trivy fixable CRITICAL 0, staging `lavcca-worker-staging:89f1c3ceea4cdc341c9159ff110f1e94a1cebc0a` |
| S5 | 완료 12-03 08:57Z | PromoterRole + `crane copy`(crane v0.22.1) → 운영 `lavcca-worker:89f1c3ceea4cdc341c9159ff110f1e94a1cebc0a`, digest `sha256:addf0b63de23e9b0cbf882af0489f74e37ba55f643cfd05abf3d65bf76ea010e` == staging. ECR 스캔 COMPLETE: CRITICAL 1(CVE-2026-52490 tiff, 도달 불가) · HIGH 19 · MEDIUM 26 · LOW 3 · UNDEFINED 1(CVE-2026-120666 openssl AES-SIV, 미사용) — `90ea025` 와 CVE 목록 동일 |
| S6 | 완료 12-03 14:25:56Z | `cs-1b-digest-addf0b63-20261203`(main 템플릿, `ImageDigest` 만 추가) 실행 → `UPDATE_COMPLETE`. 태스크 정의 `lavcca-worker:2`(`:1` INACTIVE): image `lavcca-worker@sha256:addf0b63de23e9b0cbf882af0489f74e37ba55f643cfd05abf3d65bf76ea010e`, stopTimeout 120, `WORKER_TIMEOUT_SEC` 3600, secrets 5개(이름만), 4096/16384/40 GiB, 역할 변경 없음. 클러스터 `FARGATE,FARGATE_SPOT`. 드리프트 IN_SYNC 11/11, 태스크 0. 사전 백업 `~/lavcca-work/proposals/cs1b-backup-20261203/`(`SHA256SUMS`, 배포본 `7015981f…`) |
| S8 | 완료 | #57 병합으로 저장소 템플릿 = 배포본(#44 커밋 전부 main 에 포함), S6 후 드리프트 IN_SYNC |
| S7 | 완료 12-03 | A 완료 14:42Z(`lavcca-artifacts-dev`, 버킷 `lavcca-dev-artifacts` 퍼블릭 차단·SSE-S3·버전 관리, 드리프트 IN_SYNC). B 완료 14:50Z(`lambdas/89f1c3c….zip` 15288 B, SHA256 `dde42b93…9096`, VersionId `K68xGDP.qscmbjEQBqaxoja9RgHjyzt.`). C 완료 15:07Z(`lavcca-api-dev` 28개, 매핑 Disabled 로 생성, Lambda 4개 CodeSha256 = zip). D 완료 15:29Z(`lavcca/dev/lambda` AWSCURRENT `dd5b8394…`, 키 3개). E 완료 18:13Z(토큰 없이 401, 없는 경로 404, 5xx 0) |
| S9 | 완료 12-03 19:00Z | 매핑 활성화 18:34Z → E2E 1건 PASS → 매핑 비활성화 12-04 05:33Z. 기록: `docs/S9_E2E_RECORD_20261203.md` |
| S1 | **미해결 위험(PM 예외 12-03)** | Google·Supabase 키 교체 보류 — 노출 가능성은 남은 보안 위험으로 기록, S9 선행조건에서 제외 |

## 0. 지켜야 할 불변식 (모든 단계에서 확인)

| 불변식 | 확인 방법 | 위반이면 |
|---|---|---|
| Supabase dev 0006 적용 유지(`20261202071949`, `jobs.attempt_id uuid`) | `infra/supabase/tests/dev_schema_audit.sh`(읽기 전용) → `has_attempt_id`… 또는 `0006_verify.sql` 전부 ok | 배포 중단. 0006 되돌리기는 코드 롤백 뒤에만 |
| 워커 이미지·Lambda zip 은 attempt_id 계약 이후 커밋 | `git merge-base --is-ancestor 078efc3 <이미지·zip 의 git sha>` 성공 | 그 이미지·zip 은 쓰지 않는다(`--attempt-id` 거부 → 모든 작업 실패) |
| 이미지와 Lambda 는 같은 main 커밋(또는 Lambda ≥ 이미지 커밋, 둘 다 위 조건) | 운영 태그 `lavcca-worker:<sha>` 와 `CodeKey=lambdas/<sha>.zip` 비교 | 맞춰서 다시 |
| 결과 경로 `ai-output/{job}/attempts/{attempt_id}/` | 워커 태스크 역할 `s3:PutObject ai-output/*`(확인됨), API 역할 `ai-output/*` 읽기 | IAM 변경 금지 — 경로를 바꾸지 않는다 |

## 1. 선행 관계

```
S1 Google 키 교체 ─┐
                   ├─► S2 워커 시크릿(한 번의 편집으로 S1·S2) ─────────────┐
S3 구 실행 취소 ─► S4 main 이미지 빌드·staging ─► S5 운영 승격 ─► S6 CS-1b ─┤
S7 아티팩트·API 스택 + Lambda 시크릿 (S6 과 독립, 단 S6 전에는 작업 제출 금지) ─┴─► S8 템플릿 = 배포본 확인 ─► S9 유료 E2E
```

## 2. 단계별 기준

| # | 무엇 | 승인 종류 | 통과 기준 | 되돌리기 |
|---|---|---|---|---|
| S1 | 노출된 Google 키 교체(§4) | **키 폐기·시크릿 변경**(PM, Google Cloud·AWS 콘솔) | 새 키 API 제한·할당량 설정, 노출 키 **삭제** 기록(끝 4자리·시각), 워커 시크릿에 새 값 | 새 키 삭제 후 다시 발급(폐기한 키는 복구 안 함) |
| S2 | `lavcca/dev/worker` 에 `SUPABASE_URL`·`SUPABASE_SERVICE_ROLE_KEY` 추가(§3) | **시크릿 변경**(PM, 콘솔) | §3 검증 전부 | 콘솔에서 이전 버전(`AWSPREVIOUS`)으로 |
| S3 | 실행 `46787525382`(`15d86fc`, #54 전 코드) **취소** — 승인 금지 | **워크플로 취소**(PM 또는 지시) | 상태 `completed/cancelled`, ECR 푸시 없음(이후 대상 실행은 `47045624477` — 진행 현황) | 해당 없음 |
| S4 | `47045624477` 빌드 → `lavcca-dev` 승인 → staging 푸시 | **GitHub Environment 승인**(PM) | build·smoke·Trivy(fixable CRITICAL 0) 통과, staging 태그 = `89f1c3c…`, 단일 매니페스트, ECR 스캔 COMPLETE(스캔 대기 재시도 #49), 취약점 재판정 기록 | 승격 안 함(IMMUTABLE — 태그만 남음) |
| S5 | PromoterRole 로 운영 `lavcca-worker:89f1c3c…` 승격(digest `sha256:addf0b63…`) | **이미지 승격**(PM) | 운영 digest == staging digest | 사용 안 함 |
| S6 | CS-1b: main 템플릿(#57 병합으로 #44 내용 포함) + `ImageDigest=sha256:addf0b63…` change set 생성 → 확인 → 실행 | **change set 생성·실행**(PM, 각각) | describe = `[Modify, WorkerTaskDefinition, True]`·`[Modify, WorkerCluster, False]` 만. 사후 `describe-task-definition`: image `…@sha256:<digest>`, stopTimeout 120, secrets 이름 5개, `WORKER_TIMEOUT_SEC`=3600, environment 에 `KEY|SECRET|TOKEN` 이름 없음 | 직전 배포 템플릿(CS-1b 전 `get-template`)으로 change set — 새 revision 이 `:bootstrap` 태그로 돌아간다 |
| S7 | 아티팩트 스택 → `lambdas/89f1c3ceea4cdc341c9159ff110f1e94a1cebc0a.zip`(이미지와 같은 커밋. `apps/lambdas` 는 `89f1c3c`..main 차이 없음) 업로드 → API 스택(`MaxRunning=1`, `SubnetIds`=기본 VPC 4개, `WorkerSecurityGroupId`=`sg-02f680786a4ccb833`) → `lavcca/dev/lambda` 값(§3 같은 방식, Lambda 전용 secret 키 + publishable 키) → 무료 스모크 → 큐 0 확인 후 `QueueMappingEnabled=true` 만 바꾸는 change set(매핑 Modify 1건, Replacement False) | **스택 배포·Lambda 코드 배포·시크릿 변경·매핑 활성화**(PM, 각각) | change set Add 28·Modify/Remove 0, 생성 직후 `aws lambda list-event-source-mappings --function-name lavcca-dev-dispatcher` → `State: Disabled`. 토큰 없이 `POST /jobs` 401, 없는 경로 404, reconciler `{"requeued": 0, ...}`, 큐·DLQ 0 | 진행 중 작업 0 확인 → `delete-stack` |
| S8 | 저장소 템플릿 = 배포본 확인(#57 은 이미 병합) → 드리프트 탐지 | 없음(읽기 전용) | 드리프트 IN_SYNC | — |
| S9 | 유료 E2E 1건(`AWS_PREDEPLOY_P0_AUDIT.md` §7) | **유료 실행**(PM, 비용 상한 $2·3건) | e2e_smoke 전부 PASS, `jobs.attempt_id` = 결과 폴더 = `report_prefix`, STOPPED 이벤트 커맨드에 `--attempt-id` | 큐 매핑 비활성화 + StopTask |

## 3. 워커 Supabase 시크릿 설정(S2)과 노출 방지 검증

**설정(PM, 값은 채팅·터미널·커밋·스크린샷 공유에 남기지 않는다):**
1. Supabase 대시보드 → 프로젝트 **Lavcca dev**(`vbfurkpxfudyksfuzusw`) → Project Settings → API Keys → Secret keys → **새 secret 키 생성**, 이름 `lavcca-worker-dev`
   (워커 전용 — 따로 폐기할 수 있게. Lambda 는 S7 에서 `lavcca-lambda-dev` 로 따로). publishable 키·레거시 `service_role` JWT 는 쓰지 않는다
   (워커는 `sb_publishable_` 이면 기록을 끈다).
2. AWS 콘솔 → Secrets Manager → `lavcca/dev/worker` → Retrieve secret value → **Edit** → Key/value 에 두 줄 추가:
   `SUPABASE_URL` = `https://vbfurkpxfudyksfuzusw.supabase.co`, `SUPABASE_SERVICE_ROLE_KEY` = 1번 키. 기존 세 키는 그대로(S1 과 한 번에 편집하면 버전 1개).
   CLI `put-secret-value --secret-string '…'` 는 쓰지 않는다(셸 기록·프로세스 목록에 값이 남음).

**검증(값을 보지 않는 방법만):**
| # | 확인 | 명령 / 기준 |
|---|---|---|
| V1 | 키가 다 있고 비어 있지 않음 | `python infra/aws/tools/check_worker_secret.py`(main 템플릿 기준) → `GEMINI_API_KEY`·`SUPABASE_URL`·`SUPABASE_SERVICE_ROLE_KEY: set`, `OK`(출력은 set/EMPTY/MISSING 만) |
| V2 | 새 버전이 생겼고 이전 버전이 남음 | `aws secretsmanager describe-secret --secret-id lavcca/dev/worker --query '[LastChangedDate,VersionIdsToStages]'` → 변경 시각 = 편집 시각, `AWSCURRENT`·`AWSPREVIOUS` |
| V3 | 누가 바꿨나 | `aws cloudtrail lookup-events --lookup-attributes AttributeKey=EventName,AttributeValue=PutSecretValue`(콘솔에 따라 `UpdateSecret`) → PM SSO 역할 1건(요청 본문의 값은 CloudTrail 에 기록되지 않음) |
| V4 | 태스크 정의에 평문 없음 | S6 뒤 `describe-task-definition --query 'taskDefinition.containerDefinitions[0].[environment[].name,secrets[].name]'` → environment 에 `SUPABASE_*` 없음, secrets 에 이름만. 저장소 테스트 `test_worker_secrets_only_via_secrets_manager` |
| V5 | 시크릿을 읽는 주체 | 첫 실행 뒤 CloudTrail `GetSecretValue` → `LavccaWorkerExecutionRole`(태스크 시작)과 V1 을 돌린 PM 만 |
| V6 | 로그에 키가 없음 | 첫 실행 뒤 `aws logs filter-log-events --log-group-name /lavcca/dev/worker --filter-pattern '"sb_secret_"'` 와 `'"eyJ"'`(JWT 접두사) → 0건. 워커는 메서드·경로·HTTP 코드만 기록 |
| V7 | 저장소에 값 없음 | `git log -p -S "sb_secret_" --all` 에 테스트 자리표시자(`sb_secret_TEST`)만, GitHub secret scanning 경고 0 |
| V8 | 키가 실제로 동작 | S9 에서 `jobs` 가 `queued→running→ok` 로 바뀜(워커 `status_write_errors` 0). 그 전에는 동작 여부를 값 없이 확인할 방법이 없다 — Supabase 대시보드의 키 "Last used" 로 첫 사용 확인 |

## 4. Google API 키 교체(S1)

절차는 `docs/AWS_P0_AUDIT.md` §1(사용량 확인 → 새 키 + API 제한·할당량 → 시크릿 교체 → 노출 키 **삭제** → Notion 줄 삭제)을 따른다. 추가 기준:
- 범위: 노출 키가 `GEMINI_API_KEY`·`GOOGLE_API_KEY`·`YOUTUBE_API_KEY` 중 어느 것과 같은지 값을 보지 않고는 모른다 → **Google Cloud 콘솔의 키 목록(끝 4자리)과 생성일로 PM 이 대조**하고, 같은 키가 쓰인 모든 이름을 함께 바꾼다.
- 새 키: API 제한(Generative Language / Vision / YouTube Data 중 그 키가 쓰는 것만), 일일 할당량 상한. Fargate 공인 IP 는 바뀌므로 IP 제한은 쓰지 않는다.
- 순서: 새 키 생성 → 시크릿 편집(S2 와 한 번에) → V1 = OK → **그 다음** 노출 키 삭제 → 개발자 로컬 `.env` 교체 안내.
- 검증(값 없이): V1·V2·V3, Google Cloud 콘솔에서 노출 키가 목록에 없음(삭제 시각 기록), 노출 키의 최근 90일 사용량 기록(남용 여부), Notion 페이지의 키 줄 제거.
- 영향: 워커는 아직 한 번도 실행되지 않았다 → 교체로 끊기는 서비스 없음. 로컬 분석 실행은 `.env` 교체 전까지 실패.

## 5. 승인 항목 요약(종류별 — 실행 여부는 진행 현황 표)

| 종류 | 항목 |
|---|---|
| 키 폐기 | S1 노출 Google 키 삭제 |
| 시크릿 변경 | S1·S2 `lavcca/dev/worker`, S7 `lavcca/dev/lambda` |
| 워크플로 취소 | S3 `46787525382` |
| GitHub Environment 승인 | S4 `47045624477` 의 `lavcca-dev` |
| 이미지 게시·승격 | S4 staging 푸시(승인에 포함), S5 운영 승격 |
| AWS 배포 | S6 CS-1b change set 생성·실행, S7 아티팩트·API 스택, Lambda zip 업로드 |
| PR 병합 | 없음(S8 의 #57 은 병합됨. #44 는 내용이 main 에 모두 있어 종료 대상) |
| 유료 실행 | S9 E2E |
