#!/usr/bin/env bash
# run_isolated_dev_release.sh — 지금 Dev 상태(…0017·0019·0021 뒤 0018)에서 남은 마이그레이션 전부를 번호 순서로 적용하고 역순으로 되돌린다(PM 143차).
#   파일마다: 기존 행 보존, 함수 권한 허용 목록, 배포된 API·공용 Proxy 가 부르는 함수로 작업 한 바퀴, 고객 예산 $0 거부.
#   파일별 자세한 동작은 run_isolated_00NN.sh. 일회용 컨테이너 1개, 원격 접속·유료 호출 없음. 실제 Dev 의 행·확장까지 같지는 않다.
HERE0="$(cd "$(dirname "$0")" && pwd)"
eval "$(sed -n '/^set -uo pipefail/,/^echo "이미지/p' "$HERE0/run_isolated_0012.sh" | sed '$d' | sed 's/lavcca-sb0012-/lavcca-sbrel-/')"
eval "$(sed -n '/^q() {/,/^steps() {/p' "$HERE0/run_isolated_0030.sh" | sed 's/v30_/rel_/g')"
DEV=(0012_sandbox_llm_meter 0014_llm_budget_busy 0015_sandbox_risk_budget 0016_jobs_canceled 0013_jobs_risk_genre 0017_customer_column_grants
     0019_customer_fault_exempt_daily_limit 0021_internal_daily_limits 0018_public_llm_meter)
NEW=(0020_jobs_create_idempotency 0022_public_llm_length_cap 0023_estimate_params_2027 0024_vision_cost_ledger 0025_ledger_check 0026_llm_visual_stage
     0028_llm_unknown_billing 0029_llm_genre_reserve 0030_unclear_billing_stop 0031_llm_genre_reserve_scope)
base >/dev/null || { echo "준비 실패"; exit 2; }
for m in "${DEV[@]}"; do mig "migrations/$m.sql" >/dev/null || { echo "준비 실패 $m"; exit 2; }; done

U=99999999-0000-4000-8000-000000000001
sql supabase_admin -c "insert into auth.users (id) values ('$U')" >/dev/null || { echo "준비 실패 고객"; exit 2; }
JCOL="$(q "select string_agg(quote_ident(attname), ',' order by attnum) from pg_attribute where attrelid = 'public.jobs'::regclass and attnum > 0 and not attisdropped")"
rows() { q "select concat_ws(' ', (select md5(string_agg(l::text, ',' order by id)) from public.cost_ledger l where job_id = 'rel_old'),
  (select md5(string_agg(c::text, ',' order by call_id)) from public.llm_calls c where job_id = 'rel_old'),
  (select md5(string_agg(j::text, ',' order by id)) from (select $JCOL from public.jobs where id not like 'rel\_%') j))"; }
n=0
round() {   # 배포된 API·Proxy·정산이 부르는 함수 그대로
  local a; a="$(at $((100 + n)))"
  same "$(mkpub "rel_$n" "$a") $(llm "rel_$n" "$a" $((100 + n)) 0.05 risk) $(rec $((100 + n)) done 0.02 200) $(settle "rel_$n" "$a")" "BOUND GRANTED RECORDED SETTLED" &&
  same "$(q "select (detail->>'llm_usd')::numeric::real from public.cost_ledger where job_id = 'rel_$n' and kind = 'settle'")" 0.02; }
customer() {   # 고객 예산은 $0 — 만들 수는 있고 제출은 거부, 상태 그대로
  q "update public.jobs set created_at = created_at - interval '2 days' where user_id = '$U'" >/dev/null
  same "$(svc "select public.lavcca_create_job('rel_c$n', '$U', 'uploads/rel_c$n/a.mp4', 'a.mp4', true, 5)")" t &&
  same "$(svc "select public.lavcca_budget_submit('rel_c$n', null, '$U', 1)->>'code'")" BUDGET_EXCEEDED &&
  same "$(q "select status from public.jobs where id = 'rel_c$n'")" uploading; }

mkpub rel_old "$(at 1)" >/dev/null; llm rel_old "$(at 1)" 1 >/dev/null; rec 1 done 0.02 200 >/dev/null; settle rel_old "$(at 1)" >/dev/null
# 트리거 함수 5개의 service_role 실행은 기본 권한이 넓은 격리 DB 에서만 남는다(fn_acl_verify.sql 머리말). 그 다섯만 빼고 본다
acl() { local bad; bad="$(sql postgres < "$SB/tests/fn_acl_verify.sql" | awk -F'|' '$2 != "t"' | grep -vE '^(lavcca_(immutable_columns|jobs_submitted_at|jobs_version_guard|model_status_log)|rls_auto_enable)\(\)\|f\|실제: service_role / 기대: $')"; same "$bad" ""; }
R0="$(rows)"; schema > "$WORK/s0.sql"
check "Dev 상태: 함수 권한" acl
n=1   # check 는 하위 셸에서 돌아 번호를 밖에서 올린다
check "Dev 상태: 공용 작업 한 바퀴" round
check "Dev 상태: 고객 예산 0 거부" customer
i=0
for m in "${NEW[@]}"; do
  check "$m 적용" sql postgres -1 < "$SB/migrations/$m.sql"
  i=$((i + 1)); n=$((n + 1)); schema > "$WORK/s$i.sql"
  check "  스키마 또는 값이 실제로 바뀜" bash -c '! cmp -s "$0" "$1" || [ "$2" = 0023_estimate_params_2027 ]' "$WORK/s$((i-1)).sql" "$WORK/s$i.sql" "$m"
  check "  기존 작업·원장·호출 기록 그대로" same "$(rows)" "$R0"
  check "  함수 권한" acl
  check "  공용 작업 한 바퀴" round
  check "  고객 예산 0 거부" customer
done
check "정책·단가는 켜지지 않았다" same "$(q "select concat_ws(' ', (select count(*) from public.public_llm_policy where active), (select count(*) from public.vision_policy where active), (select version from public.estimate_params where active))")" "0 0 1"
check "고객 열 권한(0017) 그대로" all_ok tests/0017_verify.sql
for ((i=${#NEW[@]}-1; i>=0; i--)); do
  check "${NEW[$i]} 되돌리기" sql postgres < "$SB/rollback/${NEW[$i]}_down.sql"
  n=$((n + 1)); schema > "$WORK/back.sql"; check "  적용 전 스키마와 같다" cmp -s "$WORK/s$i.sql" "$WORK/back.sql"
  check "  공용 작업 한 바퀴" round
done
check "모두 되돌린 뒤: 기존 기록 그대로" same "$(rows)" "$R0"
check "모두 되돌린 뒤: 함수 권한" acl
n=$((n + 1))
check "모두 되돌린 뒤: 고객 예산 0 거부" customer
echo "결과: PASS $pass / FAIL $fail"
[ "$fail" -eq 0 ]
