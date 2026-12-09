#!/usr/bin/env bash
# run_isolated_0014_order.sh — 0014 와 0013(장르, 미적용)의 순서 독립성. 0012 위에서 세 순서를 같은 컨테이너에서 차례로(되돌리기로 복귀):
#   A 0012→0014, B 0012→0013→0014, C 0012→0014→0013. 함수 본문·권한·RLS·컬럼·원장(cost_ledger·llm_calls)을 지문으로 비교.
#   마이그레이션 이력 표는 없다(각 파일의 사전 확인이 재실행·순서를 막는다) — 그 사전 확인도 본다.
HERE0="$(cd "$(dirname "$0")" && pwd)"
eval "$(sed -n '/^set -uo pipefail/,/^echo "이미지/p' "$HERE0/run_isolated_0012.sh" | sed '$d')"
M13="$SB/migrations/0013_jobs_risk_genre.sql"; D13="$SB/rollback/0013_jobs_risk_genre_down.sql"
M14="$SB/migrations/0014_llm_budget_busy.sql"; D14="$SB/rollback/0014_llm_budget_busy_down.sql"
q() { sql postgres -c "$1"; }
fn()   { q "select md5(string_agg(pg_get_functiondef(p.oid), '' order by p.proname)) from pg_proc p where p.pronamespace = 'public'::regnamespace and p.proname in ('lavcca_llm_gate','lavcca_sandbox_authorize')"; }
acl()  { q "select md5(coalesce(string_agg(p.proname || coalesce(p.proacl::text,'-'), ',' order by p.proname, p.oid), '') || (select coalesce(relacl::text,'-') from pg_class where oid = 'public.jobs'::regclass)
              || coalesce((select string_agg(grantee || privilege_type || column_name, ',' order by grantee, privilege_type, column_name) from information_schema.column_privileges where table_schema = 'public' and table_name = 'jobs' and column_name <> 'risk_genre'), ''))
            from pg_proc p where p.pronamespace = 'public'::regnamespace"; }
rls()  { q "select md5((select string_agg(tablename || policyname || coalesce(qual,'') || coalesce(with_check,'') || array_to_string(roles, ','), ',' order by tablename, policyname) from pg_policies where schemaname = 'public')
              || (select string_agg(relname || relrowsecurity::text, ',' order by relname) from pg_class where relnamespace = 'public'::regnamespace and relkind = 'r'))"; }
cols() { q "select string_agg(column_name, ',' order by ordinal_position) from information_schema.columns where table_schema = 'public' and table_name = 'jobs'"; }
ledger() { q "select md5((select coalesce(string_agg(t::text, ',' order by t::text), '') from public.cost_ledger t) || (select coalesce(string_agg(t::text, ',' order by t::text), '') from public.llm_calls t))"; }
busy() { q "select (pg_get_functiondef('public.lavcca_llm_gate(text,text,text,text,numeric)'::regprocedure) like '%LLM_BUDGET_BUSY%')::text || (pg_get_functiondef('public.lavcca_sandbox_authorize(text,text,boolean,numeric)'::regprocedure) like '%LLM_BUDGET_BUSY%')::text"; }
apply() { for f in "$@"; do sql postgres -1 < "$f" >/dev/null || { echo "적용 실패: $(basename "$f")"; return 1; }; done; }
mk_busy_case() {   # 0014 가 들어 있으면 BUSY, 아니면 EXCEEDED 여야 하는 실제 호출(새 작업)
  local j=$1 a; a="$(printf 'eeeeeeee-0000-4000-8000-%012d' "$RANDOM")"
  mkrun "$j" "$a" >/dev/null || return 1
  px "select public.lavcca_llm_gate('$j','$a','$(cid $((RANDOM+1000)))','gemini-3.8-flash',0.6)" >/dev/null
  px "select public.lavcca_llm_gate('$j','$a','$(cid $((RANDOM+40000)))','gemini-3.8-flash',0.5)->>'code'"
}

echo "이미지 $IMAGE / 0013=$(sha256sum "$M13" | cut -c1-12) 0014=$(sha256sum "$M14" | cut -c1-12)"
base >/dev/null && apply "$MIG0012" || { echo "준비 실패"; exit 2; }
# 원장 보존을 보려고 계량·원장 행을 미리 만든다(시험 컨테이너)
mkrun ord_seed 'eeeeeeee-0000-4000-8000-000000000001' >/dev/null
px "select public.lavcca_llm_gate('ord_seed','eeeeeeee-0000-4000-8000-000000000001','$(cid 1)','gemini-3.8-flash',0.2)" >/dev/null
px "select public.lavcca_llm_record('$(cid 1)','done',0.01,100,10,'{}'::jsonb)" >/dev/null
F0=$(fn); A0=$(acl); R0=$(rls); C0=$(cols); L0=$(ledger)
check "0012 기준 지문(시드 원장 행 있음)" same "$(q "select count(*) > 0 from public.llm_calls")" t

