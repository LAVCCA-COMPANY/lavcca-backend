#!/usr/bin/env bash
# run_isolated_0007_0009.sh — 0007(데이터팀 역할)과 0009(내부 팀원 신원)를 같은 DB 에 어느 순서로 적용해도 서로 깨지지 않는지 검증한다.
#   일회용 supabase/postgres 컨테이너 2개(순서 A: 0007→0009, 순서 B: 0009→0007). 원격 DB 접속 없음. Docker 필요.
#   bash infra/supabase/tests/run_isolated_0007_0009.sh
# 0008(위험 엔진 v2, docs#20)은 SQL 이 아직 없어 검증 대상이 아니다(스키마를 가정하지 않는다).
# 주의(0007 자체, 이 스크립트 범위 밖): PG16+ 에서 postgres 가 만든 역할에는 postgres 가 ADMIN 멤버(SET 없음)로 붙는다.
#   그래서 0007_test(SET ROLE)는 postgres 로는 실패하고, rollback/0007_…_down.sql 은 그 멤버십을 "로그인 역할 잔존"으로 보고 거부한다.
#   여기서는 0007_test·데이터팀 격리 검사를 supabase_admin 으로 돌리고, 0007 되돌리기는 검증하지 않는다.
set -uo pipefail

IMAGE="${PG_IMAGE:-supabase/postgres:17.12.0.005}"
HERE="$(cd "$(dirname "$0")" && pwd)"
SB="$(dirname "$HERE")"
A="lavcca-sbcompat-a-$$"
B="lavcca-sbcompat-b-$$"
pass=0; fail=0

cleanup() { docker rm -f "$A" "$B" >/dev/null 2>&1; }
trap cleanup EXIT

start() {
  docker run -d --name "$1" -e POSTGRES_PASSWORD="test-$$" "$IMAGE" >/dev/null || exit 2
  for _ in $(seq 1 90); do
    docker exec "$1" psql -U supabase_admin -h localhost -d postgres -Atqc "select to_regprocedure('auth.uid()') is not null" 2>/dev/null | grep -qx t && return 0
    sleep 2
  done
  echo "컨테이너 $1 준비 실패"; exit 2
}
sql() { local c="$1" r="$2"; shift 2; docker exec -i "$c" psql -U "$r" -h localhost -d postgres -X -q -At -v ON_ERROR_STOP=1 "$@"; }
mig() { sql "$1" postgres -1 < "$SB/$2"; }
check() {
  local name="$1"; shift
  if out="$("$@" 2>&1)"; then echo "PASS  $name"; pass=$((pass + 1))
  else echo "FAIL  $name"; echo "$out" | tail -8 | sed 's/^/      /'; fail=$((fail + 1)); fi
}
expect_fail() { if "$@"; then echo "성공하면 안 됨"; return 1; fi; return 0; }
all_ok() { local out; out="$(sql "$1" postgres < "$SB/$2")" || { echo "$out"; return 1; }
           echo "$out" | awk -F'|' '$2 != "t" { bad = 1; print "  not ok: " $0 } END { exit bad }'; }
test_pass() { sql "$1" postgres < "$SB/$2" | tail -1 | grep -qx 'PASS|0'; }
rls_pass() { sql "$1" postgres < "$SB/$2" | tail -1 | grep -qx 'PASS|0|0'; }
same() { [ "$1" = "$2" ] || { echo "다름: $1 != $2"; return 1; }; }
checksum() { sql "$1" postgres -c "select md5(coalesce(string_agg(row(id, user_id, status, input_key)::text, ',' order by id), '')) from public.jobs"; }

# 데이터팀 역할은 내부 신원·고객 작업을 읽지 못하고, 0007 이 허용한 dataset_versions 조회는 된다(ROLLBACK)
data_roles_isolated() {
  sql "$1" supabase_admin <<'SQL'
begin;
create role tc_writer login in role lavcca_data_writer;
set local role tc_writer;
do $$
begin
  perform count(*) from public.dataset_versions;   -- 0007 허용
  begin perform 1 from public.internal_principals; raise exception '데이터팀이 internal_principals 를 읽으면 안 됨' using errcode = 'P0001';
  exception when insufficient_privilege then null; end;
  begin perform 1 from public.jobs; raise exception '데이터팀이 jobs 를 읽으면 안 됨' using errcode = 'P0001';
  exception when insufficient_privilege then null; end;
  begin insert into public.internal_principals (principal_id, sso_username, permission_sets) values ('x', 'X', array['Data']);
        raise exception '데이터팀이 internal_principals 에 쓰면 안 됨' using errcode = 'P0001';
  exception when insufficient_privilege then null; end;
end $$;
reset role;
rollback;
select 'PASS', 0;
SQL
}
data_probe() { data_roles_isolated "$1" | tail -1 | grep -qx 'PASS|0'; }

