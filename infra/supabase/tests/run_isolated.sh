#!/usr/bin/env bash
# run_isolated.sh — 마이그레이션 0001~0006·0009 를 일회용 Supabase Postgres 컨테이너에서 검증한다(원격 DB 접속 없음).
#
#   bash infra/supabase/tests/run_isolated.sh            # Docker 필요. 이미지: supabase/postgres (Supabase 와 같은 역할·auth 스키마)
#   PG_IMAGE=supabase/postgres:<tag> bash ...           # 다른 버전으로
#
# 결과는 단계마다 PASS/FAIL 한 줄, 마지막에 개수. FAIL 이 하나라도 있으면 종료 코드 1. 건너뛰는 단계는 없다(SKIP 없음).
# 컨테이너 두 개(원본·복원)를 만들고 끝나면 지운다. Windows 체크아웃(autocrlf)에서 복사했다면 이 파일의 CR 을 먼저 지운다.
set -uo pipefail

IMAGE="${PG_IMAGE:-supabase/postgres:17.12.0.005}"
HERE="$(cd "$(dirname "$0")" && pwd)"
SB="$(dirname "$HERE")"
A="lavcca-sbtest-a-$$"
B="lavcca-sbtest-b-$$"
WORK="$(mktemp -d)"
pass=0; fail=0

cleanup() { docker rm -f "$A" "$B" >/dev/null 2>&1; rm -rf "$WORK"; }
trap cleanup EXIT

start() {   # 컨테이너 시작 → 초기화 스크립트가 끝날 때까지 대기
  docker run -d --name "$1" -e POSTGRES_PASSWORD="test-$$" "$IMAGE" >/dev/null || exit 2
  for _ in $(seq 1 90); do
    docker exec "$1" psql -U supabase_admin -h localhost -d postgres -Atqc "select to_regprocedure('auth.uid()') is not null" 2>/dev/null | grep -qx t && return 0
    sleep 2
  done
  echo "컨테이너 $1 준비 실패"; docker logs "$1" 2>&1 | tail -20; exit 2
}
# sql <컨테이너> <역할> [psql 옵션...] < 파일 — 오류 즉시 중단, 출력은 a|b|c
sql() { local c="$1" r="$2"; shift 2; docker exec -i "$c" psql -U "$r" -h localhost -d postgres -X -q -At -v ON_ERROR_STOP=1 "$@"; }
mig() { sql "$1" postgres -1 < "$SB/$2"; }           # SQL Editor 처럼 postgres, 한 트랜잭션
check() {   # check <이름> <명령...>
  local name="$1"; shift
  if out="$("$@" 2>&1)"; then echo "PASS  $name"; pass=$((pass + 1))
  else echo "FAIL  $name"; echo "$out" | tail -8 | sed 's/^/      /'; fail=$((fail + 1)); fi
}
expect_fail() { if "$@"; then echo "성공하면 안 됨"; return 1; fi; return 0; }
all_ok() {  # verify 파일: 모든 행의 ok 가 t
  local out; out="$(sql "$1" postgres < "$SB/$2")" || { echo "$out"; return 1; }
  echo "$out" | awk -F'|' '$2 != "t" { bad = 1; print "  not ok: " $0 } END { exit bad }'
}
rls_pass() { sql "$1" postgres < "$SB/$2" | tail -1 | grep -qx 'PASS|0|0'; }
# pg_dump 17.6+ 는 매번 다른 \restrict 토큰을 넣는다 → 비교 전에 뺀다
schema() { docker exec "$1" pg_dump -U supabase_admin -h localhost -d postgres -s -n public | grep -Ev '^(--|\\(un)?restrict )'; }
# 기존 5개 테이블 + auth 시드 사용자의 내용(0001 컬럼만 — 0004 가 더한 컬럼 제외)
checksum() {
  sql "$1" postgres <<'SQL'
select md5(string_agg(x, '#' order by x)) from (
  select 'jobs:' || md5(coalesce(string_agg(row(id, user_id, status, input_key, input_name, input_bytes, include_copyright,
         video_sha256, pipeline_version, model_version, report_prefix, error, llm_cost_usd, created_at, started_at,
         finished_at)::text, ',' order by id), '')) from public.jobs
  union all select 'job_steps:' || md5(coalesce(string_agg(t::text, ',' order by id), '')) from public.job_steps t
  union all select 'feedback:' || md5(coalesce(string_agg(t::text, ',' order by id), '')) from public.feedback t
  union all select 'copyright_matches:' || md5(coalesce(string_agg(t::text, ',' order by id), '')) from public.copyright_matches t
  union all select 'labels:' || md5(coalesce(string_agg(t::text, ',' order by id), '')) from public.labels t
  union all select 'users:' || md5(coalesce(string_agg(id::text || email, ',' order by id), '')) from auth.users
) s(x);
SQL
}
partial_failure_rolled_back() {
  expect_fail mig "$A" migrations/0004_versions_agent_runs.sql >/dev/null 2>&1 || return 1
  same "$(sql "$A" postgres -c "select to_regclass('public.model_versions') is null
    and not exists (select 1 from pg_attribute where attrelid = 'public.jobs'::regclass and attname = 'model_version_id')")" t
}
rollback_0003_restores_warning() {
  mig "$A" rollback/0003_rls_auto_enable_revoke_down.sql && expect_fail all_ok "$A" tests/0003_0004_verify.sql
}
same_schema() { diff <(echo "$1") <(echo "$2") | head -20; [ "$1" = "$2" ]; }
same() { [ "$1" = "$2" ] || { echo "다름: $1 != $2"; return 1; }; }

