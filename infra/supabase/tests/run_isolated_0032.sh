#!/usr/bin/env bash
# run_isolated_0032.sh — 0032(푼 프로그램 보류가 다시 걸리지 않음)를 0001~0012 위에서 검증한다. 일회용 컨테이너 1개, 원격 접속 없음.
HERE0="$(cd "$(dirname "$0")" && pwd)"
eval "$(sed -n '/^set -uo pipefail/,/^echo "이미지/p' "$HERE0/run_isolated_0012.sh" | sed '$d' | sed 's/lavcca-sb0012-/lavcca-sb0032-/')"
q() { sql postgres -c "$1"; }
sweep() { svc "select r->>'program_hold_set' from public.lavcca_budget_sweep() r"; }
held() { q "select coalesce((select active from public.control_flags where key = 'hold:program'), false)"; }
charge() {   # <번호...> 전액 정산 1건씩
  local n; for n in "$@"; do q "insert into public.cost_ledger (month, pool, bucket, principal_id, job_id, seq, kind, amount_usd, basis)
    values (public.lavcca_budget_month(now()), 'internal', 'pm', 'minkyu', 'l32_$n', 1, 'settle', 1, 'unsettled_fullcharge')" >/dev/null || return 1; done; }
release() { q "update public.control_flags set active = false, reason = '해제: 시험', set_by = 'pm', set_at = now() where key = 'hold:program'" >/dev/null; }

base >/dev/null || { echo "준비 실패"; exit 2; }
for g in $(seq 1 12); do q "insert into public.jobs (id, owner_principal, input_key, input_name, status, finished_at) values ('l32_$g', 'minkyu', 'x', 'x', 'failed', now())" >/dev/null || { echo "준비 실패"; exit 2; }; done
schema > "$WORK/before.sql"
charge 1 2 3
check "3건 → 보류" same "$(sweep) $(held)" "true t"
release
check "적용 전 재현: 풀어도 다음 정리에서 다시 걸린다" same "$(sweep) $(held)" "true t"
check "0032 적용" sql postgres < "$SB/migrations/0032_program_hold_release.sql"
check "실행 권한 그대로(service_role 만)" same "$(q "select has_function_privilege('service_role', 'public.lavcca_budget_sweep()', 'execute')::text || has_function_privilege('authenticated', 'public.lavcca_budget_sweep()', 'execute') || has_function_privilege('anon', 'public.lavcca_budget_sweep()', 'execute')")" truefalsefalse
release
check "푼 뒤 정리를 두 번 돌려도 다시 걸리지 않는다" same "$(sweep) $(sweep) $(held)" "false false f"
charge 4 5
check "푼 뒤 새로 2건 → 아직" same "$(sweep) $(held)" "false f"
charge 6
check "푼 뒤 새로 3건 → 다시 보류" same "$(sweep) $(held)" "true t"
check "보류 중에는 다시 켜지 않는다" same "$(sweep) $(held)" "false t"
q "update public.control_flags set active = false, set_at = now() - interval '1 day' where key = 'hold:program'" >/dev/null
check "set_at 을 빠뜨리고 풀면 다시 걸린다(막는 쪽)" same "$(sweep) $(held)" "true t"
q "delete from public.control_flags where key = 'hold:program'" >/dev/null
check "푼 적이 없으면 이번 달 전체를 센다" same "$(sweep) $(held)" "true t"
check "되돌리기" sql postgres < "$SB/rollback/0032_program_hold_release_down.sql"
schema > "$WORK/after.sql"
check "되돌린 뒤 스키마 = 적용 전" cmp -s "$WORK/before.sql" "$WORK/after.sql"
sql postgres < "$SB/migrations/0032_program_hold_release.sql" >/dev/null
sql supabase_admin -c "set session_replication_role = replica" -c "delete from public.cost_ledger where job_id like 'l32_%'" \
  -c "delete from public.jobs where id like 'l32_%'" -c "delete from public.control_flags where key = 'hold:program'" >/dev/null   # 이 시험이 넣은 행만
check "0032 위에서 0011 시험 전체" test_pass tests/0011_test.sql
echo "결과: PASS $pass / FAIL $fail"
[ "$fail" -eq 0 ]
