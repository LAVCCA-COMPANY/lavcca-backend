-- fn_acl_verify.sql — public 함수의 실행 권한이 허용 목록과 정확히 같은지(읽기 전용). 복원 + post_restore 뒤, 또는 dev 점검용.
--   출력: 함수(인자 타입)|t/f|실제 권한(기대와 다를 때만). 전부 t 여야 한다. 목록에 없는 함수 = f(새 함수는 이 목록과 post_restore.sql 을 함께 고친다).
--   역할: PUBLIC·anon·authenticated 는 어떤 함수도 실행할 수 없어야 하고, service_role·lavcca_llm_proxy·lavcca_llm_proxy_public 은 아래에 적힌 함수만.
--   없는 함수(예: 0019·0020 적용 전)는 검사하지 않는다. Proxy 함수가 있는데 lavcca_llm_proxy 역할이 없으면 f(Proxy 가 못 쓰는 복원 = 재개 금지).
--   기준은 dev 의 실제 권한이다(2026-12-22 dev 덤프: service_role 12개·Proxy 8개 + 0019·0020). 트리거 함수 5개(rls_auto_enable 등)는
--   0003·0004·0005 가 service_role 을 따로 거두지 않아 기본 권한이 넓은 DB 에서는 service_role 실행이 남지만, dev 에는 없다 → 여기서도 없음으로 본다
--   (트리거는 실행 권한 검사 없이 불리므로 기능 영향 없음).
with allow(sig, grantee) as (values
  ('lavcca_append_only()', ''),
  ('lavcca_budget_bind(text, text)', 'service_role'),
  ('lavcca_budget_close_locked(text, smallint, numeric, text, jsonb)', ''),
  ('lavcca_budget_estimate(boolean)', ''),
  ('lavcca_budget_month(timestamp with time zone)', ''),
  ('lavcca_budget_open(text)', ''),
  ('lavcca_budget_prepare_run(text, text)', 'service_role'),
  ('lavcca_budget_release(text, text)', 'service_role'),
  ('lavcca_budget_reserve_locked(text, text)', ''),
  ('lavcca_budget_settle(text, text, integer, numeric, jsonb)', 'service_role'),
  ('lavcca_budget_status(text)', 'service_role'),
  ('lavcca_budget_submit(text, text, uuid, bigint)', 'service_role'),
  ('lavcca_budget_sweep()', 'service_role'),
  ('lavcca_ledger_check()', 'service_role'),   -- 0025
  ('lavcca_budget_used(date, text, text, boolean)', ''),
  ('lavcca_create_internal_job(text, text, text, text, boolean)', 'service_role'),
  ('lavcca_create_job(text, uuid, text, text, boolean, integer)', 'service_role'),
  ('lavcca_create_job_keyed(text, uuid, text, text, boolean, integer, text, text, integer, text[], text[])', 'service_role'),
  ('lavcca_create_job_v2(text, uuid, text, text, boolean, integer, integer, text[], text[])', 'service_role'),
  ('lavcca_create_sandbox_job(text, text, text, text)', 'service_role'),
  ('lavcca_immutable_columns()', ''),
  ('lavcca_jobs_submitted_at()', ''),
  ('lavcca_jobs_version_guard()', ''),
  ('lavcca_llm_budget_check(text, text, smallint, numeric, numeric, text)', ''),
  ('lavcca_llm_calls_guard()', ''),
  ('lavcca_llm_gate(text, text, text, text, numeric)', 'lavcca_llm_proxy'),
  ('lavcca_llm_gate_v2(text, text, text, text, numeric, text, integer)', 'lavcca_llm_proxy'),
  ('lavcca_llm_job_summary(text)', 'service_role'),
  ('lavcca_llm_record(text, text, numeric, integer, integer, jsonb)', 'lavcca_llm_proxy'),
  ('lavcca_llm_spent(text, smallint)', ''),
  ('lavcca_llm_split(text, smallint)', ''),   -- 0028
  ('lavcca_llm_unclear(text, text)', ''),   -- 0030
  ('lavcca_llm_stage(text)', ''),
  ('lavcca_model_status_log()', ''),
  ('lavcca_public_add_steps(text, text, jsonb)', 'lavcca_llm_proxy_public'),
  ('lavcca_public_authorize(text, text, boolean, numeric, text)', 'lavcca_llm_proxy_public'),
  ('lavcca_public_estimate(jsonb)', ''),
  ('lavcca_public_job_update(text, text, jsonb)', 'lavcca_llm_proxy_public'),
  ('lavcca_public_live(text, text, boolean)', ''),
  ('lavcca_public_llm_gate(text, text, text, text, numeric, text)', 'lavcca_llm_proxy_public'),
  ('lavcca_public_llm_record(text, text, numeric, integer, integer, jsonb)', 'lavcca_llm_proxy_public'),
  ('lavcca_public_set_video_sec(text, text, numeric)', 'lavcca_llm_proxy_public'),
  ('lavcca_public_settle(text, text, integer, jsonb)', 'service_role'),
  ('lavcca_public_vision_gate(text, text, text, text)', 'lavcca_llm_proxy_public'),
  ('lavcca_public_vision_record(text, text, integer)', 'lavcca_llm_proxy_public'),
  ('lavcca_sandbox_add_steps(text, text, jsonb)', 'lavcca_llm_proxy'),
  ('lavcca_sandbox_authorize(text, text, boolean, numeric)', 'lavcca_llm_proxy'),
  ('lavcca_sandbox_authorize_v2(text, text, boolean, numeric, text)', 'lavcca_llm_proxy'),
  ('lavcca_sandbox_estimate(jsonb)', ''),
  ('lavcca_sandbox_job_update(text, text, jsonb)', 'lavcca_llm_proxy'),
  ('lavcca_sandbox_live(text, text, boolean)', ''),
  ('lavcca_sandbox_llm_cap(text, text, numeric, jsonb)', ''),
  ('lavcca_sandbox_llm_policy()', ''),
  ('lavcca_sandbox_policy_valid(jsonb)', ''),
  ('lavcca_sandbox_set_video_sec(text, text, numeric)', 'lavcca_llm_proxy'),
  ('lavcca_sandbox_settle(text, text, integer, jsonb)', 'service_role'),
  ('lavcca_vision_calls_guard()', ''),
  ('lavcca_vision_cap(jsonb)', ''),
  ('lavcca_vision_policy_valid(jsonb)', ''),
  ('lavcca_vision_summary(text, smallint, jsonb)', ''),
  ('rls_auto_enable()', '')
), act as (
  select p.proname || '(' || oidvectortypes(p.proargtypes) || ')' as sig,
         concat_ws(',',
           case when p.proacl is null or exists (select 1 from aclexplode(p.proacl) x where x.grantee = 0) then 'PUBLIC' end,
           case when has_function_privilege('anon', p.oid, 'EXECUTE') then 'anon' end,
           case when has_function_privilege('authenticated', p.oid, 'EXECUTE') then 'authenticated' end,
           case when has_function_privilege('service_role', p.oid, 'EXECUTE') then 'service_role' end,
           (select 'lavcca_llm_proxy' from pg_roles r where r.rolname = 'lavcca_llm_proxy' and has_function_privilege(r.oid, p.oid, 'EXECUTE')),
           (select 'lavcca_llm_proxy_public' from pg_roles r where r.rolname = 'lavcca_llm_proxy_public' and has_function_privilege(r.oid, p.oid, 'EXECUTE'))) as got
    from pg_proc p
   where p.pronamespace = 'public'::regnamespace
     and not exists (select 1 from pg_depend d where d.classid = 'pg_proc'::regclass and d.objid = p.oid and d.deptype = 'e')
), want as (
  select sig, grantee from allow
)
select act.sig, coalesce(act.got = want.grantee, false),
       case when want.sig is null then '목록에 없는 함수(실제: ' || act.got || ')' when act.got <> want.grantee then '실제: ' || act.got || ' / 기대: ' || want.grantee else '' end
  from act left join want using (sig)
union all
select 'known_functions_present', count(*) > 0, '' from act join want using (sig)
 order by 1;
