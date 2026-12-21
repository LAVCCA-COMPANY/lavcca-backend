#!/usr/bin/env bash
# run_isolated_0011.sh — 0011(비용 예약·정산 원장)을 dev 와 같은 상태(0001~0007·0009·0010 + 기존 데이터) 위에서 검증한다.
#   일회용 supabase/postgres 컨테이너 1개(+ 복원 검증용 1개, verify_backup.sh). 원격 DB 접속 없음. Docker 필요.
#   bash infra/supabase/tests/run_isolated_0011.sh
#   MIG0011=<파일> 로 다른 0011 을 넣을 수 있다(변이 시험: 잠금을 뺀 사본이 직렬화 검사에서 FAIL 하는지).
set -uo pipefail

IMAGE="${PG_IMAGE:-supabase/postgres:17.12.0.005}"
HERE="$(cd "$(dirname "$0")" && pwd)"
SB="$(dirname "$HERE")"
MIG0011="${MIG0011:-$SB/migrations/0011_cost_ledger.sql}"
A="lavcca-sb0011-$$"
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
test_pass() { local out; out="$(sql "${2:-postgres}" < "$SB/$1" 2>&1)"; echo "$out" | tail -1 | grep -qx 'PASS|0' || { echo "$out" | tail -5; return 1; }; }
rls_pass() { sql postgres < "$SB/$1" | tail -1 | grep -qx 'PASS|0|0'; }
same() { [ "$1" = "$2" ] || { echo "다름: $1 != $2"; return 1; }; }
checksum() { sql postgres -c "select md5(coalesce(string_agg(row(id, user_id, owner_principal, status, input_key, input_bytes, attempt_id)::text, ',' order by id), '')) from public.jobs"; }
schema() { docker exec "$A" pg_dump -U supabase_admin -h localhost -d postgres -s -n public | grep -Ev '^(--|\\(un)?restrict )'; }
LEDGER_Q="select count(*) || ':' || md5(coalesce(string_agg(row(id, month, pool, bucket, principal_id, user_id, job_id, seq, attempt_id, kind, amount_usd, basis, detail, created_at)::text, ',' order by id), '')) from public.cost_ledger"
svc() { sql postgres -c "set role service_role" -c "$1"; }
mkjobs() {   # mkjobs <접두> <팀원> <개수>: uploading 내부 작업(postgres 로)
  sql postgres -c "insert into public.jobs (id, owner_principal, status, input_key)
    select '$1' || g, '$2', 'uploading', 'uploads/$1' || g || '/a.mp4' from generate_series(1, $3) g" >/dev/null
}
cleanup() {   # 원장은 추가 전용이라 시험 행은 컨테이너 안에서만 TRUNCATE 트리거를 잠시 끄고 지운다(운영 절차 아님)
  sql supabase_admin -c "alter table public.cost_ledger disable trigger cost_ledger_no_truncate" \
    -c "truncate public.cost_ledger" -c "alter table public.cost_ledger enable trigger cost_ledger_no_truncate" \
    -c "delete from public.jobs where id like '$1%'" -c "delete from public.control_flags where key like 'hold:%'" >/dev/null
}

base() {   # dev 현재 상태: 0001~0006 + 기존 데이터 + 0007 + 0009 + 0010
  sql supabase_admin < "$HERE/dev_state_fixture.sql" >/dev/null &&
  for m in 0001_jobs 0002_service_role_grants; do mig "migrations/$m.sql" || return 1; done &&
  sql postgres < "$HERE/seed_existing_data.sql" >/dev/null &&
  for m in 0003_rls_auto_enable_revoke 0004_versions_agent_runs 0005_jobs_daily_limit_submitted_at 0006_jobs_attempt_id \
           0007_data_team_roles 0009_internal_principals 0010_internal_create_job; do
    mig "migrations/$m.sql" || return 1; done
}

# PM 버킷($10)에 다른 작업 20건을 동시에 제출 → 정확히 7건($1.40 × 7 = $9.80) 예약·queued, 나머지는 uploading 그대로
race_bucket() {
  local pids=() i
  mkjobs r11b_ minkyu 20
  for i in $(seq 1 20); do svc "select public.lavcca_budget_submit('r11b_$i', 'minkyu', null, 1)" >/dev/null & pids+=($!); done
  for i in "${pids[@]}"; do wait "$i" || return 1; done
  same "$(sql postgres -c "select count(*) from public.cost_ledger where kind = 'reserve' and bucket = 'pm'")" 7 || return 1
  same "$(sql postgres -c "select count(*) from public.jobs where id like 'r11b\_%' and status = 'queued'")" 7 || return 1
  same "$(sql postgres -c "select sum(amount_usd) from public.cost_ledger where bucket = 'pm'")" 9.800000 || return 1
  cleanup r11b_
}

