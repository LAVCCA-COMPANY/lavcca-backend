-- 0021 되돌리기: 두 한도 함수를 0012 정의(전원 3건)로. 기존 행·카운트 그대로.
do $$ begin
  if position('then 10 else 3 end;' in pg_get_functiondef('public.lavcca_create_sandbox_job(text,text,text,text)'::regprocedure)) = 0
     or position('p_principal <> ''gyuntak''' in pg_get_functiondef('public.lavcca_create_internal_job(text,text,text,text,boolean)'::regprocedure)) = 0 then
    raise exception '0021 down: 0021 정의가 아님 — 중단';
  end if;
end $$;

create or replace function public.lavcca_create_internal_job(p_id text, p_principal text, p_input_key text, p_input_name text,
                                                  p_include_copyright boolean)
returns boolean
language plpgsql set search_path = '' as $$
declare
  c_daily_limit constant integer := 3;
begin
  -- 팀원별 잠금(트랜잭션 끝에 풀림). 키 접두사가 고객 함수와 달라 고객 잠금과 섞이지 않는다
  perform pg_advisory_xact_lock(hashtextextended('lavcca_create_internal_job:' || coalesce(p_principal, ''), 0));
  if not exists (select 1 from public.internal_principals where principal_id = p_principal and active) then
    raise exception '등록되지 않았거나 비활성인 팀원: %', p_principal using errcode = '42501';
  end if;
  if (select count(*) from public.jobs
      where owner_principal = p_principal and lane = 'public'
        and created_at >= date_trunc('day', now() at time zone 'Asia/Seoul') at time zone 'Asia/Seoul') >= c_daily_limit then
    return false;
  end if;
  insert into public.jobs (id, owner_principal, status, input_key, input_name, include_copyright)
    values (p_id, p_principal, 'uploading', p_input_key, p_input_name, coalesce(p_include_copyright, true));
  return true;
end $$;

create or replace function public.lavcca_create_sandbox_job(p_id text, p_principal text, p_input_key text, p_input_name text)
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
