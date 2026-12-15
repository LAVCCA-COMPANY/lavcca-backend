#!/usr/bin/env bash
# run_isolated_0016.sh — 0016(jobs.status 'canceled')을 dev 와 같은 상태(0001~0012 + 기존 데이터) 위에서 검증한다.
#   일회용 supabase/postgres 컨테이너 1개. 원격 DB 접속 없음. Docker 필요.   bash infra/supabase/tests/run_isolated_0016.sh
HERE0="$(cd "$(dirname "$0")" && pwd)"
eval "$(sed -n '/^set -uo pipefail/,/^check "기준 상태/p' "$HERE0/run_isolated_0013.sh" | sed '$d' | sed 's/lavcca-sb0013-/lavcca-sb0016-/')"
check "기준 상태(0001~0012 + 기존 데이터 + sandbox 작업 1)" base
C0="$(checksum)"
schema > "$WORK/schema_before.sql"
st() { sql postgres -c "select status from public.jobs where id = '$1'"; }

check "0016 적용(한 트랜잭션)" mig migrations/0016_jobs_canceled.sql
check "기존 행 보존(checksum 같음)" same "$(checksum)" "$C0"
check "재적용 거부(이미 적용됨)" expect_fail mig migrations/0016_jobs_canceled.sql
for from in uploading queued running retry_later; do
  svc "update public.jobs set status = '$from' where id = 's13'" >/dev/null
  check "$from → canceled 허용(service_role 조건부 갱신 1행)" same "$(svc "with u as (update public.jobs set status = 'canceled' where id = 's13' and status = '$from' returning 1) select count(*) from u" | tail -1)" 1
done
check "조건 불일치면 0행(취소·완료 경합: 먼저 쓴 쪽만)" same "$(svc "with u as (update public.jobs set status = 'ok' where id = 's13' and status = 'running' returning 1) select count(*) from u" | tail -1)" 0
check "canceled 유지" same "$(st s13)" canceled
for bad in cancelled CANCELED 'canceled ' done; do
  check "거부 '$bad'" expect_fail svc "update public.jobs set status = \$\$$bad\$\$ where id = 's13'"
done
check "authenticated 는 상태를 못 바꿈(기존 권한 그대로)" expect_fail as_user "$C1" "update public.jobs set status = 'canceled' where id = 's13'"
check "롤백 거부(canceled 행 있음)" expect_fail sql postgres -1 < "$SB/rollback/0016_jobs_canceled_down.sql"
svc "update public.jobs set status = 'failed' where id = 's13'" >/dev/null
check "롤백(canceled 행 없음)" sql postgres -1 -f /dev/stdin < "$SB/rollback/0016_jobs_canceled_down.sql"
schema > "$WORK/schema_after.sql"
check "롤백 뒤 스키마 = 적용 전" diff "$WORK/schema_before.sql" "$WORK/schema_after.sql"
check "롤백 뒤 canceled 거부" expect_fail svc "update public.jobs set status = 'canceled' where id = 's13'"
echo "결과: PASS $pass / FAIL $fail"
[ "$fail" -eq 0 ]
