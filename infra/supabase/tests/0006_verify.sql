-- 0006_verify.sql — 0006 적용 후 점검. 읽기 전용. 모든 행의 ok 가 true 여야 한다.
select '0006: jobs.attempt_id uuid null 허용' as check,
       (select format_type(atttypid, atttypmod) = 'uuid' and not attnotnull
        from pg_attribute where attrelid = 'public.jobs'::regclass and attname = 'attempt_id') as ok, null as detail
union all
select '0006: service_role 이 attempt_id 를 쓰고 조건에 쓸 수 있음',
       has_column_privilege('service_role', 'public.jobs', 'attempt_id', 'UPDATE')
       and has_column_privilege('service_role', 'public.jobs', 'attempt_id', 'SELECT'), null
union all
select '0006: anon 은 못 읽고 authenticated 는 읽기만',
       not has_column_privilege('anon', 'public.jobs', 'attempt_id', 'SELECT')
       and has_column_privilege('authenticated', 'public.jobs', 'attempt_id', 'SELECT')
       and not has_column_privilege('authenticated', 'public.jobs', 'attempt_id', 'UPDATE'), null
union all
select '0006: jobs 컬럼 단위 권한 없음(테이블 단위 그대로)',
       not exists (select 1 from pg_attribute where attrelid = 'public.jobs'::regclass and attacl is not null), null;