echo "이미지 $IMAGE"
start "$A"

# ── 1. 기준선: 감사 시점 dev 재현(0001·0002 + RLS 자동 활성화 이벤트 트리거) ─────────
check "fixture: dev 기본 권한 + rls_auto_enable 이벤트 트리거" sql "$A" supabase_admin < "$HERE/dev_state_fixture.sql"
check "fixture: rls_auto_enable 정의 = dev(md5 846ec2fb…)" same   "$(sql "$A" postgres -c "select md5(pg_get_functiondef('public.rls_auto_enable()'::regprocedure))")" 846ec2fbff751d24b890656d63c3a9bf
check "baseline: 0001 적용" mig "$A" migrations/0001_jobs.sql
check "baseline: 0002 적용" mig "$A" migrations/0002_service_role_grants.sql
check "baseline: 0001_jobs_verify 8/8" all_ok "$A" tests/0001_jobs_verify.sql
check "baseline: 0001_jobs_rls_test PASS" rls_pass "$A" tests/0001_jobs_rls_test.sql
check "baseline: 0001 재실행 거부" expect_fail mig "$A" migrations/0001_jobs.sql
check "seed: 기존 데이터 적재" sql "$A" postgres < "$HERE/seed_existing_data.sql"
check "phase2_readonly_audit.sql 실행(읽기 전용, 구문)" sql "$A" postgres < "$HERE/phase2_readonly_audit.sql"
C0="$(checksum "$A")"

# ── 2. 0003 보안 수정 ───────────────────────────────────────────────
check "0003 전: 검증이 취약점을 잡는다(Advisor 조건 실패해야 함)" expect_fail all_ok "$A" tests/0003_0004_verify.sql
check "0003 적용" mig "$A" migrations/0003_rls_auto_enable_revoke.sql
check "0003 재실행(멱등)" mig "$A" migrations/0003_rls_auto_enable_revoke.sql

