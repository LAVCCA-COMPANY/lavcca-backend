-- 0003_0004_verify.sql — 0003·0004 적용 후 카탈로그 점검. 읽기 전용(SELECT 만)이라 MCP read_only 에서도 실행 가능.
-- 모든 행의 ok 가 true 여야 한다. false 면 detail 이 실제 값. 0001_jobs_verify.sql 도 계속 8/8 이어야 한다.
with t(name) as (values ('dataset_versions'), ('model_versions'), ('model_status_history'), ('agent_runs'),
                        ('agent_artifacts')),
cls as (
  select c.oid, c.relname, c.relrowsecurity, c.relacl
  from pg_class c join t on t.name = c.relname
  where c.relnamespace = 'public'::regnamespace and c.relkind = 'r'
),
client_privs as (     -- 새 테이블의 PUBLIC/anon/authenticated 권한(테이블·컬럼)
  select count(*) n from (
    select a.grantee from cls c cross join aclexplode(c.relacl) a
    union all
    select a.grantee from cls c join pg_attribute att on att.attrelid = c.oid and att.attacl is not null
    cross join aclexplode(att.attacl) a
  ) x where x.grantee in (0, 'anon'::regrole, 'authenticated'::regrole)
),
svc as (
  select string_agg(c.relname || ':' || a.privilege_type, ',' order by c.relname, a.privilege_type) v
  from cls c cross join aclexplode(c.relacl) a where a.grantee = 'service_role'::regrole
),
svc_cols as (
  select string_agg(c.relname || '.' || att.attname, ',' order by c.relname, att.attname) v
  from cls c join pg_attribute att on att.attrelid = c.oid and att.attacl is not null
  cross join aclexplode(att.attacl) a
  where a.grantee = 'service_role'::regrole and a.privilege_type = 'UPDATE'
),
fks as (              -- 새 테이블로 가는/새 테이블에서 나가는 FK 의 삭제 규칙
  select string_agg(conrelid::regclass || '->' || confrelid::regclass || ':' || confdeltype::text, ','
                    order by (conrelid::regclass || '->' || confrelid::regclass || ':' || confdeltype::text) collate "C") v,  -- 집계 안 ORDER BY 1 은 상수(정렬 없음)라 식을 적는다
         bool_and(confdeltype = 'r') all_restrict
  from pg_constraint
  where contype = 'f' and (confrelid in (select oid from cls) or conrelid in (select oid from cls))
),
definer_exposed as (  -- Security Advisor 0028/0029 와 같은 조건: public 의 SECURITY DEFINER 함수를 anon/authenticated 가 실행 가능
  select string_agg(p.oid::regprocedure::text, ',') v, count(*) n
  from pg_proc p
  where p.pronamespace = 'public'::regnamespace and p.prosecdef
    and (has_function_privilege('anon', p.oid, 'EXECUTE') or has_function_privilege('authenticated', p.oid, 'EXECUTE'))
),
own_funcs as (
  select p.oid, p.proname, p.proconfig from pg_proc p
  where p.pronamespace = 'public'::regnamespace
    and p.proname in ('lavcca_immutable_columns', 'lavcca_model_status_log', 'lavcca_jobs_version_guard')
)
select '0003: rls_auto_enable anon/authenticated/PUBLIC 실행 불가' as check,
       coalesce(not (has_function_privilege('anon', to_regprocedure('public.rls_auto_enable()'), 'EXECUTE')
                  or has_function_privilege('authenticated', to_regprocedure('public.rls_auto_enable()'), 'EXECUTE')
                  or exists (select 1 from pg_proc p cross join aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
                             where p.oid = to_regprocedure('public.rls_auto_enable()') and a.grantee = 0)), true) as ok,
       (select coalesce(proacl::text, 'default(PUBLIC)') from pg_proc where oid = to_regprocedure('public.rls_auto_enable()')) as detail
