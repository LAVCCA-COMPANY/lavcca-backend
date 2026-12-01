# AWS 배포 계획 — 아티팩트·API 스택과 CS-1 (2026-12-01, 미실행)

모든 단계는 PM 승인 뒤. 각 스택 변경은 **change set 생성 → `describe-change-set` 이 아래 표와 같은지 확인 → 실행** 순서이며,
표에 없는 변경(특히 `Replacement: True` 가 아닌 곳의 교체, 기존 리소스 삭제)이 보이면 실행하지 않고 change set 을 지운다.
명령은 `--profile lavcca-admin --region ap-northeast-2`. 템플릿 검증: cfn-lint 0건, `validate-template` 통과(3개 모두).

## 0. 선행 조건 (PM)

| # | 조건 | 상태 | 비고 |
|---|---|---|---|
| P1 | Lambda 동시 실행 할당량 10 → 1000(Service Quotas `L-B99A9384`, 무료) | **완료** | 요청 `f45c3ce8…KzU`(1건, PM 승인 2026-12-01) → 지원 케이스 처리 `CASE_CLOSED`, 적용값 **1000**(Service Quotas·Lambda 계정 설정 모두, 비예약 1000) |
| P2 | PR #45(이 계획·템플릿·재조정) 병합 | 대기 | #42 의 템플릿이 main 에 못 들어간 것도 함께 반영 |
| P3 | PR #43(staging 파이프라인 이식, `.github/`) 병합 | 대기 | main 에서 만든 이미지가 staging 으로 가게 |
| P4 | 노출된 Google 키 교체(`docs/AWS_P0_AUDIT.md` §1) | 대기 | 워커 첫 실행 전 |
| P5 | `lavcca/dev/lambda` 값 입력(스택 생성 직후, 콘솔) | — | Supabase URL·secret 키·publishable 키 JSON |
| P6 | **저장소 시크릿 `LAVCCA_AI_READ_TOKEN` 재발급**(§6) | 필요 | 원인 §6. 없으면 단계 F(이미지 빌드) 불가 |

## 1. 순서와 예상 Change Set

| 단계 | 대상 | 예상 Change Set | 비용 |
|---|---|---|---|
| A | 새 스택 `lavcca-artifacts-dev`(`lavcca-artifacts-dev.yaml`) | Add ×2: ArtifactBucket, ArtifactBucketPolicy | ≈ $0 |
| B | zip 업로드 `s3://lavcca-dev-artifacts/lambdas/<git sha>.zip`(`--sse AES256`) | — | ≈ $0 |
| C | 새 스택 `lavcca-api-dev`(`lavcca-api-dev.yaml`, CAPABILITY_NAMED_IAM) | **Add ×28**(아래), Modify/Remove 0 | 고정 ≈ $0.5/월 |
| D | P5 시크릿 값 → 스모크: 토큰 없이 `POST /jobs` = 401 `UNAUTHENTICATED`, `GET /x` = 404, reconciler 로그 `{"requeued":0,...}` | — | ≈ $0 |
| E | **CS-1a** `lavcca-worker-dev` 파라미터만 `GitHubBranch=main`(템플릿 = 현재 배포 그대로, `--use-previous-template`) | Modify GitHubEcrPushRole(신뢰 조건), Replacement False — 그 외 0 | $0 |
| F | main 에서 `worker-image` publish(환경 승인) → staging 푸시·digest → ECR 스캔 확인 → PromoterRole 로 운영 승격(digest 일치 확인) | — | ECR 저장 소량 |
| G | **CS-1b** PR #44 템플릿 + `ImageDigest=<승격 digest>` | Modify WorkerTaskDefinition **Replacement True**(`:1`→`:2`), Modify WorkerCluster(용량 공급자 +Spot) Replacement False — 그 외 0 | $0 |
| H | 비고객 테스트 영상 1건 E2E(API → SQS → ECS → S3 → jobs ok) + 노란색 7개 실환경 검증 | — | 영상 1건 ≈ $0.2(Fargate ≈ $0.09 + Gemini ≈ $0.11) |
| I | PR #44 병합(저장소 템플릿 = 배포 상태) | — | — |

C 를 G 보다 먼저 해도 되지만 G 전에는 **작업을 제출하지 않는다**(태스크 정의가 없는 `:bootstrap` 이미지를 가리켜 워커가 시작하지 못한다).

**C 의 새 리소스 28개:** HTTP API 1 · 통합 1 · 경로 3 · 스테이지 1 · Lambda 4(api·dispatcher·task-stopped·reconciler) · Lambda 권한 3 ·
SQS 매핑 1 · SQS 2(본 큐 180초·DLQ 14일, SSE) · IAM 역할 4(기능별 분리) · EventBridge 규칙 2(ECS STOPPED, 10분 일정) ·
로그 그룹 5(14일) · 시크릿 1(`lavcca/dev/lambda`, 보존).

