#!/usr/bin/env bash
# run_isolated_0023.sh — 0023(2027 예약 계수)을 dev 와 같은 상태(…0011 + 0012~0016) 위에서 검증한다.
#   일회용 supabase/postgres 컨테이너 1개. 원격 DB 접속·유료 호출 없음. Docker 필요.   bash infra/supabase/tests/run_isolated_0023.sh
HERE0="$(cd "$(dirname "$0")" && pwd)"
eval "$(sed -n '/^set -uo pipefail/,/^echo "이미지/p' "$HERE0/run_isolated_0012.sh" | sed '$d' | sed 's/lavcca-sb0012-/lavcca-sb0023-/')"
UP="$SB/migrations/0023_estimate_params_2027.sql"; RAW="$SB/manual/0023_estimate_params_2027_activate.sql"; DOWN="$SB/rollback/0023_estimate_params_2027_down.sql"
NEWP='{"gemini-3.8-flash":{"in":1.50,"out":7.50},"gemini-3.6-flash":{"in":1.5,"out":7.5}}'; OLDP='{"gemini-3.8-flash":{"in":0.75,"out":3.75},"gemini-3.6-flash":{"in":0.75,"out":3.75}}'
on() { sed -e "s|<공용 Proxy LLM_PRICES_PER_1M>|$1|" -e "s|<Sandbox Proxy LLM_PRICES_PER_1M>|$2|" "$RAW"; }
# 켜기가 바로 그 까닭으로 멈추고 활성 버전이 1 그대로인지 본다
stops() { local o; o="$(sql postgres 2>&1)" && return 1; [[ "$o" == *"$1"* ]] && same "$(sql postgres -c "select string_agg(version::text, ',') from public.estimate_params where active")" 1; }
# 픽스처의 대기·실행 작업까지 모두 끝냈다가 되돌린다
finish() { sql postgres -c "create table if not exists public.t_open(id text, status text)" -c "truncate public.t_open" \
  -c "insert into public.t_open select id, status from public.jobs where status in ('queued', 'running')" -c "update public.jobs set status = 'ok' where status in ('queued', 'running')"; }
reopen() { sql postgres -c "update public.jobs j set status = t.status from public.t_open t where t.id = j.id"; }
est() { sql postgres -c "select (public.lavcca_budget_estimate($1)->>'reserve_usd')::numeric || '/' || (public.lavcca_budget_estimate($1)->>'llm_cap_usd')::numeric"; }
ledger() { sql postgres -c "select md5(coalesce(string_agg(l::text, ',' order by id), '')) from public.cost_ledger l"; }
cap() { px "select public.lavcca_sandbox_authorize('$1', '$2', true, 0)->>'cap_usd'"; }
base >/dev/null && for m in 0012_sandbox_llm_meter 0013_jobs_risk_genre 0014_llm_budget_busy 0015_sandbox_risk_budget 0016_jobs_canceled; do
  mig "migrations/$m.sql" >/dev/null || { echo "준비 실패 $m"; exit 2; }; done
A1=aaaaaaaa-0000-4000-8000-000000000231; A2=aaaaaaaa-0000-4000-8000-000000000232

check "적용 전 예약(저작권 포함·제외)" same "$(est true) $(est false)" "1.40/0.894330 1.30/0.894330"
check "적용 전 작업 1건 예약" mkrun p23_1 $A1
C0="$(checksum)"; L0="$(ledger)"; V1="$(sql postgres -c "select params from public.estimate_params where version = 1")"
ON="$(mktemp)"; on "$NEWP" "$NEWP" > "$ON"
check "작업이 실행 중이면 켜기 거부" stops "대기·실행 중인 작업" < "$ON"
check "작업 끝냄" finish
check "넣기 전 켜기 거부" stops "버전 1 활성" < "$ON"
check "0023 넣기" sql postgres < "$UP"
check "넣기만으로는 예약·활성 버전 무변경" same "$(est true) $(est false) $(sql postgres -c "select string_agg(version::text, ',') from public.estimate_params where active")" "1.40/0.894330 1.30/0.894330 1"
check "켜기 전 되돌리기" sql postgres < "$DOWN"
check "다시 넣기" sql postgres < "$UP"
check "Proxy 단가를 안 붙이면 켜기 거부" stops "붙이지 않음" < "$RAW"
check "공용 Proxy 가 옛 단가면 켜기 거부" stops "2027년 단가와 다름" < <(on "$OLDP" "$NEWP")
check "Sandbox Proxy 가 옛 단가면 켜기 거부" stops "2027년 단가와 다름" < <(on "$NEWP" "$OLDP")
check "정책 켬" sql postgres -c "update public.sandbox_llm_policy set active = true where version = 1"
check "길이별 정책이 켜져 있으면 켜기 거부" stops "sandbox_llm_policy 가 켜져 있음" < "$ON"
check "정책 끔" sql postgres -c "update public.sandbox_llm_policy set active = false where version = 1"
check "켜기" sql postgres < "$ON"
check "작업 상태 되돌림(아래 비교용)" reopen
check "다시 켜기 거부" expect_fail sql postgres < "$ON"
check "켠 뒤 다시 넣기 거부" expect_fail sql postgres < "$UP"
check "작업·원장·버전 1 계수 보존" same "$(checksum) $(ledger) $(sql postgres -c "select params from public.estimate_params where version = 1")" "$C0 $L0 $V1"
check "켠 뒤 예약(저작권 포함·제외)" same "$(est true) $(est false)" "2.25/1.788660 2.15/1.788660"
check "바뀐 계수는 llm_a·llm_b·source 뿐" same "$(sql postgres -c "select string_agg(b.key, ',' order by b.key) from public.estimate_params a, public.estimate_params c, jsonb_each(c.params) b
  where a.version = 1 and c.version = 2 and a.params->b.key is distinct from b.value")" "llm_a,llm_b,source"
check "켜기 전에 잡은 예약은 옛 상한" same "$(cap p23_1 $A1)" "0.894330"
check "켠 뒤 작업 예약" mkrun p23_2 $A2
check "켠 뒤 예약은 새 상한" same "$(cap p23_2 $A2)" "1.788660"
check "되돌리기" sql postgres < "$DOWN"
check "되돌리기 재실행 거부" expect_fail sql postgres < "$DOWN"
check "되돌린 뒤 예약 = 적용 전" same "$(est true) $(est false)" "1.40/0.894330 1.30/0.894330"
check "버전 2 로 잡은 예약은 되돌린 뒤에도 자기 상한" same "$(cap p23_2 $A2)" "1.788660"
check "작업 모두 끝냄" finish
check "되돌린 뒤 다시 넣기·켜기 가능" sql postgres < <(cat "$UP" "$ON")
rm -f "$ON"; echo "합계 PASS $pass / FAIL $fail"; [ "$fail" = 0 ]