# ── 3. 0004: 중간 실패 원자성 → 적용 → 재실행 거부 ─────────────────────────
D1="$(schema "$A")"
sql "$A" postgres -c "create table public.agent_runs (x int)" >/dev/null   # 0004 중간(agent_runs 생성)에서 실패하게 만든다
check "0004 중간 실패 → 전체 취소(model_versions·jobs 컬럼 없음)" partial_failure_rolled_back
sql "$A" postgres -c "drop table public.agent_runs" >/dev/null
check "0004 중간 실패 뒤 스키마 원상태" same_schema "$(schema "$A")" "$D1"
check "0004 적용(기존 데이터 있는 상태)" mig "$A" migrations/0004_versions_agent_runs.sql
D2="$(schema "$A")"
check "0004 재실행 거부" expect_fail mig "$A" migrations/0004_versions_agent_runs.sql
check "0004 재실행 실패 뒤 스키마 변화 없음" same_schema "$(schema "$A")" "$D2"
check "데이터 보존: 기존 5개 테이블·사용자 checksum 동일" same "$(checksum "$A")" "$C0"

# ── 4. 계약·보안 테스트 ─────────────────────────────────────────────
check "0003_0004_verify 전부 ok" all_ok "$A" tests/0003_0004_verify.sql
check "회귀: 0001_jobs_verify 8/8" all_ok "$A" tests/0001_jobs_verify.sql
check "회귀: 0001_jobs_rls_test PASS" rls_pass "$A" tests/0001_jobs_rls_test.sql
check "0003_0004_rls_test PASS" rls_pass "$A" tests/0003_0004_rls_test.sql
check "데이터 보존: 테스트 뒤 checksum 동일" same "$(checksum "$A")" "$C0"

# ── 5. 롤백 ─────────────────────────────────────────────────────────
sql "$A" postgres -c "insert into public.dataset_versions (dataset_family, version, manifest_uri, manifest_sha256) values ('probe', '1', 's3://bkt/m', repeat('a', 64))" >/dev/null
check "0004 되돌리기: 데이터 있으면 거부" expect_fail mig "$A" rollback/0004_versions_agent_runs_down.sql
sql "$A" postgres -c "delete from public.dataset_versions where dataset_family = 'probe'" >/dev/null
check "0004 되돌리기 적용" mig "$A" rollback/0004_versions_agent_runs_down.sql
check "0004 되돌리기 뒤 스키마 = 0004 전" same_schema "$(schema "$A")" "$D1"
check "0004 되돌리기 뒤 checksum 동일" same "$(checksum "$A")" "$C0"
check "0004 재적용(되돌리기 후 앞으로)" mig "$A" migrations/0004_versions_agent_runs.sql
check "0004 재적용 스키마 = 첫 적용" same_schema "$(schema "$A")" "$D2"
check "0003 되돌리기 → 경고 상태 복귀" rollback_0003_restores_warning
check "0003 재적용" mig "$A" migrations/0003_rls_auto_enable_revoke.sql
check "재적용 뒤 0003_0004_verify 전부 ok" all_ok "$A" tests/0003_0004_verify.sql
# main(0001~0004) 상태의 기대 지문 — dev_schema_audit.sh 결과와 diff 한다
check "schema_fingerprint.sql 실행(읽기 전용)" bash -c "sql() { docker exec -i $A psql -U postgres -h localhost -d postgres -X -q -At -v ON_ERROR_STOP=1; }; sql < '$HERE/schema_fingerprint.sql' > '$WORK/fingerprint.txt'"
[ -n "${FINGERPRINT_OUT:-}" ] && cp "$WORK/fingerprint.txt" "$FINGERPRINT_OUT"