기존 리소스 영향: **없음**(새 스택). 워커 스택·S3 두 버킷·Supabase·`lavcca-egress`·오케스트레이터는 건드리지 않는다.

## 2. 월 비용 추정(서울, 목록가 기준 추정)

| 항목 | 추정 |
|---|---|
| Secrets Manager `lavcca/dev/lambda` | $0.40 |
| SQS(Lambda 폴러 빈 수신 포함, 월 100만 건 무료 안) | $0 ~ 0.3 |
| Lambda(reconciler 4,320회/월 ≈ 540 GB-s, 무료 40만 GB-s 안) · HTTP API · EventBridge | ≈ $0 |
| CloudWatch Logs(5개, 14일) · 아티팩트 S3(수 MB, 비현재 버전 30일) | < $0.1 |
| **고정 합계** | **≈ $0.5 ~ 0.8/월** |
| 작업당(Fargate 4 vCPU/16 GB 온디맨드 ≈ $0.276/시간, 10~20분) | $0.05 ~ 0.09 + Gemini ≈ $0.11 |
| 최악 상한(MAX_RUNNING 2 / 코드 상한 4) | $0.55 / $1.10 per 시간 |

월 예산 $30(현재 $0.81 사용). 고정비 추가는 예산의 3% 미만.

## 3. Rollback

| 대상 | 방법 | 남는 것 |
|---|---|---|
| A | `delete-stack lavcca-artifacts-dev` | 버킷 보존(Retain) — 필요하면 비우고 수동 삭제 |
| C | `delete-stack lavcca-api-dev`(큐가 비었는지 먼저 확인). 생성 중 실패는 CloudFormation 자동 롤백 → `ROLLBACK_COMPLETE` 스택 삭제 후 재시도 | 시크릿 보존 |
| E | 같은 방법으로 `GitHubBranch=chore/lavcca-worker-deploy` | — |
| G | 표준 템플릿(현재 배포본, `main`)으로 change set → 태스크 정의가 다시 새 revision | ECR 이미지(IMMUTABLE, 삭제 권한 없음) |
| 공통 | `UPDATE_ROLLBACK_FAILED` 면 즉시 중단·보고(원인 확인 전 continue-update-rollback 금지) | — |

Supabase 데이터는 어느 단계도 쓰지 않는다(재조정은 queued/running 작업만, 조건부 갱신).

## 4. 보안 점검 결과

- IAM: 역할 4개를 기능별로 분리. 와일드카드 동작 없음, `Resource: "*"` 는 리소스 수준 권한이 없는 `ecs:TagResource`·`ecs:ListTasks` 3곳뿐이며 모두 조건(클러스터 / RunTask) 있음.
  `ecs:StopTask` 는 이 클러스터 태스크 ARN 으로 제한. PassRole 은 워커 역할 2개·ecs-tasks 만. (테스트 `test_api_stack_roles_least_privilege`)
- Secrets: Lambda 환경변수에는 시크릿 ARN 만(키 값 없음). 워커는 태스크 정의 Secrets 로만.
- API Gateway: 경로 3개만, 스로틀 10 rps/버스트 20, 접근 로그, CORS 없음, 인증은 Supabase 토큰(api.py) — 실패 401, Auth 장애 503.
- S3 아티팩트: 퍼블릭 차단 4종, BucketOwnerEnforced, SSE-S3, TLS 강제, 버전 관리(비현재 30일 만료), 삭제 시 보존.
- checkov(무료 정적 검사): 112 통과 / 27 경고 — 처리:

| 경고 | 판단 |
|---|---|
| CKV_AWS_27 SQS 암호화 | 오탐 — `SqsManagedSseEnabled`(SSE-SQS) 사용 중, 검사는 KMS 만 인정 |
| CKV_AWS_149/158/136 KMS CMK(시크릿·로그·ECR) | 보류 — 키당 $1/월 + 호출 비용, dev 는 AWS 관리 암호화로 충분 |
| CKV_AWS_116 Lambda DLQ | 보류 — api 는 동기, dispatcher 는 SQS DLQ 사용. task-stopped 이벤트 유실은 reconciler 가 보완 |
| CKV_AWS_117 VPC 안 Lambda | 해당 없음 — Supabase·AWS 공용 API 만 호출(NAT 비용 회피) |
| CKV_AWS_115 동시성(api·task-stopped) | 해당 없음 — api 는 API Gateway 스로틀, 할당량 10 계정에서 예약 늘리면 배포 실패 |
| CKV_AWS_173 환경변수 암호화 | 해당 없음 — 비밀 없음(ARN 만) |
| CKV_AWS_18 버킷 접근 로그 · CKV_AWS_65 Container Insights | 보류 — 비용 대비 효과 낮음, CloudTrail 관리 이벤트로 감사 |

