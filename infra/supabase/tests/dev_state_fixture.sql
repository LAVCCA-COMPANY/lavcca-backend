-- dev_state_fixture.sql — 격리 DB(supabase/postgres 이미지)를 2026-11-30 감사 시점 dev 와 같게 만드는 준비 단계.
-- run_isolated.sh 가 supabase_admin 으로 0001 보다 먼저 실행한다. dev·운영에는 절대 실행하지 않는다.
--
-- 1) dev 의 기본 권한: postgres 가 만든 public 테이블에 anon/authenticated/service_role 의
--    SELECT/INSERT/UPDATE/DELETE 가 없다(infra/README.md T4, 0002 가 필요했던 이유).
-- 2) dev 에 저장소 밖에서 생긴 RLS 자동 활성화 이벤트 트리거. 함수 본문은 Supabase 문서의 예시를 따른 근사치다 —
--    실제 정의는 tests/phase2_readonly_audit.sql 로 떠서 비교한다(차이가 있으면 이 파일을 실제 정의로 바꾼다).
--    권한은 감사 결과대로 SECURITY DEFINER + anon/authenticated EXECUTE. 호스팅과 같이 postgres 가 만든다
--    (supautils: 슈퍼유저가 만든 이벤트 트리거는 슈퍼유저 소유 함수만 실행할 수 있다).
-- 3) 이미지에 든 auth.uid() 는 예전 자리표시자(request.jwt.claim.sub 만 읽음)라 호스팅 GoTrue 정의로 바꾼다
--    (request.jwt.claims 의 sub 도 읽음 — 0001_jobs_rls_test.sql 이 dev 에서 쓴 방식).

create or replace function auth.uid() returns uuid language sql stable as $$
  select coalesce(nullif(current_setting('request.jwt.claim.sub', true), ''),
                  (nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'sub'))::uuid
$$;

\connect - postgres

alter default privileges for role postgres in schema public
  revoke select, insert, update, delete on tables from anon, authenticated, service_role;

create function public.rls_auto_enable() returns event_trigger
language plpgsql security definer set search_path = pg_catalog as $$
declare cmd record;
begin
  for cmd in
    select * from pg_event_trigger_ddl_commands()
    where command_tag in ('CREATE TABLE', 'CREATE TABLE AS', 'SELECT INTO')
      and object_type in ('table', 'partitioned table')
  loop
    if cmd.schema_name = 'public' then
      begin
        execute format('alter table if exists %s enable row level security', cmd.object_identity);
      exception when others then
        raise log 'rls_auto_enable: failed to enable RLS on %', cmd.object_identity;
      end;
    end if;
  end loop;
end $$;
grant execute on function public.rls_auto_enable() to anon, authenticated;

create event trigger ensure_rls on ddl_command_end
  when tag in ('CREATE TABLE', 'CREATE TABLE AS', 'SELECT INTO')
  execute function public.rls_auto_enable();