# 같은 작업을 10번 동시에 제출 → 정확히 1건 RESERVED, 9건 ALREADY_SUBMITTED, 예약 1행, 해제 0행
race_same_job() {
  local pids=() i
  mkjobs r11s_ jihu 1
  for i in $(seq 1 10); do svc "select public.lavcca_budget_submit('r11s_1', 'jihu', null, 1)->>'code'" > "$WORK/sj_$i" & pids+=($!); done
  for i in "${pids[@]}"; do wait "$i" || return 1; done
  same "$(cat "$WORK"/sj_* | sort | uniq -c | awk '{print $2 "=" $1}' | paste -sd,)" "ALREADY_SUBMITTED=9,RESERVED=1" || return 1
  same "$(sql postgres -c "select count(*) filter (where kind = 'reserve') || '/' || count(*) filter (where kind = 'release') from public.cost_ledger")" "1/0" || return 1
  cleanup r11s_
}

# 직렬화를 타이밍 운에 맡기지 않고 본다: PM 버킷에 예약 6건($8.40)인 상태에서 A 가 7건째를 예약하고 커밋 전에 멈춘 동안
# B 가 8건째를 제출 → 잠금이 있으면 B 는 기다리다 statement_timeout, 잠금이 없으면 B 가 바로 RESERVED($11.20, 한도 초과).
# A 커밋 뒤 B 를 다시 부르면 BUDGET_EXCEEDED, 최종 예약 7건.
race_serialized() {
  local apid out
  mkjobs r11z_ minkyu 8
  for i in 1 2 3 4 5 6; do svc "select public.lavcca_budget_submit('r11z_$i', 'minkyu', null, 1)" >/dev/null || return 1; done
  sql postgres -c "set application_name = 'r11_a'" -c "begin" -c "set local role service_role" \
    -c "select public.lavcca_budget_submit('r11z_7', 'minkyu', null, 1)" -c "select pg_sleep(6)" -c "commit" >/dev/null &
  apid=$!
  for _ in $(seq 1 50); do   # A 가 원장 행을 넣었다(cost_ledger 에 RowExclusiveLock) = 7건째 예약, 커밋 전
    [ "$(sql postgres -c "select count(*) from pg_locks l join pg_stat_activity a using (pid)
          where a.application_name = 'r11_a' and l.relation = 'public.cost_ledger'::regclass and l.mode = 'RowExclusiveLock' and l.granted")" = 1 ] && break
    sleep 0.1
  done
  out="$(sql postgres -c "set statement_timeout = '1500ms'" -c "set role service_role" \
           -c "select public.lavcca_budget_submit('r11z_8', 'minkyu', null, 1)->>'code'" 2>&1)"
  case "$out" in *"statement timeout"*) ;; *) echo "B 가 기다리지 않음(잠금 없음): $out"; wait "$apid"; return 1 ;; esac
  wait "$apid" || return 1
  same "$(svc "select public.lavcca_budget_submit('r11z_8', 'minkyu', null, 1)->>'code'")" BUDGET_EXCEEDED || return 1
  same "$(sql postgres -c "select count(*) from public.cost_ledger where kind = 'reserve' and bucket = 'pm'")" 7 || return 1
  cleanup r11z_
}

# 정산과 해제가 동시에 와도(task-stopped 정산 × API 해제) 예약은 정확히 한 번 닫힌다: 묶인 예약은 해제가 거부되고 정산 1행·해제 1행
race_settle_release() {
  local pids=() i a='99999999-9999-4999-8999-999999999999'
  mkjobs r11r_ gyuntak 1
  svc "select public.lavcca_budget_submit('r11r_1', 'gyuntak', null, 1)" >/dev/null || return 1
  sql postgres -c "update public.jobs set status = 'running', attempt_id = '$a', started_at = now() where id = 'r11r_1'" >/dev/null
  svc "select public.lavcca_budget_bind('r11r_1', '$a')" >/dev/null || return 1
  sql postgres -c "update public.jobs set status = 'failed' where id = 'r11r_1'" >/dev/null
  for i in $(seq 1 5); do
    svc "select public.lavcca_budget_settle('r11r_1', '$a', 120, 0.1, null)" >/dev/null & pids+=($!)
    svc "select public.lavcca_budget_release('r11r_1', 'race')" >/dev/null & pids+=($!)
  done
  for i in "${pids[@]}"; do wait "$i" || return 1; done
  same "$(sql postgres -c "select string_agg(kind || '=' || n, ',' order by kind) from (select kind, count(*) n from public.cost_ledger group by kind) s")" \
       "bind=1,release=1,reserve=1,settle=1" || return 1
  cleanup r11r_
}

