#!/usr/bin/env bash
# run_isolated_0010.sh — 0010(내부 작업 생성·1인 일일 한도)을 dev 와 같은 상태(0001~0007·0009 + 기존 데이터) 위에서 검증한다.
#   일회용 supabase/postgres 컨테이너 1개. 원격 DB 접속 없음. Docker 필요.
#   bash infra/supabase/tests/run_isolated_0010.sh
# 0007_test 는 run_isolated_0007_0009.sh 와 같은 이유(PG16+ ADMIN 멤버십)로 supabase_admin 으로 돌린다.
set -uo pipefail

IMAGE="${PG_IMAGE:-supabase/postgres:17.12.0.005}"
HERE="$(cd "$(dirname "$0")" && pwd)"
SB="$(dirname "$HERE")"
A="lavcca-sb0010-$$"
pass=0; fail=0

WORK="$(mktemp -d)"
trap 'docker rm -f "$A" >/dev/null 2>&1; rm -rf "$WORK"' EXIT

docker run -d --name "$A" -e POSTGRES_PASSWORD="test-$$" "$IMAGE" >/dev/null || exit 2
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
test_pass() { sql "${2:-postgres}" < "$SB/$1" | tail -1 | grep -qx 'PASS|0'; }
rls_pass() { sql postgres < "$SB/$1" | tail -1 | grep -qx 'PASS|0|0'; }
same() { [ "$1" = "$2" ] || { echo "다름: $1 != $2"; return 1; }; }
checksum() { sql postgres -c "select md5(coalesce(string_agg(row(id, user_id, owner_principal, status, input_key)::text, ',' order by id), '')) from public.jobs"; }
schema() { docker exec "$A" pg_dump -U supabase_admin -h localhost -d postgres -s -n public | grep -Ev '^(--|\\(un)?restrict )'; }

base() {   # dev 현재 상태: 0001~0006 + 기존 데이터 + 0007 + 0009
  sql supabase_admin < "$HERE/dev_state_fixture.sql" >/dev/null &&
  for m in 0001_jobs 0002_service_role_grants; do mig "migrations/$m.sql" || return 1; done &&
  sql postgres < "$HERE/seed_existing_data.sql" >/dev/null &&
  for m in 0003_rls_auto_enable_revoke 0004_versions_agent_runs 0005_jobs_daily_limit_submitted_at 0006_jobs_attempt_id \
           0007_data_team_roles 0009_internal_principals; do
    mig "migrations/$m.sql" || return 1; done
}

# 같은 팀원의 생성 20건을 동시에 → 정확히 3건. 다른 팀원은 영향 없음. 끝나면 지운다(postgres 로)
race_exact() {
  local pids=() i n
  for i in $(seq 1 20); do
    sql postgres -c "set role service_role" \
      -c "select public.lavcca_create_internal_job('race10_$i', 'jihu', 'uploads/race10_$i/a.mp4', 'a.mp4', true)" >/dev/null &
    pids+=($!)
  done
  for i in "${pids[@]}"; do wait "$i" || return 1; done
  n="$(sql postgres -c "select count(*) from public.jobs where id like 'race10\_%' and owner_principal = 'jihu'")"
  same "$n" 3 || return 1
  same "$(sql postgres -c "set role service_role" -c "select public.lavcca_create_internal_job('race10_g', 'gyuntak', 'uploads/race10_g/a.mp4', 'a.mp4', true)")" t || return 1
  sql postgres -c "delete from public.jobs where id like 'race10\_%'" >/dev/null
}

