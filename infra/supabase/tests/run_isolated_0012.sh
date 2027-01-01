#!/usr/bin/env bash
# run_isolated_0012.sh — 0012(Sandbox 구분·LLM 계량)를 dev 와 같은 상태(0001~0007·0009~0011 + 기존 데이터) 위에서 검증한다.
#   일회용 supabase/postgres 컨테이너 1개. 원격 DB 접속 없음. Docker 필요.
#   bash infra/supabase/tests/run_isolated_0012.sh
#   MIG0012=<파일> 로 다른 0012 를 넣을 수 있다(변이 시험: gate 의 잠금을 뺀 사본이 동시 상한 검사에서 FAIL 하는지).
set -uo pipefail

IMAGE="${PG_IMAGE:-supabase/postgres:17.12.0.005}"
HERE="$(cd "$(dirname "$0")" && pwd)"
SB="$(dirname "$HERE")"
MIG0012="${MIG0012:-$SB/migrations/0012_sandbox_llm_meter.sql}"
A="lavcca-sb0012-$$"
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
test_pass() { local out; out="$(sql "${2:-postgres}" < "$SB/$1" 2>&1)"; echo "$out" | tail -1 | grep -qx 'PASS|0' || { echo "$out" | tail -5; return 1; }; }
rls_pass() { sql postgres < "$SB/$1" | tail -1 | grep -qx 'PASS|0|0'; }
same() { [ "$1" = "$2" ] || { echo "다름: $1 != $2"; return 1; }; }
checksum() { sql postgres -c "select md5(coalesce(string_agg(row(id, user_id, owner_principal, status, input_key, input_bytes, attempt_id)::text, ',' order by id), '')) from public.jobs"; }
schema() { docker exec "$A" pg_dump -U supabase_admin -h localhost -d postgres -s -n public | grep -Ev '^(--|\\(un)?restrict )'; }
svc() { sql postgres -c "set role service_role" -c "$1"; }
px() { sql supabase_admin -c "set role lavcca_llm_proxy" -c "$1"; }   # Proxy 전용 역할(시험에서만 관리자가 SET ROLE)
cid() { printf '00000000-0000-4000-8000-%012d' "$1"; }
# Sandbox 작업 1건: 생성 → 제출(예약) → claim → bind. <id> <attempt>
mkrun() {
  svc "select public.lavcca_create_sandbox_job('$1', 'jihu', 'internal/jihu/$1/a.mp4', 'a.mp4')" >/dev/null &&
  svc "select public.lavcca_budget_submit('$1', 'jihu', null, 1)" >/dev/null &&
  sql postgres -c "update public.jobs set status = 'running', attempt_id = '$2', started_at = now() where id = '$1'" >/dev/null &&
  same "$(svc "select public.lavcca_budget_bind('$1', '$2')->>'code'")" BOUND
}
cleanup() {   # 원장·계량은 추가 전용이라 시험 행은 컨테이너 안에서만 트리거를 잠시 끄고 지운다(운영 절차 아님)
  sql supabase_admin -c "alter table public.cost_ledger disable trigger cost_ledger_no_truncate" \
    -c "alter table public.llm_calls disable trigger llm_calls_no_truncate" \
    -c "truncate public.cost_ledger, public.llm_calls" \
    -c "alter table public.cost_ledger enable trigger cost_ledger_no_truncate" \
    -c "alter table public.llm_calls enable trigger llm_calls_no_truncate" \
    -c "delete from public.jobs where id like '$1%'" -c "delete from public.control_flags where key like 'hold:%'" >/dev/null
}
codes() { cat "$WORK"/"$1"_* | sort | uniq -c | awk '{print $2 "=" $1}' | paste -sd,; }

base() {   # dev 현재 상태: 0001~0006 + 기존 데이터 + 0007 + 0009 + 0010 + 0011
  sql supabase_admin < "$HERE/dev_state_fixture.sql" >/dev/null &&
  for m in 0001_jobs 0002_service_role_grants; do mig "migrations/$m.sql" || return 1; done &&
  sql postgres < "$HERE/seed_existing_data.sql" >/dev/null &&
  for m in 0003_rls_auto_enable_revoke 0004_versions_agent_runs 0005_jobs_daily_limit_submitted_at 0006_jobs_attempt_id \
           0007_data_team_roles 0009_internal_principals 0010_internal_create_job 0011_cost_ledger; do
    mig "migrations/$m.sql" || return 1; done
}

# 같은 call_id 를 10번 동시에 → GRANTED 1·DUPLICATE 9, 계량 1행(두 번째 Gemini 호출 없음)
race_dup() {
  local pids=() i a='bbbbbbbb-0000-4000-8000-000000000001' c; c="$(cid 1)"
  mkrun r12d_1 "$a" || return 1
  for i in $(seq 1 10); do px "select public.lavcca_llm_gate('r12d_1', '$a', '$c', 'gemini-2.5-pro', 0.1)->>'code'" > "$WORK/dup_$i" & pids+=($!); done
  for i in "${pids[@]}"; do wait "$i" || return 1; done
  same "$(codes dup)" "DUPLICATE=9,GRANTED=1" || return 1
  same "$(sql postgres -c "select count(*) from public.llm_calls")" 1 || return 1
  cleanup r12d_
}