# ── 5b. 0005: 일일 한도 원자화 + 제출 시각 ─────────────────────────────────
# 경쟁 재현: 같은 사용자의 작업 생성 20건을 동시에. 옛 API = count → (HTTP 왕복) → insert, 새 API = lavcca_create_job 한 번
RACE_USER=00000000-0000-4000-8000-0000000007a0
race() {   # race <old|new> → 만들어진 행 수 출력
  local i pids=()
  for i in $(seq 1 20); do
    if [ "$1" = old ]; then
      sql "$A" postgres -c "set role service_role" -c "do \$\$ begin
        if (select count(*) from public.jobs where user_id = '$RACE_USER' and input_key like 'uploads/race_old%'
            and created_at >= date_trunc('day', now() at time zone 'Asia/Seoul') at time zone 'Asia/Seoul') < 5 then
          perform pg_sleep(0.3);   -- api.py 의 count 응답 → insert 요청 사이
          insert into public.jobs (id, user_id, status, input_key) values ('race_old_$i', '$RACE_USER', 'uploading', 'uploads/race_old_$i/a.mp4');
        end if; end \$\$" >/dev/null &
    else
      sql "$A" postgres -c "set role service_role" -c "select public.lavcca_create_job('race_new_$i', '$RACE_USER', 'uploads/race_new_$i/a.mp4', 'a.mp4', true, 5)" >/dev/null &
    fi
    pids+=($!)
  done
  for i in "${pids[@]}"; do wait "$i" || return 1; done
  sql "$A" postgres -c "select count(*) from public.jobs where id like 'race_$1_%'"
}
race_old_exceeds() { local n; n="$(race old)" || return 1; echo "$n" > "$WORK/race_old"; [ "$n" -gt 5 ]; }
race_new_exact()   { local n; n="$(race new)" || return 1; echo "$n" > "$WORK/race_new"; [ "$n" -eq 5 ]; }
backfilled() { same "$(sql "$A" postgres -c "select count(*) from public.jobs where status <> 'uploading' and submitted_at is null")" 0; }
test_pass() { sql "$1" postgres < "$SB/$2" | tail -1 | grep -qx 'PASS|0'; }

D3="$(schema "$A")"
C2="$(checksum "$A")"
check "0005 적용(기존 데이터 있는 상태)" mig "$A" migrations/0005_jobs_daily_limit_submitted_at.sql
D4="$(schema "$A")"
check "0005 재실행 거부" expect_fail mig "$A" migrations/0005_jobs_daily_limit_submitted_at.sql
check "0005 재실행 실패 뒤 스키마 변화 없음" same_schema "$(schema "$A")" "$D4"
check "0005 데이터 보존: 기존 checksum 동일" same "$(checksum "$A")" "$C2"
check "0005 백필: 제출된 기존 행 submitted_at 채움" backfilled
check "0005_verify 전부 ok" all_ok "$A" tests/0005_verify.sql
check "0005_test PASS(한도·날짜 경계·재시도·늦은 제출·대기·권한)" test_pass "$A" tests/0005_test.sql
check "회귀: 0003_0004_verify 전부 ok" all_ok "$A" tests/0003_0004_verify.sql
check "회귀: 0001_jobs_verify 8/8" all_ok "$A" tests/0001_jobs_verify.sql
check "회귀: 0001_jobs_rls_test PASS" rls_pass "$A" tests/0001_jobs_rls_test.sql
check "회귀: 0003_0004_rls_test PASS" rls_pass "$A" tests/0003_0004_rls_test.sql
sql "$A" postgres -c "insert into auth.users (id, aud, role, email) values ('$RACE_USER', 'authenticated', 'authenticated', 'race@test.invalid')" >/dev/null
check "경쟁 재현: 옛 count→insert 는 동시 20건에 한도 5 초과" race_old_exceeds
echo "      옛 방식 생성 $(cat "$WORK/race_old" 2>/dev/null) 건 / 한도 5"
sql "$A" postgres -c "delete from public.jobs where user_id = '$RACE_USER'" >/dev/null
check "동시 20건: lavcca_create_job 은 정확히 5건" race_new_exact
echo "      새 방식 생성 $(cat "$WORK/race_new" 2>/dev/null) 건 / 한도 5"
sql "$A" postgres -c "delete from public.jobs where user_id = '$RACE_USER'; delete from auth.users where id = '$RACE_USER'" >/dev/null
check "0005 테스트 뒤 checksum 동일" same "$(checksum "$A")" "$C2"
check "0005 되돌리기 적용" mig "$A" rollback/0005_jobs_daily_limit_submitted_at_down.sql
check "0005 되돌리기 뒤 스키마 = 0005 전" same_schema "$(schema "$A")" "$D3"
check "0005 되돌리기 뒤 checksum 동일" same "$(checksum "$A")" "$C2"
check "0005 재적용" mig "$A" migrations/0005_jobs_daily_limit_submitted_at.sql
check "0005 재적용 스키마 = 첫 적용" same_schema "$(schema "$A")" "$D4"

