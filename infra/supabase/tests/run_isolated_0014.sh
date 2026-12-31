#!/usr/bin/env bash
# run_isolated_0014.sh — 0014(LLM 예약 BUSY/EXCEEDED 구분, P3-6 D8)를 로컬 컨테이너에서 검증한다. 준비는 run_isolated_0012.sh 와 같다.
#   PROXY_PY=<pg8000 있는 python> bash infra/supabase/tests/run_isolated_0014.sh
# 실제 llm_proxy.generate(대기 로직 포함)를 lavcca_llm_proxy 로그인으로 실제 함수에 붙여 동시에 돌린다(Gemini·ECS 만 가짜).
HERE0="$(cd "$(dirname "$0")" && pwd)"
eval "$(sed -n '/^set -uo pipefail/,/^echo "이미지/p' "$HERE0/run_isolated_0012.sh" | sed '$d')"   # 컨테이너·도우미·base()
A14="$SB/migrations/0014_llm_budget_busy.sql"; D14="$SB/rollback/0014_llm_budget_busy_down.sql"
: "${PROXY_PY:?pg8000 이 있는 python 경로}"
PW="px-$$-d8"; PORT=""
race() {   # <job> <scenario> [env...] → JSON 한 줄
  local j=$1 s=$2 a; shift 2; a="$(printf 'dddddddd-0000-4000-8000-%012d' "$RANDOM")"
  mkrun "$j" "$a" >/dev/null || { echo '{"error":"mkrun"}'; return; }
  echo "$a" > "$WORK/att_$j"
  env "$@" "$PROXY_PY" "$HERE/proxy_d8_race.py" 127.0.0.1 "$PORT" "$PW" "$j" "$a" "$s" "$A" | tail -1   # 앞줄은 Proxy 로그
}
pyrun() { env "${@:3}" "$PROXY_PY" "$HERE/proxy_d8_race.py" 127.0.0.1 "$PORT" "$PW" "$1" "$2" "$SCEN" | tail -1; }
jq_ok() { python3 -c "import json,sys;d=json.loads(sys.argv[1]);print(d);sys.exit(0 if eval(sys.argv[2]) else 1)" "$1" "$2"; }
under_cap() { same "$(sql postgres -c "select (public.lavcca_llm_job_summary('$1')->>'spent_usd')::numeric <= 0.89433")" t; }
summary() { sql postgres -c "select public.lavcca_llm_job_summary('$1')"; }

echo "이미지 $IMAGE / 0014 sha256=$(sha256sum "$A14" | cut -c1-16)"
check "기준선 + 0012" bash -c "true" ; base >/dev/null && sql postgres -1 < "$MIG0012" >/dev/null || { echo "준비 실패"; exit 2; }
sql supabase_admin -c "alter role lavcca_llm_proxy login password '$PW'" >/dev/null
PORT="$(docker port "$A" 5432/tcp | head -1 | sed 's/.*://')"
check "0012_test PASS(0014 전)" test_pass tests/0012_test.sql supabase_admin

R0="$(race d8a_long long)"; echo "      0012 만: $R0"
check "기존 실패 재현(0012 만): 긴 영상 12호출·동시 4 → 403 LLM_BUDGET_EXCEEDED 발생" jq_ok "$R0" "any(k.startswith('403') and 'EXCEEDED' in k for k in d['codes'])"
cleanup d8

check "0014 적용" sql postgres -1 < "$A14"
check "0014 재적용 가능(create or replace, 멱등)" sql postgres -1 < "$A14"
check "0012_verify 전부 ok(0014 뒤)" all_ok tests/0012_verify.sql
sed "s/assert pg_temp.code(r) = 'LLM_BUDGET_EXCEEDED' and (r->>'spent_usd')::numeric = 0.89, 'c6 초과/assert pg_temp.code(r) = 'LLM_BUDGET_BUSY' and (r->>'spent_usd')::numeric = 0.89, 'c6 초과/" \
  "$SB/tests/0012_test.sql" > "$SB/tests/.0012_test_as_0014.$$.sql"
