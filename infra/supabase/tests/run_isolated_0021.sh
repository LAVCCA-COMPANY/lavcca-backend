#!/usr/bin/env bash
# run_isolated_0021.sh — 0021 격리 시험: 로컬 일회용 Postgres(유닉스 소켓만, 원격 접속·Docker 없음), 0009·0012 관련 표·원 함수만 흉내(tests/0021_stub_base.sql). 끝나면 클러스터 삭제.
#   PG_BIN=/path/to/pg16/bin bash infra/supabase/tests/run_isolated_0021.sh
set -uo pipefail
T="$(cd "$(dirname "$0")" && pwd)"; SB="$(dirname "$T")"; BIN="${PG_BIN:?PG_BIN=PostgreSQL 16 bin 폴더(initdb·pg_ctl·psql)}"
D=$(mktemp -d); PORT=55021; fail=0; n=0
trap '$BIN/pg_ctl -D $D/data -m immediate stop >/dev/null 2>&1; rm -rf "$D"' EXIT
$BIN/initdb -D $D/data -U postgres -A trust >/dev/null && $BIN/pg_ctl -D $D/data -o "-k $D -p $PORT -c listen_addresses=''" -l $D/log -w start >/dev/null || { echo "pg 시작 실패"; exit 1; }
P() { $BIN/psql -h $D -p $PORT -U postgres -d postgres -X -q -v ON_ERROR_STOP=1 "$@"; }
V() { P -Atc "$1"; }
SVC() { P -Atc "set role service_role; $1" | tail -1; }   # API 와 같은 service_role 로 RPC
check() { n=$((n+1)); local name="$1"; shift; if "$@" >/dev/null 2>&1; then echo "PASS $name"; else echo "FAIL $name"; fail=$((fail+1)); fi; }
same() { [ "$1" = "$2" ] || { echo "   기대 [$2] 실제 [$1]" >&2; return 1; }; }
fail_() { ! "$@"; }
mk() { SVC "select public.lavcca_create_sandbox_job('$1', '$2', 'k', 'n')"; }
FN="select pg_get_functiondef('public.lavcca_create_sandbox_job(text,text,text,text)'::regprocedure)"
META="select proowner::regrole||'|'||coalesce(proacl::text,'')||'|'||prosecdef||'|'||coalesce(proconfig::text,'')||'|'||provolatile::text from pg_proc where proname='lavcca_create_sandbox_job'"
SUM="select md5(string_agg(id||status||lane||created_at::text, ',' order by id)) from public.jobs"
P -f $T/0021_stub_base.sql >/dev/null
DEF0=$(V "$FN"); META0=$(V "$META"); [ -n "$META0" ] && [ -n "$DEF0" ] || { echo "기준 조회 실패"; exit 1; }; echo "META0=$META0"
check "적용 전 재현: 이지후 4번째 거부(오늘 3건, 실패 포함)" same "$(mk pre4 jihu)" f
DATA0=$(V "$SUM")
check "0021 적용(한 트랜잭션)" P -1 -f $SB/migrations/0021_sandbox_daily_limit_jihu.sql
check "기존 행·제출 횟수 보존(checksum)" same "$(V "$SUM")" "$DATA0"
check "소유자·권한(service_role 만)·INVOKER·search_path 그대로" same "$(V "$META")" "$META0"
check "anon 실행 불가" fail_ P -Atc "set role anon; select public.lavcca_create_sandbox_job('x','jihu','k','n')"
check "authenticated 실행 불가" fail_ P -Atc "set role authenticated; select public.lavcca_create_sandbox_job('x','jihu','k','n')"
# 동시 제출: 이지후 오늘 3건 → 12개 동시 → 정확히 7개만 성공(합 10)
for i in $(seq 1 12); do mk c$i jihu > $D/r_$i & done; wait
check "동시 12건 → 7건만 허용(10건 상한)" same "$(cat $D/r_* | grep -c '^t$')" 7
check "이지후 오늘 sandbox 10건" same "$(V "select count(*) from public.jobs where owner_principal='jihu' and lane='sandbox' and created_at >= date_trunc('day', now() at time zone 'Asia/Seoul') at time zone 'Asia/Seoul'")" 10
check "이지후 11번째 거부" same "$(mk j11 jihu)" f
rm -f $D/r_*; for i in $(seq 1 6); do mk m$i minkyu > $D/r_$i & done; wait
check "PM(minkyu) 동시 6건 → 3건만(기존 3건 유지)" same "$(cat $D/r_* | grep -c '^t$')" 3
check "PM 4번째 거부" same "$(mk m7 minkyu)" f
check "Sandbox 비허용(gyuntak) 거부 그대로(42501)" fail_ P -Atc "set role service_role; select public.lavcca_create_sandbox_job('g1','gyuntak','k','n')"
check "비활성 이지후 거부(허용 검사 유지)" bash -c "$(declare -f P V SVC); BIN=$BIN D=$D PORT=$PORT; P -c \"begin; update public.sandbox_principals set active=false where principal_id='jihu'; set local role service_role; select public.lavcca_create_sandbox_job('z','jihu','k','n'); commit\" 2>&1 | grep -q 'Sandbox 허용 팀원이 아님'"
check "재적용 거부(가드)" fail_ P -1 -f $SB/migrations/0021_sandbox_daily_limit_jihu.sql
DATA1=$(V "$SUM")
check "되돌리기" P -1 -f $SB/rollback/0021_sandbox_daily_limit_jihu_down.sql
check "되돌린 뒤 함수 정의 = 원본(0012)" same "$(V "$FN")" "$DEF0"
check "되돌린 뒤 권한·속성 = 원본" same "$(V "$META")" "$META0"
check "되돌린 뒤 데이터 그대로" same "$(V "$SUM")" "$DATA1"
check "되돌린 뒤 이지후 3건 한도(이미 10건 → 거부)" same "$(mk after jihu)" f
check "되돌리기 재실행 거부" fail_ P -1 -f $SB/rollback/0021_sandbox_daily_limit_jihu_down.sql
check "중간 실패 시 아무것도 안 바뀜(한 트랜잭션)" bash -c "{ cat $SB/migrations/0021_sandbox_daily_limit_jihu.sql; echo 'select 1/0;'; } | $BIN/psql -h $D -p $PORT -U postgres -d postgres -X -q -1 -v ON_ERROR_STOP=1 >/dev/null 2>&1; [ \"\$($BIN/psql -h $D -p $PORT -U postgres -d postgres -Atc \"$FN\")\" = \"\$(cat <<'X'
$DEF0
X
)\" ]"
check "다시 적용 가능(되돌린 뒤)" P -1 -f $SB/migrations/0021_sandbox_daily_limit_jihu.sql
echo "== $((n-fail))/$n PASS"; [ $fail -eq 0 ]