# 백업·복원: 원장 행이 있는 상태로 덤프 → verify_backup.sh(새 컨테이너, post_restore 포함) → 0011_verify 와 원장 체크섬이 같다
restore_ok() {
  local d="$WORK/bk" t=t
  mkdir -p "$d"
  mkjobs r11k_ jihu 2
  svc "select public.lavcca_budget_submit('r11k_1', 'jihu', null, 1)" >/dev/null || return 1
  svc "select public.lavcca_budget_submit('r11k_2', 'jihu', null, 1)" >/dev/null || return 1
  sql postgres -c "update public.jobs set status = 'failed' where id = 'r11k_2'" >/dev/null
  svc "select public.lavcca_budget_release('r11k_2', 'restore-test')" >/dev/null || return 1
  # 내부 작업 행(queued·failed)을 남긴 채 덤프한다 — 지금 dev 백업과 같은 형태. 0009_verify(상시 점검)는 이 상태를 PASS 로 봐야 한다
  local want; want="$(sql postgres -c "$LEDGER_Q")"
  docker exec "$A" pg_dump -U supabase_admin -h localhost -d postgres -n public > "$d/public-$t.sql" || return 1
  docker exec "$A" pg_dump -U supabase_admin -h localhost -d postgres -a -t auth.users > "$d/users-$t.sql" || return 1
  # 0017 전 상태의 덤프(이 하네스는 0017 을 적용하지 않는다) → PM 확인 경로로 0001 상태 복원
  RESTORE_WITHOUT_0017=confirmed LEDGER_MD5="$want" bash "$HERE/verify_backup.sh" "$d" > "$WORK/restore.log" 2>&1
  local rc=$?
  grep -E '^(PASS|FAIL|원장|결과)|^      ' "$WORK/restore.log" | grep -v '^PASS' | sed 's/^/      /'
  [ "$rc" -eq 0 ] && grep -q '^PASS  0011_verify 전부 ok(복원본)' "$WORK/restore.log" && grep -q '^PASS  0009_verify 전부 ok(복원본)' "$WORK/restore.log" && grep -q '^PASS  원장 체크섬 = 백업 전 값' "$WORK/restore.log" || return 1
  cleanup r11k_
}

echo "이미지 $IMAGE / 0011=$(basename "$MIG0011") sha256=$(sha256sum "$MIG0011" | cut -c1-16)"
check "기준선(dev 상태) 0001~0007·0009·0010 + 기존 데이터" base
C0="$(checksum)"
schema > "$WORK/schema_before.sql"
check "0011 적용" sql postgres -1 < "$MIG0011"
check "데이터 보존(jobs 행 그대로)" same "$(checksum)" "$C0"
check "0011_verify 전부 ok" all_ok tests/0011_verify.sql
check "0011_test PASS(월 경계·중복·재시도·정산 누락·초과·권한)" test_pass tests/0011_test.sql
check "원장 비어 있음(테스트는 ROLLBACK)" same "$(sql postgres -c "select count(*) from public.cost_ledger")" 0
check "회귀: 0010_verify 전부 ok" all_ok tests/0010_verify.sql
check "회귀: 0010_test PASS" test_pass tests/0010_test.sql
check "회귀: 0009_verify 전부 ok" all_ok tests/0009_verify.sql
check "회귀: 0009_test PASS" test_pass tests/0009_test.sql
check "회귀: 0001_jobs_rls_test PASS(고객 RLS)" rls_pass tests/0001_jobs_rls_test.sql
check "회귀: 0005_test PASS(고객 작업 생성·한도)" test_pass tests/0005_test.sql
check "회귀: 0006_test PASS" test_pass tests/0006_test.sql
check "회귀: 0007_test PASS(supabase_admin)" test_pass tests/0007_test.sql supabase_admin
check "동시 20건(PM \$10): 정확히 7건 예약·queued" race_bucket
check "같은 작업 동시 10번: 1건 RESERVED·9건 ALREADY_SUBMITTED·해제 0" race_same_job
check "직렬화(결정적): 커밋 전 7건째가 있으면 8건째는 기다림 → 커밋 뒤 BUDGET_EXCEEDED" race_serialized
check "정산 × 해제 동시: 예약은 한 번만 닫힘(묶인 예약 해제 거부)" race_settle_release
check "백업·복원: verify_backup(post_restore) 후 0011 권한·원장 체크섬 동일" restore_ok
check "재실행 거부(가드)" expect_fail sql postgres -1 < "$MIG0011"
check "되돌리기" mig rollback/0011_cost_ledger_down.sql
same_schema() { schema > "$WORK/schema_after.sql"; diff "$WORK/schema_before.sql" "$WORK/schema_after.sql" | head -20; cmp -s "$WORK/schema_before.sql" "$WORK/schema_after.sql"; }
check "되돌린 뒤 public 스키마 = 적용 전" same_schema
check "되돌린 뒤 데이터 그대로" same "$(checksum)" "$C0"
check "재적용" sql postgres -1 < "$MIG0011"
check "재적용 뒤 0011_verify 전부 ok" all_ok tests/0011_verify.sql

echo "결과: PASS $pass / FAIL $fail / SKIP 0"
[ "$fail" -eq 0 ]