check "0012_test PASS(0014 뒤 — c6 만 BUSY 로: pending 0.74 가 끝나면 들어가는 몫. 나머지 기대값 그대로)" test_pass tests/.0012_test_as_0014.$$.sql supabase_admin
rm -f "$SB/tests/.0012_test_as_0014.$$.sql"
check "권한 그대로(Proxy 역할만 execute)" same "$(sql postgres -c "select has_function_privilege('lavcca_llm_proxy','public.lavcca_llm_gate(text,text,text,text,numeric)','execute')::text || has_function_privilege('anon','public.lavcca_llm_gate(text,text,text,text,numeric)','execute')::text || has_function_privilege('authenticated','public.lavcca_sandbox_authorize(text,text,boolean,numeric)','execute')::text")" truefalsefalse

R="$(race d8b_short short)"; echo "      $R"
check "짧은 영상 5호출·동시 4: 전부 200, 동시 Gemini ≤ 3" jq_ok "$R" "d['codes']=={'200':5} and d['max_concurrent_gemini']<=3"
check "  상한 안(계량 합계 ≤ 0.89433)" under_cap d8b_short
cleanup d8
R="$(race d8c_long long)"; echo "      $R"
check "긴 영상 12호출·동시 4: 전부 200(대기 뒤 실행), 동시 Gemini ≤ 3, 유료 호출 12" jq_ok "$R" "d['codes']=={'200':12} and d['max_concurrent_gemini']<=3 and d['gemini_calls']==12"
check "  상한 안" under_cap d8c_long
cleanup d8
R="$(race d8d_exhaust exhaust)"; echo "      $R"
check "실제 소진(호출당 실비 약 \$0.11): 일부 200 뒤 403 LLM_BUDGET_EXCEEDED, 시간 초과 아님" jq_ok "$R" "d['codes'].get('200',0)>=1 and any('EXCEEDED' in k for k in d['codes']) and not any('TIMEOUT' in k for k in d['codes'])"
check "  상한 안(실제 소진에서도)" under_cap d8d_exhaust
cleanup d8
R="$(race d8e_dup dup)"; echo "      $R"
check "같은 call_id 동시 6: 유료 호출 1번" jq_ok "$R" "d['gemini_calls']==1 and d['codes'].get('200')==1"
cleanup d8

# 멈춘 pending(15분 안): 다른 호출은 BUSY → 대기 상한 뒤 403 시간 초과, Gemini 0
mkrun d8f_stuck 'dddddddd-0000-4000-8000-0000000000f1' >/dev/null
check "멈춘 예약 0.7(기록 안 됨)" same "$(px "select public.lavcca_llm_gate('d8f_stuck','dddddddd-0000-4000-8000-0000000000f1','$(cid 901)','gemini-3.8-flash',0.7)->>'code'")" GRANTED
R="$(SCEN=timeout pyrun d8f_stuck dddddddd-0000-4000-8000-0000000000f1 WAIT=1 RETRY=1)"; echo "      $R"
check "멈춘 예약: 서버 대기 1초 → 429 BUSY(retryDelay) × 엔진 8번 → 끝내 429, 유료 호출 0" jq_ok "$R" "list(d['codes'])==['429:LLM_BUDGET_BUSY'] and d['gemini_calls']==0 and d['sec']<=30"
# 15분 넘은 pending 은 끝날 예약으로 보지 않는다 → 바로 EXCEEDED(무한 대기 없음)
sql supabase_admin -c "alter table public.llm_calls disable trigger user" -c "update public.llm_calls set created_at = now() - interval '20 minutes' where job_id = 'd8f_stuck'" -c "alter table public.llm_calls enable trigger user" >/dev/null
R="$(SCEN=timeout pyrun d8f_stuck dddddddd-0000-4000-8000-0000000000f1 WAIT=30)"; echo "      $R"
check "15분 넘은 pending: 대기 없이 403 LLM_BUDGET_EXCEEDED" jq_ok "$R" "list(d['codes'])==['403:LLM_BUDGET_EXCEEDED'] and d['sec']<2"
cleanup d8
# 대기 중 태스크 멈춤 → 대기 중단, 유료 호출 0
mkrun d8g_gone 'dddddddd-0000-4000-8000-0000000000f2' >/dev/null
px "select public.lavcca_llm_gate('d8g_gone','dddddddd-0000-4000-8000-0000000000f2','$(cid 902)','gemini-3.8-flash',0.7)" >/dev/null
R="$(SCEN=settle pyrun d8g_gone dddddddd-0000-4000-8000-0000000000f2 WAIT=30)"; rm -f /tmp/d8_gone_d8g_gone; echo "      $R"
check "대기 중 태스크 멈춤: 403 TASK_GONE, 유료 호출 0" jq_ok "$R" "list(d['codes'])==['403:TASK_GONE'] and d['gemini_calls']==0 and d['sec']<10"
cleanup d8