# 다른 call_id 20개 동시(각 0.1) → 동시 호출 상한 4: GRANTED 4·TOO_MANY_INFLIGHT 16
race_inflight() {
  local pids=() i a='bbbbbbbb-0000-4000-8000-000000000002'
  mkrun r12i_1 "$a" || return 1
  for i in $(seq 1 20); do px "select public.lavcca_llm_gate('r12i_1', '$a', '$(cid "$i")', 'gemini-2.5-pro', 0.1)->>'code'" > "$WORK/inf_$i" & pids+=($!); done
  for i in "${pids[@]}"; do wait "$i" || return 1; done
  same "$(codes inf)" "GRANTED=4,TOO_MANY_INFLIGHT=16" || return 1
  cleanup r12i_
}

# 다른 call_id 10개 동시(각 0.3) → LLM 상한 0.89433: GRANTED 2(0.6)·LLM_BUDGET_EXCEEDED 8. 잠금이 없으면 3건 이상 통과
race_cap() {
  local pids=() i a='bbbbbbbb-0000-4000-8000-000000000003'
  mkrun r12c_1 "$a" || return 1
  for i in $(seq 1 10); do px "select public.lavcca_llm_gate('r12c_1', '$a', '$(cid "$i")', 'gemini-2.5-pro', 0.3)->>'code'" > "$WORK/cap_$i" & pids+=($!); done
  for i in "${pids[@]}"; do wait "$i" || return 1; done
  same "$(codes cap)" "GRANTED=2,LLM_BUDGET_EXCEEDED=8" || return 1
  same "$(sql postgres -c "select sum(max_usd) from public.llm_calls")" 0.600000 || return 1
  cleanup r12c_
}

# 정산과 gate 가 동시에 와도: 정산의 LLM 몫 = 정산 뒤 남은 계량 합계(정산 뒤 허용된 호출이 없다)
race_settle_gate() {
  local pids=() i a='bbbbbbbb-0000-4000-8000-000000000004'
  mkrun r12s_1 "$a" || return 1
  for i in $(seq 1 8); do
    px "select public.lavcca_llm_gate('r12s_1', '$a', '$(cid "$i")', 'gemini-2.5-pro', 0.05)->>'code'" > "$WORK/sg_$i" & pids+=($!)
    [ "$i" = 3 ] && { svc "select public.lavcca_sandbox_settle('r12s_1', '$a', 60, null)->>'code'" > "$WORK/sgs" & pids+=($!); }
  done
  for i in "${pids[@]}"; do wait "$i" || return 1; done
  same "$(cat "$WORK/sgs")" SETTLED || return 1
  same "$(sql postgres -c "select (detail->>'llm_usd')::numeric = (select coalesce(sum(max_usd), 0) from public.llm_calls)
                           from public.cost_ledger where job_id = 'r12s_1' and kind = 'settle'")" t || return 1
  same "$(sql postgres -c "select count(*) from public.llm_calls c join public.cost_ledger l on l.job_id = c.job_id and l.kind = 'settle'
                           where c.xmin::text::bigint > l.xmin::text::bigint")" 0 || return 1
  cleanup r12s_
}

# 공용 격리: 0012 뒤에도 공용 작업·0011 경로가 바뀌지 않는다(공용 Lambda 가 lane 을 몰라도 같은 결과)
public_unchanged() {
  local a='bbbbbbbb-0000-4000-8000-000000000005'
  svc "select public.lavcca_create_internal_job('r12p_1', 'minkyu', 'uploads/r12p_1/a.mp4', 'a.mp4', false)" >/dev/null || return 1
  same "$(sql postgres -c "select lane from public.jobs where id = 'r12p_1'")" public || return 1
  svc "select public.lavcca_budget_submit('r12p_1', 'minkyu', null, 1)" >/dev/null || return 1
  sql postgres -c "update public.jobs set status = 'running', attempt_id = '$a', started_at = now() where id = 'r12p_1'" >/dev/null
  same "$(svc "select public.lavcca_budget_bind('r12p_1', '$a')->>'code'")" BOUND || return 1
  same "$(px "select public.lavcca_llm_gate('r12p_1', '$a', '$(cid 1)', 'gemini-2.5-pro', 0.1)->>'code'")" NOT_CURRENT_ATTEMPT || return 1
  same "$(svc "select public.lavcca_budget_settle('r12p_1', '$a', 60, 0.01, null)->>'code'")" SETTLED || return 1
  same "$(sql postgres -c "select detail->>'llm_source' from public.cost_ledger where job_id = 'r12p_1' and kind = 'settle'")" engine_estimate || return 1
  cleanup r12p_
}

