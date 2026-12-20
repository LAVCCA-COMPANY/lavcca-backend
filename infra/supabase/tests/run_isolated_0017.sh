#!/usr/bin/env bash
# run_isolated_0017.sh — 0017(고객 jobs 열 단위 SELECT)을 dev 와 같은 상태(0001~0012 + 기존 데이터) 위에서 검증한다.
#   ① 0013 미적용 상태에 적용 ② 되돌리기 ③ 0013 적용 뒤 다시 적용(risk_genre 포함) ④ 복원 스크립트(post_restore)가 0017 상태를 지키는지.
#   일회용 supabase/postgres 컨테이너 1개. 원격 DB 접속 없음. Docker 필요.   bash infra/supabase/tests/run_isolated_0017.sh
HERE0="$(cd "$(dirname "$0")" && pwd)"
eval "$(sed -n '/^set -uo pipefail/,/^check "기준 상태/p' "$HERE0/run_isolated_0013.sh" | sed '$d' | sed 's/lavcca-sb0013-/lavcca-sb0017-/')"
check "기준 상태(0001~0012 + 기존 데이터 + sandbox 작업 1)" base
C0="$(checksum)"
schema > "$WORK/schema_before.sql"
C2=00000000-0000-4000-8000-0000000000c2
q() { as_user "$1" "$2" | tail -1; }   # authenticated(claims sub=$1) 로 한 줄 결과
test17() { sql postgres < "$SB/tests/0017_test.sql" | tail -1 | grep -qx '0017_test ok'; }
restore() { sql postgres < "$SB/rollback/post_restore.sql" >/dev/null; }

check "적용 전: authenticated 가 내부 열(error)을 읽음(재현)" q "$C1" "select count(error) >= 0 from public.jobs"
check "0017 적용(한 트랜잭션, 0013 없음)" mig migrations/0017_customer_column_grants.sql
check "기존 행 보존(checksum 같음)" same "$(checksum)" "$C0"
check "재적용 거부(이미 적용됨)" expect_fail mig migrations/0017_customer_column_grants.sql
check "0017_verify 전부 ok(risk_genre 없음)" all_ok tests/0017_verify.sql
check "0001_jobs_verify 전부 ok(0017 상태 인식)" all_ok tests/0001_jobs_verify.sql
check "0017_test(authenticated 동작, ROLLBACK)" test17
check "허용 열 조회: c1 은 자기 작업 2개만" same "$(q "$C1" "select count(*) || ':' || string_agg(id, ',' order by id) from public.jobs")" "2:seed_fail,seed_ok"
check "허용 열 조회: c2 는 자기 작업 1개만(교차 격리)" same "$(q "$C2" "select string_agg(id || '/' || status, ',') from public.jobs")" "seed_q/queued"
check "c2 가 c1 작업 id 로 조회 → 0행" same "$(q "$C2" "select count(*) from public.jobs where id = 'seed_ok'")" 0
for col in error llm_cost_usd input_key report_prefix attempt_id user_id owner_principal lane model_version; do
  check "거부: jobs.$col" expect_fail as_user "$C1" "select $col from public.jobs"
done
check "거부: select *" expect_fail as_user "$C1" "select * from public.jobs"
check "거부: user_id 로 거르기(정책 밖 열 사용)" expect_fail as_user "$C1" "select id from public.jobs where user_id is not null"
check "거부: copyright_matches" expect_fail as_user "$C1" "select 1 from public.copyright_matches"
check "feedback 읽기는 그대로" q "$C1" "select count(*) >= 0 from public.feedback"
check "authenticated 쓰기 불가(그대로)" expect_fail as_user "$C1" "update public.jobs set status = 'ok' where id = 'seed_fail'"
check "service_role 은 전체 열 그대로" svc "select error, llm_cost_usd, input_key, report_prefix, attempt_id from public.jobs"
check "데이터팀 역할 jobs 접근 없음(그대로)" same "$(sql postgres -c "select bool_or(has_table_privilege(r, 'public.jobs', 'select') or has_column_privilege(r, 'public.jobs', 'id', 'select')) from unnest(array['lavcca_data_reader','lavcca_data_writer']) r")" f

check "되돌리기" mig rollback/0017_customer_column_grants_down.sql
check "되돌리기 재실행은 멈춤" expect_fail mig rollback/0017_customer_column_grants_down.sql
schema > "$WORK/schema_after.sql"
check "되돌린 뒤 public 스키마(권한 포함) = 적용 전" bash -c "diff '$WORK/schema_before.sql' '$WORK/schema_after.sql' | head -20; cmp -s '$WORK/schema_before.sql' '$WORK/schema_after.sql'"
check "되돌린 뒤 0001_jobs_verify 전부 ok" all_ok tests/0001_jobs_verify.sql
check "되돌린 뒤 데이터 그대로" same "$(checksum)" "$C0"
check "0017 중간 실패 시 아무것도 안 바뀜(한 트랜잭션)" bash -c "
  { cat '$SB/migrations/0017_customer_column_grants.sql'; echo 'select 1/0;'; } | docker exec -i $A psql -U postgres -h localhost -d postgres -X -q -1 -v ON_ERROR_STOP=1 >/dev/null 2>&1;
  [ \"\$(docker exec -i $A psql -U postgres -h localhost -d postgres -Atqc \"select has_table_privilege('authenticated', 'public.jobs', 'select')\")\" = t ]"

check "0013 적용(risk_genre 추가)" mig migrations/0013_jobs_risk_genre.sql
check "0017 다시 적용(0013 있음)" mig migrations/0017_customer_column_grants.sql
check "0017_verify 전부 ok(risk_genre 포함)" all_ok tests/0017_verify.sql
check "risk_genre 읽기 허용" q "$C1" "select count(risk_genre) >= 0 from public.jobs"

# 복원 시뮬레이션: 복원 대상 기본 권한이 표 전체 권한을 다시 준 상태 → post_restore 가 0017 상태로 되돌리는지
check "복원 흉내(authenticated 표 전체 SELECT 재부여)" sql postgres -c "grant select on table public.jobs, public.copyright_matches to authenticated"
check "post_restore 실행" restore
check "post_restore 뒤 0017_verify 전부 ok" all_ok tests/0017_verify.sql
check "post_restore 뒤 0001_jobs_verify 전부 ok" all_ok tests/0001_jobs_verify.sql
check "post_restore 두 번째 실행도 같은 결과" restore
check "두 번째 뒤 0017_verify 전부 ok" all_ok tests/0017_verify.sql
echo "결과: PASS $pass / FAIL $fail"
[ "$fail" -eq 0 ]
