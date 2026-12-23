#!/usr/bin/env bash
# run_isolated_0025.sh — 0025(원장 불일치 점검, 읽기 전용)를 0001~0012 + 기존 데이터 위에서 검증한다.
#   일회용 supabase/postgres 컨테이너 1개. 원격 DB 접속 없음. Docker 필요.   bash infra/supabase/tests/run_isolated_0025.sh
HERE0="$(cd "$(dirname "$0")" && pwd)"
eval "$(sed -n '/^set -uo pipefail/,/^echo "이미지/p' "$HERE0/run_isolated_0012.sh" | sed '$d' | sed 's/lavcca-sb0012-/lavcca-sb0025-/')"
q() { sql postgres -c "$1"; }
at() { printf 'eeeeeeee-0000-4000-8000-%012d' "$1"; }
chk() { svc "select concat_ws(' ', r->>'open_too_long', r->>'ran_not_settled', r->>'settled_not_released', r->>'settled_over_reserve') from public.lavcca_ledger_check() r"; }
# 원장은 고칠 수 없게 막혀 있다 → 옛 시각이 필요한 시험만 관리자가 잠시 트리거를 끄고 바꾼다
force() { sql supabase_admin -c "set session_replication_role = replica" -c "$1" >/dev/null; }
mk() {   # <id> <attempt> [bind]
  q "update public.jobs set created_at = created_at - interval '2 days' where id like 'l25_%'" >/dev/null &&
  svc "select public.lavcca_create_internal_job('$1', 'minkyu', 'uploads/$1/a.mp4', 'a.mp4', true)" >/dev/null &&
  svc "select public.lavcca_budget_submit('$1', 'minkyu', null, 1)->>'code'" >/dev/null &&
  q "update public.jobs set status = 'running', attempt_id = '$2', started_at = now() where id = '$1'" >/dev/null &&
  { [ -z "${3:-}" ] || same "$(svc "select public.lavcca_budget_bind('$1', '$2')->>'code'")" BOUND; }; }
end() { q "update public.jobs set status = '$2', finished_at = now() where id = '$1'" >/dev/null; }
step() { q "insert into public.job_steps (job_id, name, sec) values ('$1', 'analyze', 1)" >/dev/null; }

