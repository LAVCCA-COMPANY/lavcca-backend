#!/usr/bin/env bash
# run_isolated_0018.sh — 0018(공용 Proxy 함수·역할)을 dev 와 같은 상태(…0011 + 0012~0016) 위에서 검증한다.
#   일회용 supabase/postgres 컨테이너 1개. 원격 DB 접속·유료 호출 없음. Docker 필요.   bash infra/supabase/tests/run_isolated_0018.sh
HERE0="$(cd "$(dirname "$0")" && pwd)"
eval "$(sed -n '/^set -uo pipefail/,/^echo "이미지/p' "$HERE0/run_isolated_0012.sh" | sed '$d' | sed 's/lavcca-sb0012-/lavcca-sb0018-/')"
A18="$SB/migrations/0018_public_llm_meter.sql"; D18="$SB/rollback/0018_public_llm_meter_down.sql"
c6_busy() { sed "s/assert pg_temp.code(r) = 'LLM_BUDGET_EXCEEDED' and (r->>'spent_usd')::numeric = 0.89, 'c6 초과/assert pg_temp.code(r) = 'LLM_BUDGET_BUSY' and (r->>'spent_usd')::numeric = 0.89, 'c6 초과/" \
              "$SB/tests/0012_test.sql" > "$SB/tests/.0012_test_as_0014.$$.sql"; }
trap 'docker rm -f "$A" >/dev/null 2>&1; rm -rf "$WORK" "$SB/tests/.0012_test_as_0014.$$.sql"' EXIT
ppx() { sql supabase_admin -c "set role lavcca_llm_proxy_public" -c "$1"; }   # 공용 Proxy 역할(시험에서만 관리자가 SET ROLE)
# 공용 작업 1건: 생성 → 제출(예약) → claim → bind. <id> <attempt>
mkpub() {
  svc "select public.lavcca_create_internal_job('$1', 'minkyu', 'uploads/$1/a.mp4', 'a.mp4', false)" >/dev/null &&
  svc "select public.lavcca_budget_submit('$1', 'minkyu', null, 1)" >/dev/null &&
  sql postgres -c "update public.jobs set status = 'running', attempt_id = '$2', started_at = now() where id = '$1'" >/dev/null &&
  same "$(svc "select public.lavcca_budget_bind('$1', '$2')->>'code'")" BOUND
}
# 회귀 묶음(0012·0015 시험) 결과 한 줄 — 0018 전후가 같아야 한다
regress() {
  local r12 r15
  r12="$(sql supabase_admin < "$SB/tests/.0012_test_as_0014.$$.sql" 2>&1 | tail -1)"
  r15="$(sql supabase_admin < "$SB/tests/0015_test.sql" 2>&1 | tail -1)"
  echo "0012:$r12 0015:$r15"
}

