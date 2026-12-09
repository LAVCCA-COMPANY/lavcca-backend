#!/usr/bin/env bash
# run_isolated_0013.sh — 0013(jobs.risk_genre)을 dev 와 같은 상태(0001~0007·0009~0012 + 기존 데이터) 위에서 검증한다.
#   일회용 supabase/postgres 컨테이너 1개. 원격 DB 접속 없음. Docker 필요.   bash infra/supabase/tests/run_isolated_0013.sh
set -uo pipefail

IMAGE="${PG_IMAGE:-supabase/postgres:17.12.0.005}"
HERE="$(cd "$(dirname "$0")" && pwd)"
SB="$(dirname "$HERE")"
A="lavcca-sb0013-$$"
pass=0; fail=0
WORK="$(mktemp -d)"
trap 'docker rm -f "$A" >/dev/null 2>&1; rm -rf "$WORK"' EXIT

docker run -d --name "$A" -p 127.0.0.1::5432 -e POSTGRES_PASSWORD="test-$$" "$IMAGE" >/dev/null || exit 2
for _ in $(seq 1 90); do
  docker exec "$A" psql -U supabase_admin -h localhost -d postgres -Atqc "select to_regprocedure('auth.uid()') is not null" 2>/dev/null | grep -qx t && break
  sleep 2
done
sql() { local r="$1"; shift; docker exec -i "$A" psql -U "$r" -h localhost -d postgres -X -q -At -v ON_ERROR_STOP=1 "$@"; }
mig() { sql postgres -1 < "$SB/$1"; }
check() {
  local name="$1"; shift
  if out="$("$@" 2>&1)"; then echo "PASS  $name"; pass=$((pass + 1))
  else echo "FAIL  $name"; echo "$out" | tail -8 | sed 's/^/      /'; fail=$((fail + 1)); fi
}
expect_fail() { if "$@" >/dev/null 2>&1; then echo "성공하면 안 됨"; return 1; fi; return 0; }
all_ok() { local out; out="$(sql postgres < "$SB/$1")" || { echo "$out"; return 1; }
           echo "$out" | awk -F'|' '$2 != "t" { bad = 1; print "  not ok: " $0 } END { exit bad }'; }
same() { [ "$1" = "$2" ] || { echo "다름: $1 != $2"; return 1; }; }
checksum() { sql postgres -c "select md5(coalesce(string_agg(row(id, user_id, owner_principal, lane, status, input_key, input_bytes, attempt_id)::text, ',' order by id), '')) from public.jobs"; }
schema() { docker exec "$A" pg_dump -U supabase_admin -h localhost -d postgres -s -n public | grep -Ev '^(--|\\(un)?restrict )'; }
svc() { sql postgres -c "set role service_role" -c "$1"; }
as_user() { sql postgres -c "set role authenticated" -c "select set_config('request.jwt.claims', '{\"sub\":\"$1\",\"role\":\"authenticated\"}', false)" -c "$2"; }
C1=00000000-0000-4000-8000-0000000000c1

base() {
  sql supabase_admin < "$HERE/dev_state_fixture.sql" >/dev/null &&
  for m in 0001_jobs 0002_service_role_grants; do mig "migrations/$m.sql" || return 1; done &&
  sql postgres < "$HERE/seed_existing_data.sql" >/dev/null &&
  for m in 0003_rls_auto_enable_revoke 0004_versions_agent_runs 0005_jobs_daily_limit_submitted_at 0006_jobs_attempt_id \
           0007_data_team_roles 0009_internal_principals 0010_internal_create_job 0011_cost_ledger 0012_sandbox_llm_meter; do
    mig "migrations/$m.sql" || return 1; done &&
  svc "select public.lavcca_create_sandbox_job('s13', 'jihu', 'internal/jihu/s13/a.mp4', 'a.mp4')" >/dev/null
}
check "기준 상태(0001~0012 + 기존 데이터 + sandbox 작업 1)" base
C0="$(checksum)"; N0="$(sql postgres -c "select count(*) from public.jobs")"
C0_WO="$(sql postgres -c "select md5(coalesce(string_agg(row(id, user_id, owner_principal, lane, status, input_key, input_bytes, attempt_id)::text, ',' order by id), '')) from public.jobs where id <> 's13'")"
schema > "$WORK/schema_before.sql"

check "0013 적용(한 트랜잭션)" mig migrations/0013_jobs_risk_genre.sql
check "기존 행 보존(checksum 같음)" same "$(checksum)" "$C0"
check "기존 행 risk_genre 전부 null" same "$(sql postgres -c "select count(*) || ':' || count(risk_genre) from public.jobs")" "$N0:0"
check "컬럼: text, null 허용, 기본값 없음" same "$(sql postgres -c "select data_type || ':' || is_nullable || ':' || coalesce(column_default, '-') from information_schema.columns where table_schema = 'public' and table_name = 'jobs' and column_name = 'risk_genre'")" "text:YES:-"
for g in auto G01 G09 G10 G19 G20; do
  check "허용 $g" svc "update public.jobs set risk_genre = '$g' where id = 's13'"
