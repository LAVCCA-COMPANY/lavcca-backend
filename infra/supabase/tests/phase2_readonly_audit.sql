-- phase2_readonly_audit.sql — 0003·0004 적용 "전" dev 기준선 확정용 읽기 전용 조회 (MCP read_only / SQL Editor)
-- 데이터·스키마를 바꾸지 않는다. 사용자 행 내용은 읽지 않고 행 수만 센다. 결과를 SUPABASE_BASELINE_AUDIT.md 에 붙인다.
-- 같이 실행: tests/0001_jobs_verify.sql (8/8 이어야 함)
begin read only;

-- 1. rls_auto_enable 정의·소유자·권한 (dev_state_fixture.sql 의 근사 정의와 비교)
select p.oid::regprocedure as fn, pg_get_userbyid(p.proowner) as owner, p.prosecdef as security_definer,
       p.proconfig, p.proacl::text as acl,
       has_function_privilege('anon', p.oid, 'EXECUTE') as anon_exec,
       has_function_privilege('authenticated', p.oid, 'EXECUTE') as authenticated_exec,
       md5(pg_get_functiondef(p.oid)) as def_md5, pg_get_functiondef(p.oid) as definition
from pg_proc p where p.oid = to_regprocedure('public.rls_auto_enable()');

-- 2. 이 함수를 쓰는 이벤트 트리거(이름·이벤트·태그·켜짐 여부·소유자)
select evtname, evtevent, evttags, evtenabled::text, pg_get_userbyid(evtowner) as owner
from pg_event_trigger where evtfoid = to_regprocedure('public.rls_auto_enable()');

-- 3. 그 밖에 anon/authenticated 가 실행할 수 있는 public SECURITY DEFINER 함수 (Advisor 0028/0029 와 같은 조건)
select p.oid::regprocedure as fn, pg_get_userbyid(p.proowner) as owner
from pg_proc p
where p.pronamespace = 'public'::regnamespace and p.prosecdef
  and (has_function_privilege('anon', p.oid, 'EXECUTE') or has_function_privilege('authenticated', p.oid, 'EXECUTE'));

-- 4. 마이그레이션 이력 테이블 존재 여부(없으면 infra/README.md T4 표가 이력)
select to_regclass('supabase_migrations.schema_migrations') as cli_history_table;

-- 5. 0004 가 만들 이름이 이미 있는지(있으면 적용 중단 — 가드가 막지만 미리 확인)
select n from unnest(array['dataset_versions', 'model_versions', 'model_status_history', 'agent_runs', 'agent_artifacts',
                           'lavcca_immutable_columns', 'lavcca_model_status_log', 'lavcca_jobs_version_guard']) n
where to_regclass('public.' || n) is not null
   or exists (select 1 from pg_proc where pronamespace = 'public'::regnamespace and proname = n);

-- 6. 기존 5개 테이블 행 수(적용 전후 비교용) + jobs 컬럼 수(0001 기준 16)
select 'jobs' t, count(*) from public.jobs union all select 'job_steps', count(*) from public.job_steps
union all select 'feedback', count(*) from public.feedback union all select 'copyright_matches', count(*) from public.copyright_matches
union all select 'labels', count(*) from public.labels
union all select 'jobs_columns', count(*) from pg_attribute where attrelid = 'public.jobs'::regclass and attnum > 0 and not attisdropped;

-- 7. postgres 의 public 기본 권한(복원·새 테이블 권한 판단 근거)
select defaclobjtype::text as objtype, defaclacl::text as acl
from pg_default_acl where defaclnamespace = 'public'::regnamespace and defaclrole = 'postgres'::regrole;

commit;
