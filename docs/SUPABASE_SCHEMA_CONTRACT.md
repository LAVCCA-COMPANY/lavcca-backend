# Supabase 스키마 계약 (0001~0004)

계약의 기계 검증: `infra/supabase/tests/0001_jobs_verify.sql`(8/8), `0003_0004_verify.sql`(14/14), 동작: `0001_jobs_rls_test.sql`, `0003_0004_rls_test.sql`.
이 문서와 SQL 이 다르면 SQL 이 기준이고 이 문서를 고친다.

## 1. 역할별 권한 행렬

| 테이블 | anon | authenticated | service_role | RLS 정책 |
|---|---|---|---|---|
| jobs | — | SELECT | S/I/U/D(+기본 권한) | `jobs_select_own` |
| job_steps | — | — | S/I/U/D | 없음(서버 전용) |
| feedback | — | SELECT, INSERT(job_id, target, target_ref, verdict, comment) | S/I/U/D | `feedback_select_own`, `feedback_insert_own` |
| copyright_matches | — | SELECT | S/I/U/D | `copyright_matches_select_own` |
| labels | — | — | S/I/U/D | 없음(서버 전용) |
| dataset_versions | — | — | SELECT, INSERT | 없음(서버 전용) |
| model_versions | — | — | SELECT, INSERT, UPDATE(status, status_approval_ref, notes) | 없음 |
| model_status_history | — | — | SELECT, INSERT(트리거가 씀) | 없음 |
| agent_runs | — | — | SELECT, INSERT, UPDATE(상태·시간·모델·토큰·비용·오류·재시도·승인·원장 digest) | 없음 |
| agent_artifacts | — | — | SELECT, INSERT | 없음 |

- 새 테이블은 TRUNCATE·REFERENCES·TRIGGER·MAINTAIN 를 누구에게도 주지 않는다(PUBLIC 포함 전부 철회 후 필요한 것만 GRANT).
- 시퀀스: IDENTITY 라 GRANT 불필요(0002 와 같은 이유).
- 함수: `rls_auto_enable()`(0003 뒤) 와 트리거 함수 3개는 PUBLIC/anon/authenticated EXECUTE 없음. 트리거 함수는 SECURITY INVOKER, `search_path=''`.
- `service_role` 키는 서버(Lambda·워커·수집기)에만. 웹·에이전트에 넣지 않는다.

## 2. 쓰기 경로 계약

| 쓰는 주체 | 대상 | 규칙 |
|---|---|---|
| API Lambda | jobs INSERT/조건부 PATCH | 변경 없음. 버전 컬럼을 보내지 않아도 된다(null 허용). |
| dispatcher | jobs 상태 PATCH | 변경 없음 |
| 워커 | jobs PATCH, job_steps INSERT | 변경 없음. 버전을 기록하려면 **실행 중**(`running`) PATCH 에 `model_version_id`·`dataset_version_id` 를 넣는다. `model_version` 문자열은 비워 두면 DB 가 채운다. |
| 모델 등록(사람/CI, service_role) | model_versions INSERT, 상태 UPDATE | 상태 변경 때 `status_approval_ref` 에 PM 승인 ID. 이력은 자동. |
| 데이터셋 등록 | dataset_versions INSERT | 한 번 넣으면 끝(수정 불가). 고치려면 새 version. |
| 원장 수집기(미구현) | agent_runs UPSERT 대신 INSERT + 상태 UPDATE, agent_artifacts INSERT | 식별 컬럼 불변. 원장 digest 를 `ledger_sha256` 에. |

## 3. 오류 코드 계약 (PostgREST 는 HTTP 로 바꿔 전달)

| SQLSTATE | 언제 | PostgREST |
|---|---|---|
| 42501 | 권한 없음 / RLS 위반 / 허용되지 않은 컬럼 UPDATE | 401·403 |
| 55000 | 불변 행·컬럼 변경, 끝난 작업의 버전 참조 변경 | 400 계열 |
| 23503 | 없는 버전 참조, 참조 중인 버전·실행 삭제 | 409 |
| 23505 | 같은 (family, version), 계열당 활성 모델 2개, 같은 run_id | 409 |
| 23514 | CHECK 위반(URI·sha256 형식, 상태값, 시간 순서), `model_version` 문자열 불일치 | 400 |

## 4. 호환성

- `jobs` 기존 16컬럼·제약·정책·권한 불변. 추가 컬럼 2개는 null 허용·기본값 없음 → 기존 행 재작성 없음(메타데이터만 변경), 기존 INSERT/PATCH 그대로 동작(격리 테스트로 확인).
- `jobs.model_version` 문자열은 남긴다. 버전 FK 가 있으면 그 버전 문자열과 같아야 한다. FK 가 없으면 예전처럼 자유 문자열.
- `jobs_cache_idx(video_sha256, pipeline_version, model_version)` 는 그대로 동작.
- 웹 쿼리 `select=*` 는 새 uuid 컬럼 2개를 더 받는다(추가 필드 — 깨지는 변경 아님).

## 5. 0005 초안(미적용) — `docs/SUPABASE_DB_CONTRACT_0005.md`

- `jobs.submitted_at timestamptz`(null 허용): `uploading → queued` 때 트리거가 채움. 대기열 시간 초과 기준. 웹은 읽기만.
- `lavcca_create_job(p_id, p_user_id, p_input_key, p_input_name, p_include_copyright, p_daily_limit) → boolean`: 사용자별 잠금 아래 KST 일일 한도 확인 + INSERT. 실행은 service_role 만(PUBLIC·anon·authenticated 없음), SECURITY INVOKER.
- 검증: `tests/0005_verify.sql`, `tests/0005_test.sql`. 오류 코드 추가: 22023(한도 인자 잘못됨).

## 6. 0006 초안(미적용) — 실행 시도 식별자

- `jobs.attempt_id uuid`(null 허용): dispatcher 가 잡을 때마다 새 값. 워커·task_stopped 는 `id + status=running + attempt_id` 조건으로만 쓴다.
- 권한·정책 변화 없음(service_role 테이블 UPDATE, authenticated 테이블 SELECT — 자기 작업의 값을 읽기만, anon 없음).
- 검증: `tests/0006_verify.sql`, `tests/0006_test.sql`. 설계·순서: `docs/AWS_BACKEND_CONTRACTS.md` "실행 시도 소유권·결과 격리".