done
check "허용 null" svc "update public.jobs set risk_genre = null where id = 's13'"
for g in G00 G21 G1 g01 AUTO 'auto ' '' 'G01\n' "G01'; --"; do
  check "거부 '$g'" expect_fail svc "update public.jobs set risk_genre = \$\$$g\$\$ where id = 's13'"
done
check "authenticated 는 risk_genre 를 못 바꾼다(UPDATE 권한 없음)" expect_fail as_user "$C1" "update public.jobs set risk_genre = 'G01'"
check "authenticated 는 본인 행만 본다(RLS 그대로) + 컬럼 읽기" bash -c "
  out=\$(docker exec -i $A psql -U postgres -h localhost -d postgres -X -q -At -v ON_ERROR_STOP=1 \
    -c 'set role authenticated' -c \"select set_config('request.jwt.claims', '{\\\"sub\\\":\\\"$C1\\\",\\\"role\\\":\\\"authenticated\\\"}', false)\" \
    -c \"select count(*) filter (where user_id <> '$C1') || ':' || count(*) from public.jobs where risk_genre is null\") &&
  echo \"\$out\" | tail -1 | grep -Eq '^0:[1-9]'"
check "데이터팀 역할은 jobs 접근 없음(그대로)" same "$(sql postgres -c "select bool_or(has_table_privilege(r, 'public.jobs', 'select') or has_column_privilege(r, 'public.jobs', 'risk_genre', 'select')) from unnest(array['lavcca_data_reader','lavcca_data_writer']) r")" f
check "anon 은 jobs 접근 없음" same "$(sql postgres -c "select has_table_privilege('anon', 'public.jobs', 'select')")" f
check "비용 RPC: 장르가 있는 작업도 예약·queued(0011 그대로)" bash -c "
  docker exec -i $A psql -U postgres -h localhost -d postgres -X -q -At -v ON_ERROR_STOP=1 -c 'set role service_role' \
    -c \"update public.jobs set risk_genre = 'G08' where id = 's13'\" \
    -c \"select public.lavcca_budget_submit('s13', 'jihu', null, 1)->>'ok'\" | tail -1 | grep -qx true"
check "예약 뒤 queued 행에 장르 그대로(api 순서: 예약 → 장르 → 메시지)" same "$(sql postgres -c "select status || ':' || risk_genre from public.jobs where id = 's13'")" "queued:G08"
check "0011_verify 전부 ok" all_ok tests/0011_verify.sql
check "0012_verify 전부 ok" all_ok tests/0012_verify.sql
check "재실행은 사전 확인에서 멈춤" expect_fail mig migrations/0013_jobs_risk_genre.sql
check "rollback 중간 실패 시 아무것도 안 바뀜(한 트랜잭션)" bash -c "
  sed 's/^commit;/select 1\/0;\ncommit;/' '$SB/rollback/0013_jobs_risk_genre_down.sql' | docker exec -i $A psql -U postgres -h localhost -d postgres -X -q -v ON_ERROR_STOP=1 >/dev/null 2>&1;
  [ \"\$(docker exec -i $A psql -U postgres -h localhost -d postgres -Atqc \"select count(*) from pg_constraint where conname = 'jobs_risk_genre_format'\")\" = 1 ]"

# 되돌리기: 시험 작업 행(s13)은 예약이 생겼으니 checksum 비교 전에 원래 상태와 같은 쪽으로 맞추지 않고, s13 을 빼고 비교한다
check "rollback 적용" mig rollback/0013_jobs_risk_genre_down.sql
check "rollback 재실행은 멈춤" expect_fail mig rollback/0013_jobs_risk_genre_down.sql
schema > "$WORK/schema_after.sql"
check "되돌린 뒤 public 스키마 = 적용 전" bash -c "diff '$WORK/schema_before.sql' '$WORK/schema_after.sql' | head -20; cmp -s '$WORK/schema_before.sql' '$WORK/schema_after.sql'"
check "되돌린 뒤 시험 외 행 그대로" same "$(sql postgres -c "select md5(coalesce(string_agg(row(id, user_id, owner_principal, lane, status, input_key, input_bytes, attempt_id)::text, ',' order by id), '')) from public.jobs where id <> 's13'")" "$C0_WO"
check "0013 중간 실패 시 아무것도 안 남음(컬럼만 남지 않는다)" bash -c "
  sed 's/^commit;/select 1\/0;\ncommit;/' '$SB/migrations/0013_jobs_risk_genre.sql' | docker exec -i $A psql -U postgres -h localhost -d postgres -X -q -v ON_ERROR_STOP=1 >/dev/null 2>&1;
  [ \"\$(docker exec -i $A psql -U postgres -h localhost -d postgres -Atqc \"select count(*) from pg_attribute where attrelid = 'public.jobs'::regclass and attname = 'risk_genre' and not attisdropped\")\" = 0 ]"
check "재적용" mig migrations/0013_jobs_risk_genre.sql
check "재적용 뒤 0012_verify 전부 ok" all_ok tests/0012_verify.sql

echo "결과: PASS $pass / FAIL $fail"
[ "$fail" -eq 0 ]
