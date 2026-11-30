# AWS P0 감사 — 키 노출·CloudFormation 드리프트 (2026-12-01)

읽기 전용 감사(`lavcca-admin`, ap-northeast-2). AWS 리소스·Git 브랜치·스택은 바꾸지 않았다.

## 1. Notion 에 노출된 Google/Gemini API 키

**사실(키 값은 읽거나 옮기지 않음):**
- 위치: Notion 페이지 「18주차 (FastAPI 프로토타입 & ML 서비스화)」(LAVCCA / 이지후, 2026-04-24 편집) 본문 코드에 `GOOGLE_API_KEY = "AIza…"` 평문.
  Notion 검색 결과 미리보기에 노출돼 발견했다 — 워크스페이스 검색 권한이 있는 사람은 모두 볼 수 있다.
- 다른 곳: GitHub 조직 코드 검색 `AIza` → `lavcca-backend/infra/README.md` 1건(접두사를 설명하는 문장, 키 아님).
  로컬 저장소 현재 트리·`lavcca-backend` 전체 이력에서 키 형식(`AIza` + 35자) 0건.
- 서비스 영향(현재): AWS 워커는 `lavcca/dev/worker` 의 `GEMINI_API_KEY`·`GOOGLE_API_KEY` 를 쓰지만 배포된 태스크 정의가
  `:bootstrap`(ECR 에 없는 태그)을 가리켜 **워커가 실행된 적이 없다** → 키를 바꿔도 운영 중단은 없다.
  노출 키가 Secrets Manager 의 키와 같은지는 값을 읽지 않고는 알 수 없다 → 같다고 가정하고 둘 다 교체한다.

**폐기 전 운영 영향(2026-12-01 확인, 비밀 이름만 조회):**

| 사용처 | 이 키를 쓸 수 있나 | 폐기 시 영향 |
|---|---|---|
| AWS 워커(`lavcca/dev/worker` 의 `GEMINI_API_KEY`·`GOOGLE_API_KEY`) | 가능(값 미확인) | **없음** — 워커가 한 번도 실행된 적 없음. 다음 실행 전에 새 키로 바꾸면 된다 |
| GitHub Actions(조직 6개 저장소 시크릿·환경 시크릿) | 없음 — Google/Gemini 이름의 시크릿 0개(backend: AI 읽기 토큰·notion-sync 3개, ai: data 읽기 토큰) | 없음 |
| Lambda·API(미배포) | 쓰지 않음(Gemini 는 워커만) | 없음 |
| 개발자 로컬 `.env`(PM·AI 담당 PC의 ai/워커 실행용) | 가능성 높음(읽지 않음) | 로컬 분석 실행이 Gemini 호출에서 실패 → 새 키로 `.env` 교체 필요 |
| Notion 페이지의 예제 코드 | 노출 원본 | 예제가 동작 안 함(의도) |

폐기 시점: 새 키를 Secrets Manager 와 로컬 `.env` 에 넣은 **직후** — 서비스 중단 구간 없음(워커 미실행). 비용: 키 교체 자체는 무료.

**교체 절차(PM, 콘솔 — 값은 채팅·터미널·커밋에 남기지 않는다):**
1. Google Cloud Console → 해당 프로젝트 → API 및 서비스 → 사용자 인증 정보: 노출 키(콘솔이 보여 주는 끝 4자리로 식별)의
   **사용량·결제**(지난 90일)를 먼저 확인해 남용 여부 기록.
2. 새 키 생성 → **API 제한**(Generative Language API / Vision 등 필요한 것만) + 할당량 상한. 키 이름에 용도(`lavcca-dev-worker`).
3. AWS 콘솔 → Secrets Manager → `lavcca/dev/worker` → Retrieve → Edit: `GEMINI_API_KEY`(·`GOOGLE_API_KEY` 가 같은 키면 함께) 교체.
4. 노출 키 **삭제**(비활성화가 아니라 삭제 — Notion 페이지 기록·내보내기에 남아도 무효).
5. Notion 페이지에서 키 줄 삭제(`"<GEMINI_API_KEY>"` 같은 자리표시자로). 페이지 버전 기록에는 남으므로 4번이 실제 조치다.
6. 확인: `python infra/aws/tools/check_worker_secret.py` → `GEMINI_API_KEY: set … OK`(값은 출력 안 함). 워커 첫 실행(§3) 때 실제 호출 확인.

## 2. CloudFormation 드리프트 — 원인

스택 `lavcca-worker-dev`(UPDATE_COMPLETE, 마지막 갱신 2026-11-18 11:26 UTC). `DriftInformation`: NOT_CHECKED.

| 시점 | 배포 템플릿 | 저장소와의 관계 |
|---|---|---|
| 10/22 생성 → 10/27 갱신 | 백업 `~/lavcca-backups/2026-10-27/aws/lavcca-worker-dev.deployed.yaml` | main 에서 `c92d42b`(10/21) 의 3개 변경을 뺀 것 |
| **11/18 갱신(현재)** | 로컬 `~/lavcca-work/proposals/backend-ecr-separation-20261118/phase1a-final-review.yaml` 과 **바이트 단위 동일** | 어느 브랜치에도 커밋되지 않음 |

