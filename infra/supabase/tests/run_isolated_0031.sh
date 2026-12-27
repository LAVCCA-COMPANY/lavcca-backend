#!/usr/bin/env bash
# run_isolated_0031.sh — 0031(장르 몫을 남기는 범위)을 0026 만 있는 DB 와 0029 까지 있는 DB 양쪽에서 검증한다. 일회용 컨테이너 1개, 원격 접속 없음.
HERE0="$(cd "$(dirname "$0")" && pwd)"
eval "$(sed -n '/^set -uo pipefail/,/^echo "이미지/p' "$HERE0/run_isolated_0012.sh" | sed '$d' | sed 's/lavcca-sb0012-/lavcca-sb0031-/')"
UP="$SB/migrations/0031_llm_genre_reserve_scope.sql"; DOWN="$SB/rollback/0031_llm_genre_reserve_scope_down.sql"
UP29="$SB/migrations/0029_llm_genre_reserve.sql"; DOWN29="$SB/rollback/0029_llm_genre_reserve_down.sql"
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
hold() { can "$1" "$2" 0.01 "$3" | cut -d/ -f3; }
genre() { q "update public.jobs set risk_genre = $2 where id = '$1'" >/dev/null; }
# ── 1. 0029 를 적용한 곳 ──
sql postgres < "$UP29" >/dev/null; schema > "$WORK/at29.sql"
new v31_fix 1; genre v31_fix "'G01'"; new v31_auto 2; genre v31_auto "'auto'"; new v31_null 3; new v31_past 6
check "적용 전(0029): 장르를 고른 작업과 전사에서도 장르 몫을 남긴다" same "$(hold v31_fix 1 tier2) $(hold v31_auto 2 transcribe)" "0.380000 0.380000"
gate v31_past "$(at 6)" 1 0.2 transcribe >/dev/null   # 적용 전에 쓴 행이 적용 뒤 판단에 그대로 이어지는지
check "0031 적용(0029 위)" sql postgres < "$UP"
schema > "$WORK/on29.sql"
check "적용 전 호출 기록이 그대로 셈에 든다" same "$(q "select public.lavcca_llm_budget_check('v31_past', '$(at 6)', 1::smallint, 0.89433, 0.01, 'refine')->>'spent_usd'")" 0.200000
check "장르를 고른 작업은 어느 단계에서도 장르 몫을 남기지 않는다" same "$(for s in transcribe refine tier2 other genre; do hold v31_fix 1 $s; done | sort -u)" 0.340000
check "auto·고르지 않은 작업은 전사 말고는 장르 몫을 남긴다" same "$(for s in refine tier2 other; do hold v31_auto 2 $s; hold v31_null 3 $s; done | sort -u)" 0.380000
check "전사와 장르 호출은 위험 몫만 남긴다" same "$(for s in transcribe genre; do hold v31_auto 2 $s; hold v31_null 3 $s; done | sort -u)" 0.340000
check "위험·화면 판정과 옛 Proxy 경로(단계 null)는 몫이 없다" same "$(for s in risk visual; do hold v31_auto 2 $s; done | sort -u) $(q "select (public.lavcca_llm_budget_check('v31_auto', '$(at 2)', 1::smallint, 0.89433, 0.1, null)->>'risk_hold_usd')")" "0.000000 0.000000"
new v31_full 4
gate v31_full "$(at 4)" 11 0.514 transcribe >/dev/null
check "전사가 상한까지 예약한 동안 장르는 기다리고(BUSY)" same "$(can v31_full 4 0.04 genre)" "LLM_BUDGET_BUSY/risk_reserved/0.370000"
px "select public.lavcca_llm_record('$(cid 11)', 'done', 0.02, 1, 1, '{}')" >/dev/null 2>&1 || q "update public.llm_calls set status = 'done', cost_usd = 0.02 where job_id = 'v31_full'" >/dev/null
check "  전사가 실비로 정산되면 장르와 위험 몫이 모두 들어간다" same "$(gate v31_full "$(at 4)" 12 0.04 genre) $(can v31_full 4 0.37 risk | cut -d/ -f1)" "GRANTED/genre OK"
new v31_near 7
NEAR="$(gate v31_near "$(at 7)" 31 0.52 transcribe)"; q "update public.llm_calls set status = 'done', cost_usd = 0.52, finished_at = now() where job_id = 'v31_near'" >/dev/null
check "알려진 한계: 전사 실비가 예약에 가까우면 장르는 거절되고(미판정), 위험 몫은 그대로 남는다" same "$NEAR $(can v31_near 7 0.018 genre | cut -d/ -f1,2) $(can v31_near 7 0.37 risk | cut -d/ -f1)" "GRANTED/transcribe LLM_BUDGET_EXCEEDED/risk_reserved OK"
new v31_cap 5; genre v31_cap "'G01'"
check "상한은 그대로다: 고른 장르라도 위험 몫을 침범하면 거절" same "$(gate v31_cap "$(at 5)" 21 0.525 tier2) $(gate v31_cap "$(at 5)" 22 0.524 tier2)" "LLM_BUDGET_EXCEEDED/tier2 GRANTED/tier2"
check "다시 적용해도 같다" sql postgres < "$UP"
sql postgres < "$DOWN" >/dev/null; schema > "$WORK/back29.sql"
check "되돌리면 0029 상태와 같다" cmp -s "$WORK/at29.sql" "$WORK/back29.sql"
# ── 2. 0029 가 없는 곳 ──
sql postgres < "$DOWN29" >/dev/null; schema > "$WORK/at26.sql"
check "0029 를 되돌리면 처음과 같다" cmp -s "$WORK/before.sql" "$WORK/at26.sql"
check "0031 적용(0029 없이)" sql postgres < "$UP"
schema > "$WORK/on26.sql"
check "어느 쪽에서 적용해도 같은 함수가 된다" cmp -s "$WORK/on29.sql" "$WORK/on26.sql"
sql postgres < "$DOWN29" >/dev/null; schema > "$WORK/back26.sql"
check "0029 되돌리기 파일로 0026 상태로 돌아간다" cmp -s "$WORK/before.sql" "$WORK/back26.sql"
# ── 3. 잘못된 조합 ──
refused() { ! sql postgres < "$UP" >/dev/null 2>&1; }
sql postgres < "$UP" >/dev/null 2>&1; schema > "$WORK/pre.sql"
q "alter table public.sandbox_llm_policy disable trigger all" >/dev/null 2>&1; q "alter table public.sandbox_llm_policy drop constraint sandbox_llm_policy_params_check; insert into public.sandbox_llm_policy (version, active, params) select 99, false, params || '{\"genre_reserve_usd\": 0.03}' from public.sandbox_llm_policy where version = 1" >/dev/null
check "0027 제출본의 정책 항목이 있으면 적용을 거부한다" refused
cleanup v31_
echo "결과: PASS $pass / FAIL $fail"
[ "$fail" -eq 0 ]
