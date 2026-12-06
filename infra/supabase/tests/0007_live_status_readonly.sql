-- 0007_live_status_readonly.sql — 원격 dev DB 에서 0007(데이터팀 역할) 실제 적용 여부와 RLS 정책 원문을 읽기만 한다.
-- PM 이 Supabase SQL Editor 에서 실행. 쓰기 없음(READ ONLY 트랜잭션, 마지막에 ROLLBACK). 비밀값을 출력하지 않는다.
-- SQL Editor 는 마지막 결과만 보여 준다: 번호 블록을 하나씩 선택해 실행(Run selected)한다. 모든 블록이 SELECT 뿐이다.
-- 결과를 그대로 붙여 주면 0007 적용 여부(DOC → VERIFIED)와 0009 적용 전 기준선을 확정한다.
begin read only;

-- 1) 서버 버전 (PG16+ 이면 0007_test/되돌리기의 ADMIN 멤버십 문제 해당)
select 'server_version' as check, current_setting('server_version') as value;

-- 2) 마이그레이션 기록 (Supabase CLI 를 안 썼다면 비어 있거나 테이블이 없을 수 있음 → 3)으로 판단)
select 'schema_migrations_table' as check, to_regclass('supabase_migrations.schema_migrations')::text as value;
-- 위 값이 null 이 아닐 때만 다음 줄을 실행:
-- select version, name from supabase_migrations.schema_migrations order by version;

-- 3) 0007 역할 존재와 속성
select 'role' as check, rolname, rolcanlogin, rolsuper, rolcreaterole, rolbypassrls, rolconfig
from pg_roles where rolname like 'lavcca_data_%' order by rolname;

-- 4) 0007 역할의 멤버(누가 이 역할을 쓰는지). PG16+ 은 admin_option/set_option/inherit_option 구분
select 'membership' as check, r.rolname as role, m.rolname as member, m.rolcanlogin as member_can_login,
       am.admin_option, am.inherit_option, am.set_option, g.rolname as grantor
from pg_auth_members am
join pg_roles r on r.oid = am.roleid
join pg_roles m on m.oid = am.member
join pg_roles g on g.oid = am.grantor
where r.rolname like 'lavcca_data_%' order by 2, 3;

-- 5) public 스키마 RLS 정책 원문 전체
select 'policy' as check, schemaname, tablename, policyname, permissive, roles, cmd, qual, with_check
from pg_policies where schemaname = 'public' order by tablename, policyname;

-- 6) 테이블별 RLS 켜짐/강제 여부
select 'rls' as check, c.relname, c.relrowsecurity, c.relforcerowsecurity
from pg_class c join pg_namespace n on n.oid = c.relnamespace
where n.nspname = 'public' and c.relkind in ('r', 'p') order by c.relname;

-- 7) 테이블 권한 (고객·서비스·데이터팀 역할)
select 'table_grant' as check, table_name, grantee, string_agg(privilege_type, ',' order by privilege_type) as privileges
from information_schema.role_table_grants
where table_schema = 'public'
  and grantee in ('anon', 'authenticated', 'service_role', 'lavcca_data_reader', 'lavcca_data_writer', 'PUBLIC')
group by table_name, grantee order by table_name, grantee;

-- 8) 컬럼 단위 권한 (feedback insert 등)
select 'column_grant' as check, table_name, grantee, privilege_type, string_agg(column_name, ',' order by column_name) as columns
from information_schema.column_privileges
where table_schema = 'public' and grantee in ('anon', 'authenticated', 'lavcca_data_reader', 'lavcca_data_writer')
  and (table_name, grantee, privilege_type) not in (
    select table_name, grantee, privilege_type from information_schema.role_table_grants where table_schema = 'public')
group by table_name, grantee, privilege_type order by 2, 3, 4;

-- 9) 0009 미적용 확인 (null 이어야 함) + jobs.user_id NOT NULL 여부(0009 전엔 true)
select 'internal_principals' as check, to_regclass('public.internal_principals')::text as value
union all
select 'jobs.user_id_not_null', attnotnull::text from pg_attribute
where attrelid = 'public.jobs'::regclass and attname = 'user_id'
union all
select 'jobs.attempt_id(0006)', (count(*) = 1)::text from pg_attribute
where attrelid = 'public.jobs'::regclass and attname = 'attempt_id' and not attisdropped;

rollback;
