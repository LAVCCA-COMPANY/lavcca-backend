#!/usr/bin/env bash
# run_isolated_0015.sh — 0015(Sandbox 위험 판정 보호 몫·길이 비례 상한)를 dev 와 같은 상태(…0011 + 0012·0013·0014) 위에서 검증한다.
#   일회용 supabase/postgres 컨테이너 1개. 원격 DB 접속·유료 호출 없음. Docker 필요.   bash infra/supabase/tests/run_isolated_0015.sh
HERE0="$(cd "$(dirname "$0")" && pwd)"
eval "$(sed -n '/^set -uo pipefail/,/^echo "이미지/p' "$HERE0/run_isolated_0012.sh" | sed '$d')"   # 컨테이너·도우미·base()
A15="$SB/migrations/0015_sandbox_risk_budget.sql"; D15="$SB/rollback/0015_sandbox_risk_budget_down.sql"
FX="$HERE/fixtures/sandbox_14jobs_20261215.json"
c6_busy() { sed "s/assert pg_temp.code(r) = 'LLM_BUDGET_EXCEEDED' and (r->>'spent_usd')::numeric = 0.89, 'c6 초과/assert pg_temp.code(r) = 'LLM_BUDGET_BUSY' and (r->>'spent_usd')::numeric = 0.89, 'c6 초과/" \
              "$SB/tests/0012_test.sql" > "$SB/tests/.0012_test_as_0014.sql"; }
policy() { sql postgres -c "update public.sandbox_llm_policy set active = $1 where version = 1" >/dev/null; }
replay() { docker exec -i "$A" psql -U supabase_admin -h localhost -d postgres -X -q -At -F '|' -v ON_ERROR_STOP=1 -v policy="$1" -v fx="$(cat "$FX")" < "$HERE/0015_replay.sql"; }
py_ok() { python3 -c "import sys;rows=[l.split('|') for l in open(sys.argv[1]).read().splitlines()];sys.exit(0 if eval(sys.argv[2]) else 1)" "$1" "$2" || { cat "$1"; return 1; }; }
race() {   # <job> <attempt> <n> <usd> <stage> → codes. 같은 작업에 n 개 동시 gate_v2
  local pids=() i
  for i in $(seq 1 "$3"); do px "select public.lavcca_llm_gate_v2('$1', '$2', '$(cid "$((i + $6))")', 'gemini-3.8-flash', $4, '$5')->>'code'" > "$WORK/rc_$1_$5_$i" & pids+=($!); done
  for i in "${pids[@]}"; do wait "$i" || return 1; done
}

echo "이미지 $IMAGE / 0015 sha256=$(sha256sum "$A15" | cut -c1-16) / 재생 자료 $(python3 -c "import json;d=json.load(open('$FX'));print(len(d['jobs']),'건',sum(len(j['calls']) for j in d['jobs']),'호출')")"
check "기준선 + 0012·0013·0014" bash -c "true"
base >/dev/null && for m in 0012_sandbox_llm_meter 0013_jobs_risk_genre 0014_llm_budget_busy; do mig "migrations/$m.sql" >/dev/null || { echo "준비 실패 $m"; exit 2; }; done
C0="$(checksum)"; schema > "$WORK/schema_0014.sql"; c6_busy
check "0015 적용" sql postgres -1 < "$A15"
check "0015 재적용은 거부(이미 있음 — 한 번만)" expect_fail sql postgres -1 < "$A15"
check "데이터 보존(jobs 행 그대로)" same "$(checksum)" "$C0"
check "정책 시드 비활성(적용만으로 동작 변화 없음)" same "$(sql postgres -c "select count(*) filter (where active) || '/' || count(*) from public.sandbox_llm_policy")" 0/1
verify12() {   # 0012_verify 중 "Proxy 함수 정확히 5개" 만 0015 의 3개(gate_v2·authorize_v2·set_video_sec)만큼 늘어난 것이 맞다
  sql postgres < "$SB/tests/0012_verify.sql" | awk -F'|' '$2 != "t"' > "$WORK/v12"
  same "$(cat "$WORK/v12")" "0012: Proxy 역할이 실행할 수 있는 public 함수 = 정확히 5개|f|lavcca_llm_gate,lavcca_llm_gate_v2,lavcca_llm_record,lavcca_sandbox_add_steps,lavcca_sandbox_authorize,lavcca_sandbox_authorize_v2,lavcca_sandbox_job_update,lavcca_sandbox_set_video_sec"
}
check "0012_verify: 나머지 전부 ok, Proxy 실행 함수는 5 + 0015 의 3개(v2 2·길이 1)뿐" verify12
check "회귀: 0012_test PASS(0014 기대값 — 정책 꺼짐이면 0014 와 같음)" test_pass tests/.0012_test_as_0014.sql supabase_admin
check "0015_test PASS(정책 형식·예약 1.50·길이 상한·보호 몫·stage 누락/위조·failed/멈춘 pending·403 반복·사용자 예산·권한)" test_pass tests/0015_test.sql supabase_admin
check "회귀: 0011_test PASS(공용 예약, 정책 꺼짐)" test_pass tests/0011_test.sql
policy true
check "회귀: 0011_test PASS(공용 예약, 정책 켬 — 공용은 그대로)" test_pass tests/0011_test.sql
policy false

