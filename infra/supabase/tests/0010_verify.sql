-- 0010_verify.sql — 0010 적용 후 점검. 읽기 전용. 모든 행의 ok 가 true 여야 한다.
select '0010: lavcca_create_internal_job 존재(SECURITY INVOKER, search_path 고정)' as check,
       exists (select 1 from pg_proc where oid = to_regprocedure('public.lavcca_create_internal_job(text, text, text, text, boolean)')
               and not prosecdef and proconfig @> array['search_path=""']) as ok, null as detail
union all
select '0010: service_role 만 실행 가능(anon·authenticated·PUBLIC 불가)',
       has_function_privilege('service_role', 'public.lavcca_create_internal_job(text, text, text, text, boolean)', 'EXECUTE')
       and not has_function_privilege('anon', 'public.lavcca_create_internal_job(text, text, text, text, boolean)', 'EXECUTE')
       and not has_function_privilege('authenticated', 'public.lavcca_create_internal_job(text, text, text, text, boolean)', 'EXECUTE')
       and not exists (select 1 from pg_proc p cross join lateral aclexplode(p.proacl) a
                       where p.oid = to_regprocedure('public.lavcca_create_internal_job(text, text, text, text, boolean)') and a.grantee = 0), null
union all
select '0010: 함수 안 일일 한도 상수 3',
       pg_get_functiondef(to_regprocedure('public.lavcca_create_internal_job(text, text, text, text, boolean)'))
         like '%c_daily_limit constant integer := 3;%', null
union all
select '0010: 고객 함수 lavcca_create_job 그대로(서버 전용)',
       has_function_privilege('service_role', 'public.lavcca_create_job(text, uuid, text, text, boolean, integer)', 'EXECUTE')
       and not has_function_privilege('authenticated', 'public.lavcca_create_job(text, uuid, text, text, boolean, integer)', 'EXECUTE'), null
union all
select '0010: 고객 RLS 정책 jobs_select_own 그대로',
       exists (select 1 from pg_policies where schemaname = 'public' and tablename = 'jobs'
               and policyname = 'jobs_select_own' and qual like '%auth.uid()%'), null;
