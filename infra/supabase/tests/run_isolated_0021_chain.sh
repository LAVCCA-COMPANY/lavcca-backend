#!/usr/bin/env bash
# run_isolated_0021_chain.sh — 0021(팀원 일일 한도: 이지후 Sandbox 10건·고균탁 공용 무제한) 격리 검증.
#   실제 마이그레이션 0001~0016(Dev 상태) → 0021 → 0017·0019·0020. 로컬 일회용 Postgres(유닉스 소켓만, 원격·Docker 없음).
#   Supabase 기본 객체는 tests/0021_supa_prelude.sql 로 최소 흉내. 0018(#156)은 main 밖이라 제외. 유료 호출 없음.
#   한계: PG16·Supabase 확장/이벤트 트리거 없음, 번호 순 적용(Dev 실제는 0014~0016 뒤 0013) → Dev 적용 직전·직후 읽기 전용 확인으로 메운다.
#   PG_BIN=/path/to/pg16/bin bash infra/supabase/tests/run_isolated_0021_chain.sh
set -uo pipefail
T="$(cd "$(dirname "$0")" && pwd)"; SB="$(dirname "$T")"; BIN="${PG_BIN:?PG_BIN=PostgreSQL 16 bin 폴더}"
D=$(mktemp -d); PORT=55025; fail=0; n=0
trap '$BIN/pg_ctl -D $D/data -m immediate stop >/dev/null 2>&1; rm -rf "$D"' EXIT
$BIN/initdb -D $D/data -U postgres -A trust >/dev/null && $BIN/pg_ctl -D $D/data -o "-k $D -p $PORT -c listen_addresses=''" -l $D/log -w start >/dev/null || { echo "pg 시작 실패"; exit 1; }
DB=postgres   # 동작 확인(시드 있음). 회귀 시험은 같은 기반을 복제한 reg(오늘 작업 0건)에서
P() { $BIN/psql -h $D -p $PORT -U postgres -d $DB -X -q -v ON_ERROR_STOP=1 "$@"; }
V() { P -Atc "$1"; }
check() { n=$((n+1)); local name="$1"; shift; if "$@" >/dev/null 2>&1; then echo "PASS $name"; else echo "FAIL $name"; fail=$((fail+1)); fi; }
same() { [ "$1" = "$2" ] || { echo "   기대 [$2] 실제 [$1]" >&2; return 1; }; }
nope() { ! "$@"; }
mig() { P -1 -f "$SB/$1"; }
SBF='public.lavcca_create_sandbox_job(text,text,text,text)'; INF='public.lavcca_create_internal_job(text,text,text,text,boolean)'
sbx() { V "set role service_role; select public.lavcca_create_sandbox_job('$1', '$2', 'internal/$2/$1/a.mp4', 'a.mp4')" | tail -1; }
pub() { V "set role service_role; select public.lavcca_create_internal_job('$1', '$2', 'uploads/$1/a.mp4', 'a.mp4', true)" | tail -1; }
par() { local f=$1 who=$2 k=$3 i; rm -f "$D"/r_*; for i in $(seq 1 "$k"); do $f "${who}_$f$i" "$who" > "$D/r_$i" & done; wait; cat "$D"/r_* | grep -c '^t$'; }
seq_() { local f=$1 who=$2 k=$3 i; for i in $(seq 1 "$k"); do $f "${who}_s$f$i" "$who"; done | tr -d '\n'; }
today() { V "select count(*) from public.jobs where owner_principal = '$1' and lane = '$2' and created_at >= date_trunc('day', now() at time zone 'Asia/Seoul') at time zone 'Asia/Seoul'"; }
META="select string_agg(p.oid::regprocedure::text||'|'||proowner::regrole||'|'||coalesce(proacl::text,'')||'|'||prosecdef||'|'||coalesce(proconfig::text,'')||'|'||provolatile::text, ' ; ' order by 1) from pg_proc p where oid in ('$SBF'::regprocedure, '$INF'::regprocedure)"
DEFS="select md5(pg_get_functiondef('$SBF'::regprocedure)||pg_get_functiondef('$INF'::regprocedure))"
CUST="select md5(string_agg(pg_get_functiondef(oid), '' order by oid::regprocedure::text)) from pg_proc where proname like 'lavcca_create_job%'"
SUM="select md5(string_agg(id||coalesce(owner_principal,'')||status||lane||created_at::text, ',' order by id)) from public.jobs"
v12() { [ "$(P -At -F'|' -f "$SB/tests/0012_verify.sql" | awk -F'|' '$2!="t"{print $1}')" = "0012: Proxy 역할이 실행할 수 있는 public 함수 = 정확히 5개" ]; }   # Dev 15/16 과 같음(0015 분)
allok() { [ -z "$(P -At -F'|' -f "$SB/tests/$1" | awk -F'|' '$2!="t"')" ]; }
pass() { [ "$(P -At -f "$1" | tail -1)" = "${2:-PASS|0}" ]; }
inactive_gyuntak_refused() { local o; o=$(P -c "begin; update public.internal_principals set active = false where principal_id = 'gyuntak'; set local role service_role; select public.lavcca_create_internal_job('gz', 'gyuntak', 'k', 'n', true); commit" 2>&1); [[ "$o" == *"비활성인 팀원"* ]]; }   # 실패한 트랜잭션은 자동 롤백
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