# 대기 중 작업 정산(취소·종료): 다음 재질의에서 live 확인이 실패 → 403, 유료 0
mkrun d8h_cancel 'dddddddd-0000-4000-8000-0000000000f3' >/dev/null
px "select public.lavcca_llm_gate('d8h_cancel','dddddddd-0000-4000-8000-0000000000f3','$(cid 903)','gemini-3.8-flash',0.7)" >/dev/null
( SCEN=cancel pyrun d8h_cancel dddddddd-0000-4000-8000-0000000000f3 WAIT=15 > "$WORK/cancel.out" ) &
sleep 3; svc "select public.lavcca_sandbox_settle('d8h_cancel','dddddddd-0000-4000-8000-0000000000f3',60,'{}'::jsonb)->>'code'" > "$WORK/settle.out"; wait
R="$(cat "$WORK/cancel.out")"; echo "      정산=$(cat "$WORK/settle.out") $R"
check "대기 중 작업 정산: 403(BUSY 아님)·유료 0·대기 상한 전에 끝남" jq_ok "$R" "all(k.startswith('403') for k in d['codes']) and d['gemini_calls']==0 and d['sec']<12"
cleanup d8

# 슬롯 고갈: 엔진 동시 6 + 상태 기록 스레드, Lambda 슬롯 4(지금)·6. 서버 대기 30초(긴 대기)와 3초(짧은 대기 + 429 retryDelay 1초)
for cfg in "4 30" "4 3" "6 3"; do set -- $cfg
  R="$(race d8s_$1_$2 slots SLOTS=$1 WAIT=$2 RETRY=1 GEN_SEC=2)"; echo "      슬롯 $1 서버대기 $2초: $R"; echo "$R" > "$WORK/slots_$1_$2"
  check "  슬롯 $1·대기 $2: 상한 안" under_cap d8s_$1_$2
  cleanup d8
done
# 슬롯 4(운영 현재값)는 엔진 동시 6 과 겹치면 LLM 1건이 엔진 재시도(8번)를 다 쓰고 429 로 끝날 수 있다(실행마다 다름) → 판정하지 않고 관측값만 남긴다.
# 장시간 영상 운영 전 예약 동시성 6(아래 판정) 또는 경로 분리가 필요하다(C단계 보고, PM 승인 사항).
echo "      관측(판정 아님) 슬롯 4·짧은 대기: $(cat "$WORK/slots_4_3")"
check "짧은 대기가 긴 대기보다 상태 기록 throttle 비율이 낮거나 같다(슬롯 4)" python3 -c "
import json;a=json.load(open('$WORK/slots_4_30'))['writer'];b=json.load(open('$WORK/slots_4_3'))['writer']
r=lambda w:w['throttled']/max(1,w['ok']+w['throttled']);print(round(r(a),2),round(r(b),2));exit(0 if r(b)<=r(a) else 1)"
check "슬롯 6: LLM 12건 200, 상태 기록 throttle 비율 < 슬롯 4" python3 -c "
import json;a=json.load(open('$WORK/slots_4_3'));b=json.load(open('$WORK/slots_6_3'))
r=lambda w:w['throttled']/max(1,w['ok']+w['throttled']);print(round(r(a['writer']),2),round(r(b['writer']),2));exit(0 if b['codes']=={'200':12} and r(b['writer'])<r(a['writer']) else 1)"

