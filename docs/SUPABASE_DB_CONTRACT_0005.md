# Supabase·DB 계약 안정화 — 0005 초안 (2026-12-02)

상태: **초안 — dev 미적용.** 적용·배포는 별도 PM 승인(§7). 기준 `main` @ `85c6370`(PR #50 병합 후).
구현: `infra/supabase/migrations/0005_jobs_daily_limit_submitted_at.sql`, 되돌리기 `rollback/0005_…_down.sql`.

## 1. 감사 결과

| 항목 | 결과 |
|---|---|
| main 마이그레이션 = dev 실측 | 같음(service_role 기본 권한 8줄 차이만, 영향 없음) — §1.1 |
| `jobs`·버전·에이전트 FK | `jobs.model_version_id`·`dataset_version_id` → RESTRICT, `model_versions.training_dataset_version_id` → RESTRICT, `model_status_history`·`agent_runs`·`agent_artifacts` RESTRICT. 0005 는 이 테이블들을 건드리지 않음 — 회귀(0003_0004_verify, RLS 테스트) 통과 |
| Auth·RLS·service_role | 웹(authenticated)은 `jobs` SELECT(자기 것)만. 쓰기는 service_role(API·dispatcher·워커). 0005 의 새 함수도 service_role 만 실행(§4 권한 테스트) |
| **결함 A — 일일 한도 경쟁** | `api.py` 가 `count` → `insert` 를 HTTP 두 번으로 부른다. 같은 사용자 동시 20건 → **20건 생성(한도 5)** 재현(격리 DB, 3회 반복 동일) |
| **결함 B — 대기열 시간 초과 기준** | reconcile 이 `queued` 를 `created_at` 기준 6시간으로 실패 처리. 만들고 6시간 뒤 제출한 작업이 **제출 즉시 failed** 대상(재현: `test_late_submit_after_creation_is_not_timed_out` 이 main 코드에서 실패) |
| PostgreSQL 정규식 `$` | Python 과 달리 끝 줄바꿈을 통과시키지 않음 — `jobs.id` CHECK 는 원래 맞음(0005_test 에서 `E't5d_x\n'` → 23514 확인) |

### 1.1 dev 실측(읽기 전용)

`infra/supabase/tests/dev_schema_audit.sh`(PM 이 비밀번호 입력, 모든 질의 `begin read only`, 카탈로그와 집계 숫자만)로
`schema_fingerprint.sql` 출력을 받아 격리 컨테이너의 main 기대 지문(266줄)과 diff 했다(2026-12-02 14:16 KST, dev 262줄).

- **같음**: 테이블·컬럼(형식·null·기본값)·PK/FK/UNIQUE/CHECK·인덱스·트리거·함수 정의 md5(`rls_auto_enable` 포함)·RLS·정책 4개·
  anon/authenticated 테이블·컬럼 권한·이벤트 트리거. → **main 0001~0004 = dev 스키마.**
- **다름(service_role 기본 권한만, 8줄)**: 격리 이미지는 service_role 에 트리거 함수 4개 EXECUTE 와 IDENTITY 시퀀스 4개 USAGE 를 주지만 dev 는 주지 않는다.
  둘 다 쓰는 경로가 없다(트리거 실행은 EXECUTE 를 보지 않음, IDENTITY INSERT 는 시퀀스 권한을 보지 않음 — 0002 주석). 0005 는 `lavcca_create_job` 실행을 service_role 에 **명시적으로** 주므로 dev 에서도 동작한다. 격리 픽스처(`dev_state_fixture.sql`)의 기본 권한 재현이 이 부분만 덜 맞다.
- 집계(읽기 전용): 서버 17.11, `transaction_read_only=on`, 마이그레이션 이력 2행(0003·0004), `jobs` 0행 → 한도 초과·늦은 제출의 실제 피해 없음, 0005 백필 대상 0행, `has_0005=false`.

## 2. 설계

### 2.1 원자적 일일 한도 — `lavcca_create_job(...) → boolean`
- API 는 `count`·`insert` 대신 PostgREST RPC 하나(`POST /rest/v1/rpc/lavcca_create_job`)를 부른다. 함수는 한 트랜잭션에서
  `pg_advisory_xact_lock(사용자별 키)` → 오늘(KST 0시~) 행 수 확인 → 한도 안이면 `uploading` 행 INSERT 후 `true`, 아니면 `false`.
- 잠금은 사용자별(다른 사용자끼리는 기다리지 않음), 커밋·롤백 때 풀림. 실패한 호출(PK·CHECK 위반)은 행을 남기지 않아 한도를 쓰지 않는다.
- 한도 값은 지금처럼 Lambda 환경변수 `DAILY_JOB_LIMIT` → 인자 `p_daily_limit`(null·0 이하 거부). 날짜 경계는 DB 시계(`now()`, `created_at` 과 같은 시계).
- SECURITY INVOKER + `search_path=''`. 실행 권한은 service_role 만(PUBLIC·anon·authenticated 철회 — Supabase 기본 권한이 주므로 명시).
- API 응답: `true` → 201, `false` → 429 `DAILY_LIMIT`, 그 밖(함수 없음 404, 이상한 응답) → 503 `UPSTREAM_UNAVAILABLE`(한도 초과로 둘러대지 않음).
- 고려했지만 안 한 것: BEFORE INSERT 트리거(한도 값이 DB 로 들어가야 함), SERIALIZABLE(재시도 로직 필요), 사용자별 카운터 테이블(새 테이블·정리 필요).

### 2.2 제출 시각 — `jobs.submitted_at`
- null 허용 `timestamptz`. 트리거 `jobs_submitted_at` 이 `uploading → queued`(또는 `queued` 로 INSERT) 때 `now()` 로 채운다.
  → **옛 API 코드 그대로여도 채워진다**(배포 순서 위험 감소). reconcile 의 `running → queued` 재투입은 원래 제출 시각을 유지, API 의 SQS 실패 되돌림(`queued → uploading`) 뒤 재제출은 새 시각.
- 백필: `status <> 'uploading'` 인 기존 행 = `coalesce(started_at, created_at)` → 기존 판정과 같은 결과(갑자기 실패·구제되는 행 없음).
- dispatcher reconcile: `queued` 시간 초과를 `submitted_at < now - QUEUED_MAX_SEC` 로. 부분 인덱스 `jobs_queued_submitted_idx`.
- 일일 한도는 계속 `created_at`(만든 날) 기준 — 어제 만들고 오늘 제출한 작업은 어제 한도에 든다.

## 3. 변경 파일

| 파일 | 변경 |
|---|---|
| `infra/supabase/migrations/0005_jobs_daily_limit_submitted_at.sql` | 컬럼 1 + 백필 + 트리거 1 + 함수 2 + 인덱스 1 + 권한 |
| `infra/supabase/rollback/0005_…_down.sql` | 0005 가 만든 것만 제거(CASCADE 없음) |
| `infra/supabase/rollback/post_restore.sql` | 복원 후 0005 함수 실행 권한도 다시 걷어냄(복원 대상 기본 권한이 anon 에 EXECUTE 를 줌) |
| `infra/supabase/tests/0005_verify.sql`, `0005_test.sql`, `schema_fingerprint.sql`, `dev_schema_audit.sh`, `run_isolated.sh` | 검증 |
| `apps/lambdas/api.py`, `supa.py`(`rpc`), `dispatcher.py`(reconcile 1줄) | 사용 측 |
| `apps/lambdas/tests/test_db_contract.py`(신규), `test_lambdas.py`·`test_fault_injection.py` 가짜 | 테스트 |

워커(`apps/worker`)는 변경 없음 — `jobs` PATCH(status·started_at·finished_at 등)는 그대로 동작(0005_test §4).

## 4. 테스트 증거

격리: `bash infra/supabase/tests/run_isolated.sh`(WSL2 Docker, `supabase/postgres:17.12.0.005`) — **PASS 66 / FAIL 0 / SKIP 0**(0005 추가 22단계, 3회 반복 동일).

| 필수 테스트 | 어디서 | 결과 |
|---|---|---|
| 동시 요청 시 한도 초과 방지 | run_isolated 5b: 같은 사용자 동시 20연결 | 옛 count→insert **20건**(재현) / `lavcca_create_job` **정확히 5건** |
| 날짜 경계 | 0005_test §2: KST 0시 1초 전 5건 + 0시 정각 4건 | 5번째 허용, 6번째 거부(정각은 오늘로 셈) |
| 재시도 | 0005_test §3: 같은 id 재호출(23505), 잘못된 id(23514), 한도 0·-1·null(22023) | 실패한 호출은 행·한도 안 씀, 뒤이은 정상 호출 허용 |
| 생성 후 늦은 업로드·제출 | 0005_test §4 + pytest `test_late_submit_after_creation_is_not_timed_out` | 7시간 전 생성·지금 제출 → 시간 초과 아님(옛 규칙은 초과) |
| 정상 큐 대기 처리 | 0005_test §4 + pytest `test_queue_wait_timeout_counts_from_submit` | 제출 후 5시간·5:59 → 대기, 7시간·6:01 → failed. 재투입은 제출 시각 유지 |
| 기존 API 호환 | 0005_test §6(옛 insert·count 경로), pytest 전체 | 옛 API 는 0005 위에서도 동작. 새 API 는 0005 필요(§6) |
| RLS·권한 경계 | 0005_test §5, 0005_verify | anon·authenticated: 함수 실행·`submitted_at` 수정·INSERT 모두 42501. authenticated 는 자기 작업의 `submitted_at` 만 읽음 |
| 롤백·복원 | run_isolated 5b·6 | 되돌리기 → 스키마 = 0005 전, checksum 동일 → 재적용 = 첫 적용. pg_dump 복원 + post_restore 뒤 0005_verify·0005_test 통과 |
| 회귀 | run_isolated | 0001_jobs_verify 8/8, 0003_0004_verify, RLS 테스트 2종 — 0005 적용 뒤에도 통과 |

pytest(Windows 로컬): `python -m pytest apps/lambdas/tests apps/worker/tests .claude/hooks -q` → 213 passed, 7 skipped(Linux 전용).
새 `test_db_contract.py` 10건 중 8건이 main 코드에서 실패(결함 재현), 수정 후 전부 통과.

## 5. 영향

- **스키마**: `jobs` 에 null 허용 컬럼 1개 — 메타데이터 변경. 백필 UPDATE 는 `uploading` 아닌 행 전부를 한 번 다시 씀(현재 dev 행 수는 §1.1, 마지막 기록 0행).
  `ADD COLUMN`·`CREATE TRIGGER` 는 짧은 `ACCESS EXCLUSIVE` 잠금 — 트래픽 없는 dev 에선 무시할 수준.
- **웹**: `select=*` 에 `submitted_at` 이 추가로 옴(추가 필드, 깨지지 않음). 웹 쓰기 경로 변화 없음.
- **API**: 한도 초과 판정이 정확해짐(동시 요청 시 429 가 실제로 나감). 응답 형식·코드 불변.
- **PostgREST**: 새 함수는 스키마 캐시 갱신 후 보인다(Supabase 는 DDL 뒤 자동 갱신. 404 가 나면 `notify pgrst, 'reload schema'`).

## 6. 배포·되돌리기 순서

1. (승인) dev 백업 → `0005_…sql` 한 트랜잭션 적용 → `0005_verify.sql` 전부 ok → `0005_test.sql` PASS → `0001_jobs_verify`·`0003_0004_verify` 회귀.
2. (승인) API·dispatcher Lambda 배포(아직 미배포 — CS/API 스택 PR 과 함께). **0005 전에 새 API 를 배포하면 작업 생성이 503.**
3. 되돌리기: Lambda 를 0005 전 코드로 → `0005_…_down.sql`. 잃는 것은 `submitted_at` 값뿐(파생 값).

## 7. 남은 위험

- `DAILY_JOB_LIMIT` 이 여러 Lambda 버전에서 다르면 호출마다 다른 한도(값은 인자로 들어감) — 배포 설정 하나로 관리.
- 업로드만 하고 제출하지 않은 `uploading` 행도 한도를 쓴다(기존 동작 그대로 — 정책 결정 필요 시 PM).
- 웹이 API 응답을 못 받고 다시 POST 하면 새 job 이 하나 더 생긴다(요청 멱등 키 없음 — 기존 동작, 계약 변경 필요).
- 워커 시작 PATCH(`status=running`)는 조건 없이 덮어쓴다(기존 동작, 이번 범위 밖 — reconcile 의 `started_at` 조건과 함께 별도 검토).
- 격리 픽스처가 dev 의 service_role 기본 권한(함수·시퀀스)을 덜 재현한다(§1.1) — 테스트 환경만의 차이, 0005 는 명시적 GRANT 로 무관.