echo "이미지 $IMAGE / 0012=$(basename "$MIG0012") sha256=$(sha256sum "$MIG0012" | cut -c1-16)"
check "기준선(dev 상태) 0001~0007·0009~0011 + 기존 데이터" base
C0="$(checksum)"
schema > "$WORK/schema_before.sql"
check "0012 적용" sql postgres -1 < "$MIG0012"
check "데이터 보존(jobs 행 그대로)" same "$(checksum)" "$C0"
check "기존 행 전부 lane=public" same "$(sql postgres -c "select count(*) from public.jobs where lane <> 'public'")" 0
check "0012_verify 전부 ok" all_ok tests/0012_verify.sql
check "0012_test PASS(한도 분리·소유권·중복·동시·상한·중단·추가 전용·정산·상태 중계·토큰 즉시 무효·Proxy 역할 최소 권한)" test_pass tests/0012_test.sql supabase_admin
check "계량 비어 있음(테스트는 ROLLBACK)" same "$(sql postgres -c "select count(*) from public.llm_calls")" 0
check "회귀: 0011_verify 전부 ok" all_ok tests/0011_verify.sql
check "회귀: 0011_test PASS" test_pass tests/0011_test.sql
check "회귀: 0010_verify 전부 ok" all_ok tests/0010_verify.sql
check "회귀: 0010_test PASS(공용 1인 3건)" test_pass tests/0010_test.sql
check "회귀: 0009_verify 전부 ok" all_ok tests/0009_verify.sql
check "회귀: 0009_test PASS" test_pass tests/0009_test.sql
check "회귀: 0001_jobs_rls_test PASS(고객 RLS)" rls_pass tests/0001_jobs_rls_test.sql
check "회귀: 0005_test PASS(고객 작업 생성·한도)" test_pass tests/0005_test.sql
check "회귀: 0006_test PASS" test_pass tests/0006_test.sql
check "회귀: 0007_test PASS(supabase_admin)" test_pass tests/0007_test.sql supabase_admin
check "같은 call_id 동시 10번: GRANTED 1·DUPLICATE 9·계량 1행" race_dup
check "다른 호출 동시 20건: 동시 상한 4" race_inflight
check "동시 10건 × 0.3: LLM 상한 0.89433 안에서 정확히 2건" race_cap
check "정산 × gate 동시: 정산 뒤 허용된 호출 없음·정산 LLM = 계량 합계" race_settle_gate
check "공용 격리: 공용 작업은 Proxy 불가·0011 정산 그대로" public_unchanged
# 실제 드라이버(pg8000)로 Proxy DB 클라이언트를 lavcca_llm_proxy 로그인으로(시험 컨테이너에서만 LOGIN·암호를 준다).
#   PROXY_PY=<pg8000 이 있는 python> 이 없으면 SKIP
proxy_db() {
  local a='bbbbbbbb-0000-4000-8000-000000000007' port pw="px-$$-test"
  mkrun r12x_1 "$a" || return 1
  sql supabase_admin -c "alter role lavcca_llm_proxy login password '$pw'" >/dev/null || return 1
  port="$(docker port "$A" 5432/tcp | head -1 | sed 's/.*://')"
  "$PROXY_PY" "$HERE/proxy_db_smoke.py" 127.0.0.1 "$port" "$pw" r12x_1 "$a" || return 1
  sql supabase_admin -c "alter role lavcca_llm_proxy nologin password null" >/dev/null
  cleanup r12x_
}
if [ -n "${PROXY_PY:-}" ]; then check "Proxy DB 클라이언트(pg8000, lavcca_llm_proxy 로그인): 함수 5개만·직접 접근 42501" proxy_db
else echo "SKIP  Proxy DB 클라이언트(PROXY_PY 없음)"; fi
check "재실행 거부(가드)" expect_fail sql postgres -1 < "$MIG0012"
mkrun r12k_1 'bbbbbbbb-0000-4000-8000-000000000006' >/dev/null
check "되돌리기 거부(Sandbox 작업이 있으면 — 증적 보존)" expect_fail mig rollback/0012_sandbox_llm_meter_down.sql
cleanup r12k_
check "되돌리기" mig rollback/0012_sandbox_llm_meter_down.sql
same_schema() { schema > "$WORK/schema_after.sql"; diff "$WORK/schema_before.sql" "$WORK/schema_after.sql" | head -20; cmp -s "$WORK/schema_before.sql" "$WORK/schema_after.sql"; }
check "되돌린 뒤 public 스키마 = 적용 전" same_schema
check "되돌린 뒤 데이터 그대로" same "$(checksum)" "$C0"
check "재적용" sql postgres -1 < "$MIG0012"
check "재적용 뒤 0012_verify 전부 ok" all_ok tests/0012_verify.sql

echo "결과: PASS $pass / FAIL $fail"
[ "$fail" -eq 0 ]