fns() { sql postgres -c "select md5(string_agg(pg_get_functiondef(p.oid) || coalesce(p.proacl::text, ''), '|' order by p.oid::regprocedure::text))
  from pg_proc p join pg_namespace n on n.oid = p.pronamespace where n.nspname = 'public' and p.prokind = 'f' and p.proname not like 'lavcca\\_public\\_%'"; }
echo "이미지 $IMAGE / 0018 sha256=$(sha256sum "$A18" | cut -c1-16)"
base >/dev/null && for m in 0012_sandbox_llm_meter 0013_jobs_risk_genre 0014_llm_budget_busy 0015_sandbox_risk_budget 0016_jobs_canceled; do
  mig "migrations/$m.sql" >/dev/null || { echo "준비 실패 $m"; exit 2; }; done
c6_busy
C0="$(checksum)"; schema > "$WORK/schema_before.sql"; R0="$(regress)"; F0="$(fns)"
echo "      0018 전 회귀: $R0"
check "0018 전 회귀 시험 통과(기준선)" same "$R0" "0012:PASS|0 0015:PASS|0"

check "0018 적용(한 트랜잭션)" sql postgres -1 < "$A18"
check "재적용 거부(이미 적용됨)" expect_fail sql postgres -1 < "$A18"
check "기존 행 보존(checksum 같음)" same "$(checksum)" "$C0"
check "기존 함수 정의·권한 무변경(공용 함수 밖 전부 md5 같음)" same "$(fns)" "$F0"
check "Sandbox Proxy 역할 실행 함수 목록 무변경(공용 함수 0개)" same "$(sql postgres -c "
  select string_agg(p.proname, ',' order by p.proname) from pg_proc p join pg_namespace n on n.oid = p.pronamespace
  where n.nspname = 'public' and has_function_privilege('lavcca_llm_proxy', p.oid, 'execute') and p.proname like 'lavcca\_%'")" \
  "lavcca_llm_gate,lavcca_llm_gate_v2,lavcca_llm_record,lavcca_sandbox_add_steps,lavcca_sandbox_authorize,lavcca_sandbox_authorize_v2,lavcca_sandbox_job_update,lavcca_sandbox_set_video_sec"
check "공용 Proxy 역할 실행 함수 = 공용 5개뿐" same "$(sql postgres -c "
  select string_agg(p.proname, ',' order by p.proname) from pg_proc p join pg_namespace n on n.oid = p.pronamespace
  where n.nspname = 'public' and has_function_privilege('lavcca_llm_proxy_public', p.oid, 'execute') and p.proname like 'lavcca\_%'")" \
  "lavcca_public_add_steps,lavcca_public_authorize,lavcca_public_job_update,lavcca_public_llm_gate,lavcca_public_llm_record"
check "공용 Proxy 역할 표 권한 0" same "$(sql postgres -c "
  select count(*) from information_schema.role_table_grants where grantee = 'lavcca_llm_proxy_public'")" 0
check "anon·authenticated 는 공용 함수 실행 불가" same "$(sql postgres -c "
  select count(*) from pg_proc p where p.proname like 'lavcca\_public\_%'
    and (has_function_privilege('anon', p.oid, 'execute') or has_function_privilege('authenticated', p.oid, 'execute'))")" 0
check "0018_test PASS(흐름·교차 lane·중단·정산·재시도)" test_pass tests/0018_test.sql supabase_admin
check "회귀: 0012·0015 시험 결과가 0018 전과 같음" same "$(regress)" "$R0"

# 동시성: 같은 공용 작업에 call 20개 동시(각 0.1) → 동시 호출 상한 4
mkpub r18i_1 'cccccccc-0000-4000-8000-000000000181' >/dev/null
pids=(); for i in $(seq 1 20); do ppx "select public.lavcca_public_llm_gate('r18i_1', 'cccccccc-0000-4000-8000-000000000181', '$(cid "$i")', 'gemini-2.5-pro', 0.1, 'tier2')->>'code'" > "$WORK/pinf_$i" & pids+=($!); done
for p in "${pids[@]}"; do wait "$p"; done
check "동시 20 gate → GRANTED 4·TOO_MANY_INFLIGHT 16" same "$(codes pinf)" "GRANTED=4,TOO_MANY_INFLIGHT=16"
cleanup r18i_
# 같은 call_id 10번 동시 → 1행만
mkpub r18d_1 'cccccccc-0000-4000-8000-000000000182' >/dev/null
pids=(); for i in $(seq 1 10); do ppx "select public.lavcca_public_llm_gate('r18d_1', 'cccccccc-0000-4000-8000-000000000182', '$(cid 1)', 'gemini-2.5-pro', 0.1, 'tier2')->>'code'" > "$WORK/pdup_$i" & pids+=($!); done
for p in "${pids[@]}"; do wait "$p"; done
check "같은 call_id 동시 10 → GRANTED 1·DUPLICATE 9, 계량 1행" bash -c "[ '$(codes pdup)' = 'DUPLICATE=9,GRANTED=1' ] && [ \"\$(docker exec '$A' psql -U postgres -h localhost -d postgres -Atqc \"select count(*) from public.llm_calls where job_id = 'r18d_1'\")\" = 1 ]"
cleanup r18d_
# 정산 × gate 경합: 정산의 LLM 몫 = 정산 뒤 남은 계량 합계, 정산 뒤 생긴 호출 0
mkpub r18s_1 'cccccccc-0000-4000-8000-000000000183' >/dev/null
pids=(); for i in $(seq 1 8); do
  ppx "select public.lavcca_public_llm_gate('r18s_1', 'cccccccc-0000-4000-8000-000000000183', '$(cid "$i")', 'gemini-2.5-pro', 0.05, 'tier2')->>'code'" > "$WORK/psg_$i" & pids+=($!)
  [ "$i" = 3 ] && { svc "select public.lavcca_public_settle('r18s_1', 'cccccccc-0000-4000-8000-000000000183', 60, null)->>'code'" > "$WORK/psgs" & pids+=($!); }
done
for p in "${pids[@]}"; do wait "$p"; done
check "정산 × gate 동시: SETTLED 1번" same "$(cat "$WORK/psgs")" SETTLED
check "  정산 LLM 몫 = 계량 합계(pending 은 최악값)" same "$(sql postgres -c "select (detail->>'llm_usd')::numeric = (select coalesce(sum(max_usd), 0) from public.llm_calls where job_id = 'r18s_1')
  from public.cost_ledger where job_id = 'r18s_1' and kind = 'settle'")" t
check "  정산 뒤 허용된 호출 0" same "$(sql postgres -c "select count(*) from public.llm_calls c join public.cost_ledger l on l.job_id = c.job_id and l.kind = 'settle'
  where c.job_id = 'r18s_1' and c.xmin::text::bigint > l.xmin::text::bigint")" 0
cleanup r18s_

# 되돌리기: 적용 전 스키마로, Sandbox 회귀 그대로, 다시 적용 가능
check "롤백 실행" sql postgres -1 < "$D18"
schema > "$WORK/schema_after.sql"
check "롤백 뒤 스키마 = 적용 전" diff "$WORK/schema_before.sql" "$WORK/schema_after.sql"
check "롤백 뒤 공용 역할 없음" same "$(sql postgres -c "select count(*) from pg_roles where rolname = 'lavcca_llm_proxy_public'")" 0
check "롤백 뒤 회귀 결과 = 적용 전" same "$(regress)" "$R0"
check "롤백 뒤 재적용" sql postgres -1 < "$A18"
check "재적용 뒤 0018_test PASS" test_pass tests/0018_test.sql supabase_admin
echo "결과: PASS $pass / FAIL $fail"
[ "$fail" -eq 0 ]
