#!/usr/bin/env bash
# run_isolated_0028.sh — 0028(확인된 LLM 비용과 과금 모름 예약액 분리)과 예산 경계를 …0011 + 0012~0016·0018·0022·0026 위에서 검증한다.
#   일회용 컨테이너 1개, 원격 접속·유료 호출 없음.
HERE0="$(cd "$(dirname "$0")" && pwd)"
eval "$(sed -n '/^set -uo pipefail/,/^echo "이미지/p' "$HERE0/run_isolated_0012.sh" | sed '$d' | sed 's/lavcca-sb0012-/lavcca-sb0028-/')"
UP="$SB/migrations/0028_llm_unknown_billing.sql"; DOWN="$SB/rollback/0028_llm_unknown_billing_down.sql"
q() { sql postgres -c "$1"; }
at() { printf 'eeeeeeee-0000-4000-8000-%012d' "$1"; }
gate() { px "select concat_ws('/', r->>'code', r->>'scope') from public.lavcca_llm_gate_v2('$1', '$2', '$(cid "$3")', 'gemini-3.8-flash', $4, '$5', 4) r"; }
rec() { px "select public.lavcca_llm_record('$(cid "$1")', '$2', $3, null, null, '{\"http\": $4}')->>'code'"; }
settle() { svc "select public.lavcca_sandbox_settle('$1', '$2', 0, null)->>'code'"; }
split() { q "select concat_ws(' ', (d->>'llm_usd')::numeric::real, (d->'event'->>'llm_known_usd')::numeric::real, (d->'event'->>'llm_unknown_usd')::numeric::real, d->'event'->>'llm_unknown_calls')
  from (select detail d from public.cost_ledger where job_id = '$1' and kind = 'settle') x"; }
flag() { q "insert into public.control_flags (key, active, reason) values ('$1', $2, 't') on conflict (key) do update set active = $2" >/dev/null; }
new() { q "update public.jobs set created_at = created_at - interval '2 days' where id like 'v28_%'" >/dev/null; mkrun "$1" "$2" >/dev/null && q "select public.lavcca_sandbox_set_video_sec('$1', '$2', 57)" >/dev/null; }
base >/dev/null && for m in 0012_sandbox_llm_meter 0013_jobs_risk_genre 0014_llm_budget_busy 0015_sandbox_risk_budget 0016_jobs_canceled 0018_public_llm_meter 0022_public_llm_length_cap 0026_llm_visual_stage; do
  sql postgres < "$SB/migrations/$m.sql" >/dev/null || { echo "준비 실패 $m"; exit 2; }; done
q "update public.sandbox_llm_policy set active = true where version = 1" >/dev/null
schema > "$WORK/before.sql"
new v28_0 "$(at 0)"; gate v28_0 "$(at 0)" 1 0.1 risk >/dev/null; rec 1 failed null 503 >/dev/null; settle v28_0 "$(at 0)" >/dev/null
L0="$(q "select md5(string_agg(l::text, ',' order by id)) from public.cost_ledger l")"
check "0028 적용" sql postgres < "$UP"
check "이미 있는 원장 행 무변경" same "$(q "select md5(string_agg(l::text, ',' order by id)) from public.cost_ledger l")" "$L0"

# ── 확인된 비용과 과금 모름을 나눠 적는다 ──
A1="$(at 1)"; new v28_1 "$A1"
gate v28_1 "$A1" 11 0.05 risk >/dev/null; rec 11 done 0.012 200 >/dev/null      # 정상
gate v28_1 "$A1" 12 0.06 risk >/dev/null; rec 12 failed null 503 >/dev/null     # 공급자 5xx
gate v28_1 "$A1" 13 0.07 risk >/dev/null; rec 13 failed null 429 >/dev/null     # 분당·종류 불명 429
gate v28_1 "$A1" 14 0.08 risk >/dev/null; rec 14 done 0 429 >/dev/null          # 일일 한도 거절
gate v28_1 "$A1" 15 0.09 risk >/dev/null                                        # 기록 유실(pending)
check "과금 모름을 나중에 0달러로 바꿀 수 없음" same "$(rec 12 done 0 200) $(q "select status || cost_usd from public.llm_calls where call_id = '$(cid 12)'")" "ALREADY_RECORDED failed0.060000"
check "정산: 합계 0.232 = 확인 0.012 + 모름 0.22(3건)" same "$(settle v28_1 "$A1") $(split v28_1)" "SETTLED 0.232 0.012 0.22 3"
check "작업 요약에도 같은 값" same "$(svc "select concat_ws(' ', (r->>'spent_usd')::numeric::real, (r->>'llm_known_usd')::numeric::real, (r->>'llm_unknown_usd')::numeric::real, r->>'llm_unknown_calls') from public.lavcca_llm_job_summary('v28_1') r")" "0.232 0.012 0.22 3"
check "두 번째 정산 거부, 정산 뒤 늦게 온 기록도 원장을 바꾸지 않음" same "$(rec 15 done 0.001 200) $(settle v28_1 "$A1") $(split v28_1) $(q "select count(*) from public.cost_ledger where job_id = 'v28_1' and kind = 'settle'")" "RECORDED ALREADY_SETTLED 0.232 0.012 0.22 3 1"
check "정산 뒤 새 유료 요청 거부" same "$(gate v28_1 "$A1" 16 0.01 risk)" NO_BOUND_RESERVATION
A2="$(at 2)"; new v28_2 "$A2"
check "호출이 없던 작업: 0 0 0" same "$(settle v28_2 "$A2") $(split v28_2)" "SETTLED 0 0 0 0"

# ── 예산 경계: 위험 판정 몫(risk_reserved)은 다른 차단을 넘지 못한다 ──
A3="$(at 3)"; new v28_3 "$A3"
check "다른 단계는 위험 판정 몫에서 막힘" same "$(gate v28_3 "$A3" 31 0.6 tier2)" LLM_BUDGET_EXCEEDED/risk_reserved
check "같은 금액의 위험 판정은 허용" same "$(gate v28_3 "$A3" 32 0.6 risk)" GRANTED
rec 32 failed null 503 >/dev/null
check "과금 모름 0.6 이 남아 위험 판정도 상한에서 막힘(자리 부족이 아님)" same "$(gate v28_3 "$A3" 33 0.4 risk)" LLM_BUDGET_EXCEEDED/job_cap
check "남은 상한 안이면 허용" same "$(gate v28_3 "$A3" 34 0.29 risk)" GRANTED
check "진행 중이라 모자라면 자리 부족" same "$(gate v28_3 "$A3" 35 0.2 risk)" LLM_BUDGET_BUSY/job_cap
rec 34 done 0 400 >/dev/null
flag halt true; check "긴급 중단이면 위험 판정도 거부" same "$(gate v28_3 "$A3" 36 0.01 risk)" HALTED; flag halt false
flag hold:program true; check "예산 보류면 위험 판정도 거부" same "$(gate v28_3 "$A3" 37 0.01 risk)" BUDGET_HOLD; flag hold:program false
check "거부는 행도 예약도 남기지 않음" same "$(q "select count(*) || ' ' || sum(max_usd) from public.llm_calls where job_id = 'v28_3'")" "2 0.890000"
flag halt true; check "중단 뒤에도 이미 보낸 요청의 기록과 정산은 된다" same "$(settle v28_3 "$A3") $(split v28_3)" "SETTLED 0.6 0 0.6 1"; flag halt false

# ── 동시: 기록·정산·새 요청이 겹쳐도 정산액 = 그때의 계량 합, 상한 안 ──
A4="$(at 4)"; new v28_4 "$A4"; for i in 41 42 43 44; do gate v28_4 "$A4" $i 0.2 risk >/dev/null; done; pids=()
rec 41 failed null 503 >/dev/null & pids+=($!); rec 42 done 0.05 200 >/dev/null & pids+=($!); settle v28_4 "$A4" > "$WORK/s1" & pids+=($!); settle v28_4 "$A4" > "$WORK/s2" & pids+=($!)
for i in 45 46; do gate v28_4 "$A4" $i 0.09 risk >/dev/null & pids+=($!); done; for p in "${pids[@]}"; do wait "$p"; done
check "동시에 두 번 정산해도 1행" same "$(cat "$WORK/s1" "$WORK/s2" | sort | tr '\n' ' ')$(q "select count(*) from public.cost_ledger where job_id = 'v28_4' and kind = 'settle'")" "ALREADY_SETTLED SETTLED 1"
check "합계 = 확인 + 모름, 상한 0.89433 안" same "$(q "select (d->>'llm_usd')::numeric = (d->'event'->>'llm_known_usd')::numeric + (d->'event'->>'llm_unknown_usd')::numeric and (d->>'llm_usd')::numeric <= 0.89433 from (select detail d from public.cost_ledger where job_id = 'v28_4' and kind = 'settle') x")" t
check "새 함수는 아무 역할도 실행 못 함" same "$(q "select bool_or(has_function_privilege(r, 'public.lavcca_llm_split(text,smallint)', 'execute')) from unnest(array['anon','authenticated','service_role','lavcca_llm_proxy','lavcca_llm_proxy_public']) r")" f
check "정산 함수 권한 그대로" same "$(q "select has_function_privilege('service_role', 'public.lavcca_public_settle(text,text,integer,jsonb)', 'execute') and not has_function_privilege('authenticated', 'public.lavcca_sandbox_settle(text,text,integer,jsonb)', 'execute')")" t
check "되돌리기" sql postgres < "$DOWN"; schema > "$WORK/after.sql"
check "되돌리면 스키마 = 적용 전" cmp -s "$WORK/before.sql" "$WORK/after.sql"
check "다시 적용" sql postgres < "$UP"
echo "결과: PASS $pass / FAIL $fail"
[ "$fail" -eq 0 ]