union all
select '0003: 이벤트 트리거 유지(켜짐, 같은 함수)',
       to_regprocedure('public.rls_auto_enable()') is null
       or exists (select 1 from pg_event_trigger where evtfoid = to_regprocedure('public.rls_auto_enable()') and evtenabled <> 'D'),
       (select string_agg(evtname || ':' || evtenabled::text, ',') from pg_event_trigger
        where evtfoid = to_regprocedure('public.rls_auto_enable()'))
union all
select 'Advisor 0028/0029: 노출된 SECURITY DEFINER 함수 0개', (select n from definer_exposed) = 0, (select v from definer_exposed)
union all
select '0004: 새 테이블 5개 존재', (select count(*) from cls) = 5, (select count(*) from cls)::text
union all
select '0004: 새 테이블 RLS 모두 켜짐', (select bool_and(relrowsecurity) from cls),
       (select string_agg(relname, ',') from cls where not relrowsecurity)
union all
select '0004: 새 테이블 정책 0개(service_role 전용)',
       not exists (select 1 from pg_policies where schemaname = 'public' and tablename in (select name from t)),
       (select string_agg(tablename || ':' || policyname, ',') from pg_policies
        where schemaname = 'public' and tablename in (select name from t))
union all
select '0004: PUBLIC/anon/authenticated 권한 없음', (select n from client_privs) = 0, (select n from client_privs)::text
union all
select '0004: service_role 테이블 권한 정확히', (select v from svc) =
       'agent_artifacts:INSERT,agent_artifacts:SELECT,agent_runs:INSERT,agent_runs:SELECT,'
       'dataset_versions:INSERT,dataset_versions:SELECT,model_status_history:INSERT,model_status_history:SELECT,'
       'model_versions:INSERT,model_versions:SELECT', (select v from svc)
union all
select '0004: service_role UPDATE 컬럼 정확히', (select v from svc_cols) =
       'agent_runs.approval_ref,agent_runs.cost_usd,agent_runs.ended_at,agent_runs.environment,agent_runs.error_code,'
       'agent_runs.input_tokens,agent_runs.ledger_sha256,agent_runs.model,agent_runs.model_version_id,'
       'agent_runs.output_tokens,agent_runs.retry_count,agent_runs.started_at,agent_runs.status,'
       'model_versions.notes,model_versions.status,model_versions.status_approval_ref', (select v from svc_cols)
union all
select '0004: 새 FK 전부 ON DELETE RESTRICT(CASCADE 없음)', (select all_restrict from fks), (select v from fks)
union all
select '0004: jobs 새 컬럼 2개(null 허용)',
       (select count(*) from pg_attribute where attrelid = 'public.jobs'::regclass and not attisdropped and not attnotnull
          and attname in ('model_version_id', 'dataset_version_id')) = 2, null
union all
select '0004: UNIQUE 버전 식별자 + 활성 모델 1개 제약',
       (select count(*) from pg_indexes where schemaname = 'public' and indexname in
         ('dataset_versions_dataset_family_version_key', 'model_versions_model_family_version_key',
          'model_versions_one_active_idx', 'agent_artifacts_run_id_direction_uri_key')) = 4, null
union all
select '0004: 트리거 6개',
       (select count(*) from pg_trigger where not tgisinternal and tgname in
         ('dataset_versions_immutable', 'model_versions_immutable', 'model_versions_status_log', 'jobs_version_guard',
          'agent_runs_immutable', 'agent_artifacts_immutable')) = 6, null
union all
select '0004: 트리거 함수 3개 search_path 고정·anon/authenticated 실행 불가',
       (select count(*) from own_funcs where proconfig @> array['search_path=""']
          and not has_function_privilege('anon', oid, 'EXECUTE')
          and not has_function_privilege('authenticated', oid, 'EXECUTE')) = 3,
       (select string_agg(proname || ':' || coalesce(array_to_string(proconfig, ';'), '-'), ',') from own_funcs);
