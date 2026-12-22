#!/usr/bin/env bash
# run_isolated_0021_chain.sh — 실제 마이그레이션 0001~0016(Dev 상태) 위 0021 → 0017·0019·0020 순서 검증. 로컬 일회용 Postgres(유닉스 소켓만,
#   원격·Docker 없음). Supabase 기본 객체는 tests/0021_supa_prelude.sql 로 최소 흉내. 0018(#156)은 main 밖이라 제외.
#   PG_BIN=/path/to/pg16/bin bash infra/supabase/tests/run_isolated_0021_chain.sh
set -uo pipefail
T="$(cd "$(dirname "$0")" && pwd)"; SB="$(dirname "$T")"; BIN="${PG_BIN:?PG_BIN=PostgreSQL 16 bin 폴더}"
D=$(mktemp -d); PORT=55025; fail=0; n=0
trap '$BIN/pg_ctl -D $D/data -m immediate stop >/dev/null 2>&1; rm -rf "$D"' EXIT
$BIN/initdb -D $D/data -U postgres -A trust >/dev/null && $BIN/pg_ctl -D $D/data -o "-k $D -p $PORT -c listen_addresses=''" -l $D/log -w start >/dev/null || { echo "pg 시작 실패"; exit 1; }
P() { $BIN/psql -h $D -p $PORT -U postgres -d postgres -X -q -v ON_ERROR_STOP=1 "$@"; }
check() { n=$((n+1)); local name="$1"; shift; if "$@" >/dev/null 2>&1; then echo "PASS $name"; else echo "FAIL $name"; fail=$((fail+1)); fi; }
mig() { P -1 -f "$SB/$1"; }
# 0012_verify: 0015 가 Proxy 실행 함수를 늘려 'Proxy … 정확히 5개' 1건만 false 인 것이 기대(Dev 15/16 과 같음)
v12() { [ "$(P -At -F'|' -f "$SB/tests/0012_verify.sql" | awk -F'|' '$2!="t"{print $1}')" = "0012: Proxy 역할이 실행할 수 있는 public 함수 = 정확히 5개" ]; }
allok() { [ -z "$(P -At -F'|' -f "$SB/tests/$1" | awk -F'|' '$2!="t"')" ]; }
pass() { [ "$(P -At -f "$1" | tail -1)" = "${2:-PASS|0}" ]; }
# 0012_test 를 그 시점 기대값으로: 0014(c6 → BUSY, run_isolated_0014 와 같음) + 0021(jihu sandbox 10건 허용·11건째 거부)
python3 -I - "$SB/tests/0012_test.sql" "$D/t12_14.sql" "$D/t12_21.sql" <<'PY'
import sys
s = open(sys.argv[1], encoding="utf-8").read()
s = s.replace("assert pg_temp.code(r) = 'LLM_BUDGET_EXCEEDED' and (r->>'spent_usd')::numeric = 0.89, 'c6 초과",
              "assert pg_temp.code(r) = 'LLM_BUDGET_BUSY' and (r->>'spent_usd')::numeric = 0.89, 'c6 초과")
open(sys.argv[2], "w", encoding="utf-8").write(s)
a = "  for i in 1..3 loop\n    assert public.lavcca_create_sandbox_job('t12_sb' || i"
b = "assert not public.lavcca_create_sandbox_job('t12_sb4', 'jihu', 'internal/jihu/t12_sb4/a.mp4', 'a.mp4'), 'sandbox 4건째 false';"
assert s.count(a) == 1 and s.count(b) == 1
s = s.replace(a, a.replace("1..3", "1..10")).replace(b, "assert not public.lavcca_create_sandbox_job('t12_sb11', 'jihu', 'internal/jihu/t12_sb11/a.mp4', 'a.mp4'), 'sandbox 11건째 false(0021)';")
open(sys.argv[3], "w", encoding="utf-8").write(s)
PY
FN="select md5(pg_get_functiondef('public.lavcca_create_sandbox_job(text,text,text,text)'::regprocedure))"
check "Supabase 최소 흉내" P -f "$T/0021_supa_prelude.sql"
for m in 0001 0002 0003 0004 0005 0006 0007 0009 0010 0011 0012 0013 0014 0015 0016; do check "적용 $m" mig migrations/$(cd "$SB/migrations" && ls ${m}_*.sql); done
check "0021 전: 0012_verify 15/16(0015 분 1건만)" v12
check "0021 전: 0012_test(0014 기대값)" pass "$D/t12_14.sql"
nopass() { ! pass "$@"; }
check "0021 전: 0012_test 0021 기대값은 실패(시험이 한도를 실제로 봄)" nopass "$D/t12_21.sql"
F0=$(P -Atc "$FN")
check "0021 적용" mig migrations/0021_sandbox_daily_limit_jihu.sql
check "0021 후: 0012_verify 15/16 그대로(새 불일치 없음)" v12
check "0021 후: 0012_test(0014+0021 기대값 — 한도 분리·정산·예약·Proxy 권한 회귀)" pass "$D/t12_21.sql"
check "0021 후: 0010_test" pass "$SB/tests/0010_test.sql"
check "0021 후: 0011_test(예약·정산 원장)" pass "$SB/tests/0011_test.sql"
check "0021 후: 0015_test(Sandbox 위험 예산)" pass "$SB/tests/0015_test.sql"
check "0021 후: 0010_verify·0011_verify 전부 ok" bash -c "$(declare -f P allok); BIN=$BIN D=$D PORT=$PORT SB=$SB; allok 0010_verify.sql && allok 0011_verify.sql"
F21=$(P -Atc "$FN")
for m in 0017 0019 0020; do check "0021 뒤 $m 적용(순서 문제 없음)" mig migrations/$(cd "$SB/migrations" && ls ${m}_*.sql); done
check "0017~0020 가 0021 함수 안 건드림" bash -c "[ \"\$($BIN/psql -h $D -p $PORT -U postgres -d postgres -Atc \"$FN\")\" = $F21 ]"
check "0017_test" pass "$SB/tests/0017_test.sql" "0017_test ok"
check "0017_verify 전부 ok" allok 0017_verify.sql
check "0017~0020 뒤 0012_verify 15/16 그대로" v12
check "0017~0020 뒤 0012_test(0021 기대값)" pass "$D/t12_21.sql"
check "0017~0020 뒤 0021 되돌리기" mig rollback/0021_sandbox_daily_limit_jihu_down.sql
check "되돌린 정의 = 0021 전 정의" bash -c "[ \"\$($BIN/psql -h $D -p $PORT -U postgres -d postgres -Atc \"$FN\")\" = $F0 ]"
check "0021 다시 적용" mig migrations/0021_sandbox_daily_limit_jihu.sql
echo "== $((n-fail))/$n PASS"; [ $fail -eq 0 ]