# (C단계) 정산 뒤 늦은 기록: 엔진이 끝난 뒤에도 Proxy 가 Gemini 를 마저 부르고 기록하는 경우 — 정산 1번, 금액 불변(pending 은 최악값으로 이미 포함)
mkrun d8p_late 'dddddddd-0000-4000-8000-0000000000f5' >/dev/null
check "  늦은 호출 gate GRANTED(pending 0.3)" same "$(px "select public.lavcca_llm_gate('d8p_late','dddddddd-0000-4000-8000-0000000000f5','$(cid 905)','gemini-3.8-flash',0.3)->>'code'")" GRANTED
S1="$(svc "select public.lavcca_sandbox_settle('d8p_late','dddddddd-0000-4000-8000-0000000000f5',60,'{}'::jsonb)->>'code'")"
AMT1="$(sql postgres -c "select amount_usd from public.cost_ledger where job_id = 'd8p_late' and kind = 'settle'")"
check "정산 뒤 늦은 기록: 정산 SETTLED($S1), 기록 RECORDED" same "$(px "select public.lavcca_llm_record('$(cid 905)','done',0.01,100,10,'{}'::jsonb)->>'code'")" RECORDED
S2="$(svc "select public.lavcca_sandbox_settle('d8p_late','dddddddd-0000-4000-8000-0000000000f5',60,'{}'::jsonb)->>'code'")"; echo "      두 번째 정산 코드: $S2"
check "  settle 행 1개·금액 불변(늦은 실비 0.01 < 정산에 넣은 pending 0.3)" same "$(sql postgres -c "select count(*)::text || ':' || (max(amount_usd) = $AMT1)::text || ':' || (max((detail->>'llm_usd')::numeric) >= 0.3)::text from public.cost_ledger where job_id = 'd8p_late' and kind = 'settle'")" "1:true:true"
cleanup d8

# (C단계) 사용자 간 격리: jihu 작업이 실제 소진(403)되는 동안 minkyu 작업(짧은 영상)은 영향 없음
sql postgres -c "insert into public.sandbox_principals (principal_id, note) values ('minkyu', 'C단계 시험') on conflict do nothing" >/dev/null
mkrunp() { svc "select public.lavcca_create_sandbox_job('$1', '$3', 'internal/$3/$1/a.mp4', 'a.mp4')" >/dev/null &&
  svc "select public.lavcca_budget_submit('$1', '$3', null, 1)" >/dev/null &&
  sql postgres -c "update public.jobs set status = 'running', attempt_id = '$2', started_at = now() where id = '$1'" >/dev/null &&
  same "$(svc "select public.lavcca_budget_bind('$1', '$2')->>'code'")" BOUND; }
mkrunp d8u_jihu 'dddddddd-0000-4000-8000-0000000000e1' jihu && mkrunp d8u_pm 'dddddddd-0000-4000-8000-0000000000e2' minkyu
LED0="$(sql postgres -c "select string_agg(kind || ':' || amount_usd, ',' order by id) from public.cost_ledger where job_id = 'd8u_pm'")"
( SCEN=exhaust pyrun d8u_jihu dddddddd-0000-4000-8000-0000000000e1 > "$WORK/u_jihu.out" ) &
( SCEN=short pyrun d8u_pm dddddddd-0000-4000-8000-0000000000e2 > "$WORK/u_pm.out" ) & wait
RJ="$(cat "$WORK/u_jihu.out")"; RP="$(cat "$WORK/u_pm.out")"; echo "      jihu=$RJ"; echo "      minkyu=$RP"
check "사용자 격리: jihu 실제 소진 403 발생" jq_ok "$RJ" "any('EXCEEDED' in k for k in d['codes'])"
check "  minkyu 짧은 영상 5호출 전부 200(다른 사용자 소진 영향 없음)" jq_ok "$RP" "d['codes']=={'200':5}"
check "  jihu 상한 안" under_cap d8u_jihu
check "  minkyu 상한 안" under_cap d8u_pm
check "  minkyu 원장(예약·묶음) 행은 jihu 소진 뒤에도 그대로" same "$(sql postgres -c "select string_agg(kind || ':' || amount_usd, ',' order by id) from public.cost_ledger where job_id = 'd8u_pm'")" "$LED0"
GJ="$(python3 -c "import json,sys;print(json.loads(sys.argv[1])['gemini_calls'])" "$RJ")"; GP="$(python3 -c "import json,sys;print(json.loads(sys.argv[1])['gemini_calls'])" "$RP")"
check "  계량 행이 작업을 넘나들지 않음(작업별 계량 행 수 = 그 작업의 유료 호출 수 $GJ:$GP)" same "$(sql postgres -c "select (public.lavcca_llm_job_summary('d8u_jihu')->>'calls') || ':' || (public.lavcca_llm_job_summary('d8u_pm')->>'calls')")" "$GJ:$GP"
cleanup d8u

check "되돌리기(0012 본문)" sql postgres -1 < "$D14"
check "되돌린 뒤 원래 0012_test PASS" test_pass tests/0012_test.sql supabase_admin
check "재적용" sql postgres -1 < "$A14"
sql supabase_admin -c "alter role lavcca_llm_proxy nologin password null" >/dev/null
echo "결과: PASS $pass / FAIL $fail"
[ "$fail" -eq 0 ]
