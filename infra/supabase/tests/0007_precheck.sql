-- 0007_precheck.sql — 0007 적용 전·후 상태를 읽기만 해서 보여 준다(SQL Editor 에 붙여 실행, 변경 없음).
-- 기대(적용 전): has_0004..has_0006 = true, has_0007 = false, data_login_roles = (없음)
-- 기대(적용 후): has_0007 = true, policies = 4, 사람별 역할을 만든 뒤 data_login_roles 에 minkyu_data·gyuntak_data
begin read only;
select 'server'      as k, current_setting('server_version') || ' read_only=' || current_setting('transaction_read_only') as v
union all select 'migrations', coalesce((select string_agg(version || ':' || coalesce(name, ''), ', ' order by version)
                                        from supabase_migrations.schema_migrations), '(이력 없음)')   -- Supabase 전용 스키마
union all select 'has_0004', (to_regclass('public.dataset_versions') is not null)::text
union all select 'has_0005', exists (select 1 from pg_attribute where attrelid = 'public.jobs'::regclass and attname = 'submitted_at')::text
union all select 'has_0006', exists (select 1 from pg_attribute where attrelid = 'public.jobs'::regclass and attname = 'attempt_id')::text
union all select 'has_0007', ((select count(*) from pg_roles where rolname in ('lavcca_data_reader', 'lavcca_data_writer')) = 2)::text
union all select 'policies', (select count(*) from pg_policies where policyname in ('data_team_read', 'data_team_insert'))::text
union all select 'data_login_roles', coalesce((select string_agg(r.rolname || ' in ' || g.rolname
                     || coalesce(' until ' || r.rolvaliduntil::date, ''), ', ' order by r.rolname)
                   from pg_auth_members m join pg_roles r on r.oid = m.member join pg_roles g on g.oid = m.roleid
                   where g.rolname in ('lavcca_data_reader', 'lavcca_data_writer') and r.rolcanlogin
                     and (m.inherit_option or m.set_option)), '(없음)')   -- PG16+ 생성자(postgres)의 ADMIN 전용 멤버십 제외
union all select 'dataset_versions_rows', (select count(*) from public.dataset_versions)::text;
commit;