# ── 5c. 0006: 실행 시도 식별자 ────────────────────────────────────────────
D5="$(schema "$A")"
C3="$(checksum "$A")"
check "0006 적용(기존 데이터 있는 상태)" mig "$A" migrations/0006_jobs_attempt_id.sql
D6="$(schema "$A")"
check "0006 재실행 거부" expect_fail mig "$A" migrations/0006_jobs_attempt_id.sql
check "0006 데이터 보존: 기존 checksum 동일" same "$(checksum "$A")" "$C3"
check "0006_verify 전부 ok" all_ok "$A" tests/0006_verify.sql
check "0006_test PASS(시도 소유권 조건부 갱신·권한)" test_pass "$A" tests/0006_test.sql
check "회귀: 0005_verify 전부 ok" all_ok "$A" tests/0005_verify.sql
check "회귀: 0005_test PASS" test_pass "$A" tests/0005_test.sql
check "회귀: 0001_jobs_verify 8/8" all_ok "$A" tests/0001_jobs_verify.sql
check "회귀: 0001_jobs_rls_test PASS" rls_pass "$A" tests/0001_jobs_rls_test.sql
check "0006 되돌리기 적용" mig "$A" rollback/0006_jobs_attempt_id_down.sql
check "0006 되돌리기 뒤 스키마 = 0006 전" same_schema "$(schema "$A")" "$D5"
check "0006 되돌리기 뒤 checksum 동일" same "$(checksum "$A")" "$C3"
check "0006 재적용" mig "$A" migrations/0006_jobs_attempt_id.sql
check "0006 재적용 스키마 = 첫 적용" same_schema "$(schema "$A")" "$D6"

