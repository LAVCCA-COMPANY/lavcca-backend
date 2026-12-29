#!/usr/bin/env bash
# run_isolated_0027.sh — 0027(띄움 요청을 보낸 시도 기록)을 …0011 + 0012~0019 위에서 검증한다. 일회용 컨테이너 1개, 원격 접속 없음.
HERE0="$(cd "$(dirname "$0")" && pwd)"
eval "$(sed -n '/^set -uo pipefail/,/^echo "이미지/p' "$HERE0/run_isolated_0012.sh" | sed '$d' | sed 's/lavcca-sb0012-/lavcca-sb0027-/')"
UP="$SB/migrations/0027_jobs_launch_attempt.sql"; DOWN="$SB/rollback/0027_jobs_launch_attempt_down.sql"
base >/dev/null && for m in 0012_sandbox_llm_meter 0013_jobs_risk_genre 0014_llm_budget_busy 0015_sandbox_risk_budget 0016_jobs_canceled 0017_customer_column_grants 0019_customer_fault_exempt_daily_limit 0018_public_llm_meter; do
  mig "migrations/$m.sql" >/dev/null || { echo "준비 실패 $m"; exit 2; }; done
sql postgres -c "update public.budget_buckets set default_limit_usd = 200; update public.budget_pools set default_limit_usd = 200; update public.budget_program set cap_usd = 200" >/dev/null
U() { printf '00000000-0000-4000-8000-%012d' "$1"; }
new() { svc "select public.lavcca_create_internal_job('$1', 'minkyu', 'uploads/$1/a.mp4', 'a.mp4', false)" >/dev/null; sql postgres -c "update public.jobs set created_at = created_at - interval '2 days'" >/dev/null
        same "$(svc "select public.lavcca_budget_submit('$1', 'minkyu', null, 1)->>'code'")" RESERVED && sql postgres -c "update public.jobs set status='running', attempt_id='$2', started_at=now() where id='$1'" >/dev/null; }
