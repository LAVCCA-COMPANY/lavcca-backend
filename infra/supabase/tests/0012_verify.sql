-- 0012_verify.sql — 0012 적용 후 점검. 읽기 전용. 모든 행의 ok 가 true 여야 한다(SQL Editor 또는 psql, postgres).
with proxy_rpc(sig) as (values
  ('public.lavcca_sandbox_authorize(text, text, boolean, numeric)'), ('public.lavcca_llm_gate(text, text, text, text, numeric)'),
  ('public.lavcca_llm_record(text, text, numeric, integer, integer, jsonb)'), ('public.lavcca_sandbox_job_update(text, text, jsonb)'),
  ('public.lavcca_sandbox_add_steps(text, text, jsonb)')),
svc_rpc(sig) as (values ('public.lavcca_sandbox_settle(text, text, integer, jsonb)'), ('public.lavcca_llm_job_summary(text)')),
helper(sig) as (values ('public.lavcca_llm_calls_guard()'), ('public.lavcca_llm_spent(text, smallint)'),
  ('public.lavcca_sandbox_live(text, text, boolean)')),
creator(sig) as (values ('public.lavcca_create_sandbox_job(text, text, text, text)'),
  ('public.lavcca_create_internal_job(text, text, text, text, boolean)')),
tbl(t) as (values ('sandbox_principals'), ('llm_calls')),
px(oid) as (select oid from pg_roles where rolname = 'lavcca_llm_proxy'),
role_(oid) as (select oid from pg_roles where rolname in ('anon', 'authenticated', 'lavcca_data_reader', 'lavcca_data_writer'))
select '0012: RPC 7개 SECURITY DEFINER·owner postgres·search_path 고정' as check,
       (select count(*) = 7 from (select sig from proxy_rpc union all select sig from svc_rpc) s join pg_proc p on p.oid = to_regprocedure(s.sig)
        where p.prosecdef and pg_get_userbyid(p.proowner) = 'postgres' and p.proconfig @> array['search_path=""']) as ok, null as detail
union all
select '0012: 작업 생성 2개·도우미 3개 SECURITY INVOKER·search_path 고정',
       (select count(*) = 5 from (select sig from helper union all select sig from creator) s join pg_proc p on p.oid = to_regprocedure(s.sig)
        where not p.prosecdef and p.proconfig @> array['search_path=""']), null
union all
select '0012: Proxy RPC 5개는 lavcca_llm_proxy 만 실행(service_role·anon·authenticated·데이터팀·PUBLIC 불가)',
       (select bool_and(has_function_privilege((select oid from px), sig, 'EXECUTE')
          and not has_function_privilege('service_role', sig, 'EXECUTE')
          and not exists (select 1 from role_ where has_function_privilege(role_.oid, sig, 'EXECUTE'))
          and not exists (select 1 from pg_proc p cross join lateral aclexplode(p.proacl) a where p.oid = to_regprocedure(sig) and a.grantee = 0))
        from proxy_rpc), null
union all
select '0012: settle·summary·작업 생성은 service_role 만(Proxy 역할 불가)',
       (select bool_and(has_function_privilege('service_role', sig, 'EXECUTE')
          and not has_function_privilege((select oid from px), sig, 'EXECUTE')
          and not exists (select 1 from role_ where has_function_privilege(role_.oid, sig, 'EXECUTE'))
          and not exists (select 1 from pg_proc p cross join lateral aclexplode(p.proacl) a where p.oid = to_regprocedure(sig) and a.grantee = 0))
        from (select sig from svc_rpc union all select sig from creator) s), null
union all
select '0012: 도우미는 아무도 실행 불가(PUBLIC 없음)',
       (select bool_and(not has_function_privilege('service_role', sig, 'EXECUTE') and not has_function_privilege((select oid from px), sig, 'EXECUTE')
          and not exists (select 1 from role_ where has_function_privilege(role_.oid, sig, 'EXECUTE'))
          and not exists (select 1 from pg_proc p cross join lateral aclexplode(p.proacl) a where p.oid = to_regprocedure(sig) and a.grantee = 0))
        from helper), null
union all
select '0012: Proxy 역할이 실행할 수 있는 public 함수 = 정확히 5개',
       (select count(*) = 5 and bool_and(p.oid in (select to_regprocedure(sig) from proxy_rpc))
        from pg_proc p where p.pronamespace = 'public'::regnamespace and p.prokind = 'f'
          and has_function_privilege((select oid from px), p.oid, 'EXECUTE')),
       (select string_agg(p.proname, ',' order by p.proname) from pg_proc p where p.pronamespace = 'public'::regnamespace
          and p.prokind = 'f' and has_function_privilege((select oid from px), p.oid, 'EXECUTE'))
union all
select '0012: Proxy 역할은 public·auth·storage 표·시퀀스 권한 없음(고객·공용·원장 직접 접근 불가)',
       not exists (select 1 from pg_class c join pg_namespace n on n.oid = c.relnamespace
                   where n.nspname in ('public', 'auth', 'storage')
                     and case when c.relkind in ('r', 'v', 'm', 'p', 'f') then has_table_privilege((select oid from px), c.oid, 'SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER') else false end)
       and not exists (select 1 from pg_class c join pg_namespace n on n.oid = c.relnamespace
                   where n.nspname in ('public', 'auth', 'storage')
                     and case when c.relkind = 'S' then has_sequence_privilege((select oid from px), c.oid, 'USAGE, SELECT, UPDATE') else false end), null
union all
select '0012: Proxy 역할 속성(슈퍼·역할 생성·DB 생성·RLS 우회·복제 없음, 접속 8, 다른 역할 소속 없음)',
       exists (select 1 from pg_roles where rolname = 'lavcca_llm_proxy' and not rolsuper and not rolcreaterole and not rolcreatedb
               and not rolbypassrls and not rolreplication and not rolinherit and rolconnlimit = 8)
       and not exists (select 1 from pg_auth_members where member = (select oid from px)),
       (select 'login=' || rolcanlogin from pg_roles where rolname = 'lavcca_llm_proxy')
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
