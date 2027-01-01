#!/usr/bin/env bash
# run_isolated_restore_tables.sh — 복원 대상 기본 권한이 모든 표에 전체 권한을 다시 준 상태에서 post_restore 가 마이그레이션 직후의 표 권한으로 되돌리는지(N-058).
#   일회용 컨테이너 1개, 원격 접속 없음. POST_RESTORE 로 다른 판을 줄 수 있다(역검증용).
HERE0="$(cd "$(dirname "$0")" && pwd)"
eval "$(sed -n '/^set -uo pipefail/,/^echo "이미지/p' "$HERE0/run_isolated_0012.sh" | sed '$d' | sed 's/lavcca-sb0012-/lavcca-sbtbl-/')"
PR="${POST_RESTORE:-$SB/rollback/post_restore.sql}"
base >/dev/null || { echo "준비 실패"; exit 2; }
for m in 0012_sandbox_llm_meter 0014_llm_budget_busy 0015_sandbox_risk_budget 0016_jobs_canceled 0013_jobs_risk_genre 0017_customer_column_grants 0019_customer_fault_exempt_daily_limit \
         0021_internal_daily_limits 0018_public_llm_meter 0020_jobs_create_idempotency 0022_public_llm_length_cap 0023_estimate_params_2027 0024_vision_cost_ledger 0025_ledger_check \
         0026_llm_visual_stage 0028_llm_unknown_billing 0029_llm_genre_reserve 0030_unclear_billing_stop 0031_llm_genre_reserve_scope; do
  mig "migrations/$m.sql" >/dev/null || { echo "준비 실패 $m"; exit 2; }; done
acl() { sql postgres -c "select c.relname, r.rolname, (select coalesce(string_agg(p, ',' order by p), '-') from unnest(array['SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'REFERENCES', 'TRIGGER']) p
    where has_table_privilege(r.rolname, c.oid, p))
  from pg_class c, (values ('anon'), ('authenticated'), ('service_role')) r(rolname)
  where c.relnamespace = 'public'::regnamespace and c.relkind = 'r' and c.relname <> all (array['jobs', 'job_steps', 'feedback', 'copyright_matches', 'labels'])
  order by 1, 2"; }   # 고객 표 5개의 열 권한은 run_isolated_0017.sh 가 본다
acl > "$WORK/a0"
check "마이그레이션 직후: 계량·정책 표는 anon 에게 닫혀 있다" same "$(grep -E '^(llm_calls|sandbox_|vision_|public_llm).*\|anon\|' "$WORK/a0" | cut -d'|' -f3 | sort -u)" "-"
sql postgres -c "grant all on all tables in schema public to anon, authenticated, service_role" >/dev/null
check "복원 상태 재현: 권한이 실제로 넓어졌다" bash -c '! cmp -s "$0" "$1"' "$WORK/a0" <(acl)
check "post_restore 실행" sql postgres < "$PR"
acl > "$WORK/a1"
check "post_restore 뒤 표 권한이 마이그레이션 직후와 같다" diff "$WORK/a0" "$WORK/a1"
check "두 번째 실행" sql postgres < "$PR"
acl > "$WORK/a2"; check "두 번 실행해도 표 권한이 같다" cmp "$WORK/a1" "$WORK/a2"
echo "결과: PASS $pass / FAIL $fail"; [ "$fail" -eq 0 ]