base() {   # 0001~0006 + 기존 데이터(run_isolated.sh 와 같은 픽스처)
  sql "$1" supabase_admin < "$HERE/dev_state_fixture.sql" >/dev/null &&
  for m in 0001_jobs 0002_service_role_grants; do mig "$1" "migrations/$m.sql" || return 1; done &&
  sql "$1" postgres < "$HERE/seed_existing_data.sql" >/dev/null &&
  for m in 0003_rls_auto_enable_revoke 0004_versions_agent_runs 0005_jobs_daily_limit_submitted_at 0006_jobs_attempt_id; do
    mig "$1" "migrations/$m.sql" || return 1; done
}
both_ok() {   # 두 마이그레이션의 검증·테스트와 고객 경로 회귀를 한 번에
  local c="$1" p="$2"
  check "$p 0007_test PASS(supabase_admin)" bash -c "$(declare -f sql); sql $c supabase_admin < '$SB/tests/0007_test.sql' | tail -1 | grep -qx 'PASS|0'"
  check "$p 0009_verify 전부 ok" all_ok "$c" tests/0009_verify.sql
  check "$p 0009_test PASS" test_pass "$c" tests/0009_test.sql
  check "$p 데이터팀 역할 격리(internal_principals·jobs 불가, dataset_versions 가능)" data_probe "$c"
  check "$p 회귀: 0001_jobs_rls_test PASS(고객 RLS)" rls_pass "$c" tests/0001_jobs_rls_test.sql
  check "$p 회귀: 0005_test PASS(고객 작업 생성)" test_pass "$c" tests/0005_test.sql
  check "$p 회귀: 0006_test PASS" test_pass "$c" tests/0006_test.sql
  check "$p 정책 수: data_team_* 4개" same "$(sql "$c" postgres -c "select count(*) from pg_policies where policyname in ('data_team_read','data_team_insert')")" 4
}

echo "이미지 $IMAGE"
start "$A"; start "$B"

# ── 순서 A: 0007 → 0009 ───────────────────────────────────────────
check "A 기준선 0001~0006 + 기존 데이터" base "$A"
CA="$(checksum "$A")"
check "A 0007 적용" mig "$A" migrations/0007_data_team_roles.sql
check "A 0009 적용(0007 위)" mig "$A" migrations/0009_internal_principals.sql
check "A 데이터 보존" same "$(checksum "$A")" "$CA"
both_ok "$A" "A"
check "A 0009 되돌리기(0007 남김)" mig "$A" rollback/0009_internal_principals_down.sql
check "A 되돌린 뒤 0007_test PASS(supabase_admin)" bash -c "$(declare -f sql); sql $A supabase_admin < '$SB/tests/0007_test.sql' | tail -1 | grep -qx 'PASS|0'"
check "A 0009 재적용(0007 위)" mig "$A" migrations/0009_internal_principals.sql
both_ok "$A" "A(0009 재적용)"

# ── 순서 B: 0009 → 0007 ───────────────────────────────────────────
check "B 기준선 0001~0006 + 기존 데이터" base "$B"
CB="$(checksum "$B")"
check "B 0009 적용" mig "$B" migrations/0009_internal_principals.sql
check "B 0007 적용(0009 위)" mig "$B" migrations/0007_data_team_roles.sql
check "B 데이터 보존" same "$(checksum "$B")" "$CB"
both_ok "$B" "B"
check "B 두 순서의 public 스키마 동일" bash -c "
  d() { docker exec \$1 pg_dump -U supabase_admin -h localhost -d postgres -s -n public | grep -Ev '^(--|\\\\(un)?restrict )'; }
  diff <(d $A) <(d $B) | head -20; [ \"\$(d $A)\" = \"\$(d $B)\" ]"

echo "결과: PASS $pass / FAIL $fail / SKIP 0"
[ "$fail" -eq 0 ]
