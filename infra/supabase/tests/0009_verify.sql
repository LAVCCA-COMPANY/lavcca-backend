-- 0009_verify.sql — 0009 가 적용된 DB 의 상시 점검(적용 직후·복원본·운영 중 언제나). 읽기 전용. 모든 행의 ok 가 true 여야 한다.
-- 적용 직후에만 성립하는 검사(내부 작업 0건)는 0009_verify_post_apply.sql 에 따로 있다 — 0009 를 적용한 바로 그때만 함께 돌린다.
select '0009: internal_principals RLS 켜짐·정책 없음' as check,
       (select relrowsecurity from pg_class where oid = 'public.internal_principals'::regclass)
       and not exists (select 1 from pg_policies where schemaname = 'public' and tablename = 'internal_principals') as ok, null as detail
union all
select '0009: anon·authenticated 는 internal_principals 접근 불가',
       not has_table_privilege('anon', 'public.internal_principals', 'SELECT,INSERT,UPDATE,DELETE')
       and not has_table_privilege('authenticated', 'public.internal_principals', 'SELECT,INSERT,UPDATE,DELETE'), null
union all
select '0009: service_role 은 읽기·등록·수정(삭제 없음)',
       has_table_privilege('service_role', 'public.internal_principals', 'SELECT')
       and has_table_privilege('service_role', 'public.internal_principals', 'INSERT')
       and has_table_privilege('service_role', 'public.internal_principals', 'UPDATE')
       and not has_table_privilege('service_role', 'public.internal_principals', 'DELETE'), null
union all
select '0009: 시드 3명, 관리자는 Lavcca-Admin 1명',
       (select count(*) = 3 from public.internal_principals)
       and (select array_agg(principal_id) = array['minkyu'] from public.internal_principals
            where role = 'admin' and permission_sets @> array['Lavcca-Admin']), null
union all
select '0009: jobs.owner_principal text null 허용, user_id null 허용',
       (select format_type(atttypid, atttypmod) = 'text' and not attnotnull
        from pg_attribute where attrelid = 'public.jobs'::regclass and attname = 'owner_principal')
       and (select not attnotnull from pg_attribute where attrelid = 'public.jobs'::regclass and attname = 'user_id'), null
union all
select '0009: 소유자 정확히 하나 검사 존재',
       exists (select 1 from pg_constraint where conrelid = 'public.jobs'::regclass and conname = 'jobs_exactly_one_owner'), null
union all
select '0009: 소유자 검사·owner_principal FK 가 유효(NOT VALID 아님)',
       (select convalidated from pg_constraint where conrelid = 'public.jobs'::regclass and conname = 'jobs_exactly_one_owner')
       and exists (select 1 from pg_constraint where conrelid = 'public.jobs'::regclass and contype = 'f' and convalidated
                   and confrelid = 'public.internal_principals'::regclass
                   and conkey = array[(select attnum from pg_attribute where attrelid = 'public.jobs'::regclass and attname = 'owner_principal')]), null
union all
select '0009: jobs 행 전부 소유자 정확히 하나(고객 또는 내부)',
       not exists (select 1 from public.jobs where (user_id is null) = (owner_principal is null)),
       (select count(*) filter (where user_id is not null) || ' 고객 / ' || count(*) filter (where owner_principal is not null) || ' 내부' from public.jobs)
union all
select '0009: 내부 작업 소유자는 전부 등록된 팀원',
       not exists (select 1 from public.jobs j where j.owner_principal is not null
                   and not exists (select 1 from public.internal_principals i where i.principal_id = j.owner_principal)), null
union all
select '0009: 고객 RLS 정책 jobs_select_own 그대로',
       exists (select 1 from pg_policies where schemaname = 'public' and tablename = 'jobs'
               and policyname = 'jobs_select_own' and qual like '%auth.uid()%'), null;