# ── 5d. 0009: 내부 팀원(AWS SSO) 신원·작업 소유권 (0007·0008 과 무관 — 0006 위에 바로) ──────────
internal_job_blocks_rollback() {
  sql "$A" postgres -c "insert into public.jobs (id, owner_principal, status, input_key) values ('t9_keep', 'jihu', 'uploading', 'internal/jihu/t9_keep/a.mp4')" >/dev/null || return 1
  expect_fail mig "$A" rollback/0009_internal_principals_down.sql >/dev/null 2>&1 || return 1
  sql "$A" postgres -c "delete from public.jobs where id = 't9_keep'" >/dev/null
}
D7="$(schema "$A")"
C4="$(checksum "$A")"
check "0009 적용(기존 데이터 있는 상태)" mig "$A" migrations/0009_internal_principals.sql
D8="$(schema "$A")"
check "0009 재실행 거부" expect_fail mig "$A" migrations/0009_internal_principals.sql
check "0009 데이터 보존: 기존 checksum 동일" same "$(checksum "$A")" "$C4"
check "0009_verify 전부 ok" all_ok "$A" tests/0009_verify.sql
check "0009_verify_post_apply ok(적용 직후: 기존 jobs 전부 고객 소유)" all_ok "$A" tests/0009_verify_post_apply.sql
# 검출력: 상시 점검은 내부 작업이 있어도 ok, 적용 직후 점검은 FAIL, 상시 점검은 소유자 둘 다 없는 행(NOT VALID 우회)을 FAIL
verify_split_power() {
  sql "$A" postgres -c "insert into public.jobs (id, owner_principal, status, input_key) values ('t9_split', 'jihu', 'uploading', 'internal/jihu/t9_split/a.mp4')" >/dev/null || return 1
  all_ok "$A" tests/0009_verify.sql || { echo "상시 점검이 내부 작업을 FAIL 로 봄"; return 1; }
  expect_fail all_ok "$A" tests/0009_verify_post_apply.sql >/dev/null || return 1
  sql "$A" postgres -c "delete from public.jobs where id = 't9_split'" >/dev/null || return 1
  sql "$A" postgres -c "alter table public.jobs drop constraint jobs_exactly_one_owner" -c "alter table public.jobs add constraint jobs_exactly_one_owner check ((user_id is null) <> (owner_principal is null)) not valid" >/dev/null || return 1
  expect_fail all_ok "$A" tests/0009_verify.sql >/dev/null || { echo "NOT VALID 검사를 못 잡음"; return 1; }
  sql "$A" postgres -c "alter table public.jobs validate constraint jobs_exactly_one_owner" >/dev/null || return 1
  all_ok "$A" tests/0009_verify.sql
}
check "0009 점검 분리 검출력(내부 작업·NOT VALID)" verify_split_power
check "0009_test PASS(소유자 하나·FK·고객 RLS·권한)" test_pass "$A" tests/0009_test.sql
check "회귀: 0006_test PASS" test_pass "$A" tests/0006_test.sql
check "회귀: 0005_test PASS(고객 작업 생성·일일 한도)" test_pass "$A" tests/0005_test.sql
check "회귀: 0001_jobs_verify 8/8" all_ok "$A" tests/0001_jobs_verify.sql
check "회귀: 0001_jobs_rls_test PASS" rls_pass "$A" tests/0001_jobs_rls_test.sql
check "0009 되돌리기: 내부 작업 있으면 거부" internal_job_blocks_rollback
check "0009 되돌리기 적용" mig "$A" rollback/0009_internal_principals_down.sql
check "0009 되돌리기 뒤 스키마 = 0009 전" same_schema "$(schema "$A")" "$D7"
check "0009 되돌리기 뒤 checksum 동일" same "$(checksum "$A")" "$C4"
check "0009 재적용" mig "$A" migrations/0009_internal_principals.sql
check "0009 재적용 스키마 = 첫 적용" same_schema "$(schema "$A")" "$D8"

# ── 6. 백업 → 새 DB 복원 ─────────────────────────────────────────────
sql "$A" postgres < "$HERE/0003_0004_rls_test.sql" >/dev/null   # (ROLLBACK 이라 남는 것 없음)
sql "$A" postgres -c "insert into public.dataset_versions (dataset_family, version, manifest_uri, manifest_sha256) values ('casedb', '2026.11.0', 's3://bkt/m', repeat('a', 64))" >/dev/null
C1="$(checksum "$A")"
check "백업: pg_dump(auth.users 데이터 + public 전체)" bash -c "
  docker exec $A pg_dump -U supabase_admin -h localhost -d postgres -a -t auth.users > '$WORK/users.sql' &&
  docker exec $A pg_dump -U supabase_admin -h localhost -d postgres -n public | grep -vx 'CREATE SCHEMA public;' > '$WORK/public.sql'"
start "$B"
# 복원 대상은 호스팅 프로젝트처럼 GoTrue auth.uid() 만 갖춘 빈 DB(픽스처의 \connect 앞부분)
sed '/^\\connect/,$d' "$HERE/dev_state_fixture.sql" | sql "$B" supabase_admin >/dev/null
check "복원: 새 컨테이너에 적용" bash -c "
  docker exec -i $B psql -U supabase_admin -h localhost -d postgres -X -q -v ON_ERROR_STOP=1 -1 < '$WORK/users.sql' &&
  docker exec -i $B psql -U supabase_admin -h localhost -d postgres -X -q -v ON_ERROR_STOP=1 -1 < '$WORK/public.sql'"
