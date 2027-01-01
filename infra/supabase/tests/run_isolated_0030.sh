#!/usr/bin/env bash
# run_isolated_0030.sh — 0030(과금 불명 중단을 재시작 뒤에도 유지)을 0012~0029 위에서 검증한다. 일회용 컨테이너 1개, 원격 접속·유료 호출 없음.
HERE0="$(cd "$(dirname "$0")" && pwd)"
eval "$(sed -n '/^set -uo pipefail/,/^echo "이미지/p' "$HERE0/run_isolated_0012.sh" | sed '$d' | sed 's/lavcca-sb0012-/lavcca-sb0030-/')"
UP="$SB/migrations/0030_unclear_billing_stop.sql"; DOWN="$SB/rollback/0030_unclear_billing_stop_down.sql"
q() { sql postgres -c "$1"; }
ppx() { sql supabase_admin -c "set role lavcca_llm_proxy_public" -c "$1"; }
at() { printf 'bbbbbbbb-0000-4000-8000-%012d' "$1"; }
mkpub() { q "update public.jobs set created_at = created_at - interval '2 days' where id like 'v30_%'" >/dev/null
  svc "select public.lavcca_create_internal_job('$1', 'minkyu', 'uploads/$1/a.mp4', 'a.mp4', true)" >/dev/null && svc "select public.lavcca_budget_submit('$1', 'minkyu', null, 1)" >/dev/null; run "$1" "$2"; }
run() { q "update public.jobs set status = 'running', attempt_id = '$2', started_at = now() where id = '$1'" >/dev/null
  svc "select public.lavcca_budget_prepare_run('$1', '$2')" >/dev/null; svc "select public.lavcca_budget_bind('$1', '$2')->>'code'"; }
llm() { ppx "select concat_ws('/', r->>'code', r->>'scope') from public.lavcca_public_llm_gate('$1', '$2', '$(cid "$3")', 'gemini-3.8-flash', ${4:-0.05}, '${5:-risk}') r"; }
auth() { ppx "select r->>'code' from public.lavcca_public_authorize('$1', '$2', true, 0.01, 'risk') r"; }
rec() { ppx "select public.lavcca_public_llm_record('$(cid "$1")', '$2', $3, null, null, '{\"http\": $4}')->>'code'"; }
vis() { ppx "select concat_ws('/', r->>'code', r->>'scope') from public.lavcca_public_vision_gate('$1', '$2', '$(cid "$3")', '${4:-logo}') r"; }
vrec() { ppx "select public.lavcca_public_vision_record('$(cid "$1")', '$2', $3)->>'code'"; }
settle() { svc "select public.lavcca_public_settle('$1', '$2', 0, null)->>'code'"; }
steps() { ppx "select public.lavcca_public_job_update('$1', '$2', '{\"error\": \"t\"}')"; }
base >/dev/null && for m in 0012_sandbox_llm_meter 0013_jobs_risk_genre 0014_llm_budget_busy 0015_sandbox_risk_budget 0016_jobs_canceled 0018_public_llm_meter 0022_public_llm_length_cap 0024_vision_cost_ledger 0026_llm_visual_stage 0028_llm_unknown_billing 0029_llm_genre_reserve; do
  sql postgres < "$SB/migrations/$m.sql" >/dev/null || { echo "준비 실패 $m"; exit 2; }; done
q "update public.vision_policy set active = true where version = 2" >/dev/null
schema > "$WORK/before.sql"

# ── 지금의 빈틈 ──
mkpub v30_0 "$(at 1)" >/dev/null; llm v30_0 "$(at 1)" 1 >/dev/null; rec 1 failed null 504 >/dev/null; settle v30_0 "$(at 1)" >/dev/null
check "적용 전 재현: 응답 유실 뒤 새 시도가 묶이고 새 유료 요청이 허용된다" same "$(run v30_0 "$(at 2)") $(llm v30_0 "$(at 2)" 2)" "BOUND GRANTED"
L0="$(q "select md5(string_agg(l::text, ',' order by id)) from public.cost_ledger l")"
check "0030 적용" sql postgres < "$UP"
check "이미 있는 원장 행 무변경" same "$(q "select md5(string_agg(l::text, ',' order by id)) from public.cost_ledger l")" "$L0"
check "적용 뒤 같은 작업은 막힌다" same "$(llm v30_0 "$(at 2)" 3)" "BILLING_UNCLEAR/job"

