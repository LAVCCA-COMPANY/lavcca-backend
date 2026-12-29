#!/usr/bin/env bash
# run_isolated_0020_chain.sh — 지금 Dev 상태에 0020 만 적용하고 같은 요청이 겹칠 때 작업·하루 횟수·예약이 하나인지 본다(PM 145차).
#   만들기 규칙의 자세한 시험은 run_isolated_0020.sh. 일회용 컨테이너 1개, 원격 접속·유료 호출 없음.
HERE0="$(cd "$(dirname "$0")" && pwd)"
eval "$(sed -n '/^set -uo pipefail/,/^echo "이미지/p' "$HERE0/run_isolated_0012.sh" | sed '$d' | sed 's/lavcca-sb0012-/lavcca-sbidem-/')"
q() { sql postgres -c "$1"; }
DEV=(0012_sandbox_llm_meter 0014_llm_budget_busy 0015_sandbox_risk_budget 0016_jobs_canceled 0013_jobs_risk_genre 0017_customer_column_grants
     0019_customer_fault_exempt_daily_limit 0021_internal_daily_limits 0018_public_llm_meter)
base >/dev/null || { echo "준비 실패"; exit 2; }
for m in "${DEV[@]}"; do mig "migrations/$m.sql" >/dev/null || { echo "준비 실패 $m"; exit 2; }; done
U=99999999-0000-4000-8000-000000000001
sql supabase_admin -c "insert into auth.users (id) values ('$U')" >/dev/null || { echo "준비 실패 고객"; exit 2; }
svc "select public.lavcca_create_job('old1', '$U', 'uploads/old1/a.mp4', 'a.mp4', true, 5)" >/dev/null
schema > "$WORK/s0.sql"
check "0020 적용(Dev 상태)" mig migrations/0020_jobs_create_idempotency.sql

k() { svc "select concat_ws('/', r->>'result', r->>'job_id') from public.lavcca_create_job_keyed('$1', '$U', 'uploads/$1/a.mp4', 'a.mp4', true, 5, '$2', '$3', null, null, null) r" | tail -1; }
submit() { svc "select public.lavcca_budget_submit('$1', null, '$U', 1)->>'code'" | tail -1; }
par() { rm -f "$WORK"/par.*; local i; for i in $(seq 1 8); do ( "$@" > "$WORK/par.$i" 2>&1 ) & done; wait; sort "$WORK"/par.* | uniq -c | tr -s ' ' | sed 's/^ //' | tr '\n' ';'; }
new() { k "id$BASHPID" "$1" h1 | cut -d/ -f1; }
today() { q "select count(*) from public.jobs where user_id = '$U'"; }
reserves() { q "select count(*) || '/' || count(distinct job_id) from public.cost_ledger where user_id = '$U' and kind = 'reserve'"; }

check "같은 키 8개 동시 → 작업 1개" same "$(par new key-aaaa-1)" "1 created;7 replay;"
JOB="$(q "select id from public.jobs where idempotency_key = 'key-aaaa-1'")"
check "하루 횟수는 1만 늘어난다(앞 작업 1 + 1)" same "$(today)" 2
check "고객 예산 0: 제출 거부, 예약 없음" same "$(submit "$JOB") $(reserves)" "BUDGET_EXCEEDED 0/0"
check "거부 뒤 같은 키 → 같은 작업, 횟수 그대로" same "$(k x1 key-aaaa-1 h1) $(today)" "replay/$JOB 2"
q "update public.budget_buckets set default_limit_usd = 10 where bucket = 'customer_beta'; update public.budget_pools set default_limit_usd = 10 where pool = 'customer'" >/dev/null   # 격리 DB 에서만
check "같은 작업 제출 8개 동시 → 접수 1개" same "$(par submit "$JOB")" "7 ALREADY_SUBMITTED;1 RESERVED;"
check "비용 예약은 1개" same "$(reserves)" 1/1
check "접수 뒤 같은 키 재전송 → 같은 작업, 예약·횟수 그대로" same "$(k x2 key-aaaa-1 h1) $(reserves) $(today)" "replay/$JOB 1/1 2"
check "같은 키·다른 내용 → 거절, 예약·횟수 그대로" same "$(k x3 key-aaaa-1 h2 | cut -d/ -f1) $(reserves) $(today)" "mismatch 1/1 2"
check "키 없는 옛 화면: 지금 함수로 그대로 만든다" same "$(svc "select public.lavcca_create_job('old2', '$U', 'uploads/old2/a.mp4', 'a.mp4', true, 5)" | tail -1)" t
check "0020 앞에 만든 작업도 제출된다" same "$(submit old1)" RESERVED
check "하루 5건: 남은 2건 뒤 새 키는 한도" same "$(k y1 key-bbbb-1 h1 | cut -d/ -f1) $(k y2 key-bbbb-2 h1 | cut -d/ -f1) $(k y3 key-bbbb-3 h1)" "created created limit"
check "한도에 닿아도 앞 키는 같은 작업" same "$(k y4 key-aaaa-1 h1)" "replay/$JOB"
N="$(today)"; L="$(q "select md5(string_agg(l::text, ',' order by id)) from public.cost_ledger l")"
check "0020 되돌리기(접수된 작업이 있어도)" mig rollback/0020_jobs_create_idempotency_down.sql
schema > "$WORK/s1.sql"; check "되돌린 뒤 스키마 = 적용 전" cmp -s "$WORK/s0.sql" "$WORK/s1.sql"
check "되돌린 뒤 작업 수·원장 그대로" same "$(today) $(q "select md5(string_agg(l::text, ',' order by id)) from public.cost_ledger l")" "$N $L"
echo "결과: PASS $pass / FAIL $fail"
[ "$fail" -eq 0 ]
