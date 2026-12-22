-- 0021_stub_base.sql — run_isolated_0021.sh 전용 최소 기반: 0009·0012 의 관련 표·0012 원 함수·권한만(Supabase 역할 흉내). 운영 DB 와 무관.
create role anon nologin; create role authenticated nologin; create role service_role nologin;
create table public.internal_principals (principal_id text primary key, active boolean not null default true);
create table public.sandbox_principals (principal_id text primary key references public.internal_principals, active boolean not null default true, note text);
create table public.jobs (id text primary key, owner_principal text references public.internal_principals, status text not null,
  input_key text, input_name text, include_copyright boolean, lane text not null default 'public', created_at timestamptz not null default now());
grant select, insert on public.jobs to service_role; grant select on public.internal_principals, public.sandbox_principals to service_role;
-- ── Sandbox 작업 생성: 허용된 팀원만, 하루 3건(공용과 별도), 저작권 검사 끔(Vision 비용 없음) ──
create function public.lavcca_create_sandbox_job(p_id text, p_principal text, p_input_key text, p_input_name text)
returns boolean language plpgsql set search_path = '' as $$
declare c_daily_limit constant integer := 3;
begin
  perform pg_advisory_xact_lock(hashtextextended('lavcca_create_sandbox_job:' || coalesce(p_principal, ''), 0));
  if not exists (select 1 from public.internal_principals ip join public.sandbox_principals sp using (principal_id)
                 where ip.principal_id = p_principal and ip.active and sp.active) then
    raise exception 'Sandbox 허용 팀원이 아님: %', p_principal using errcode = '42501';
  end if;
  if (select count(*) from public.jobs where owner_principal = p_principal and lane = 'sandbox'
        and created_at >= date_trunc('day', now() at time zone 'Asia/Seoul') at time zone 'Asia/Seoul') >= c_daily_limit then
    return false;
  end if;
  insert into public.jobs (id, owner_principal, status, input_key, input_name, include_copyright, lane)
    values (p_id, p_principal, 'uploading', p_input_key, p_input_name, false, 'sandbox');
  return true;
end $$;
revoke execute on function public.lavcca_create_sandbox_job(text, text, text, text) from public, anon, authenticated, service_role;
grant execute on function public.lavcca_create_sandbox_job(text, text, text, text) to service_role;
insert into public.internal_principals values ('minkyu', true), ('jihu', true), ('gyuntak', true);
insert into public.sandbox_principals (principal_id) values ('jihu'), ('minkyu');
-- 오늘(KST) 이지후 3건(실패 포함) = 운영과 같은 상태, + 어제 1건·공용 lane 1건(세지 않아야 함)
insert into public.jobs (id, owner_principal, status, lane, created_at) values
  ('j_fail', 'jihu', 'failed', 'sandbox', now()), ('j_p1', 'jihu', 'partial', 'sandbox', now()), ('j_p2', 'jihu', 'partial', 'sandbox', now()),
  ('j_yday', 'jihu', 'partial', 'sandbox', now() - interval '2 days'), ('j_pub', 'jihu', 'ok', 'public', now());