# ── LLM 응답 유실 → 전부 중단 ──
AT="$(at 10)"; mkpub v30_1 "$AT" >/dev/null
check "정상 호출과 확실한 거절(0달러) 뒤에는 계속" same "$(llm v30_1 "$AT" 11) $(rec 11 done 0.01 200) $(llm v30_1 "$AT" 12) $(rec 12 done 0 429) $(llm v30_1 "$AT" 13)" "GRANTED RECORDED GRANTED RECORDED GRANTED"
check "답은 받았는데 토큰 수가 없던 호출은 응답 유실이 아니다" same "$(rec 13 failed null 200) $(llm v30_1 "$AT" 14) $(llm v30_1 "$AT" 15)" "RECORDED GRANTED GRANTED"
check "공급자 5xx 기록 뒤 LLM·확인·Vision 모두 거절" same "$(rec 14 failed null 503) $(llm v30_1 "$AT" 16) $(auth v30_1 "$AT") $(vis v30_1 "$AT" 17)" "RECORDED BILLING_UNCLEAR/job BILLING_UNCLEAR BILLING_UNCLEAR/job"
check "중단 전에 보낸 요청의 기록과 상태 기록은 된다" same "$(rec 15 done 0.02 200) $(steps v30_1 "$AT")" "RECORDED 1"
check "거절은 행을 남기지 않는다" same "$(q "select count(*) from public.llm_calls where job_id = 'v30_1'")" 5
check "정산 1행, 두 번째는 거부" same "$(settle v30_1 "$AT") $(settle v30_1 "$AT") $(q "select count(*) from public.cost_ledger where job_id = 'v30_1' and kind = 'settle'")" "SETTLED ALREADY_SETTLED 1"
check "정산: 확인 0.03 + 모름 0.10" same "$(q "select concat_ws(' ', (detail->'event'->>'llm_known_usd')::numeric::real, (detail->'event'->>'llm_unknown_usd')::numeric::real) from public.cost_ledger where job_id = 'v30_1' and kind = 'settle'")" "0.03 0.1"
check "새 시도로 다시 떠도 막힌다" same "$(run v30_1 "$(at 11)") $(llm v30_1 "$(at 11)" 18) $(vis v30_1 "$(at 11)" 19)" "BOUND BILLING_UNCLEAR/job BILLING_UNCLEAR/job"

# ── 워커가 죽어 결과를 못 적은 호출 ──
AT="$(at 20)"; mkpub v30_2 "$AT" >/dev/null; llm v30_2 "$AT" 21 >/dev/null
check "같은 시도의 진행 중 호출은 막지 않는다" same "$(llm v30_2 "$AT" 22)" GRANTED
settle v30_2 "$AT" >/dev/null
check "앞 시도의 진행 중 기록(결과 모름)이 남으면 새 시도는 막힌다" same "$(run v30_2 "$(at 21)") $(llm v30_2 "$(at 21)" 23)" "BOUND BILLING_UNCLEAR/job"
check "늦게 온 결과가 정상이면 풀린다" same "$(rec 21 done 0.01 200) $(rec 22 done 0.01 200) $(llm v30_2 "$(at 21)" 24)" "RECORDED RECORDED GRANTED"

# ── Vision 응답 유실 → Vision 만 중단, LLM 은 예산 안에서 계속 ──
AT="$(at 30)"; mkpub v30_3 "$AT" >/dev/null
check "그림 하나의 오류(200)는 계속" same "$(vis v30_3 "$AT" 31) $(vrec 31 failed 200) $(vis v30_3 "$AT" 32)" "GRANTED RECORDED GRANTED"
check "Vision 유실 뒤 로고·역검색 모두 거절, LLM 은 계속" same "$(vrec 32 failed null) $(vis v30_3 "$AT" 33) $(vis v30_3 "$AT" 34 web) $(llm v30_3 "$AT" 35)" "RECORDED BILLING_UNCLEAR/copyright BILLING_UNCLEAR/copyright GRANTED"
check "그래도 LLM 은 작업 상한을 넘지 못한다" same "$(llm v30_3 "$AT" 36 0.9)" "LLM_BUDGET_EXCEEDED/job_cap"
rec 35 done 0.01 200 >/dev/null; settle v30_3 "$AT" >/dev/null
check "새 시도에서도 Vision 만 막힌다" same "$(run v30_3 "$(at 31)") $(vis v30_3 "$(at 31)" 37)" "BOUND BILLING_UNCLEAR/copyright"