check "복원 직후: 대상 기본 권한이 붙어 검증 실패(재현)" expect_fail all_ok "$B" tests/0001_jobs_verify.sql
# 0017 전 백업(표식 없음): 확인 없이 돌리면 고객 jobs·copyright_matches 조회를 막는다(I4 fail closed) → PM 확인 줄을 붙여 0001 상태로
pr_confirmed() { { echo "select set_config('lavcca.restore_without_0017', 'confirmed', true);"; cat "$SB/rollback/post_restore.sql"; } | sql "$B" postgres -1; }
check "복원: post_restore(확인 없음) 적용" mig "$B" rollback/post_restore.sql
check "복원: 0017 표식 없음 → 고객 jobs·copyright_matches 조회 막음(fail closed)" same "$(sql "$B" postgres -c "select has_table_privilege('authenticated', 'public.jobs', 'SELECT') or has_table_privilege('authenticated', 'public.copyright_matches', 'SELECT')")" f
check "복원: fail closed 상태는 0001_jobs_verify 실패(서비스 재개 금지)" expect_fail all_ok "$B" tests/0001_jobs_verify.sql
check "복원: post_restore + PM 확인(0017 전 백업)" pr_confirmed
check "복원: post_restore + PM 확인 재실행(멱등)" pr_confirmed
check "복원: 기존 데이터 checksum 동일" same "$(checksum "$B")" "$C1"
check "복원: 새 테이블 행 수 동일" same "$(sql "$B" postgres -c 'select count(*) from public.dataset_versions')" 1
# 기본 권한(ALTER DEFAULT PRIVILEGES)은 프로젝트 설정이라 대상 것을 따른다 — 그 줄만 빼고 비교
# 트리거 함수 5개의 service_role 실행 권한도 뺀다: 원본(이 하네스)은 이미지 기본 권한 때문에 트리거 함수에도 service_role EXECUTE 가 남지만,
#   post_restore 는 dev 와 같은 허용 목록으로 맞춘다 → 그 부분은 아래 fn_acl_verify 가 함수·역할별로 정확히 판정한다
NOCMP='^ALTER DEFAULT PRIVILEGES|^GRANT ALL ON FUNCTION public\.(rls_auto_enable|lavcca_immutable_columns|lavcca_model_status_log|lavcca_jobs_version_guard|lavcca_jobs_submitted_at)\(\) TO service_role;$'
check "복원: 스키마 동일(기본 권한 설정·트리거 함수의 service_role 실행 권한 제외)" same_schema "$(schema "$B" | grep -vE "$NOCMP")" "$(schema "$A" | grep -vE "$NOCMP")"
check "복원: 함수 실행 권한 = 허용 목록(fn_acl_verify)" all_ok "$B" tests/fn_acl_verify.sql
check "복원: 0003_0004_verify 전부 ok(이벤트 트리거 포함)" all_ok "$B" tests/0003_0004_verify.sql
check "복원: 0001_jobs_verify 8/8" all_ok "$B" tests/0001_jobs_verify.sql
check "복원: 0001_jobs_rls_test PASS" rls_pass "$B" tests/0001_jobs_rls_test.sql
check "복원: 0003_0004_rls_test PASS" rls_pass "$B" tests/0003_0004_rls_test.sql
check "복원: 0005_verify 전부 ok(함수 실행 권한 포함)" all_ok "$B" tests/0005_verify.sql
check "복원: 0005_test PASS" test_pass "$B" tests/0005_test.sql
check "복원: 0006_verify 전부 ok" all_ok "$B" tests/0006_verify.sql
check "복원: 0006_test PASS" test_pass "$B" tests/0006_test.sql
check "복원: 0009_verify 전부 ok(internal_principals 권한 포함)" all_ok "$B" tests/0009_verify.sql
check "복원: 0009_test PASS" test_pass "$B" tests/0009_test.sql

echo "결과: PASS $pass / FAIL $fail / SKIP 0"
[ "$fail" -eq 0 ]