# 직렬화를 타이밍 운에 맡기지 않고 본다: 이미 2건인 팀원으로 A 가 3건째를 만든 뒤 커밋 전에 멈춰 있는 동안
# B 가 같은 팀원으로 생성 → 잠금이 있으면 B 는 기다리다 statement_timeout, 잠금이 없으면 B 가 바로 4건째(true)를 만든다.
# A 커밋 뒤 B 를 다시 부르면 false, 최종 3건.
race_serialized() {
  local apid out n
  sql postgres -c "insert into public.internal_principals (principal_id, sso_username, permission_sets) values ('race10s', 'Race10S', array['Data'])" \
    -c "insert into public.jobs (id, owner_principal, status, input_key) select 'race10s_' || g, 'race10s', 'ok', 'uploads/race10s_' || g || '/a.mp4' from generate_series(1, 2) g" \
    >/dev/null || return 1
  sql postgres -c "set application_name = 'race10_a'" -c "begin" -c "set local role service_role" \
    -c "select public.lavcca_create_internal_job('race10s_a', 'race10s', 'uploads/race10s_a/a.mp4', 'a.mp4', true)" \
    -c "select pg_sleep(6)" -c "commit" >/dev/null &
  apid=$!
  for _ in $(seq 1 50); do   # A 가 행을 넣었다(jobs 에 RowExclusiveLock) = 3건째를 만들고 커밋 전
    [ "$(sql postgres -c "select count(*) from pg_locks l join pg_stat_activity a using (pid)
          where a.application_name = 'race10_a' and l.relation = 'public.jobs'::regclass and l.mode = 'RowExclusiveLock' and l.granted")" = 1 ] && break
    sleep 0.1
  done
  out="$(sql postgres -c "set statement_timeout = '1500ms'" -c "set role service_role" \
           -c "select public.lavcca_create_internal_job('race10s_b', 'race10s', 'uploads/race10s_b/a.mp4', 'a.mp4', true)" 2>&1)"
  case "$out" in *"statement timeout"*) ;; *) echo "B 가 기다리지 않음(잠금 없음): $out"; wait "$apid"; return 1 ;; esac
  wait "$apid" || return 1
  same "$(sql postgres -c "set role service_role" -c "select public.lavcca_create_internal_job('race10s_b', 'race10s', 'uploads/race10s_b/a.mp4', 'a.mp4', true)")" f || return 1
  n="$(sql postgres -c "select count(*) from public.jobs where owner_principal = 'race10s'")"
  same "$n" 3 || return 1
  sql postgres -c "delete from public.jobs where owner_principal = 'race10s'" -c "delete from public.internal_principals where principal_id = 'race10s'" >/dev/null
}

echo "이미지 $IMAGE"
check "기준선(dev 상태) 0001~0007·0009 + 기존 데이터" base
C0="$(checksum)"
schema > "$WORK/schema_before.sql"
check "0010 적용" mig migrations/0010_internal_create_job.sql
check "데이터 보존(jobs 행 그대로)" same "$(checksum)" "$C0"
check "0010_verify 전부 ok" all_ok tests/0010_verify.sql
check "0010_test PASS" test_pass tests/0010_test.sql
check "회귀: 0009_verify 전부 ok" all_ok tests/0009_verify.sql
check "회귀: 0009_test PASS" test_pass tests/0009_test.sql
check "회귀: 0001_jobs_rls_test PASS(고객 RLS)" rls_pass tests/0001_jobs_rls_test.sql
check "회귀: 0005_test PASS(고객 작업 생성·한도)" test_pass tests/0005_test.sql
check "회귀: 0006_test PASS" test_pass tests/0006_test.sql
check "회귀: 0007_test PASS(supabase_admin)" test_pass tests/0007_test.sql supabase_admin
check "동시 20건: 같은 팀원은 정확히 3건, 다른 팀원 무관" race_exact
check "직렬화(결정적): 커밋 전 3건째가 있으면 다음 생성은 기다림 → 커밋 뒤 false" race_serialized
check "재실행 거부(가드)" expect_fail mig migrations/0010_internal_create_job.sql
check "되돌리기" mig rollback/0010_internal_create_job_down.sql
same_schema() { schema > "$WORK/schema_after.sql"; diff "$WORK/schema_before.sql" "$WORK/schema_after.sql" | head -20; cmp -s "$WORK/schema_before.sql" "$WORK/schema_after.sql"; }
check "되돌린 뒤 public 스키마 = 적용 전" same_schema
check "되돌린 뒤 데이터 그대로" same "$(checksum)" "$C0"
check "재적용" mig migrations/0010_internal_create_job.sql
check "재적용 뒤 0010_verify 전부 ok" all_ok tests/0010_verify.sql

echo "결과: PASS $pass / FAIL $fail / SKIP 0"
[ "$fail" -eq 0 ]