# 동시 예약 겹침(정책 켬, 길이 57초 → 상한 0.89433, 보호 0.30)
policy true
mkrun r15a_1 'cccccccc-0000-4000-8000-000000000001' >/dev/null && sql postgres -c "select public.lavcca_sandbox_set_video_sec('r15a_1','cccccccc-0000-4000-8000-000000000001',57)" >/dev/null
race r15a_1 cccccccc-0000-4000-8000-000000000001 10 0.3 tier2 0
check "동시 other 10×0.3: 1건만(0.3+0.3+보호 0.3 ≤ 0.894, 두 번째는 0.9) → GRANTED 1·BUSY 9" same "$(codes "rc_r15a_1_tier2")" "GRANTED=1,LLM_BUDGET_BUSY=9"
race r15a_1 cccccccc-0000-4000-8000-000000000001 10 0.3 risk 100
check "이어서 동시 risk 10×0.3: 보호 몫까지 1건 더(0.6) → GRANTED 1·BUSY 9" same "$(codes "rc_r15a_1_risk")" "GRANTED=1,LLM_BUDGET_BUSY=9"
check "  예약 합계 ≤ 상한(0.6)" same "$(sql postgres -c "select sum(max_usd) from public.llm_calls where job_id = 'r15a_1'")" 0.600000
cleanup r15a_
mkrun r15b_1 'cccccccc-0000-4000-8000-000000000002' >/dev/null && sql postgres -c "select public.lavcca_sandbox_set_video_sec('r15b_1','cccccccc-0000-4000-8000-000000000002',57)" >/dev/null
( race r15b_1 cccccccc-0000-4000-8000-000000000002 6 0.2 tier2 0 ) & ( race r15b_1 cccccccc-0000-4000-8000-000000000002 6 0.2 risk 100 ) & wait
check "섞어서 동시 other 6 + risk 6(각 0.2, 동시 4 상한): 예약 합계 ≤ 상한, other 예약 + 남은 보호 ≤ 상한" same "$(sql postgres -c "
  select (sum(max_usd) <= 0.89433 and sum(max_usd) filter (where stage <> 'risk') + greatest(0, 0.30 - coalesce(sum(max_usd) filter (where stage = 'risk'), 0)) <= 0.89433)::text
  from public.llm_calls where job_id = 'r15b_1'")" true
cleanup r15b_
policy false