base >/dev/null || { echo "준비 실패"; exit 2; }
force "delete from public.cost_ledger"   # 기존 데이터에 시험용 원장이 있어도 셈은 0 에서 시작한다
mig migrations/0016_jobs_canceled.sql >/dev/null || { echo "준비 실패"; exit 2; }
schema > "$WORK/before.sql"
check "0025 적용" sql postgres < "$SB/migrations/0025_ledger_check.sql"
check "다시 적용 거부" expect_fail sql postgres < "$SB/migrations/0025_ledger_check.sql"
check "빈 원장 → 0" same "$(chk)" "0 0 0 0"
mk l25_ok "$(at 1)" bind; step l25_ok; end l25_ok ok
check "실행이 끝나고 정산 전(95분 안) → 0" same "$(chk)" "0 0 0 0"
check "  정산" same "$(svc "select public.lavcca_budget_settle('l25_ok', '$(at 1)', 600, 0.1, null)->>'code'")" SETTLED
check "정상 정산 → 0" same "$(chk)" "0 0 0 0"
mk l25_deny "$(at 2)"; end l25_deny failed
check "  예산 확인에서 거부된 작업의 해제" same "$(svc "select public.lavcca_budget_release('l25_deny', 'BUDGET_HOLD')->>'code'")" RELEASED
check "실행 전 거부(started_at 은 있음) → 0" same "$(chk)" "0 0 0 0"
mk l25_race "$(at 3)"; end l25_race canceled
svc "select public.lavcca_budget_release('l25_race', 'canceled')" >/dev/null; step l25_race
check "풀린 뒤 실행된 작업(기동 중 취소) → ran_not_settled 1" same "$(chk)" "0 1 0 0"
mk l25_open "$(at 4)" bind; end l25_open failed
force "update public.cost_ledger set created_at = now() - interval '3 hours' where job_id = 'l25_open'"
check "작업이 방금 끝났으면 예약이 오래됐어도 → open 0" same "$(chk)" "0 1 0 0"
q "update public.jobs set finished_at = now() - interval '101 minutes' where id = 'l25_open'" >/dev/null
check "끝난 지 101분인데 열려 있음 → open 1" same "$(chk)" "1 1 0 0"
q "update public.jobs set status = 'running' where id = 'l25_open'" >/dev/null
check "실행 중이면 세지 않음" same "$(chk)" "0 1 0 0"
mk l25_over "$(at 5)" bind; step l25_over; end l25_over ok
svc "select public.lavcca_budget_settle('l25_over', '$(at 5)', 600, 0.1, null)" >/dev/null
force "update public.cost_ledger s set amount_usd = 1.1 * (select r.amount_usd from public.cost_ledger r where r.job_id = s.job_id and r.kind = 'reserve') where job_id = 'l25_over' and kind = 'settle'"
check "정산이 예약의 1.1배(허용 범위 1.2배 안) → 0" same "$(chk)" "0 1 0 0"
force "update public.cost_ledger set amount_usd = 99 where job_id = 'l25_over' and kind = 'settle'"
check "정산이 허용 범위를 넘음 → over 1" same "$(chk)" "0 1 0 1"
force "delete from public.cost_ledger where job_id = 'l25_over' and kind = 'release'"
check "정산만 있고 해제 없음 → settled_not_released 1" same "$(chk)" "0 1 1 1"
force "delete from public.cost_ledger where job_id = 'l25_over'"   # 일부러 망가뜨린 행은 여기까지
force "update public.cost_ledger set created_at = created_at - interval '25 hours' where job_id like 'l25_%'"
check "닫힌 것은 24시간이 지나면 알람을 붙잡지 않고, 열린 예약은 실행 중이어도 하루가 넘으면 셈 → open 1" same "$(chk)" "1 0 0 0"
q "update public.jobs set status = 'failed', finished_at = now() - interval '90 days' where id = 'l25_open'" >/dev/null
force "update public.cost_ledger set created_at = created_at - interval '90 days' where job_id = 'l25_open'"
check "석 달 묵은 미정산 예약도 빠지지 않음 → open 1" same "$(chk)" "1 0 0 0"
svc "select public.lavcca_budget_sweep()" >/dev/null
check "정리가 닫으면 사라짐 → 0" same "$(chk)" "0 0 0 0"
L0="$(q "select md5(string_agg(l::text, ',' order by id)) from public.cost_ledger l")"; chk >/dev/null
check "점검은 원장을 바꾸지 않음" same "$(q "select md5(string_agg(l::text, ',' order by id)) from public.cost_ledger l")" "$L0"
# 장기 운영: 끝난 작업 20만 건(원장 80만 행) + 열린 예약 1건. Lambda 는 DB 응답을 10초 기다린다
force "insert into public.jobs (id, owner_principal, input_key, input_name, status, created_at, finished_at) select 'big_' || g, 'minkyu', 'x', 'x', 'ok', now() - g * interval '1 minute', now() - g * interval '1 minute' from generate_series(1, 200000) g" &&
force "insert into public.cost_ledger (month, pool, bucket, principal_id, job_id, seq, attempt_id, kind, amount_usd, basis, created_at)
  select date_trunc('month', now() - g * interval '1 minute')::date, 'internal', 'pm', 'minkyu', 'big_' || g, 1, case when k = 'bind' then gen_random_uuid()::text end, k,
         case k when 'reserve' then 1 when 'settle' then 0.5 else 0 end, case k when 'reserve' then 'estimate_reserve' when 'settle' then 'settle_measured' else k end, now() - g * interval '1 minute'
  from generate_series(1, 200000) g, unnest(array['reserve', 'bind', 'settle', 'release']) k where not (g = 150000 and k in ('settle', 'release'))"
same "$(q "select count(*) from public.cost_ledger where job_id like 'big_%'")" 799998 || { echo "FAIL 대량 자료 준비"; fail=$((fail + 1)); }
sql supabase_admin -c "vacuum analyze public.cost_ledger" -c "analyze public.jobs" >/dev/null
check "80만 행에서도 5초 안에 묵은 예약 1건을 찾음" same "$(sql postgres -c "set statement_timeout = '5s'" -c "set role service_role" -c "select r->>'open_too_long' from public.lavcca_ledger_check() r")" 1
echo "  80만 행 실행 시간: $(q "explain (analyze, timing off) select public.lavcca_ledger_check()" | grep 'Execution Time')"
check "거부: 고객 실행" expect_fail sql postgres -c "set role authenticated" -c "select public.lavcca_ledger_check()"
check "거부: anon 실행" expect_fail sql postgres -c "set role anon" -c "select public.lavcca_ledger_check()"
check "되돌리기" sql postgres < "$SB/rollback/0025_ledger_check_down.sql"
schema > "$WORK/after.sql"
check "되돌린 뒤 스키마 = 적용 전" cmp -s "$WORK/before.sql" "$WORK/after.sql"
echo "결과: PASS $pass / FAIL $fail"
[ "$fail" -eq 0 ]
