-- 0012_verify.sql — 0012 적용 후 점검. 읽기 전용. 모든 행의 ok 가 true 여야 한다(SQL Editor 또는 psql, postgres).
with rpc(sig) as (values
  ('public.lavcca_llm_gate(text, text, text, text, numeric)'), ('public.lavcca_llm_record(text, text, numeric, integer, integer, jsonb)'),
  ('public.lavcca_sandbox_settle(text, text, integer, jsonb)'), ('public.lavcca_llm_job_summary(text)')),
helper(sig) as (values ('public.lavcca_llm_calls_guard()'), ('public.lavcca_llm_spent(text, smallint)')),
creator(sig) as (values ('public.lavcca_create_sandbox_job(text, text, text, text)'),
  ('public.lavcca_create_internal_job(text, text, text, text, boolean)')),
tbl(t) as (values ('sandbox_principals'), ('llm_calls')),
role_(oid) as (select oid from pg_roles where rolname in ('anon', 'authenticated', 'lavcca_data_reader', 'lavcca_data_writer'))
select '0012: RPC 4개 SECURITY DEFINER·owner postgres·search_path 고정' as check,
       (select count(*) = 4 from rpc join pg_proc p on p.oid = to_regprocedure(rpc.sig)
        where p.prosecdef and pg_get_userbyid(p.proowner) = 'postgres' and p.proconfig @> array['search_path=""']) as ok, null as detail
union all
select '0012: 작업 생성 2개·도우미 2개 SECURITY INVOKER·search_path 고정',
       (select count(*) = 4 from (select sig from helper union all select sig from creator) s join pg_proc p on p.oid = to_regprocedure(s.sig)
        where not p.prosecdef and p.proconfig @> array['search_path=""']), null
union all
select '0012: RPC·작업 생성은 service_role 만 실행(anon·authenticated·데이터팀·PUBLIC 불가)',
       (select bool_and(has_function_privilege('service_role', sig, 'EXECUTE')
          and not exists (select 1 from role_ where has_function_privilege(role_.oid, sig, 'EXECUTE'))
          and not exists (select 1 from pg_proc p cross join lateral aclexplode(p.proacl) a where p.oid = to_regprocedure(sig) and a.grantee = 0))
        from (select sig from rpc union all select sig from creator) s), null
union all
select '0012: 도우미는 service_role 도 실행 불가(PUBLIC 없음)',
       (select bool_and(not has_function_privilege('service_role', sig, 'EXECUTE')
          and not exists (select 1 from role_ where has_function_privilege(role_.oid, sig, 'EXECUTE'))
          and not exists (select 1 from pg_proc p cross join lateral aclexplode(p.proacl) a where p.oid = to_regprocedure(sig) and a.grantee = 0))
        from helper), null
union all
select '0012: 테이블 2개 RLS 켜짐·정책 없음',
       (select count(*) = 2 from tbl join pg_class c on c.oid = to_regclass('public.' || tbl.t) where c.relrowsecurity)
       and not exists (select 1 from pg_policies where schemaname = 'public' and tablename in (select t from tbl)), null
union all
select '0012: service_role 은 읽기만(쓰기·TRUNCATE 없음), anon·authenticated·데이터팀 권한 없음',
       (select bool_and(has_table_privilege('service_role', 'public.' || t, 'SELECT')
          and not has_table_privilege('service_role', 'public.' || t, 'INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER')
          and not exists (select 1 from role_ where has_table_privilege(role_.oid, 'public.' || t, 'SELECT, INSERT, UPDATE, DELETE')))
        from tbl), null
union all
select '0012: llm_calls 수정·삭제·TRUNCATE 트리거 2개',
       (select count(*) = 2 from pg_trigger where tgrelid = 'public.llm_calls'::regclass and not tgisinternal and tgenabled = 'O'), null
union all
select '0012: jobs.lane NOT NULL 기본 public·검사 2개',
       exists (select 1 from information_schema.columns where table_schema = 'public' and table_name = 'jobs' and column_name = 'lane'
               and is_nullable = 'NO' and column_default = '''public''::text')
       and (select count(*) = 2 from pg_constraint where conrelid = 'public.jobs'::regclass
            and conname in ('jobs_lane_check', 'jobs_sandbox_internal_only') and convalidated), null
union all
select '0012: 고객 작업은 전부 public, Sandbox 는 내부 작업만',
       not exists (select 1 from public.jobs where lane <> 'public' and owner_principal is null), null
union all
select '0012: 공용 작업 생성은 lane=public 만 센다',
       pg_get_functiondef('public.lavcca_create_internal_job(text, text, text, text, boolean)'::regprocedure) like '%lane = ''public''%', null
union all
select '0012: Sandbox 허용 팀원(활성)',
       true, (select string_agg(principal_id || case when active then '' else '(비활성)' end, ',' order by principal_id) from public.sandbox_principals)
union all
select '0012: 계량 pending 중 15분 넘은 것 없음(있으면 Proxy 기록 누락 — 상한 전액으로 계산됨)',
       not exists (select 1 from public.llm_calls where status = 'pending' and created_at < now() - interval '15 minutes'),
       (select count(*)::text from public.llm_calls where status = 'pending' and created_at < now() - interval '15 minutes');
