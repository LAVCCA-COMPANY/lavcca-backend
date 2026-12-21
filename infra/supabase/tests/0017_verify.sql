-- 0017_verify.sql — 0017 적용 후 카탈로그 점검. 읽기 전용(SELECT 만). 모든 행의 ok 가 true 여야 한다(false 면 detail = 실제 값).
with cols as (   -- authenticated 가 SELECT 할 수 있는 jobs 열(열 단위 권한)
  select string_agg(a.attname, ',' order by a.attname) v
  from pg_attribute a cross join aclexplode(a.attacl) x
  where a.attrelid = 'public.jobs'::regclass and x.grantee = 'authenticated'::regrole and x.privilege_type = 'SELECT'
),
want as (
  select string_agg(c, ',' order by c) v from unnest(array['created_at', 'finished_at', 'id', 'include_copyright', 'input_name',
    'started_at', 'status', 'submitted_at'] || case when exists (select 1 from pg_attribute where attrelid = 'public.jobs'::regclass
    and attname = 'risk_genre' and not attisdropped) then array['risk_genre'] else array[]::text[] end) c
),
cm_cols as (
  select count(*) n from pg_attribute a cross join aclexplode(a.attacl) x
  where a.attrelid = 'public.copyright_matches'::regclass and x.grantee in ('anon'::regrole, 'authenticated'::regrole)
)
select '0017 표식(jobs 표 주석) 있음 — 복원 후 판단 근거' as check, coalesce(obj_description('public.jobs'::regclass, 'pg_class'), '') like 'lavcca:migration=0017%' as ok, obj_description('public.jobs'::regclass, 'pg_class') as detail
union all
select 'jobs: authenticated 표 단위 SELECT 없음', not has_table_privilege('authenticated', 'public.jobs', 'SELECT') as ok, null as detail
union all
select 'jobs: authenticated 열 SELECT = 허용 목록', (select v from cols) = (select v from want), (select v from cols)
union all
select 'jobs: authenticated 쓰기 권한 없음', not has_table_privilege('authenticated', 'public.jobs', 'INSERT,UPDATE,DELETE'), null
union all
select 'jobs: 내부 열(error·llm_cost_usd·input_key·report_prefix) 읽기 불가',
       not (has_column_privilege('authenticated', 'public.jobs', 'error', 'SELECT')
            or has_column_privilege('authenticated', 'public.jobs', 'llm_cost_usd', 'SELECT')
            or has_column_privilege('authenticated', 'public.jobs', 'input_key', 'SELECT')
            or has_column_privilege('authenticated', 'public.jobs', 'report_prefix', 'SELECT')), null
union all
select 'copyright_matches: authenticated·anon SELECT 없음',
       not has_table_privilege('authenticated', 'public.copyright_matches', 'SELECT')
       and not has_table_privilege('anon', 'public.copyright_matches', 'SELECT') and (select n from cm_cols) = 0, null
union all
select 'jobs RLS 켜짐 + jobs_select_own 그대로',
       (select relrowsecurity from pg_class where oid = 'public.jobs'::regclass)
       and exists (select 1 from pg_policies where schemaname = 'public' and tablename = 'jobs' and policyname = 'jobs_select_own'), null
union all
select 'anon: jobs 접근 없음', not has_table_privilege('anon', 'public.jobs', 'SELECT')
       and not exists (select 1 from pg_attribute a cross join aclexplode(a.attacl) x
                       where a.attrelid = 'public.jobs'::regclass and x.grantee = 'anon'::regrole), null
union all
select 'service_role: jobs·copyright_matches 읽기·쓰기 그대로',
       has_table_privilege('service_role', 'public.jobs', 'SELECT,INSERT,UPDATE,DELETE')
       and has_table_privilege('service_role', 'public.copyright_matches', 'SELECT,INSERT,UPDATE,DELETE'), null
union all
select 'feedback: authenticated SELECT 그대로', has_table_privilege('authenticated', 'public.feedback', 'SELECT'), null;
