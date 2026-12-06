#!/usr/bin/env bash
# verify_backup.sh <백업 폴더> — dev 에서 받은 논리 백업(users-*.sql, public-*.sql)을 일회용 컨테이너에 복원해 쓸 수 있는지 판정한다.
#   schema-auth-users-*.sql(dev 의 auth.users 정의, pg_dump -s -t auth.users)이 있으면 이미지의 자리표시자 auth.users 를
#   그 정의로 바꾼 뒤 복원한다. auth.users 에 행이 있는데 이 파일이 없으면 열이 맞지 않아 FAIL 이다(기준 완화 없음).
# 원격 접속 없음. 백업 받는 법: docs/SUPABASE_MIGRATION_PLAN.md §4. Docker 필요(이미지는 run_isolated.sh 와 같음).
#   EXPECT_FN_MD5=<md5> 를 주면 복원된 rls_auto_enable() 정의가 dev 감사 값과 같은지도 본다.
#   EXTRACT_FN=<파일> 을 주면 복원된 rls_auto_enable() 정의를 그 파일로 꺼낸다(dev_state_fixture.sql 갱신용).
# 결과는 PASS/FAIL 한 줄씩, FAIL 이 있으면 종료 코드 1.
set -uo pipefail

IMAGE="${PG_IMAGE:-supabase/postgres:17.12.0.005}"
SB="$(cd "$(dirname "$0")/.." && pwd)"
DIR="$1"
C="lavcca-restore-$$"
pass=0; fail=0
U="$(ls "$DIR"/users-*.sql | tail -1)"; P="$(ls "$DIR"/public-*.sql | tail -1)"
AS="$(ls "$DIR"/schema-auth-users-*.sql 2>/dev/null | tail -1)"
trap 'docker rm -f "$C" >/dev/null 2>&1' EXIT

docker run -d --name "$C" -e POSTGRES_PASSWORD="test-$$" "$IMAGE" >/dev/null || exit 2
for _ in $(seq 1 90); do
  docker exec "$C" psql -U supabase_admin -h localhost -d postgres -Atqc "select to_regprocedure('auth.uid()') is not null" 2>/dev/null | grep -qx t && break
  sleep 2
done
sql() { local r="$1"; shift; docker exec -i "$C" psql -U "$r" -h localhost -d postgres -X -q -At -v ON_ERROR_STOP=1 "$@"; }
check() {
  local name="$1"; shift
  if out="$("$@" 2>&1)"; then echo "PASS  $name"; pass=$((pass + 1))
  else echo "FAIL  $name"; echo "$out" | tail -6 | sed 's/^/      /'; fail=$((fail + 1)); fi
}
all_ok() { local o; o="$(sql postgres < "$SB/$1")" || { echo "$o"; return 1; }; echo "$o" | awk -F'|' '$2 != "t" { b = 1; print "  not ok: " $0 } END { exit b }'; }
rls_pass() { sql postgres < "$SB/$1" | tail -1 | grep -qx 'PASS|0|0'; }
restore_public() { grep -vx 'CREATE SCHEMA public;' "$P" | sql supabase_admin -1; }   # public 은 대상에 이미 있다
fn_guarded() {
  [ "$(sql postgres -c "select exists (select 1 from pg_event_trigger where evtfoid = 'public.rls_auto_enable()'::regprocedure)
    and not has_function_privilege('anon', 'public.rls_auto_enable()', 'EXECUTE')
    and not has_function_privilege('authenticated', 'public.rls_auto_enable()', 'EXECUTE')")" = t ]
}
# 이미지의 auth.users 는 GoTrue 마이그레이션 전 자리표시자다 → 백업과 함께 받은 dev 정의로 바꾼다(대상은 아직 비어 있다)
auth_users_from_dev() { { echo 'drop table auth.users cascade;'; cat "$AS"; } | sql supabase_admin -1; }
fn_md5() { [ "$(sql postgres -c "select md5(pg_get_functiondef('public.rls_auto_enable()'::regprocedure))")" = "$EXPECT_FN_MD5" ]; }

echo "백업 $(basename "$U") sha256=$(sha256sum "$U" | cut -c1-16) / $(basename "$P") sha256=$(sha256sum "$P" | cut -c1-16)"
for f in "$U" "$P" ${AS:+"$AS"}; do
  check "pg_dump 정상 종료: $(basename "$f")" grep -qx -- '-- PostgreSQL database dump complete' "$f"
done
# 대상 = 호스팅처럼 GoTrue auth.uid() 만 갖춘 빈 DB(픽스처의 \connect 앞부분)
sed '/^\\connect/,$d' "$SB/tests/dev_state_fixture.sql" | sql supabase_admin >/dev/null
# 이미지의 auth.users 는 GoTrue 마이그레이션 전 자리표시자라 실제 덤프의 COPY 열(email_confirmed_at 등)을 못 받는다.
# dev 정의(schema-auth-users-*.sql)가 있으면 먼저 그 정의로 바꾼다. 데이터 행이 없으면 행 수만 판정하고, 있으면 복원한다(실패 = FAIL).
[ -n "$AS" ] && check "대상 auth.users = 백업의 dev 정의($(basename "$AS"))" auth_users_from_dev
users_rows() { awk '/^COPY auth\.users /{c=1; next} /^\\\.$/{c=0} c' "$U" | grep -c . || true; }
if [ "$(users_rows)" = 0 ]; then
  check "auth.users 덤프 데이터 0행(복원할 행 없음)" grep -q '^COPY auth\.users ' "$U"
  echo "      참고: auth.users 열 호환(GoTrue 스키마)은 이 이미지에서 검증하지 않음"
else
  [ -z "$AS" ] && echo "      주의: schema-auth-users-*.sql 이 없어 auth.users 열이 dev 와 다를 수 있음(행이 있으면 FAIL 예상)"
  check "복원: auth.users 데이터 $(users_rows)행" sql supabase_admin -1 < "$U"
fi
check "복원: public 스키마+데이터" restore_public
[ -n "${EXPECT_FN_MD5:-}" ] && check "복원된 rls_auto_enable 정의 md5 = dev 감사 값" fn_md5
[ -n "${EXTRACT_FN:-}" ] && sql postgres -c "select pg_get_functiondef('public.rls_auto_enable()'::regprocedure)" > "$EXTRACT_FN"
check "post_restore.sql 적용" sql postgres -1 < "$SB/rollback/post_restore.sql"
check "0001_jobs_verify 8/8" all_ok tests/0001_jobs_verify.sql
check "0001_jobs_rls_test PASS" rls_pass tests/0001_jobs_rls_test.sql
check "rls_auto_enable: 이벤트 트리거 있음, anon/authenticated 실행 불가" fn_guarded
echo "행 수: $(sql postgres -c "select string_agg(t || '=' || n, ' ') from (
  select 'jobs' t, count(*) n from public.jobs union all select 'job_steps', count(*) from public.job_steps
  union all select 'feedback', count(*) from public.feedback union all select 'copyright_matches', count(*) from public.copyright_matches
  union all select 'labels', count(*) from public.labels union all select 'auth.users', count(*) from auth.users) s")"
echo "결과: PASS $pass / FAIL $fail / SKIP 0"
[ "$fail" -eq 0 ]
