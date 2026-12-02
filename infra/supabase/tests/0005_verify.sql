-- 0005_verify.sql — 0005 적용 후 카탈로그·불변식 점검. 읽기 전용(SELECT 만). 모든 행의 ok 가 true 여야 한다.
with f(sig) as (values ('public.lavcca_create_job(text,uuid,text,text,boolean,integer)'), ('public.lavcca_jobs_submitted_at()')),
fn as (
  select p.oid, p.oid::regprocedure::text sig, p.prosecdef, p.proconfig from pg_proc p join f on p.oid = to_regprocedure(f.sig)
),
exec as (
  select string_agg(sig || ':' || r, ',' order by sig, r) v
  from fn cross join unnest(array['public', 'anon', 'authenticated']) r
  where has_function_privilege(r, fn.oid, 'EXECUTE')
)
select '0005: jobs.submitted_at timestamptz null 허용' as check,
       (select format_type(atttypid, atttypmod) = 'timestamp with time zone' and not attnotnull
        from pg_attribute where attrelid = 'public.jobs'::regclass and attname = 'submitted_at') as ok, null as detail
union all
select '0005: 함수 2개 존재', (select count(*) from fn) = 2, (select count(*) from fn)::text
union all
select '0005: 함수 SECURITY INVOKER + search_path 고정', (select bool_and(not prosecdef and proconfig @> array['search_path=""']) from fn),
       (select string_agg(sig || ':' || prosecdef || ':' || coalesce(array_to_string(proconfig, ','), '-'), ' ') from fn)
union all
select '0005: PUBLIC/anon/authenticated 는 두 함수 실행 불가', (select v from exec) is null, (select v from exec)
union all
select '0005: service_role 은 lavcca_create_job 실행 가능',
       has_function_privilege('service_role', 'public.lavcca_create_job(text,uuid,text,text,boolean,integer)', 'EXECUTE'), null
union all
select '0005: 트리거 jobs_submitted_at 켜짐',
       exists (select 1 from pg_trigger where tgrelid = 'public.jobs'::regclass and tgname = 'jobs_submitted_at' and tgenabled = 'O'), null
union all
select '0005: 대기열 인덱스', to_regclass('public.jobs_queued_submitted_idx') is not null, null
union all   -- reconcile 이 submitted_at 으로만 고르므로 null 이면 영원히 안 잡힌다
select '0005: queued/running 인데 submitted_at 없는 행 0', (select count(*) = 0 from public.jobs where status in ('queued', 'running') and submitted_at is null),
       (select count(*) from public.jobs where status in ('queued', 'running') and submitted_at is null)::text
union all
select '0005: authenticated jobs 컬럼 권한 없음(SELECT 는 테이블 단위)',
       not exists (select 1 from pg_attribute where attrelid = 'public.jobs'::regclass and attacl is not null), null;
