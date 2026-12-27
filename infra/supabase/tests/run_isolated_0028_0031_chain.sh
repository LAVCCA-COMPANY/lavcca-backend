#!/usr/bin/env bash
# run_isolated_0028_0031_chain.sh — 0028→0029→0030→0031 을 차례로 적용하고 역순으로 되돌린다(PM 99차 C28). 도중 실패·기존 행·실행 중 작업도 본다.
# 파일마다의 자세한 동작은 run_isolated_0028~0031.sh. 일회용 컨테이너 1개, 원격 접속·유료 호출 없음.
HERE0="$(cd "$(dirname "$0")" && pwd)"
eval "$(sed -n '/^set -uo pipefail/,/^echo "이미지/p' "$HERE0/run_isolated_0012.sh" | sed '$d' | sed 's/lavcca-sb0012-/lavcca-sbchain-/')"
eval "$(sed -n '/^q() {/,/^steps() {/p' "$HERE0/run_isolated_0030.sh" | sed 's/v30_/vch_/g')"
FILES=(0028_llm_unknown_billing 0029_llm_genre_reserve 0030_unclear_billing_stop 0031_llm_genre_reserve_scope)
base >/dev/null && for m in 0012_sandbox_llm_meter 0013_jobs_risk_genre 0014_llm_budget_busy 0015_sandbox_risk_budget 0016_jobs_canceled 0018_public_llm_meter 0022_public_llm_length_cap 0024_vision_cost_ledger 0026_llm_visual_stage; do
  sql postgres < "$SB/migrations/$m.sql" >/dev/null || { echo "준비 실패 $m"; exit 2; }; done
q "update public.vision_policy set active = true where version = 2; update public.public_llm_policy set active = true where version = 1" >/dev/null
rows() { q "select concat_ws(' ', (select md5(string_agg(l::text, ',' order by id)) from public.cost_ledger l), (select md5(string_agg(c::text, ',' order by call_id)) from public.llm_calls c), (select md5(string_agg(j::text, ',' order by id)) from public.jobs j))"; }
hold() { q "select b->>'risk_hold_usd' from public.lavcca_llm_budget_check('$1', '$2', 1::smallint, 0.89433, 0.01, '$3') b"; }

A1="$(at 1)"; A2="$(at 2)"
mkpub vch_done "$A1" >/dev/null; llm vch_done "$A1" 1 >/dev/null; rec 1 done 0.02 200 >/dev/null; settle vch_done "$A1" >/dev/null   # 끝난 작업
mkpub vch_live "$A2" >/dev/null; llm vch_live "$A2" 2 0.05 refine >/dev/null                                                                    # 적용하는 동안 실행 중(호출 1건 진행 중)
R0="$(rows)"; schema > "$WORK/s0.sql"
i=0
for m in "${FILES[@]}"; do
  sed 's/^commit;$/select 1 \/ 0;\ncommit;/' "$SB/migrations/$m.sql" > "$WORK/broken.sql"
  check "$m: 끝에서 실패하면 아무것도 남지 않는다" bash -c 'grep -q "1 / 0" "$0"' "$WORK/broken.sql"
  sql postgres < "$WORK/broken.sql" >/dev/null 2>&1 && { echo "FAIL  깨진 파일이 성공함"; fail=$((fail+1)); }
  schema > "$WORK/half.sql"; check "  스키마 그대로" cmp -s "$WORK/s$i.sql" "$WORK/half.sql"
  check "$m 적용" sql postgres < "$SB/migrations/$m.sql"
  i=$((i+1)); schema > "$WORK/s$i.sql"
  check "  기존 작업·원장·호출 기록 그대로" same "$(rows)" "$R0"
done
check "실행 중이던 작업: 진행 중 호출이 기록되고 다음 호출도 된다" same "$(rec 2 done 0.03 200) $(llm vch_live "$A2" 3 0.05 refine)" "RECORDED GRANTED"
check "네 파일이 함께 맞물린다: 고르지 않은 장르는 전사만 몫에서 빠진다" same "$(hold vch_live "$A2" tier2) $(hold vch_live "$A2" transcribe)" "0.380000 0.340000"
check "  응답 유실 뒤 새 유료 요청은 막힌다" same "$(rec 3 failed null 504) $(llm vch_live "$A2" 4 0.05 genre)" "RECORDED BILLING_UNCLEAR/job"
check "  정산은 1번, 확인 0.03 + 모름 0.05" same "$(settle vch_live "$A2") $(settle vch_live "$A2") $(q "select concat_ws(' ', (detail->'event'->>'llm_known_usd')::numeric::real, (detail->'event'->>'llm_unknown_usd')::numeric::real) from public.cost_ledger where job_id = 'vch_live' and kind = 'settle'")" "SETTLED ALREADY_SETTLED 0.03 0.05"
R1="$(rows)"
for ((i=${#FILES[@]}-1; i>=0; i--)); do
  check "${FILES[$i]} 되돌리기" sql postgres < "$SB/rollback/${FILES[$i]}_down.sql"
  schema > "$WORK/back.sql"; check "  적용 전 스키마와 같다" cmp -s "$WORK/s$i.sql" "$WORK/back.sql"
done
check "되돌린 뒤에도 정산 기록은 그대로" same "$(rows)" "$R1"
check "되돌린 뒤 새 작업이 돈다" same "$(mkpub vch_new "$(at 3)") $(llm vch_new "$(at 3)" 9)" "BOUND GRANTED"
echo "결과: PASS $pass / FAIL $fail"
[ "$fail" -eq 0 ]