## 5. PM 승인이 필요한 범위

1. P1 Lambda 할당량 증가 요청(무료, 계정 설정)
2. 단계 A·C(새 스택 2개, 고정 ≈ $0.5/월) + B 업로드
3. 단계 E(CS-1a, 워커 스택 파라미터) · F(main publish·승격) · G(CS-1b)
4. 단계 H(유료 ECS 실행, 영상 1건 ≈ $0.2)
5. PR 병합: #45 → #43(P6 뒤 build 재실행 통과 확인) → (G 실행 뒤) #44

## 6. `LAVCCA_AI_READ_TOKEN` 실패 원인과 교체 (2026-12-01, 값 미열람)

| 가능한 원인 | 그럴 때의 증상 | 관측(PR #43 run, `actions/checkout` of `LAVCCA-COMPANY/ai`) | 판정 |
|---|---|---|---|
| Actions secrets 전달 실패 | 빈 값 검사에서 실패 | 통과, `***` 로 가려짐(값 있음). 같은 저장소 PR(포크 아님) | 원인 아님 |
| ai 저장소 권한 없음 | `remote: Repository not found`(404) | 없음 | 가능성 낮음 |
| 조직 정책·승인 대기 | 403 + 정책 문구 | 없음 | 가능성 낮음 |
| **토큰 만료·폐기** | 자격 증명 거부(401) → git 이 사용자명을 물음 → `could not read Username` | **일치**(3회 재시도 모두) | **가장 유력** |

근거: 시크릿 값은 10/27 이후 그대로이고 10/27 빌드(`refactor/split-ai-data`)는 같은 토큰으로 성공. 30일 만료면 11/26 경. 토큰 설정 화면에서 "Expired" 확인.
같은 날 등록된 ai 저장소의 `LAVCCA_DATA_READ_TOKEN`(eval-gate 만 사용)도 같은 만료일 가능성 — 함께 확인.

교체(PM, GitHub 화면 — 값은 채팅·터미널·커밋에 넣지 않는다):
1. github.com → 프로필 Settings → Developer settings → Personal access tokens → **Fine-grained tokens** → 기존 토큰 상태 확인 → **Regenerate** 또는 새로 만들기.
2. Resource owner **LAVCCA-COMPANY** · Repository access **Only select repositories → `ai`** · Repository permissions **Contents: Read-only**(Metadata 는 자동 읽기) · 그 밖 권한 없음 ·
   Expiration 90일(만료 1주 전 교체 일정 등록).
3. 조직이 fine-grained 토큰 승인을 요구하면: 조직 Settings → Personal access tokens → Pending requests → Approve.
4. `lavcca-backend` → Settings → Secrets and variables → Actions → Repository secrets → `LAVCCA_AI_READ_TOKEN` → Update.
5. 확인: PR #43 의 실패한 `build` 잡 재실행(이미지 빌드·Trivy 만, AWS 접근 없음) → ai 체크아웃·빌드 통과.
후속 제안: 만료 없는 **ai 저장소 읽기 전용 deploy key**(SSH) + `actions/checkout` `ssh-key` 로 바꾸면 만료 사고가 없다(`.github/` 변경, 별도 PR·승인).

## 7. CS-1a / CS-1b 독립 검증 (정적 분석, change set 미생성)

현재 배포 템플릿과 PR #44 템플릿을 cfn-lint 파서로 읽어 참조 관계를 계산했다.
- **CS-1a**(템플릿 그대로, `GitHubBranch=main`): 이 파라미터를 참조하는 리소스는 **`GitHubEcrPushRole` 하나**(신뢰 정책 조건), 출력 0 → Modify 1, 교체 없음.
- **CS-1b**(#44, `ImageDigest`): 리소스 추가·삭제 0, 변경 2 — `WorkerCluster.CapacityProviders`(중단 없음), `WorkerTaskDefinition.ContainerDefinitions`(교체 → 새 revision).
  `ImageDigest`/`UseDigest` 는 태스크 정의만 참조. 태스크 정의 ARN 을 쓰는 곳은 스택 출력뿐이고 API 스택은 family(`lavcca-worker`)로 부른다 → 교체 영향 없음.
- 두 변경은 서로 다른 리소스만 건드리므로 순서대로 각각 적용·롤백할 수 있다(1a 롤백 = `GitHubBranch` 원래 값, 1b 롤백 = 표준 템플릿).