# ── Dev 상태 만들기 ──
check "Supabase 최소 흉내" P -f "$T/0021_supa_prelude.sql"
for m in 0001 0002 0003 0004 0005 0006 0007 0009 0010 0011 0012 0013 0014 0015 0016; do check "적용 $m" mig migrations/$(cd "$SB/migrations" && ls ${m}_*.sql); done
check "Dev 와 같게 minkyu Sandbox 허용" P -c "insert into public.sandbox_principals (principal_id, note) values ('minkyu', 'PM')"

# ── 회귀(reg 복제본, 시드 없음): 기존 시험이 0021 전후·0017~0020 뒤 그대로인지 ──
check "회귀용 복제 DB(reg = 0001~0016 기반)" P -c "create database reg template postgres"
DB=reg
check "[reg] 0021 전: 0012_verify 15/16(0015 분 1건만)" v12
check "[reg] 0021 전: 0012_test(0014 기대값)" pass "$D/t12_14.sql"
check "[reg] 0021 전: 0012_test 0021 기대값은 실패(시험이 한도를 실제로 봄)" nope pass "$D/t12_21.sql"
check "[reg] 0021 적용" mig migrations/0021_internal_daily_limits.sql
check "[reg] 0021 후: 0012_verify 15/16 그대로(새 불일치 없음)" v12
check "[reg] 0021 후: 0005_test(고객 일일 한도)" pass "$SB/tests/0005_test.sql"
check "[reg] 0021 후: 0010_test(팀원 공용 한도·소유권 — jihu·minkyu 3건)" pass "$SB/tests/0010_test.sql"
check "[reg] 0021 후: 0011_test(예약·정산·중복 차감·예산 초과 거부)" pass "$SB/tests/0011_test.sql"
check "[reg] 0021 후: 0012_test(0014+0021 기대값 — 한도 분리·계량·Proxy 권한)" pass "$D/t12_21.sql"
check "[reg] 0021 후: 0015_test(Sandbox 위험 예산)" pass "$SB/tests/0015_test.sql"
check "[reg] 0021 후: 0010_verify 전부 ok(공용 상수 3 유지)" allok 0010_verify.sql
check "[reg] 0021 후: 0011_verify 전부 ok" allok 0011_verify.sql
for m in 0017 0019 0020; do check "[reg] 0021 뒤 $m 적용(순서 문제 없음)" mig migrations/$(cd "$SB/migrations" && ls ${m}_*.sql); done
check "[reg] 0017_test" pass "$SB/tests/0017_test.sql" "0017_test ok"
check "[reg] 0017_verify 전부 ok" allok 0017_verify.sql
check "[reg] 0017~0020 뒤 0012_verify 15/16 그대로" v12
check "[reg] 0017~0020 뒤 0012_test(0021 기대값)" pass "$D/t12_21.sql"
# 0010_test 는 0017(고객 열 권한) 뒤 0021 과 무관하게 "permission denied for table jobs" 로 멈춘다(기존 상태) → 여기서 안 본다
check "[reg] 0017~0020 뒤 0011_test" pass "$SB/tests/0011_test.sql"
DB=postgres

# ── 동작(시드: 오늘 사용량 = 운영과 같게 이지후 Sandbox 3·고균탁 공용 3, 실제 함수로 생성) ──
for i in 1 2 3; do sbx seed_j$i jihu >/dev/null; pub seed_g$i gyuntak >/dev/null; done
check "적용 전 재현: 이지후 Sandbox 4번째 거부" same "$(sbx pre_j4 jihu)" f
check "적용 전 재현: 고균탁 공용 4번째 거부" same "$(pub pre_g4 gyuntak)" f
M0=$(V "$META"); D0=$(V "$DEFS"); C0=$(V "$CUST"); S0=$(V "$SUM")
[ -n "$M0" ] && [ -n "$D0" ] && [ -n "$C0" ] && [ -n "$S0" ] || { echo "기준 조회 실패"; exit 1; }

