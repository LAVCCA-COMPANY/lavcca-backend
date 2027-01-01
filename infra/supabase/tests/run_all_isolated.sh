#!/usr/bin/env bash
# run_all_isolated.sh — 격리 DB 시험(run_isolated*.sh)을 모두 돌린다(N-096). CI(db-tests.yml)와 사람이 같은 명령을 쓴다. 일회용 DB 만 쓰고 원격 접속은 없다.
#   PROXY_PY=<pg8000 있는 python> PG_BIN=<PostgreSQL 16 bin> [JOBS=3] [OUT=<기록 폴더>] bash infra/supabase/tests/run_all_isolated.sh
#   하나라도 실패하거나, 건너뛰거나, PASS 줄이 없으면 실패한다.
set -uo pipefail
cd "$(dirname "$0")"
: "${PROXY_PY:?pg8000 이 있는 python 경로}" "${PG_BIN:?PostgreSQL 16 bin 폴더}"
export PROXY_PY PG_BIN OUT="${OUT:-$(mktemp -d)}"
one() {
  local log="$OUT/${1%.sh}.log" rc=0
  timeout 900 bash "$1" > "$log" 2>&1 || rc=$?
  if [ "$rc" = 0 ] && grep -qE 'PASS' "$log" && ! grep -qE '^ *(FAIL|SKIP) ' "$log"; then echo "OK    $1 — $(tail -n 1 "$log")"; return 0; fi
  echo "실패  $1 (종료 코드 $rc) — $(tail -n 1 "$log")"; grep -E -A6 '^ *(FAIL|SKIP) ' "$log" | head -n 40; return 1
}
export -f one
set -- run_isolated*.sh
printf '%s\n' "$@" | xargs -P "${JOBS:-3}" -I{} bash -c 'one {}'; rc=$?
echo "격리 DB 시험 $# 개, 기록 $OUT"
[ "$rc" = 0 ]
