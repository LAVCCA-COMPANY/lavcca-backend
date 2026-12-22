-- 로컬 PG16 에서 Supabase 기본 객체 최소 흉내(격리 시험 전용): 역할·auth.users·auth.uid()
create role anon nologin; create role authenticated nologin; create role service_role nologin bypassrls;
create role supabase_admin nologin; create role authenticator nologin;
create schema auth; create schema extensions;
create table auth.users (id uuid primary key, aud text, role text, email text, created_at timestamptz default now());
create function auth.uid() returns uuid language sql stable as $$   -- 호스팅 GoTrue 정의(dev_state_fixture.sql 과 같음)
  select coalesce(nullif(current_setting('request.jwt.claim.sub', true), ''),
                  (nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'sub'))::uuid
$$;
create function auth.role() returns text language sql stable as $$ select nullif(current_setting('request.jwt.claim.role', true), '') $$;
create function auth.jwt() returns jsonb language sql stable as $$ select coalesce(nullif(current_setting('request.jwt.claims', true), ''), '{}')::jsonb $$;
grant usage on schema auth to anon, authenticated, service_role;