# ── 0021 ──
check "0021 적용(한 트랜잭션)" mig migrations/0021_internal_daily_limits.sql
check "기존 행·작업 이력 보존(checksum)" same "$(V "$SUM")" "$S0"
check "두 함수 소유자·권한(service_role 만)·INVOKER·search_path·volatility 그대로" same "$(V "$META")" "$M0"
check "고객 생성 함수(lavcca_create_job*) 정의 그대로" same "$(V "$CUST")" "$C0"
for r in anon authenticated; do
  check "$r: Sandbox 함수 실행 불가" nope V "set role $r; select public.lavcca_create_sandbox_job('x', 'jihu', 'k', 'n')"
  check "$r: 공용 팀원 함수 실행 불가" nope V "set role $r; select public.lavcca_create_internal_job('x', 'gyuntak', 'k', 'n', true)"
done
check "이지후 Sandbox 동시 12건 → 7건만(오늘 3 + 7 = 10)" same "$(par sbx jihu 12)" 7
check "이지후 Sandbox 오늘 10건" same "$(today jihu sandbox)" 10
check "이지후 Sandbox 11번째 거부" same "$(sbx j11 jihu)" f
check "고균탁 공용 4번째 허용" same "$(pub g4 gyuntak)" t
check "고균탁 공용 동시 15건 전부 허용(건수 제한 없음)" same "$(par pub gyuntak 15)" 15
check "고균탁 공용 오늘 19건(3+1+15)" same "$(today gyuntak public)" 19
check "고균탁 공용 20번째도 허용" same "$(pub g20 gyuntak)" t
check "고균탁 Sandbox 는 여전히 비허용(42501)" nope V "set role service_role; select public.lavcca_create_sandbox_job('gs1', 'gyuntak', 'k', 'n')"
check "이지후 공용은 3건 그대로(tttf)" same "$(seq_ pub jihu 4)" tttf
check "PM(minkyu) 공용 동시 6건 → 3건만" same "$(par pub minkyu 6)" 3
check "PM(minkyu) Sandbox 동시 6건 → 3건만" same "$(par sbx minkyu 6)" 3
check "고균탁 비활성이면 공용도 거부(등록 검사 유지)" inactive_gyuntak_refused
check "미등록 팀원 공용 거부" nope V "set role service_role; select public.lavcca_create_internal_job('nb', 'nobody', 'k', 'n', true)"
check "0021 후(시드 DB): 0012_verify 15/16 그대로" v12
check "재적용 거부(가드)" nope mig migrations/0021_internal_daily_limits.sql
D21=$(V "$DEFS")

# ── 이후 마이그레이션 순서 ──
for m in 0017 0019 0020; do check "0021 뒤 $m 적용(순서 문제 없음)" mig migrations/$(cd "$SB/migrations" && ls ${m}_*.sql); done
check "0017~0020 가 0021 두 함수 안 건드림" same "$(V "$DEFS")" "$D21"

# ── 되돌리기 ──
S1=$(V "$SUM")
check "중간 실패 시 아무것도 안 바뀜(한 트랜잭션)" bash -c "{ cat '$SB/rollback/0021_internal_daily_limits_down.sql'; echo 'select 1/0;'; } | $BIN/psql -h $D -p $PORT -U postgres -d postgres -X -q -1 -v ON_ERROR_STOP=1 >/dev/null 2>&1; [ \"\$($BIN/psql -h $D -p $PORT -U postgres -d postgres -Atc \"$DEFS\")\" = $D21 ]"
check "0021 되돌리기(0017~0020 위)" mig rollback/0021_internal_daily_limits_down.sql
check "되돌린 두 함수 정의 = 0021 전 정의" same "$(V "$DEFS")" "$D0"
check "되돌린 뒤 권한·속성 = 0021 전" same "$(V "$META")" "$M0"
check "되돌린 뒤 데이터 그대로" same "$(V "$SUM")" "$S1"
check "되돌린 뒤 고균탁 공용 다시 3건 한도(이미 초과 → 거부)" same "$(pub after_g gyuntak)" f
check "되돌리기 재실행 거부" nope mig rollback/0021_internal_daily_limits_down.sql
check "0021 다시 적용" mig migrations/0021_internal_daily_limits.sql
echo "== $((n-fail))/$n PASS"; [ $fail -eq 0 ]