end() { sql postgres -c "update public.jobs set status='failed' where id='$1'" >/dev/null; }
launch() { svc "update public.jobs set launch_attempt_id = $2 where id = '$1'" >/dev/null; }
rel() { svc "select public.lavcca_budget_release('$1', 'reconcile_never_launched')->>'code'"; }
kinds() { sql postgres -c "select string_agg(kind || coalesce(':' || basis, ''), ',' order by id) from public.cost_ledger where job_id = '$1'"; }
new d0 "$(U 1)"; end d0; check "지금 정의: 떴는데 증거가 모두 없으면 비용 없이 풀린다(문제 재현)" same "$(rel d0)" RELEASED
P0="$(sql postgres -c "select md5(prosrc) from pg_proc where proname='lavcca_budget_prepare_run'")"
R0="$(sql postgres -c "select md5(prosrc) from pg_proc where proname='lavcca_budget_release'")"
J0="$(checksum)"
check "0027 적용" sql postgres < "$UP"
check "기존 작업 행 무변경, 새 칸은 모두 null" same "$(checksum)|$(sql postgres -c "select count(*) from public.jobs where launch_attempt_id is not null")" "$J0|0"
check "다시 적용 거부" expect_fail sql postgres < "$UP"
new d1 "$(U 2)"; launch d1 "'$(U 2)'"; end d1
check "띄움 기록 있고 묶음 없음 → 풀지 않는다" same "$(rel d1)" MAY_HAVE_LAUNCHED
check "그 예약은 열린 채로 남는다" same "$(kinds d1)" "$(kinds d1 | grep -v release)"
sql supabase_admin -c "set session_replication_role=replica" -c "update public.cost_ledger set created_at = created_at - interval '3 hours' where job_id='d1'" >/dev/null
svc "select public.lavcca_budget_sweep()" >/dev/null; A1="$(kinds d1)"; svc "select public.lavcca_budget_sweep()" >/dev/null
check "정리 작업이 유예 뒤 전액으로 한 번만 닫는다" same "$A1|$(echo "$A1" | grep -c unsettled_fullcharge)|$(kinds d1)" "$A1|1|$A1"
new d2 "$(U 3)"; launch d2 "'$(U 3)'"; launch d2 null; end d2; check "RunTask 거부가 확실해 기록을 비움 → 비용 없이 푼다" same "$(rel d2)" RELEASED
new d3 "$(U 4)"; end d3; check "옛 행(null) → 지금과 같다" same "$(rel d3)" RELEASED
new d4 "$(U 5)"; launch d4 "'$(U 5)'"; svc "select public.lavcca_budget_bind('d4', '$(U 5)')" >/dev/null; end d4; check "묶인 예약 → 지금과 같이 BOUND" same "$(rel d4)" BOUND
check "고객·익명 역할은 새 칸을 읽지 못한다" same "$(sql postgres -c "select has_column_privilege('authenticated','public.jobs','launch_attempt_id','select')::text || has_column_privilege('anon','public.jobs','launch_attempt_id','select')::text")" falsefalse
check "워커 기록 함수(0018)는 새 칸을 받지 않는다" bash -c "! grep -q launch_attempt_id $SB/migrations/0018_public_llm_meter.sql"
check "실행 권한이 그대로다" same "$(sql postgres -c "select has_function_privilege('service_role','public.lavcca_budget_release(text,text)','execute')::text || has_function_privilege('authenticated','public.lavcca_budget_release(text,text)','execute')::text")" truefalse
# 83차 8가지 상황
prep() { svc "select public.lavcca_budget_prepare_run('$1', '$2')->>'code'"; }
bind() { svc "select public.lavcca_budget_bind('$1', '$2')->>'code'"; }
settle() { svc "select public.lavcca_budget_settle('$1', '$2', 120, 0.05, '{}'::jsonb)->>'code'"; }
n() { sql postgres -c "select count(*) from public.cost_ledger where job_id='$1' and kind='settle'"; }
again() { sql postgres -c "update public.jobs set status='running', attempt_id='$2', started_at=now() where id='$1'" >/dev/null; }
new e1 "$(U 11)"; end e1; check "① 첫 실행 전 취소 → 비용 없이 해제" same "$(rel e1)" RELEASED
new e2 "$(U 12)"; prep e2 "$(U 12)" >/dev/null; launch e2 "'$(U 12)'"; bind e2 "$(U 12)" >/dev/null; end e2
check "② 실행 중 취소(묶임) → 해제 거부, 종료 때 실제 비용으로 정산" same "$(rel e2)|$(settle e2 "$(U 12)")|$(n e2)" "BOUND|SETTLED|1"
new e3 "$(U 13)"; prep e3 "$(U 13)" >/dev/null; launch e3 "'$(U 13)'"; again e3 "$(U 14)"
check "③ 앞 실행의 묶음이 유실된 채 재실행 → 앞 예약은 전액으로 닫고 새 예약을 받는다" same "$(prep e3 "$(U 14)")|$(kinds e3 | grep -c unsettled_fullcharge)|$(sql postgres -c "select count(*) from public.cost_ledger where job_id='e3' and kind='reserve'")" "RESERVED|1|2"
check "③ 새 실행의 칸은 비어 있고, 뜨지 않았으면 비용 없이 풀린다" same "$(sql postgres -c "select launch_attempt_id is null from public.jobs where id='e3'")|$(end e3; rel e3)" "t|RELEASED"
new e4 "$(U 15)"; prep e4 "$(U 15)" >/dev/null; launch e4 "'$(U 15)'"; end e4
check "④ 지금 실행의 이력 유실(묶음·문구 없음) → 해제 거부" same "$(rel e4)" MAY_HAVE_LAUNCHED
check "④ 그 뒤 종료 이벤트가 오면 실제 비용으로 정산" same "$(settle e4 "$(U 15)")|$(n e4)" "SETTLED|1"
new e5 "$(U 16)"; prep e5 "$(U 16)" >/dev/null; launch e5 "'$(U 16)'"; launch e5 null; end e5
check "⑤ 예약 해제: 거부가 확실한 실행 → 해제 1번, 다시 불러도 그대로" same "$(rel e5)|$(rel e5)" "RELEASED|NO_OPEN_RESERVATION"
check "⑥ 이미 과금·정산된 실행 → 해제할 예약이 없다" same "$(rel e2)|$(n e2)" "NO_OPEN_RESERVATION|1"
new e7 "$(U 17)"; prep e7 "$(U 17)" >/dev/null; launch e7 "'$(U 17)'"; bind e7 "$(U 17)" >/dev/null; end e7
F7="$(svc "select public.lavcca_budget_settle('e7', '$(U 17)', 120, null, '{}'::jsonb)->>'code'")"
check "⑦ 과금 불명확(LLM 금액 모름) → 예약의 LLM 몫 전액" same "$F7|$(sql postgres -c "select (s.amount_usd >= r.amount_usd * 0.5)::text from public.cost_ledger s join public.cost_ledger r on r.job_id=s.job_id and r.seq=s.seq and r.kind='reserve' where s.job_id='e7' and s.kind='settle'")" "SETTLED|true"
B8="$(kinds e2)"; settle e2 "$(U 12)" >/dev/null; settle e4 "$(U 15)" >/dev/null
check "⑧ 정산 뒤 중복 요청 → 원장이 그대로" same "$(kinds e2)|$(n e2)|$(n e4)" "$B8|1|1"
new e9 "$(U 18)"; prep e9 "$(U 18)" >/dev/null; check "옛 행(null)은 실행 준비도 지금과 같다(예약 물려받음)" same "$(again e9 "$(U 19)"; prep e9 "$(U 19)")|$(sql postgres -c "select count(*) from public.cost_ledger where job_id='e9' and kind='reserve'")" "RESERVED|1"
# 동시 처리: 앞 시도의 묶음이 없는 작업을 같은 시도가 두 번 준비하고, 해제와 정리도 함께 온다 → 전액 1번, 열린 예약 1개
new r1 "$(U 21)"; prep r1 "$(U 21)" >/dev/null; launch r1 "'$(U 21)'"; again r1 "$(U 22)"
for i in 1 2 3 4; do prep r1 "$(U 22)" >/dev/null & rel r1 >/dev/null & svc "select public.lavcca_budget_sweep()" >/dev/null & done; wait
check "동시 준비 4·해제 4·정리 4 → 전액 1번, 예약 2개(열림 1)" same "$(kinds r1 | grep -o unsettled_fullcharge | wc -l)|$(sql postgres -c "select count(*) from public.cost_ledger where job_id='r1' and kind='reserve'")|$(sql postgres -c "select count(*) from public.lavcca_budget_open('r1')")" "1|2|1"
# 앞 시험이 만든 전액 정산이 3건을 넘었다 → 운영과 같은 "월 3건 접수 보류"가 걸린다. 확인한 뒤 보류를 풀고 이어 간다
svc "select public.lavcca_budget_sweep()" >/dev/null; svc "select public.lavcca_create_internal_job('h1', 'minkyu', 'uploads/h1/a.mp4', 'a.mp4', false)" >/dev/null
check "이번 달 전액 정산 3건 이상이면 새 접수가 보류된다(0027 이 바꾸지 않은 정책)" same "$(svc "select public.lavcca_budget_submit('h1', 'minkyu', null, 1)->>'code'")" BUDGET_HOLD
sql supabase_admin -c "alter table public.estimate_params disable trigger user" -c "update public.estimate_params set params = params || '{\"fullcharge_hold_count\": 1000000}' where active" -c "delete from public.control_flags where key like 'hold:%'" >/dev/null
new r2 "$(U 23)"; prep r2 "$(U 23)" >/dev/null; launch r2 "'$(U 23)'"; end r2
for i in 1 2 3 4; do settle r2 "$(U 23)" >/dev/null & rel r2 >/dev/null & done; wait
check "동시 정산 4·해제 4 → 정산 1번, 비용 없이 풀리지 않음" same "$(n r2)|$(sql postgres -c "select count(*) from public.lavcca_budget_open('r2')")" "1|0"
check "기록이 있는 채 되돌리기" sql postgres < "$DOWN"
check "되돌려도 기록은 남는다" same "$(sql postgres -c "select launch_attempt_id is not null from public.jobs where id='r2'")" t
check "되돌린 해제 정의가 0011 과 같다" same "$(sql postgres -c "select md5(prosrc) from pg_proc where proname='lavcca_budget_release'")" "$R0"
new d5 "$(U 6)"; launch d5 "'$(U 6)'"; end d5; check "되돌린 뒤 지금 정의로 돌아온다" same "$(rel d5)" RELEASED
check "되돌린 실행 준비 정의가 0011 과 같다" same "$(sql postgres -c "select md5(prosrc) from pg_proc where proname='lavcca_budget_prepare_run'")" "$P0"
echo "결과: PASS $pass / FAIL $fail"
[ "$fail" -eq 0 ]
