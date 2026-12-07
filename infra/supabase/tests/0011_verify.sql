-- 0011_verify.sql — 0011 적용 후 점검. 읽기 전용. 모든 행의 ok 가 true 여야 한다(SQL Editor 또는 psql, postgres).
with rpc(sig) as (values
  ('public.lavcca_budget_submit(text, text, uuid, bigint)'), ('public.lavcca_budget_prepare_run(text, text)'),
  ('public.lavcca_budget_bind(text, text)'), ('public.lavcca_budget_settle(text, text, integer, numeric, jsonb)'),
  ('public.lavcca_budget_release(text, text)'), ('public.lavcca_budget_sweep()'), ('public.lavcca_budget_status(text)')),
helper(sig) as (values
  ('public.lavcca_append_only()'), ('public.lavcca_budget_month(timestamp with time zone)'),
  ('public.lavcca_budget_used(date, text, text, boolean)'), ('public.lavcca_budget_estimate(boolean)'),
  ('public.lavcca_budget_reserve_locked(text, text)'), ('public.lavcca_budget_open(text)'),
  ('public.lavcca_budget_close_locked(text, smallint, numeric, text, jsonb)')),
tbl(t) as (values ('budget_pools'), ('budget_buckets'), ('budget_program'), ('principal_budget'), ('control_flags'),
  ('estimate_params'), ('cost_ledger'), ('cost_external_snapshots')),
role_(oid) as (select oid from pg_roles where rolname in ('anon', 'authenticated', 'lavcca_data_reader', 'lavcca_data_writer'))
select '0011: RPC 7개 SECURITY DEFINER·owner postgres·search_path 고정' as check,
       (select count(*) = 7 from rpc join pg_proc p on p.oid = to_regprocedure(rpc.sig)
        where p.prosecdef and pg_get_userbyid(p.proowner) = 'postgres' and p.proconfig @> array['search_path=""']) as ok, null as detail
union all
select '0011: 도우미 7개 SECURITY INVOKER·search_path 고정',
       (select count(*) = 7 from helper join pg_proc p on p.oid = to_regprocedure(helper.sig)
        where not p.prosecdef and p.proconfig @> array['search_path=""']), null
union all
select '0011: RPC 는 service_role 만 실행(anon·authenticated·데이터팀·PUBLIC 불가)',
       (select bool_and(has_function_privilege('service_role', sig, 'EXECUTE')
          and not exists (select 1 from role_ where has_function_privilege(role_.oid, sig, 'EXECUTE'))
          and not exists (select 1 from pg_proc p cross join lateral aclexplode(p.proacl) a where p.oid = to_regprocedure(sig) and a.grantee = 0))
        from rpc), null
union all
select '0011: 도우미는 service_role 도 실행 불가(PUBLIC 없음)',
       (select bool_and(not has_function_privilege('service_role', sig, 'EXECUTE')
          and not exists (select 1 from role_ where has_function_privilege(role_.oid, sig, 'EXECUTE'))
          and not exists (select 1 from pg_proc p cross join lateral aclexplode(p.proacl) a where p.oid = to_regprocedure(sig) and a.grantee = 0))
        from helper), null
union all
select '0011: 테이블 8개 RLS 켜짐·정책 없음',
       (select count(*) = 8 from tbl join pg_class c on c.oid = to_regclass('public.' || tbl.t) where c.relrowsecurity)
       and not exists (select 1 from pg_policies where schemaname = 'public' and tablename in (select t from tbl)), null
union all
select '0011: service_role 은 읽기만(쓰기·TRUNCATE 없음), 외부 스냅숏은 권한 없음',
       (select bool_and(has_table_privilege('service_role', 'public.' || t, 'SELECT') = (t <> 'cost_external_snapshots')
          and not has_table_privilege('service_role', 'public.' || t, 'INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER')) from tbl), null
union all
select '0011: anon·authenticated·데이터팀은 테이블 권한 없음',
       (select bool_and(not has_table_privilege(role_.oid, 'public.' || t, 'SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER'))
        from tbl cross join role_), null
union all
select '0011: 원장·외부 스냅숏 추가 전용 트리거 4개',
       (select count(*) = 4 from pg_trigger where not tgisinternal and tgfoid = to_regprocedure('public.lavcca_append_only()')
        and tgrelid in ('public.cost_ledger'::regclass, 'public.cost_external_snapshots'::regclass)), null
union all
select '0011: 기본 한도 = PM 10·AI 25·데이터 20·예비 5(예약 불가)·고객 0, 프로그램 60',
       (select string_agg(bucket || '=' || default_limit_usd::numeric(10, 2) || ':' || reservable, ',' order by bucket) from public.budget_buckets)
         = 'ai_dev=25.00:true,customer_beta=0.00:true,data=20.00:true,pm=10.00:true,reserve=5.00:false'
       and (select cap_usd = 60 from public.budget_program),
       (select string_agg(bucket || '=' || default_limit_usd::numeric(10, 2), ',' order by bucket) from public.budget_buckets)
union all
select '0011: 팀원 대응 minkyu→pm, jihu→ai_dev, gyuntak→data',
       (select string_agg(principal_id || '>' || bucket, ',' order by principal_id) from public.principal_budget)
         = 'gyuntak>data,jihu>ai_dev,minkyu>pm', null
union all
select '0011: 활성 추정 파라미터 1개, 예약액 $1.40(저작권)·$1.30(없음)',
       (select count(*) = 1 from public.estimate_params where active)
       and (public.lavcca_budget_estimate(true)->>'reserve_usd')::numeric = 1.40
       and (public.lavcca_budget_estimate(false)->>'reserve_usd')::numeric = 1.30,
       public.lavcca_budget_estimate(true)->>'reserve_usd'
union all
select '0011: 긴급 중단(halt) 꺼짐, 보류 없음',
       exists (select 1 from public.control_flags where key = 'halt' and not active)
       and not exists (select 1 from public.control_flags where key like 'hold:%' and active), null
union all
select '0011: 기존 0010 함수·고객 RLS 그대로',
       has_function_privilege('service_role', 'public.lavcca_create_internal_job(text, text, text, text, boolean)', 'EXECUTE')
       and not has_function_privilege('authenticated', 'public.lavcca_create_internal_job(text, text, text, text, boolean)', 'EXECUTE')
       and exists (select 1 from pg_policies where schemaname = 'public' and tablename = 'jobs' and policyname = 'jobs_select_own'), null;
