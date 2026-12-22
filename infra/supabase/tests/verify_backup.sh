#!/usr/bin/env bash
# verify_backup.sh <백업 폴더> — dev 에서 받은 논리 백업(users-*.sql, public-*.sql)을 일회용 컨테이너에 복원해 쓸 수 있는지 판정한다.
#   schema-auth-users-*.sql(dev 의 auth.users 정의, pg_dump -s -t auth.users)이 있으면 이미지의 자리표시자 auth.users 를
#   그 정의로 바꾼 뒤 복원한다. auth.users 에 행이 있는데 이 파일이 없으면 열이 맞지 않아 FAIL 이다(기준 완화 없음).
#   역할은 클러스터 객체라 `pg_dump -n public` 에 없다. 덤프의 정책·GRANT 가 참조하는데 대상에 없는 역할만 만든다:
#   roles-*.sql(pg_dumpall -r --no-role-passwords)이 있으면 그 정의로, 없으면 0007 데이터팀 역할에 한해 0007 정의로.
#   그 밖의 모르는 역할은 FAIL(만들어 내지 않는다). 대상에 이미 있는 역할(Supabase 예약 역할 등)은 건드리지 않는다.
# 원격 접속 없음. 백업 받는 법: docs/SUPABASE_MIGRATION_PLAN.md §4. Docker 필요(이미지는 run_isolated.sh 와 같음).
#   EXPECT_FN_MD5=<md5> 를 주면 복원된 rls_auto_enable() 정의가 dev 감사 값과 같은지도 본다.
#   EXTRACT_FN=<파일> 을 주면 복원된 rls_auto_enable() 정의를 그 파일로 꺼낸다(dev_state_fixture.sql 갱신용).
#   0017(고객 jobs 열 단위 SELECT): 백업의 jobs 표 주석 표식으로 판단한다(post_restore.sql 과 같은 근거). 표식이 없으면
#   post_restore 가 고객 조회를 막고 이 스크립트도 FAIL 이다. 0017 전 백업임을 PM 이 마이그레이션 기록으로 확인했으면
#   RESTORE_WITHOUT_0017=confirmed 로 실행한다(post_restore 앞에 확인 한 줄을 붙인다 = 0001 상태).
# 결과는 PASS/FAIL 한 줄씩, FAIL 이 있으면 종료 코드 1.
set -uo pipefail

IMAGE="${PG_IMAGE:-supabase/postgres:17.12.0.005}"
SB="$(cd "$(dirname "$0")/.." && pwd)"
DIR="$1"
C="lavcca-restore-$$"
pass=0; fail=0
U="$(ls "$DIR"/users-*.sql | tail -1)"; P="$(ls "$DIR"/public-*.sql | tail -1)"
AS="$(ls "$DIR"/schema-auth-users-*.sql 2>/dev/null | tail -1)"
RF="$(ls "$DIR"/roles-*.sql 2>/dev/null | tail -1)"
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

