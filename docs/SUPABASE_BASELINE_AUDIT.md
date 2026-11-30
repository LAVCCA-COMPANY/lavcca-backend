# Supabase 기준선 감사 (Phase 2, 2026-11-30)

대상: Supabase `Lavcca dev` (ref `vbfurkpxfudyksfuzusw`, ap-northeast-2, PostgreSQL 17) · 저장소 `lavcca-backend` `main` @ `3b8f64c`.

## 1. 증거 출처와 한계

| 출처 | 내용 | 상태 |
|---|---|---|
| PM 읽기 전용 감사(2026-11-30, 작업 지시서 §1) | 5개 테이블·컬럼·PK/FK/CHECK·인덱스 일치, RLS 정책 4개, 카탈로그 검증 8/8, service_role 권한 정상, 마이그레이션 이력 0건, `supabase_migrations.schema_migrations` 없음, `public.rls_auto_enable()` SECURITY DEFINER + anon/authenticated EXECUTE | **인용** (이 세션에서 재조회 못 함) |
| `infra/README.md` T4 적용 기록 | 2026-10-21 `0001`·`0002` SQL Editor 적용, 검증 8/8, RLS PASS, API 17/17 | 저장소 기록 |
| 저장소 SQL·코드 | `infra/supabase/**`, `apps/lambdas/*.py`, `apps/worker/worker.py` | 이 세션에서 직접 확인 |
| 격리 DB 재현 | `supabase/postgres:17.12.0.005` + `tests/dev_state_fixture.sql` | 이 세션에서 실행 (`SUPABASE_TEST_REPORT.md`) |

**이 세션에는 Supabase MCP·CLI·DB 자격 증명이 없어 dev 를 직접 재조회하지 않았다.** 원격 재확인은
`infra/supabase/tests/phase2_readonly_audit.sql` + `tests/0001_jobs_verify.sql` 를 PM 이 읽기 전용으로 실행해 이 문서 §6 에 붙인다.
특히 `rls_auto_enable()` 의 실제 본문·소유자는 아직 저장소에 없다 — 격리 테스트는 Supabase 문서 예시를 따른 근사 정의를 쓴다.

## 2. 저장소 계약 ↔ dev (PM 감사 기준)

| 항목 | 저장소(0001·0002) | dev(감사) | 판정 |
|---|---|---|---|
| 테이블 | jobs, job_steps, feedback, copyright_matches, labels | 같음 | 일치 |
| 컬럼·PK·FK·CHECK·인덱스 | 0001 정의 | 같음 | 일치 |
| RLS | 5개 켜짐, 정책 4개(jobs_select_own, copyright_matches_select_own, feedback_select_own, feedback_insert_own) | 같음 | 일치 |
| job_steps·labels 정책 0개 | 의도(서버 전용) | 같음 | 일치 |
| 권한 | anon 없음, authenticated SELECT 3 + feedback INSERT 5컬럼, service_role S/I/U/D | 8/8 | 일치 |
| `public.rls_auto_enable()` + 이벤트 트리거 | **없음** | 있음, SECURITY DEFINER, anon/authenticated EXECUTE | **저장소 밖 변경** → 0003 |
| 마이그레이션 이력 | `infra/README.md` 표 | `schema_migrations` 없음 | 원인 §4 |

## 3. 코드가 쓰는 DB 계약 (0004 가 깨면 안 되는 것)

| 호출자 | 테이블·동작 | 컬럼 |
|---|---|---|
| `api.py` create_job | jobs INSERT(service_role) · 일일 한도 count | id, user_id, status, input_key, input_name, include_copyright · user_id, created_at |
| `api.py` submit_job | jobs SELECT/조건부 PATCH | id, user_id, status, input_key, include_copyright, input_bytes |
| `dispatcher.py` | jobs 조건부 PATCH(queued/running → failed 등) | id, status, error |
| `worker.py` JobStatus | jobs PATCH, job_steps INSERT | status, started_at, finished_at, error, report_prefix, llm_cost_usd · job_id, name, sec, maxrss_mb |
| 웹(RLS) | jobs·copyright_matches·feedback SELECT, feedback INSERT | 0001 GRANT 그대로 |

`jobs.model_version`·`pipeline_version` 은 현재 **어떤 코드도 쓰지 않는다**(0001 의 자리만 있음). 0004 는 이 문자열 컬럼을 유지하고
FK 로 정규화된 참조를 옆에 더한다.

## 4. 마이그레이션 이력이 없는 이유

0001·0002 는 Supabase CLI(`supabase db push`)가 아니라 **SQL Editor 에 파일을 붙여 실행**했다(`infra/README.md` T4 에 명시).
`supabase_migrations.schema_migrations` 는 CLI 가 처음 push 할 때 만드는 테이블이라 생기지 않았다. 결함이 아니라 운영 방식이다.
또 파일 이름이 CLI 형식(`<타임스탬프>_이름.sql`, `supabase/migrations/`)이 아니어서 그대로는 CLI 로 정합화할 수 없다.
정합화 방안은 `SUPABASE_MIGRATION_PLAN.md` §1.

부수 발견: `0001_jobs.sql` 머리말 "아직 어디에도 적용 안 함"은 낡았다(적용됨). 적용된 마이그레이션 파일은 건드리지 않고 이 문서와 README 표로 정정한다.

## 5. `public.rls_auto_enable()` 감사

- 저장소 어디에도 없다 → 대시보드/SQL Editor 에서 만든 것. 이름·형태가 Supabase 문서의 "새 테이블 RLS 자동 활성화" 이벤트 트리거
  예시와 같다(추정, §6 의 실제 정의로 확정).
- 목적: public 에 `CREATE TABLE` 이 생기면 RLS 를 켠다(이벤트 트리거 `ddl_command_end`). 0004 의 새 테이블에도 발동한다 — 0004 는 RLS 를 스스로도 켠다.
- 외부 사용자에게 EXECUTE 가 필요한가: **아니다.** 이벤트 트리거는 발동 시 EXECUTE 를 검사하지 않는다(격리 테스트: 철회 후에도 새 테이블 RLS 자동 활성화 PASS).
- 위험: 반환형이 `event_trigger` 여도 **직접 호출된다.** 격리 DB 에서 anon 의 `select pg_typeof(public.rls_auto_enable())` 가 오류 없이
  소유자(postgres) 권한으로 본문을 실행했다. 근사 정의의 본문은 이벤트 밖에서 할 일이 없지만, 실제 본문은 §6 으로 확인해야 한다.
- 조치: `0003_rls_auto_enable_revoke.sql` — PUBLIC·anon·authenticated EXECUTE 만 철회(함수·트리거 삭제 없음).

## 6. dev 재확인 결과 (PM 실행 후 채움)

| 조회 | 결과 |
|---|---|
| `tests/0001_jobs_verify.sql` | _대기_ |
| `phase2_readonly_audit.sql` 1 (정의·소유자·ACL·def_md5) | _대기_ |
| 2 (이벤트 트리거) | _대기_ |
| 3 (노출된 SECURITY DEFINER 함수 전체) | _대기_ |
| 4 (`schema_migrations`) | _대기_ |
| 5 (0004 이름 충돌) | _대기 — 0행이어야 함_ |
| 6 (행 수, jobs 컬럼 16) | _대기_ |
| 7 (postgres 기본 권한) | _대기_ |

실제 `rls_auto_enable` 정의가 `tests/dev_state_fixture.sql` 과 다르면 픽스처를 실제 정의로 바꾸고 `run_isolated.sh` 를 다시 돌린 뒤에 적용한다.
