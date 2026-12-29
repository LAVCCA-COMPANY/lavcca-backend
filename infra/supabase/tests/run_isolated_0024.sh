#!/usr/bin/env bash
# run_isolated_0024.sh — 0024(Vision 비용 원장)를 dev 와 같은 상태(…0011 + 0012~0016) + 0018·0022 위에서 검증한다.
#   일회용 supabase/postgres 컨테이너 1개. 원격 DB 접속·유료 호출 없음. Docker 필요.   bash infra/supabase/tests/run_isolated_0024.sh
HERE0="$(cd "$(dirname "$0")" && pwd)"
eval "$(sed -n '/^set -uo pipefail/,/^echo "이미지/p' "$HERE0/run_isolated_0012.sh" | sed '$d' | sed 's/lavcca-sb0012-/lavcca-sb0024-/')"
UP="$SB/migrations/0024_vision_cost_ledger.sql"; DOWN="$SB/rollback/0024_vision_cost_ledger_down.sql"
q() { sql postgres -c "$1"; }
ppx() { sql supabase_admin -c "set role lavcca_llm_proxy_public" -c "$1"; }   # 공용 Proxy 역할(시험에서만 관리자가 SET ROLE)
at() { printf 'dddddddd-0000-4000-8000-%012d' "$1"; }
# 공용 작업: 생성 → 제출(예약) → claim → bind. <id> <attempt> [저작권 true|false]. 하루 3건 제한 때문에 앞 작업은 어제로 옮긴다
mkpub() {
  q "update public.jobs set created_at = created_at - interval '2 days' where id like 'v24_%'" >/dev/null &&
  svc "select public.lavcca_create_internal_job('$1', 'minkyu', 'uploads/$1/a.mp4', 'a.mp4', ${3:-true})" >/dev/null &&
  svc "select public.lavcca_budget_submit('$1', 'minkyu', null, 1)->>'code'" >/dev/null &&
  q "update public.jobs set status = 'running', attempt_id = '$2', started_at = now() where id = '$1'" >/dev/null &&
  same "$(svc "select public.lavcca_budget_bind('$1', '$2')->>'code'")" BOUND
}
gate() { ppx "select public.lavcca_public_vision_gate('$1', '$2', '$3', '$4')->>'code'"; }
rec() { ppx "select public.lavcca_public_vision_record('$1', '$2', $3)->>'code'"; }
settle() { svc "select public.lavcca_public_settle('$1', '$2', 0, null)->>'code'"; }
settled() { q "select (detail->>'vision_usd')::numeric || '/' || coalesce(detail->'vision'->>'source', 'fixed') || '/' || amount_usd from public.cost_ledger where job_id = '$1' and kind = 'settle'"; }
vis() { q "select concat_ws(',', v->>'logo_sent', v->>'web_sent', (v->>'logo_usd')::numeric::real, (v->>'web_usd')::numeric::real, (v->>'text_usd')::numeric::real, v->>'unknown', (v->>'unused_usd')::numeric::real)
  from (select detail->'vision' v from public.cost_ledger where job_id = '$1' and kind = 'settle') x"; }
use() { q "update public.vision_policy set active = false where active; update public.vision_policy set active = true where version = $1" >/dev/null; }
est() { q "select (public.lavcca_budget_estimate(true)->>'reserve_usd')::numeric || '/' || (public.lavcca_budget_estimate(false)->>'reserve_usd')::numeric"; }
ledger() { q "select md5(coalesce(string_agg(l::text, ',' order by id), '')) from public.cost_ledger l"; }
acl() {   # 이번에 만들거나 바꾼 함수만(트리거 함수 5개는 기본 권한이 넓은 새 DB 에서 원래 f — fn_acl_verify.sql 머리말)
  local o; o="$(q "$(cat "$SB/tests/fn_acl_verify.sql")" | grep -E '^lavcca_(vision|public_vision|budget_(estimate|settle))')"
  same "$(echo "$o" | wc -l) $(echo "$o" | awk -F'|' '$2 != "t"' | wc -l)" "8 0" || { echo "$o"; return 1; }; }

base >/dev/null && for m in 0012_sandbox_llm_meter 0013_jobs_risk_genre 0014_llm_budget_busy 0015_sandbox_risk_budget 0016_jobs_canceled 0018_public_llm_meter; do
  mig "migrations/$m.sql" >/dev/null || { echo "준비 실패 $m"; exit 2; }; done
check "0022 전에는 적용 거부" expect_fail sql postgres < "$UP"
sql postgres < "$SB/migrations/0022_public_llm_length_cap.sql" >/dev/null || exit 2
schema > "$WORK/before.sql"

# ── 적용 전후 같음(기존 원장 하위 호환) ──
check "적용 전에 잡은 예약 1건(v24_0)" mkpub v24_0 "$(at 0)"
check "적용 전에 끝난 작업 1건(v24_1)" mkpub v24_1 "$(at 1)"
check "  정산" same "$(settle v24_1 "$(at 1)")" SETTLED
E0="$(est)"; L0="$(ledger)"; J0="$(checksum)"
check "0024 적용" sql postgres < "$UP"
check "다시 적용 거부" expect_fail sql postgres < "$UP"
check "기존 작업·원장 행 무변경" same "$(checksum) $(ledger)" "$J0 $L0"
check "정책을 켜기 전 예약액 무변경" same "$(est)" "$E0"
check "정책을 켜기 전 gate 거부" same "$(gate v24_0 "$(at 0)" "$(cid 1)" logo)" VISION_NOT_RESERVED
use 2
check "적용 전에 잡은 예약은 정책을 켠 뒤에도 고정액으로 정산" same "$(settle v24_0 "$(at 0)") $(settled v24_0)" "SETTLED 0.10/fixed/$(q "select amount_usd from public.cost_ledger where job_id = 'v24_1' and kind = 'settle'")"

# ── 정책 2(Proxy 경유): 예약 = 상한, 정산 = 호출 기록 ──
check "켠 뒤 예약: 저작권 포함 \$2.00, 제외는 그대로" same "$(est)" "2.00/${E0#*/}"
mkpub v24_2 "$(at 2)"
check "호출 0회 → Vision \$0" same "$(settle v24_2 "$(at 2)") $(settled v24_2 | cut -d/ -f1,2)" "SETTLED 0/meter"
mkpub v24_3 "$(at 3)"; A3="$(at 3)"
for i in 1 2 3; do gate v24_3 "$A3" "$(cid "$i")" logo >/dev/null; done; gate v24_3 "$A3" "$(cid 4)" web >/dev/null
check "정상 응답 기록" same "$(rec "$(cid 1)" done 200)" RECORDED
check "공급자 오류 기록(과금 모름)" same "$(rec "$(cid 2)" failed 503)" RECORDED
check "같은 호출 두 번 기록 → 처음 값 유지" same "$(rec "$(cid 2)" done 200) $(q "select status || http from public.vision_calls where call_id = '$(cid 2)'")" "ALREADY_RECORDED failed503"
check "없는 호출 기록 → NOT_FOUND" same "$(rec "$(cid 99)" done 200)" NOT_FOUND
check "같은 call_id 재전송 거부" same "$(gate v24_3 "$A3" "$(cid 1)" logo)" DUPLICATE
check "다른 시도의 gate 거부" same "$(gate v24_3 "$(at 9)" "$(cid 5)" logo)" NOT_CURRENT_ATTEMPT
check "허용 밖 종류 거부" expect_fail gate v24_3 "$A3" "$(cid 5)" face
q "update public.control_flags set active = true where key = 'halt'" >/dev/null
check "긴급 중단이면 거부" same "$(gate v24_3 "$A3" "$(cid 5)" logo)" HALTED
q "update public.control_flags set active = false where key = 'halt'" >/dev/null
mkpub v24_a "$(at 10)"; gate v24_a "$(at 10)" "$(cid 500)" logo >/dev/null; gate v24_a "$(at 10)" "$(cid 501)" logo >/dev/null
q "update public.control_flags set active = true where key = 'halt'" >/dev/null
check "긴급 중단 전에 나간 호출의 결과는 중단 중에도 기록" same "$(rec "$(cid 500)" done 200)" RECORDED
check "중단 중 정산: 나간 호출 2건(결과 모름 1건 포함)은 남고 새 호출은 없다" same "$(gate v24_a "$(at 10)" "$(cid 502)" logo) $(settle v24_a "$(at 10)") $(settled v24_a | cut -d/ -f1,2)" "HALTED SETTLED 0.003000/meter"
q "update public.control_flags set active = false where key = 'halt'" >/dev/null
check "정산(로고 3·역검색 1, 응답 유실·기록 실패·오류도 전액)" same "$(settle v24_3 "$A3") $(settled v24_3 | cut -d/ -f1,2) $(vis v24_3)" "SETTLED 0.009500/meter 3,1,0.0045,0.0035,0.0015,3,0.7155"
check "정산 뒤 gate 거부(늦게 온 호출)" same "$(gate v24_3 "$A3" "$(cid 6)" logo)" NO_BOUND_RESERVATION
check "정산 두 번째 거부, 원장 1행" same "$(settle v24_3 "$A3") $(q "select count(*) from public.cost_ledger where job_id = 'v24_3' and kind = 'settle'")" "ALREADY_SETTLED 1"

# ── 상한: 349회 뒤 동시 12건 → 1건만. 역검색은 따로 센다 ──
mkpub v24_4 "$(at 4)"; A4="$(at 4)"
q "insert into public.vision_calls (call_id, job_id, attempt_id, seq, kind, usd) select '00000000-0000-4000-9000-' || lpad(i::text, 12, '0'), 'v24_4', '$A4', 1, 'logo', 0.0015 from generate_series(1, 349) i" >/dev/null
pids=(); for i in $(seq 1 12); do gate v24_4 "$A4" "$(cid $((100 + i)))" logo > "$WORK/vl_$i" & pids+=($!); done; for p in "${pids[@]}"; do wait "$p"; done
check "350회 직전 동시 12건 → 1건만 허용" same "$(codes vl)" "GRANTED=1,VISION_BUDGET_EXCEEDED=11"
check "로고가 찼어도 역검색은 허용" same "$(gate v24_4 "$A4" "$(cid 120)" web)" GRANTED
q "insert into public.vision_calls (call_id, job_id, attempt_id, seq, kind, usd) select '00000000-0000-4000-9001-' || lpad(i::text, 12, '0'), 'v24_4', '$A4', 1, 'web', 0.005 from generate_series(1, 39) i" >/dev/null
check "역검색 41번째 거부" same "$(gate v24_4 "$A4" "$(cid 121)" web)" VISION_BUDGET_EXCEEDED
check "최대로 써도 예약과 같다(\$0.725)" same "$(settle v24_4 "$A4") $(settled v24_4 | cut -d/ -f1,2)" "SETTLED 0.725000/meter"
# ── 정산과 gate 동시 ──
mkpub v24_5 "$(at 5)"; A5="$(at 5)"; pids=()
for i in $(seq 1 8); do gate v24_5 "$A5" "$(cid $((200 + i)))" logo > "$WORK/vs_$i" & pids+=($!); [ "$i" = 4 ] && { settle v24_5 "$A5" > "$WORK/vsettle" & pids+=($!); }; done; for p in "${pids[@]}"; do wait "$p"; done
check "정산과 동시에 온 gate: 정산액 = 남은 호출 기록" same "$(cat "$WORK/vsettle") $(q "select (detail->>'vision_usd')::numeric = (select coalesce(sum(usd), 0) from public.vision_calls where job_id = 'v24_5') from public.cost_ledger where job_id = 'v24_5' and kind = 'settle'")" "SETTLED t"

# ── 중단된 작업: 종료 알림이 유실되면 sweep 이 Vision 상한을 포함한 예약 전액으로 닫는다 ──
mkpub v24_6 "$(at 6)"; gate v24_6 "$(at 6)" "$(cid 300)" logo >/dev/null
q "update public.jobs set status = 'failed' where id = 'v24_6'; set session_replication_role = replica; update public.cost_ledger set created_at = created_at - interval '5701 seconds' where job_id = 'v24_6'" >/dev/null 2>&1 ||
  sql supabase_admin -c "set session_replication_role = replica" -c "update public.cost_ledger set created_at = created_at - interval '5701 seconds' where job_id = 'v24_6'" >/dev/null
q "select public.lavcca_budget_sweep()" >/dev/null
check "알림 유실 → 예약 전액 정산" same "$(q "select basis || amount_usd from public.cost_ledger where job_id = 'v24_6' and kind = 'settle'")" "unsettled_fullcharge2.000000"

# ── 실행 중 정책 변경·저작권 끈 작업·정책 1(직접 호출) ──
mkpub v24_7 "$(at 7)"; use 1
check "실행 중 정책을 바꿔도 그 작업은 사본대로" same "$(gate v24_7 "$(at 7)" "$(cid 400)" web) $(settle v24_7 "$(at 7)") $(settled v24_7 | cut -d/ -f1,2)" "GRANTED SETTLED 0.005000/meter"
mkpub v24_8 "$(at 8)"
check "정책 1: gate 거부, 상한 전액 정산" same "$(gate v24_8 "$(at 8)" "$(cid 401)" logo) $(settle v24_8 "$(at 8)") $(settled v24_8 | cut -d/ -f1,2)" "VISION_NOT_RESERVED SETTLED 0.7250/reserve_cap"
mkpub v24_9 "$(at 9)" false
check "저작권을 끈 작업: gate 거부, Vision \$0" same "$(gate v24_9 "$(at 9)" "$(cid 402)" logo) $(settle v24_9 "$(at 9)") $(settled v24_9 | cut -d/ -f1,2)" "VISION_NOT_RESERVED SETTLED 0/fixed"

# ── 권한·증적·잘못된 정책 ──
check "호출 기록 수정·삭제 거부" expect_fail q "delete from public.vision_calls"
check "금액 수정 거부" expect_fail q "update public.vision_calls set usd = 0.0001, status = 'done', finished_at = now() where status = 'pending'"
check "Sandbox Proxy 역할은 Vision gate 불가" expect_fail px "select public.lavcca_public_vision_gate('v24_9', '$(at 9)', '$(cid 1)', 'logo')"
check "service_role 은 읽기만" same "$(svc "select count(*) > 0 from public.vision_calls") $(expect_fail svc "insert into public.vision_policy (version, params) values (9, '{}')" && echo 거부)" "t 거부"
check "잘못된 정책 거부(단가 0)" expect_fail q "insert into public.vision_policy (version, params) select 8, params || '{\"logo_usd\": 0}' from public.vision_policy where version = 1"
check "잘못된 정책 거부(상한 \$2 초과)" expect_fail q "insert into public.vision_policy (version, params) select 8, params || '{\"logo_usd\": 0.05}' from public.vision_policy where version = 1"
check "잘못된 정책 거부(칸 빠짐)" expect_fail q "insert into public.vision_policy (version, params) select 8, params - 'web_max' from public.vision_policy where version = 1"
check "함수 실행 권한 = 허용 목록" acl
check "0023 과 함께 적용 가능" sql postgres < "$SB/migrations/0023_estimate_params_2027.sql"
check "0023 되돌리기" sql postgres < "$SB/rollback/0023_estimate_params_2027_down.sql"

# ── 되돌리기 ──
check "정책이 켜져 있거나 호출 기록이 있으면 되돌리기 거부" expect_fail sql postgres < "$DOWN"
q "update public.vision_policy set active = false where active" >/dev/null
check "정책을 꺼도 호출 기록이 있으면 거부" expect_fail sql postgres < "$DOWN"
check "정책만 끄면 예약액은 적용 전과 같다(1차 되돌리기)" same "$(est)" "$E0"
sql supabase_admin -c "set session_replication_role = replica" -c "delete from public.vision_calls" >/dev/null   # 시험용(운영 절차 아님)
check "기록이 없으면 되돌리기" sql postgres < "$DOWN"
schema > "$WORK/after.sql"
check "되돌린 뒤 스키마 = 적용 전" diff "$WORK/before.sql" "$WORK/after.sql"
check "되돌린 뒤 다시 적용" sql postgres < "$UP"
echo "합계 PASS $pass / FAIL $fail"; [ "$fail" = 0 ]
