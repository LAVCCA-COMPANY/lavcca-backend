# Supabase 최종 ERD (Phase 2)

상태: **확정 — 0004 로 구현, 격리 검증(44/44), dev 적용·검증 완료(2026-11-30).** 구현: `infra/supabase/migrations/0004_versions_agent_runs.sql`.
이전 초안(PR #35 `02-erd-lineage-proposal`)과의 차이는 §1 결정에 적었다.

## 1. 핵심 결정

| 검토 엔터티 | 결정 | 이유 |
|---|---|---|
| `analysis_jobs` | **만들지 않는다. `jobs` 가 분석 작업이다.** | `jobs` 1행 = 업로드 1건의 분석 1회(API·dispatcher·워커·웹 RLS 가 모두 jobs 기준). 재분석은 API 가 새 `jobs` 행을 만든다 → 1:N 이 이미 성립. 별도 테이블은 상태 이중 관리와 API·워커 변경만 만든다. |
| `analysis_findings` | **보류(명세만, §4).** | 쓰는 코드가 없다(리포트 JSON → DB 적재는 T7 미구현). 버전 추적은 `jobs` 의 FK 로 충분. 적재기를 만들 때 함께 만든다. 저작권 탐지 결과는 이미 `copyright_matches`. |
| `model_versions` | 만든다 | 모델 재현(S3 아티팩트 + sha256), 상태·배포 이력 |
| `dataset_versions` | 만든다 | 학습·추론 데이터 재현(manifest + sha256), 완전 불변 |
| `model_status_history` | 만든다(추가) | 상태 변경 이력을 트리거가 자동 기록 → 섀도·활성·롤백 감사. `model_dataset_links` 는 만들지 않는다(학습 데이터셋 1개 FK 로 시작, 다대다 필요 시 추가). |
| `agent_runs` | 만든다 | 에이전트 실행 1회 = 1행. 오케스트레이터 원장의 **사본**(§5) |
| `agent_artifacts` | 만든다 | 실행의 입력·출력 아티팩트 참조(URI + sha256), 1:N |
| `agent_definitions`·`orchestrator_tasks`·`agent_run_events` (PR #35) | 만들지 않는다 | 작업·승인·이벤트의 권위 있는 기록은 원장. DB 에 또 두면 중복. `agent_id`·`task_id` 는 원장 식별자를 그대로 쓴다. |

## 2. ERD

```mermaid
erDiagram
  AUTH_USERS ||--o{ JOBS : "owns (user_id, CASCADE)"
  AUTH_USERS ||--o{ FEEDBACK : "writes (user_id, CASCADE)"
  AUTH_USERS |o--o{ LABELS : "labeler"
  JOBS ||--o{ JOB_STEPS : "has (CASCADE)"
  JOBS ||--o{ FEEDBACK : "receives (CASCADE)"
  JOBS ||--o{ COPYRIGHT_MATCHES : "finds (CASCADE)"
  JOBS |o--o{ LABELS : "source (SET NULL)"
  MODEL_VERSIONS |o--o{ JOBS : "model_version_id (RESTRICT)"
  DATASET_VERSIONS |o--o{ JOBS : "dataset_version_id (RESTRICT)"
  DATASET_VERSIONS |o--o{ MODEL_VERSIONS : "training_dataset_version_id (RESTRICT)"
  MODEL_VERSIONS ||--o{ MODEL_STATUS_HISTORY : "status log (RESTRICT)"
  MODEL_VERSIONS |o--o{ AGENT_RUNS : "model_version_id (RESTRICT)"
  AGENT_RUNS ||--o{ AGENT_ARTIFACTS : "run_id (RESTRICT)"
  JOBS ||--o{ ANALYSIS_FINDINGS : "deferred"

  JOBS {
    text id PK
    uuid user_id FK
    text status
    text model_version "legacy string, kept"
    uuid model_version_id FK "0004, nullable"
    uuid dataset_version_id FK "0004, nullable"
  }
  MODEL_VERSIONS {
    uuid id PK
    text model_family UK
    text version UK
    text artifact_uri
    text artifact_sha256
    uuid training_dataset_version_id FK
    text status
  }
  DATASET_VERSIONS {
    uuid id PK
    text dataset_family UK
    text version UK
    text manifest_uri
    text manifest_sha256
  }
  MODEL_STATUS_HISTORY {
    bigint id PK
    uuid model_version_id FK
    text from_status
    text to_status
    text approval_ref
  }
  AGENT_RUNS {
    text run_id PK
    text task_id
    text parent_task_id
    text agent_id
    text agent_role
    text status
    uuid model_version_id FK
  }
  AGENT_ARTIFACTS {
    bigint id PK
    text run_id FK
    text direction
    text uri
    text sha256
  }
```

`agent_runs.task_id`·`parent_task_id` 는 원장 작업 ID(FK 없음 — 원장이 DB 밖). 고객 도메인(`jobs`)과 개발 에이전트 도메인(`agent_runs`) 사이 FK 는 두지 않는다.

## 3. 엔터티 명세

공통: 새 테이블은 RLS 켜짐 + 정책 0개 + anon/authenticated 권한 없음 → **서버(service_role) 전용**. 시각은 `timestamptz`.

### jobs (기존 + 0004 컬럼 2개)
- PK `id text`(`^[A-Za-z0-9_-]{1,64}$`). FK `user_id → auth.users` CASCADE(기존). **추가** `model_version_id`·`dataset_version_id` → RESTRICT, null 허용.
- 1 사용자 : N jobs. 1 model_version : N jobs. 1 dataset_version : N jobs.
- 트리거 `jobs_version_guard`: `model_version_id` 가 있으면 `model_version` 문자열을 채우고(비었을 때) 다르면 거부(23514). 끝난 작업(ok/partial/failed)에 한 번 기록된 버전 참조 변경 거부(55000), 비어 있던 것의 백필은 허용.
- 인덱스 추가: 두 FK 각각 부분 인덱스(`is not null`).
- 0005 초안(미적용): `submitted_at`(제출 시각, 트리거) + 작업 생성 함수 `lavcca_create_job`(원자적 일일 한도) — `docs/SUPABASE_DB_CONTRACT_0005.md`.
- 소유권·RLS: 기존 그대로(`jobs_select_own`). 웹은 새 uuid 컬럼도 읽지만 버전 테이블은 못 읽는다.
- 보존: 기존 정책(사용자 삭제 시 CASCADE). 버전 FK 는 RESTRICT 라 작업이 남아 있는 버전은 지워지지 않는다.

### dataset_versions
- PK `id uuid`. UNIQUE(`dataset_family`, `version`). 필수: family, version, `manifest_uri`(s3://), `manifest_sha256`(hex 64). 선택: taxonomy_version, record_count(≥0), notes.
- 완전 불변(트리거가 모든 UPDATE 거부, 서버에 UPDATE/DELETE 권한 없음). 삭제: 참조되면 RESTRICT.
- 보존: 영구(참조 무결성). 폐기는 새 버전 등록으로.

### model_versions
- PK `id uuid`. UNIQUE(`model_family`, `version`). 부분 UNIQUE(`model_family`) where `status='active'` → 계열당 활성 1개.
- 필수: family, version, `artifact_uri`(s3://), `artifact_sha256`. 선택: training_dataset_version_id(FK RESTRICT), status_approval_ref, notes.
- `status`: registered → shadow → active → retired | rolled_back. 서버는 status·status_approval_ref·notes 만 UPDATE(컬럼 GRANT), 식별 컬럼은 트리거로 누구도 변경 불가. DELETE 권한 없음.
- 보존: 영구.

### model_status_history
- PK `id bigint identity`. FK `model_version_id` RESTRICT. 1 model : N 이력.
- `model_versions` INSERT·status 변경 시 트리거가 자동 기록(from, to, approval_ref, changed_by=current_user, changed_at). 추가 전용(UPDATE/DELETE 권한 없음).
- 인덱스 (model_version_id, changed_at). 보존: 영구.

### agent_runs
- PK `run_id text`(원장 실행 ID). 필수: task_id, agent_id, agent_role(소문자 식별자), status(queued/running/succeeded/failed/cancelled/blocked), retry_count(≥0, 기본 0).
- 선택: parent_task_id, started_at, ended_at(≥ started_at), environment, model(외부 LLM id), model_version_id(자체 모델, RESTRICT), input/output_tokens(≥0), cost_usd(≥0), error_code, approval_ref(PM 승인 식별자 — OTP·토큰 금지), ledger_sha256(원장 레코드 digest).
- 식별 컬럼(run_id, task_id, parent_task_id, agent_id, agent_role, created_at) 불변. 서버는 상태·시간·비용 컬럼만 UPDATE. DELETE 권한 없음.
- 인덱스: task_id, parent_task_id(부분), (agent_id, started_at desc), model_version_id(부분).
- 보존: 제안 1년 후 원장 기준으로 정리(자동 삭제 미구현 — PM 결정). 정리 시 artifacts 먼저(RESTRICT).

### agent_artifacts
- PK `id bigint identity`. FK `run_id` RESTRICT. UNIQUE(run_id, direction, uri). 1 run : N artifacts.
- 필수: direction(input/output), kind(소문자 식별자), uri(≤1024). 선택: sha256, bytes. 완전 불변, 추가 전용.
- 내용은 저장하지 않고 위치·digest 만(프롬프트·고객 원본·비밀 금지).

## 4. 보류 엔터티: analysis_findings (명세만)

리포트 JSON → DB 적재기(T7)와 함께 만든다. 그때의 명세:
- PK `id bigint identity`, FK `job_id → jobs` CASCADE(작업과 수명 같음), UNIQUE(job_id, segment_idx, label).
- 필수: label(`^L(0[1-9]|1[0-2])$`), segment_idx(≥0), confidence numeric(0~1). 선택: ts_start/ts_end, evidence(≤2000).
- 사용 버전은 `jobs.model_version_id` 로 추적(중복 저장 안 함).
- RLS: `copyright_matches_select_own` 과 같은 "자기 작업만 SELECT" 정책 1개, 쓰기는 service_role.

## 5. 에이전트 이력 — 원장과의 관계

**권위 있는 기록 = 오케스트레이터 원장(task·승인·라운드·diff digest).** DB 로 이관하지 않는다.
- 이유: 승인 게이트·OTP·예산 상한이 원장/러너에 있고, 원장은 저장소 밖에서 동작한다. DB 를 원본으로 바꾸면 에이전트 러너에 DB 쓰기 자격 증명이 필요해진다.
- `agent_runs`·`agent_artifacts` 는 **조회·비용 집계용 사본**이다. 원장 레코드의 digest(`ledger_sha256`)로 대조한다.
- 쓰기는 사람이 승인한 서버 측 수집기(service_role, 서버 전용)만. **에이전트에게 DB 자격 증명을 주지 않는다.** 수집기 자체는 이 단계 범위 밖(미구현).

## 6. Shadow·Rollback 확장

- Shadow: 같은 입력을 섀도 모델로 다시 돌린 결과는 새 `jobs` 행(같은 `video_sha256`, 다른 `model_version_id`)으로 남기면 비교 가능. 웹 노출 여부는 별도 플래그가 필요할 때 추가.
- Rollback: 활성 모델을 `rolled_back` 으로, 이전 버전을 `active` 로(계열당 활성 1개 제약). 이력과 승인 ID 가 자동으로 남고, 과거 작업의 참조는 그대로.