# ── 긴급 중단이 먼저, 다른 작업은 무관, 동시 요청 ──
q "insert into public.control_flags (key, active, reason) values ('halt', true, 't') on conflict (key) do update set active = true" >/dev/null
check "긴급 중단은 HALTED 로" same "$(llm v30_1 "$(at 11)" 41)" HALTED
q "update public.control_flags set active = false where key = 'halt'" >/dev/null
settle v30_0 "$(at 2)" >/dev/null; settle v30_1 "$(at 11)" >/dev/null; settle v30_2 "$(at 21)" >/dev/null; settle v30_3 "$(at 31)" >/dev/null   # 시험 예산을 비운다
AT="$(at 40)"; mkpub v30_4 "$AT" >/dev/null
check "다른 작업은 영향 없음" same "$(llm v30_4 "$AT" 42)" GRANTED
# 앞뒤는 거래 번호로 가린다: 번호는 잠금을 얻은 뒤에 붙는다. 시각(now())은 잠금을 기다리기 전 값이라 순서가 뒤집혀 보인다
rec 42 failed null 504 > "$WORK/r42" & for i in 43 44 45 46 47 48; do llm v30_4 "$AT" "$i" > "$WORK/g$i" & done; wait
check "유실 기록과 동시에 온 요청: 기록 뒤의 것은 모두 거절" same "$(cat "$WORK/r42") $(llm v30_4 "$AT" 49) $(q "select count(*) from public.llm_calls c where job_id = 'v30_4' and xmin::text::bigint > (select xmin::text::bigint from public.llm_calls where call_id = '$(cid 42)')")" "RECORDED BILLING_UNCLEAR/job 0"
check "새 함수는 아무 역할도 직접 실행 못 함" expect_fail ppx "select public.lavcca_llm_unclear('v30_1', 'x')"
sandbox="$(at 50)"; mkrun v30_s "$sandbox" >/dev/null; px "select public.lavcca_llm_gate('v30_s', '$sandbox', '$(cid 51)', 'gemini-3.8-flash', 0.05)" >/dev/null; px "select public.lavcca_llm_record('$(cid 51)', 'failed', null, null, null, '{\"http\": 504}')" >/dev/null
check "Sandbox 도 같다" same "$(px "select public.lavcca_llm_gate('v30_s', '$sandbox', '$(cid 52)', 'gemini-3.8-flash', 0.05)->>'code'")" BILLING_UNCLEAR
# ── 정산이 오기 전에 워커가 죽고 새 시도가 뜬 경우 ──
settle v30_4 "$(at 40)" >/dev/null; AT="$(at 60)"; mkpub v30_5 "$AT" >/dev/null; llm v30_5 "$AT" 61 >/dev/null; rec 61 failed null 504 >/dev/null
q "update public.jobs set status = 'failed', error = 't' where id = 'v30_5'" >/dev/null
check "호출이 나간 예약은 해제되지 않는다" same "$(svc "select public.lavcca_budget_release('v30_5', 't')->>'code'")" BOUND
check "새 시도: 앞 예약은 전액으로 닫히고 새 유료 요청은 막힌다" same "$(run v30_5 "$(at 61)") $(llm v30_5 "$(at 61)" 62) $(q "select string_agg(seq || basis, ',') from public.cost_ledger where job_id = 'v30_5' and kind = 'settle'")" "BOUND BILLING_UNCLEAR/job 1unsettled_fullcharge"
check "늦게 온 앞 시도 정산은 두 번 적지 않는다" same "$(settle v30_5 "$AT") $(q "select count(*) from public.cost_ledger where job_id = 'v30_5' and kind = 'settle'")" "ALREADY_SETTLED 1"
check "되돌리기" sql postgres < "$DOWN"
schema > "$WORK/after.sql"
check "되돌리면 스키마 = 적용 전" diff "$WORK/before.sql" "$WORK/after.sql"
check "다시 적용" sql postgres < "$UP"
echo "결과: PASS $pass / FAIL $fail"
[ "$fail" -eq 0 ]
