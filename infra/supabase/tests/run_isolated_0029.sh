#!/usr/bin/env bash
# run_isolated_0029.sh — 0029(장르 판정 몫)를 …0011 + 0012~0016·0018·0022·0026 위에서 검증한다. 일회용 컨테이너 1개, 원격 접속 없음.
HERE0="$(cd "$(dirname "$0")" && pwd)"
eval "$(sed -n '/^set -uo pipefail/,/^echo "이미지/p' "$HERE0/run_isolated_0012.sh" | sed '$d' | sed 's/lavcca-sb0012-/lavcca-sb0029-/')"
UP="$SB/migrations/0029_llm_genre_reserve.sql"; DOWN="$SB/rollback/0029_llm_genre_reserve_down.sql"
q() { sql postgres -c "$1"; }
gate() { px "select r->>'code' || '/' || coalesce(r->>'stage', '') from public.lavcca_llm_gate_v2('$1', '$2', '$(cid "$3")', 'gemini-3.8-flash', $4, '$5', 4) r"; }
at() { printf 'ffffffff-0000-4000-8000-%012d' "$1"; }
base >/dev/null && for m in 0012_sandbox_llm_meter 0013_jobs_risk_genre 0014_llm_budget_busy 0015_sandbox_risk_budget 0016_jobs_canceled 0018_public_llm_meter 0022_public_llm_length_cap 0026_llm_visual_stage; do
  sql postgres < "$SB/migrations/$m.sql" >/dev/null || { echo "준비 실패 $m"; exit 2; }; done
q "update public.sandbox_llm_policy set active = true where version = 1" >/dev/null
schema > "$WORK/before.sql"
# 시험용 정책: 상한 0.89433, 위험 몫 = (호출 수 − 1) × 0.03 + 0.28(0015 정책 v1) → 호출 수 신고 전 3회 0.34, 신고 뒤 4회 0.37
new() { mkrun "$1" "$(at "$2")" >/dev/null && q "select public.lavcca_sandbox_set_video_sec('$1', '$(at "$2")', 57)" >/dev/null; q "update public.jobs set created_at = created_at - interval '2 days' where id = '$1'" >/dev/null; }
can() { q "select r->>'code' || '/' || coalesce(r->>'scope', '') || '/' || (r->>'risk_hold_usd') from (select coalesce(b || case when (b->>'ok')::boolean then '{\"code\": \"OK\"}'::jsonb else '{}'::jsonb end, '{}') r from public.lavcca_llm_budget_check('$1', '$(at "$2")', 1::smallint, 0.89433, $3, '$4') b) x"; }
new v29_old 1
check "적용 전 재현: 앞 단계가 채우면 장르가 risk_reserved" same "$(gate v29_old "$(at 1)" 1 0.52 tier2) $(can v29_old 1 0.031 genre)" "GRANTED/tier2 LLM_BUDGET_BUSY/risk_reserved/0.370000"
check "0029 적용" sql postgres < "$UP"
new v29_a 2
H="$(can v29_a 2 0.01 tier2 | cut -d/ -f3)"
check "장르 전에는 다른 단계가 위험 몫 + 장르 몫을 남긴다" same "$H" 0.380000
check "  남는 몫까지는 허용, 넘으면 거절" same "$(can v29_a 2 0.48433 tier2 | cut -d/ -f1) $(gate v29_a "$(at 2)" 11 0.484331 tier2)" "OK LLM_BUDGET_EXCEEDED/tier2"
check "앞 단계가 가득 채워도 장르가 나간다" same "$(gate v29_a "$(at 2)" 12 0.48433 tier2) $(gate v29_a "$(at 2)" 13 0.04 genre)" "GRANTED/tier2 GRANTED/genre"
check "장르 뒤에도 위험 몫 0.37 이 그대로 남는다" same "$(can v29_a 2 0.000001 tier2 | cut -d/ -f2) $(can v29_a 2 0.37 risk | cut -d/ -f1)" "risk_reserved OK"
check "전체 상한을 넘는 위험 요청은 거절" same "$(gate v29_a "$(at 2)" 14 0.370001 risk)" "LLM_BUDGET_BUSY/risk"
check "위험 몫을 다 써도 합계 = 상한" same "$(gate v29_a "$(at 2)" 15 0.37 risk) $(q "select sum(max_usd) from public.llm_calls where job_id = 'v29_a'")" "GRANTED/risk 0.894330"
new v29_b 3
check "장르가 제 몫보다 커서 위험 몫을 침범하면 거절" same "$(gate v29_b "$(at 3)" 21 0.48433 tier2) $(can v29_b 3 0.05 genre | cut -d/ -f2)" "GRANTED/tier2 risk_reserved"
new v29_c 4
gate v29_c "$(at 4)" 31 0.02 genre >/dev/null
check "장르를 했으면 장르 몫을 더 남기지 않는다" same "$(can v29_c 4 0.01 tier2 | cut -d/ -f3)" 0.370000
new v29_d 5
gate v29_d "$(at 5)" 41 0.1 visual >/dev/null
check "장르가 정해져 위험·화면 판정을 시작했으면 장르 몫 없음" same "$(can v29_d 5 0.01 tier2 | cut -d/ -f3)" 0.340000
new v29_e 6
for i in 51 52 53; do gate v29_e "$(at 6)" "$i" 0.3 tier2 > "$WORK/e$i" & done; gate v29_e "$(at 6)" 54 0.04 genre > "$WORK/e54" & wait
check "앞 단계 3개와 장르가 동시에 와도 장르가 나가고 위험 몫이 남는다" same "$(cat "$WORK/e54") $(q "select sum(max_usd) <= 0.52433 from public.llm_calls where job_id = 'v29_e'") $(can v29_e 6 0.37 risk | cut -d/ -f1)" "GRANTED/genre t OK"
check "옛 Proxy 경로(단계 null)와 정책 없는 작업은 그대로" same "$(q "select (public.lavcca_llm_budget_check('v29_a', '$(at 2)', 1::smallint, 0.89433, 0.1, null)->>'risk_hold_usd') || ' ' || (public.lavcca_llm_budget_check('nojob', '$(at 9)', 1::smallint, 0.89433, 0.1, 'tier2')->>'risk_hold_usd')")" "0.000000 0.000000"
cleanup v29_
sql postgres < "$DOWN" >/dev/null; schema > "$WORK/after.sql"
check "되돌리면 스키마 = 적용 전" cmp -s "$WORK/before.sql" "$WORK/after.sql"
echo "결과: PASS $pass / FAIL $fail"
[ "$fail" -eq 0 ]