# 실제 Proxy(generate, LLM_STAGE_BUDGET=true) + 실제 0015 함수, Gemini·ECS 만 가짜(PROXY_PY 가 있을 때만)
if [ -n "${PROXY_PY:-}" ]; then
  PW="px-$$-15"; sql supabase_admin -c "alter role lavcca_llm_proxy login password '$PW'" >/dev/null
  PORT="$(docker port "$A" 5432/tcp | head -1 | sed 's/.*://')"
  prace() {   # <job> <attempt> <scenario> <plan> → JSON
    mkrun "$1" "$2" >/dev/null && sql postgres -c "select public.lavcca_sandbox_set_video_sec('$1','$2',57)" >/dev/null
    env LLM_STAGE_BUDGET=true STAGE_PLAN="$4" "$PROXY_PY" "$HERE/proxy_d8_race.py" 127.0.0.1 "$PORT" "$PW" "$1" "$2" "$3" "$A" | tail -1
  }
  jq_ok() { python3 -c "import json,sys;d=json.loads(sys.argv[1]);print(d);sys.exit(0 if eval(sys.argv[2]) else 1)" "$1" "$2"; }
  policy true
  R="$(prace r15p_1 cccccccc-0000-4000-8000-000000000011 long tier2:9,risk:3)"; echo "      $R"
  check "Proxy 실연동(켬): 긴 영상 12호출(tier2 9 → risk 3)·동시 4 → 전부 200(BUSY 대기 뒤), 상한 안" jq_ok "$R" "d['codes']=={'200':12}"
  check "  계량 합계 ≤ 0.89433, risk 3건 stage 기록" same "$(sql postgres -c "select (sum(case status when 'done' then cost_usd else max_usd end) <= 0.89433)::text || count(*) filter (where stage = 'risk') from public.llm_calls where job_id = 'r15p_1'")" true3
  cleanup r15p_
  R="$(RISK_OUT_TOKENS=7700 prace r15q_1 cccccccc-0000-4000-8000-000000000012 exhaust tier2:9,risk:3)"; echo "      $R"
  check "Proxy 실연동(켬): 앞 단계가 비쌈(호출당 실비 약 \$0.11)·risk 는 실측 최대 출력(7,664 → 7,700) → tier2 일부 403, risk 3건 모두 200" jq_ok "$R" \
    "d['by_stage'].get('risk:200')==3 and any(k.startswith('tier2:403:LLM_BUDGET_EXCEEDED') for k in d['by_stage'])"
  check "  상한 안" same "$(sql postgres -c "select (sum(case status when 'done' then cost_usd else max_usd end) <= 0.89433)::text from public.llm_calls where job_id = 'r15q_1'")" true
  cleanup r15q_
  # 한계(판정 안 함, 관측만): 보호 몫은 금액(0.30)이다. risk 호출이 실측보다 훨씬 비싸면(호출당 약 \$0.11) 마지막 축은 여전히 거부될 수 있다
  R="$(prace r15s_1 cccccccc-0000-4000-8000-000000000014 exhaust tier2:9,risk:3)"; echo "      관측(risk 도 \$0.11/호출) $R"
  cleanup r15s_
  policy false
  R="$(prace r15r_1 cccccccc-0000-4000-8000-000000000013 exhaust tier2:9,risk:3)"; echo "      대조(정책 꺼짐) $R"
  check "대조(꺼짐): 같은 상황에서 risk 가 403 을 받는다(장애 재현)" jq_ok "$R" "any(k.startswith('risk:403') for k in d['by_stage'])"
  cleanup r15r_
else
  echo "SKIP  Proxy 실연동(PROXY_PY 없음 — pg8000 있는 python 경로)"
fi

# 14건 재생(순차): 정책 꺼짐 = 실제 결과 재현, 켬 = 전부 통과
replay off > "$WORK/rp_off"; replay on > "$WORK/rp_on"
echo "      꺼짐:"; sed 's/^/        /' "$WORK/rp_off"; echo "      켬:"; sed 's/^/        /' "$WORK/rp_on"
check "재생 꺼짐: 913c8e5b·a2ca252b 만 risk 거부(실제 장애 재현), 나머지 12건 거부 없음" py_ok "$WORK/rp_off" \
  "len(rows)==14 and sorted(r[0] for r in rows if r[6]!='{}')==['913c8e5b','a2ca252b'] and all(set(eval(r[6]))=={'risk'} for r in rows if r[6]!='{}')"
check "재생 켬: 14건 모두 거부 0(B 는 추정 호출 포함)" py_ok "$WORK/rp_on" "len(rows)==14 and all(r[6]=='{}' for r in rows)"
check "재생 켬: 작업마다 계량 합계 ≤ 실효 상한 ≤ 1.117898, 정산 합계 ≤ 예약 1.50" py_ok "$WORK/rp_on" \
  "len(rows)==14 and all(float(r[7])<=float(r[3])<=1.117898 and float(r[9])<=float(r[4])==1.5 for r in rows)"
check "재생 꺼짐: 계량 합계 ≤ 0.89433, 예약 1.30" py_ok "$WORK/rp_off" "len(rows)==14 and all(float(r[7])<=0.89433 and float(r[4])==1.3 for r in rows)"

# 되돌리기 → 0014 상태 그대로 → 다시 적용
check "되돌리기 적용" sql postgres -1 < "$D15"
schema > "$WORK/schema_down.sql"
check "되돌린 스키마 = 0014 스키마" bash -c "diff <(grep -v '^\$' '$WORK/schema_0014.sql') <(grep -v '^\$' '$WORK/schema_down.sql')"
check "되돌린 뒤 0012_test PASS(0014 기대값)" test_pass tests/.0012_test_as_0014.sql supabase_admin
check "다시 0015 적용" sql postgres -1 < "$A15"
check "다시 적용 뒤 0015_test PASS" test_pass tests/0015_test.sql supabase_admin
rm -f "$SB/tests/.0012_test_as_0014.sql"
echo "PASS $pass / FAIL $fail"
[ "$fail" = 0 ]