- **배포에만 있음**(11/18 ECR 분리 1단계): 파라미터 `StagingRepositoryName`·`PromoterPrincipalArn`, 역할 `PromoterRole`(`LavccaWorkerImagePromoter`),
  GitHub 푸시 역할에 staging 저장소 쓰기, 출력 `PromoterRoleArn`.
- **main(=`chore/lavcca-worker-deploy`, 템플릿 파일 동일)에만 있음**: 클러스터 `CapacityProviders: [FARGATE, FARGATE_SPOT]`,
  컨테이너 `StopTimeout: 120`, 환경변수 `WORKER_TIMEOUT_SEC=3600`. → 배포값은 `FARGATE` 만, `StopTimeout: 30`, 변수 없음(워커 기본값 3600 으로 같은 동작).
- 원인: 스택을 저장소 커밋이 아니라 로컬 파일로 갱신했고(10/22·10/27·11/18), 그 파일이 커밋되지 않았다. `c92d42b` 는 커밋 뒤 배포되지 않았다.
- 브랜치: `chore/lavcca-worker-deploy` 에만 있는 커밋 6개(#29 staging 푸시 워크플로, #30 단일 manifest, #31 CODEOWNERS), main 에만 49개.
  스택 파라미터 `GitHubBranch=chore/lavcca-worker-deploy` → GitHub OIDC 푸시는 그 브랜치에서만 된다(main 의 publish 는 AWS 에서 거부 = fail closed).

## 3. 단일 표준 템플릿

이 PR 의 `infra/aws/cloudformation/lavcca-worker-dev.yaml` = **현재 배포 템플릿 그대로**(줄바꿈 정규화 후 `get-template` 과 동일, cfn-lint 0건,
계정·VPC ID 없음). 이후 모든 스택 변경은 이 파일의 PR diff → change set 검토 → PM 승인 순서로만 한다.

대조 명령(읽기 전용):
```
aws cloudformation get-template --stack-name lavcca-worker-dev --template-stage Original --query TemplateBody --output text \
  --profile lavcca-admin --region ap-northeast-2 | tr -d '\r' | diff - <(tr -d '\r' < infra/aws/cloudformation/lavcca-worker-dev.yaml) && echo SAME
```

main 에만 있던 3개 변경은 이 PR 에서 **템플릿에서 빠지고**(배포와 같게) 아래 CS-1 에서 다시 넣는다. 브랜치 병합은 별도 PR·승인.

## 4. 다음 스택 변경 CS-1 (계획만 — 승인 전 실행 금지)

목적: 워커를 실제로 실행 가능하게(이미지 digest 고정) + main 의 미배포 3개 반영.

| 변경 | 리소스 | 예상 Change Set | 영향 |
|---|---|---|---|
| `ImageDigest` 파라미터 추가, 컨테이너 `Image: <repo>@sha256:…` | WorkerTaskDefinition | **Replace**(새 revision `:2`, `:1` 비활성) | 실행 중 태스크·서비스 없음 → 중단 없음 |
| `StopTimeout: 120`, `WORKER_TIMEOUT_SEC=3600` | WorkerTaskDefinition | (위 교체에 포함) | — |
| `CapacityProviders: [FARGATE, FARGATE_SPOT]` | WorkerCluster | Modify, Replacement False | 기본 전략 그대로(온디맨드) |
| 그 밖 | GitHubEcrPushRole·ExecutionRole·TaskRole·PromoterRole·ECR·Secret·LogGroup·SG·OIDC | **변화 없음이어야 함** | 보이면 실행하지 않고 change set 삭제 |

전후 리소스: 11개 동일(추가·삭제 0), 태스크 정의 revision 만 `:1 → :2`.

선행 조건: staging 이미지 → 운영 승격(PromoterRole, digest 일치 확인, 절차 `proposals/…/PROCEDURE.md` 2단계), 승격 digest 를 파라미터로.

**Rollback:** 같은 스택에 이 PR 의 표준 템플릿 + 이전 파라미터(`UsePreviousValue`)로 change set → 태스크 정의가 다시 교체된다(새 revision).
ECR 이미지는 IMMUTABLE·삭제 권한 없음이라 그대로 남는다. 실패한 change set 은 CloudFormation 이 자동 롤백(UPDATE_ROLLBACK_COMPLETE)하고,
`UPDATE_ROLLBACK_FAILED` 면 즉시 중단·보고(continue-update-rollback 은 원인 확인 후).

## 5. AWS 현황 요약 (2026-12-01)

ECS `lavcca-dev`(서비스·태스크 0), 태스크 정의 `lavcca-worker:1`(4 vCPU/16 GB/40 GiB, 이미지 `:bootstrap` = 실행 불가) ·
ECR `lavcca-worker`(1개, 10/24) · `lavcca-worker-staging`(스택 밖, 11/19 이미지) · Lambda·API Gateway·SQS **없음** ·
S3 두 버킷 퍼블릭 차단, CORS 없음, 버전 관리 꺼짐, 업로드 30일 삭제 · Secrets `lavcca/dev/worker` 하나 · 예산 $30/월(사용 $0.81).