# 0: 적용 중 실패 → 전부 되돌아간다(파일 전체가 begin…commit 한 트랜잭션). commit 바로 앞에 실패 문장을 넣은 사본으로 확인
sed 's/^commit;$/select 1 \/ 0;   -- 시험용 실패 주입\ncommit;/' "$M14" > "$WORK/0014_fail.sql"
check "0 실패 주입 사본은 commit 앞에 실패 문장이 있다" grep -q '^select 1 / 0;' "$WORK/0014_fail.sql"
check "0 실패 주입 적용은 오류로 끝난다" bash -c "! docker exec -i '$A' psql -U postgres -h localhost -d postgres -X -q -v ON_ERROR_STOP=1 < '$WORK/0014_fail.sql' >/dev/null 2>&1"
check "0 실패 뒤 함수 = 0012(BUSY 없음)" same "$(fn)|$(busy)" "$F0|falsefalse"
check "0 실패 뒤 권한·RLS·원장 그대로" same "$(acl)|$(rls)|$(ledger)" "$A0|$R0|$L0"

# A: 0012 → 0014
check "A 0014 적용" apply "$M14"
FA=$(fn); check "A 함수 2개 BUSY 포함" same "$(busy)" truetrue
check "A 권한 그대로" same "$(acl)" "$A0"; check "A RLS 그대로" same "$(rls)" "$R0"; check "A 원장 그대로" same "$(ledger)" "$L0"
check "A 실제 호출: BUSY" same "$(mk_busy_case ord_a)" LLM_BUDGET_BUSY
check "A 0012_verify ok" all_ok tests/0012_verify.sql
check "A 되돌리기 → 함수 = 0012" bash -c "$(declare -f apply sql q fn); A=$A; apply '$D14' && [ \"\$(fn)\" = '$F0' ]"
L0=$(ledger)   # A 의 시험 호출 행이 원장에 더해졌다(추가 전용) — 이후 비교 기준 갱신

# B: 0012 → 0013 → 0014
check "B 0013 적용" apply "$M13"
check "B 0014 적용" apply "$M14"
check "B 함수 본문 = A" same "$(fn)" "$FA"
check "B 컬럼 risk_genre 있음" same "$(cols)" "$C0,risk_genre"
check "B 권한 그대로(risk_genre 열 제외)" same "$(acl)" "$A0"; check "B RLS 그대로" same "$(rls)" "$R0"; check "B 원장 그대로" same "$(ledger)" "$L0"
check "B 실제 호출: BUSY" same "$(mk_busy_case ord_b)" LLM_BUDGET_BUSY
check "B 0012_verify ok" all_ok tests/0012_verify.sql
check "B 장르 값 쓰기(0013 동작)" q "update public.jobs set risk_genre = 'G08' where id = 'ord_b'"
FB_STATE="$(fn)|$(cols)|$(acl)|$(rls)"
check "B 되돌리기 0014 → 0013(역순)" apply "$D14" "$D13"
check "B 되돌린 뒤 함수 = 0012, 컬럼 = 0012" same "$(fn)|$(cols)" "$F0|$C0"
L0=$(ledger)

# C: 0012 → 0014 → 0013
check "C 0014 적용" apply "$M14"
check "C 0013 적용(0014 뒤에도 사전 확인 통과)" apply "$M13"
check "C 최종 상태 = B 최종 상태(함수·컬럼·권한·RLS)" same "$(fn)|$(cols)|$(acl)|$(rls)" "$FB_STATE"
check "C 원장 그대로" same "$(ledger)" "$L0"
check "C 0014 재적용(멱등, 0013 있어도)" apply "$M14"
check "C 0013 재실행은 사전 확인에서 멈춤" expect_fail apply "$M13"
check "C 0014 만 되돌리기(0013 유지)" apply "$D14"
check "C → 함수 = 0012, 컬럼에 risk_genre 유지" same "$(fn)|$(cols)" "$F0|$C0,risk_genre"
check "C 0014 다시 적용 → 함수 = A" bash -c "$(declare -f apply sql q fn); A=$A; apply '$M14' && [ \"\$(fn)\" = '$FA' ]"
check "C 0013 되돌리기(0014 유지) → 함수 그대로" bash -c "$(declare -f apply sql q fn); A=$A; apply '$D13' && [ \"\$(fn)\" = '$FA' ]"
check "C 최종: 0012+0014, 권한·RLS 그대로" same "$(cols)|$(acl)|$(rls)" "$C0|$A0|$R0"
echo "결과: PASS $pass / FAIL $fail"
[ "$fail" -eq 0 ]