# 덤프(public)가 GRANT ... TO / CREATE POLICY ... TO / OWNER TO 로 참조하는 역할 이름
dump_roles() {
  { grep -E '^(GRANT|REVOKE) ' "$P" | sed -E 's/^.* (TO|FROM) ([^;]*);?$/\2/; s/ (WITH|GRANTED BY) .*$//'
    grep -E '^CREATE POLICY ' "$P" | sed -nE 's/^CREATE POLICY [^ ]+ ON [^ ]+( AS [A-Z]+)?( FOR [A-Z]+)? TO ([^ ,]+(, [^ ,]+)*).*$/\3/p'
    grep -E '^ALTER .* OWNER TO ' "$P" | sed -E 's/^.* OWNER TO ([^;]+);$/\1/'
  } | tr ',' '\n' | sed -E 's/^ +//; s/ +$//; s/^"(.*)"$/\1/' | grep -vx 'PUBLIC' | grep -v '^$' | sort -u
}
missing_roles() {   # 덤프가 참조하는데 대상에 없는 역할
  local r; for r in $(dump_roles); do
    [ "$(sql supabase_admin -c "select count(*) from pg_roles where rolname = '$r'")" = 0 ] && echo "$r"
  done; return 0
}
# 대상에 없는 역할을 만든다. dev 처럼 postgres(CREATEROLE, superuser 아님)가 만든다 → 생성자 멤버십도 dev 와 같다
prepare_roles() {
  local miss; miss="$(missing_roles)"
  if [ -z "$miss" ]; then echo "덤프 참조 역할 모두 대상에 있음"; return 0; fi
  if [ -n "$RF" ]; then
    local re; re="$(echo "$miss" | paste -sd'|')"
    # 없는 역할의 CREATE/ALTER ROLE, 그리고 없는 역할이 멤버로 들어가는 GRANT 만. GRANTED BY 는 대상에 그 역할이 없을 수 있어 뺀다
    local ddl; ddl="$(grep -E "^(CREATE ROLE ($re);|ALTER ROLE ($re) )" "$RF"
      grep -E "^GRANT [^ ]+ TO ($re)( |;)" "$RF" | sed -E 's/ GRANTED BY [^ ;]+//')"
    # 특권 속성 역할은 dev 에서도 postgres 가 만들 수 없다 → 만들어 내지 않고 FAIL
    if echo "$ddl" | grep -E '^ALTER ROLE .* WITH ' | grep -qwE 'SUPERUSER|REPLICATION|BYPASSRLS'; then
      echo "특권 속성(SUPERUSER/REPLICATION/BYPASSRLS) 역할이 있음:"; echo "$ddl" | grep -wE 'SUPERUSER|REPLICATION|BYPASSRLS'; return 1
    fi
    # PG16+: superuser 가 아니면 NOSUPERUSER·NOREPLICATION·NOBYPASSRLS 를 적는 것조차 거부된다(새 역할의 기본값이라 빼도 같다)
    echo "$ddl" | sed -E '/^ALTER ROLE .* WITH /{s/ NOSUPERUSER//; s/ NOREPLICATION//; s/ NOBYPASSRLS//}' | sql postgres -1 || return 1
  else
    local bad; bad="$(echo "$miss" | grep -vxE 'lavcca_data_reader|lavcca_data_writer' || true)"
    [ -z "$bad" ] || { echo "덤프가 참조하는 역할의 정의가 없음: $(echo $bad) → roles-*.sql 을 함께 받을 것"; return 1; }
    grep -E '^(create role|alter role) lavcca_data_(reader|writer) ' "$SB/migrations/0007_data_team_roles.sql" | sql postgres -1 || return 1
    echo "      참고: roles-*.sql 없음 → 0007 정의로 데이터팀 역할 생성(개인 로그인 역할 멤버십은 검증하지 않음)"
  fi
  miss="$(missing_roles)"; [ -z "$miss" ] || { echo "여전히 없는 역할: $(echo $miss)"; return 1; }
  echo "만든 역할: $(echo "$(dump_roles)" | paste -sd' ')"
}
has_role() { [ "$(sql supabase_admin -c "select count(*) from pg_roles where rolname = '$1'")" = 1 ]; }
# public 정책 전체가 정확히 기대 집합인지(0001 의 4개 + 0007 이 있으면 데이터팀 4개). 덜하거나 더하면 FAIL
EXPECT_POL='copyright_matches:copyright_matches_select_own:SELECT:authenticated,feedback:feedback_insert_own:INSERT:authenticated,feedback:feedback_select_own:SELECT:authenticated,jobs:jobs_select_own:SELECT:authenticated'
EXPECT_POL_0007='dataset_versions:data_team_insert:INSERT:lavcca_data_writer,dataset_versions:data_team_read:SELECT:lavcca_data_reader+lavcca_data_writer,model_status_history:data_team_read:SELECT:lavcca_data_reader+lavcca_data_writer,model_versions:data_team_read:SELECT:lavcca_data_reader+lavcca_data_writer'
policies_exact() {
  local want got
  want="$(echo "$EXPECT_POL${HAS0007:+,$EXPECT_POL_0007}" | tr ',' '\n' | sort | paste -sd,)"
  # 집계 안 ORDER BY 1 은 상수(정렬 없음) — 식 + collate "C" 로 정렬한다
  got="$(sql postgres -c "select string_agg(tablename || ':' || policyname || ':' || cmd || ':' || array_to_string(roles, '+'), ',' order by (tablename || ':' || policyname || ':' || cmd || ':' || array_to_string(roles, '+')) collate \"C\")
         from pg_policies where schemaname = 'public'" | tr ',' '\n' | sort | paste -sd,)"
  [ "$got" = "$want" ] || { echo "기대: $want"; echo "실제: $got"; return 1; }
}
test0007_pass() { sql postgres < "$SB/tests/0007_test.sql" | tail -1 | grep -qx 'PASS|0'; }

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
check "클러스터 역할 준비(덤프가 참조하는 역할)" prepare_roles
check "복원: public 스키마+데이터" restore_public
has_role lavcca_data_writer && HAS0007=1 || HAS0007=
[ -n "${EXPECT_FN_MD5:-}" ] && check "복원된 rls_auto_enable 정의 md5 = dev 감사 값" fn_md5
[ -n "${EXTRACT_FN:-}" ] && sql postgres -c "select pg_get_functiondef('public.rls_auto_enable()'::regprocedure)" > "$EXTRACT_FN"
post_restore() {
  { [ "${RESTORE_WITHOUT_0017:-}" = confirmed ] && echo "select set_config('lavcca.restore_without_0017', 'confirmed', true);"
    cat "$SB/rollback/post_restore.sql"; } | sql postgres -1
}
has_m0017() { [ "$(sql postgres -c "select coalesce(obj_description('public.jobs'::regclass, 'pg_class'), '') like 'lavcca:migration=0017%'")" = t ]; }
no_customer_jobs_read() { [ "$(sql postgres -c "select not has_table_privilege('authenticated', 'public.jobs', 'SELECT')
  and not has_column_privilege('authenticated', 'public.jobs', 'error', 'SELECT')
  and not has_table_privilege('authenticated', 'public.copyright_matches', 'SELECT')")" = t ]; }
test0017_pass() { sql postgres < "$SB/tests/0017_test.sql" | tail -1 | grep -qx '0017_test ok'; }
check "post_restore.sql 적용" post_restore
# 함수 실행 권한: 개수가 아니라 함수(인자 타입)·역할별 허용 목록과 정확히 같아야 한다. 다시 실행해도 같아야 한다(멱등)
check "함수 실행 권한 = 허용 목록(PUBLIC·anon·authenticated 0, service_role·Proxy 는 목록만)" all_ok tests/fn_acl_verify.sql
check "post_restore.sql 재실행(멱등)" post_restore
check "재실행 뒤에도 함수 실행 권한 = 허용 목록" all_ok tests/fn_acl_verify.sql
if has_m0017; then
  echo "      0017 표식 있음 → 고객 jobs 는 허용 열만"
  check "0017_verify 전부 ok(복원본)" all_ok tests/0017_verify.sql
  check "0017_test PASS(내부 열·copyright_matches 거부)" test0017_pass
  check "0001_jobs_verify 8/8(0017 상태)" all_ok tests/0001_jobs_verify.sql
elif [ "${RESTORE_WITHOUT_0017:-}" = confirmed ]; then
  echo "      0017 표식 없음 + RESTORE_WITHOUT_0017=confirmed(PM 확인) → 0001 상태"
  check "0001_jobs_verify 8/8" all_ok tests/0001_jobs_verify.sql
  check "0001_jobs_rls_test PASS" rls_pass tests/0001_jobs_rls_test.sql
else
  check "0017 표식 없음 → 고객 jobs·copyright_matches 조회 권한 복구 안 함(fail closed)" no_customer_jobs_read
  check "0017 상태 확인(표식 또는 PM 확인 RESTORE_WITHOUT_0017=confirmed) — 없으면 서비스 재개 금지" false
fi
check "rls_auto_enable: 이벤트 트리거 있음, anon/authenticated 실행 불가" fn_guarded
check "public 정책 전체 = 기대 집합(0001 4개${HAS0007:+ + 0007 4개})" policies_exact
[ -n "$HAS0007" ] && check "0007_test PASS(데이터팀 최소 권한, postgres 로)" test0007_pass
# 0009·0010 이 담긴 백업이면 그 verify 도 본다(복원 대상 기본 권한이 새 함수·테이블에 anon/authenticated 권한을 다시 주므로)
# 0009 는 상시 점검(0009_verify.sql)만 본다 — 적용 직후 전용 검사(0009_verify_post_apply.sql, 내부 작업 0건)는 내부 작업이 있는 운영 백업에서 성립하지 않는다
has_obj() { [ "$(sql postgres -c "select $1 is not null")" = t ]; }
has_obj "to_regclass('public.internal_principals')" && check "0009_verify 전부 ok(복원본)" all_ok tests/0009_verify.sql
has_obj "to_regprocedure('public.lavcca_create_internal_job(text,text,text,text,boolean)')" && check "0010_verify 전부 ok(복원본)" all_ok tests/0010_verify.sql
# 0011: 원장 권한(SECURITY DEFINER 함수·테이블)과 데이터. 체크섬은 백업 전 dev 에서 같은 식으로 구한 값과 비교한다(LEDGER_MD5=<값> 이면 판정)
if has_obj "to_regclass('public.cost_ledger')"; then
  check "0011_verify 전부 ok(복원본)" all_ok tests/0011_verify.sql
  LEDGER_Q="select count(*) || ':' || md5(coalesce(string_agg(row(id, month, pool, bucket, principal_id, user_id, job_id, seq, attempt_id, kind, amount_usd, basis, detail, created_at)::text, ',' order by id), '')) from public.cost_ledger"
  got_ledger="$(sql postgres -c "$LEDGER_Q")"
  echo "원장 체크섬: $got_ledger"
  [ -n "${LEDGER_MD5:-}" ] && check "원장 체크섬 = 백업 전 값" [ "$got_ledger" = "$LEDGER_MD5" ]
fi
echo "행 수: $(sql postgres -c "select string_agg(t || '=' || n, ' ') from (
  select 'jobs' t, count(*) n from public.jobs union all select 'job_steps', count(*) from public.job_steps
  union all select 'feedback', count(*) from public.feedback union all select 'copyright_matches', count(*) from public.copyright_matches
  union all select 'labels', count(*) from public.labels union all select 'auth.users', count(*) from auth.users) s")"
echo "결과: PASS $pass / FAIL $fail / SKIP 0"
[ "$fail" -eq 0 ]
