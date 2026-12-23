#!/usr/bin/env bash
# run_isolated_0026.sh — 0026(화면 판정 단계 visual)을 …0011 + 0012~0016·0018·0022 위에서 검증한다. 일회용 컨테이너 1개, 원격 접속 없음.
HERE0="$(cd "$(dirname "$0")" && pwd)"
eval "$(sed -n '/^set -uo pipefail/,/^echo "이미지/p' "$HERE0/run_isolated_0012.sh" | sed '$d' | sed 's/lavcca-sb0012-/lavcca-sb0026-/')"
UP="$SB/migrations/0026_llm_visual_stage.sql"; DOWN="$SB/rollback/0026_llm_visual_stage_down.sql"
q() { sql postgres -c "$1"; }
gate() { px "select r->>'code' || '/' || coalesce(r->>'stage', '') from public.lavcca_llm_gate_v2('$1', '$2', '$(cid "$3")', 'gemini-3.8-flash', $4, '$5', 4) r"; }
at() { printf 'ffffffff-0000-4000-8000-%012d' "$1"; }
ask() { q "select string_agg(public.lavcca_llm_budget_check('$1', '$2', 1::smallint, 0.89433, u, s)::text, ' ' order by u, s) from unnest(array[0.01, 0.1, 0.3, 0.5, 0.8]) u, unnest(array['tier2', 'other', 'risk']) s"; }
base >/dev/null && for m in 0012_sandbox_llm_meter 0013_jobs_risk_genre 0014_llm_budget_busy 0015_sandbox_risk_budget 0016_jobs_canceled 0018_public_llm_meter 0022_public_llm_length_cap; do
  sql postgres < "$SB/migrations/$m.sql" >/dev/null || { echo "준비 실패 $m"; exit 2; }; done
q "update public.sandbox_llm_policy set active = true where version = 1" >/dev/null
schema > "$WORK/before.sql"
mkrun v26_old "$(at 0)" >/dev/null
check "적용 전 DB 는 visual 을 거절하지 않고 other 로 적음(새 Proxy 가 먼저 떠도 안전)" same "$(gate v26_old "$(at 0)" 1 0.01 visual)" GRANTED/other
L0="$(q "select md5(string_agg(c::text, ',' order by call_id)) from public.llm_calls c")"
check "0026 적용" sql postgres < "$UP"
check "기존 계량 행 무변경" same "$(q "select md5(string_agg(c::text, ',' order by call_id)) from public.llm_calls c")" "$L0"
for s in risk visual; do   # 같은 호출을 단계 이름만 다르게 적은 두 작업
  j="v26_$s"; a="$(at $([ $s = risk ] && echo 1 || echo 2))"; k=$([ $s = risk ] && echo 100 || echo 200)
  mkrun "$j" "$a" >/dev/null && q "select public.lavcca_sandbox_set_video_sec('$j', '$a', 57)" >/dev/null
  check "$s 로 기록" same "$(gate "$j" "$a" $((k + 1)) 0.2 $s) $(gate "$j" "$a" $((k + 2)) 0.1 tier2)" "GRANTED/$s GRANTED/tier2"
done
check "예산 판단이 단계 이름과 무관하게 같음(금액 5 × 단계 3)" same "$(ask v26_visual "$(at 2)")" "$(ask v26_risk "$(at 1)")"
check "visual 요청 자체도 risk 와 같은 판단(보호 몫을 쓸 수 있음)" same \
  "$(q "select string_agg((public.lavcca_llm_budget_check('v26_old', '$(at 0)', 1::smallint, 0.89433, u, 'visual') - 'stage')::text, ' ' order by u) from unnest(array[0.1, 0.6, 0.8, 0.9]) u")" \
  "$(q "select string_agg((public.lavcca_llm_budget_check('v26_old', '$(at 0)', 1::smallint, 0.89433, u, 'risk') - 'stage')::text, ' ' order by u) from unnest(array[0.1, 0.6, 0.8, 0.9]) u")"
# PM 73차 2절: 관문에서 거부된 요청은 행도 예약도 없다 → 추가 화면을 뺀 한 번의 새 요청이 중복 없이 예약된다
q "update public.jobs set created_at = created_at - interval '2 days' where id = 'v26_old'" >/dev/null   # 하루 3건 한도
mkrun v26_fill "$(at 3)" >/dev/null && q "select public.lavcca_sandbox_set_video_sec('v26_fill', '$(at 3)', 57)" >/dev/null   # 상한 0.89433
rows() { q "select count(*) || ' ' || coalesce(sum(max_usd), 0) from public.llm_calls where job_id = 'v26_fill'"; }
check "상한을 넘는 요청은 EXCEEDED, 행·예약 0" same "$(gate v26_fill "$(at 3)" 301 0.95 risk) $(rows)" "LLM_BUDGET_EXCEEDED/risk 0 0"
for i in 302 303 304; do gate v26_fill "$(at 3)" "$i" 0.6 risk > "$WORK/g$i" & done; wait
check "동시에 3개가 와도 상한 안의 1개만 예약" same "$(cat "$WORK"/g30[234] | sort | tr '\n' ' ')$(rows)" "GRANTED/risk LLM_BUDGET_BUSY/risk LLM_BUDGET_BUSY/risk 1 0.600000"
check "두 번째도 상한을 넘으면 거부, 행 그대로" same "$(gate v26_fill "$(at 3)" 305 0.95 risk) $(rows)" "LLM_BUDGET_EXCEEDED/risk 1 0.600000"
check "모르는 단계는 여전히 other" same "$(q "select public.lavcca_llm_stage('screen') || public.lavcca_llm_stage(null) || public.lavcca_llm_stage('visual')")" otherothervisual
check "함수 권한 무변경" same "$(q "select has_function_privilege('authenticated', 'public.lavcca_llm_budget_check(text,text,smallint,numeric,numeric,text)', 'execute')")" "$(q "select has_function_privilege('authenticated', 'public.lavcca_llm_spent(text,smallint)', 'execute')")"
check "visual 행이 있는 채 되돌리기" sql postgres < "$DOWN"
check "  기록은 남고 새 호출은 other" same "$(q "select count(*) from public.llm_calls where stage = 'visual'") $(gate v26_visual "$(at 2)" 203 0.01 visual)" "1 GRANTED/other"
check "  다시 적용" sql postgres < "$UP"
cleanup v26_
sql postgres < "$DOWN" >/dev/null; schema > "$WORK/after.sql"
check "visual 행이 없을 때 되돌리면 스키마 = 적용 전" cmp -s "$WORK/before.sql" "$WORK/after.sql"
echo "결과: PASS $pass / FAIL $fail"
[ "$fail" -eq 0 ]
