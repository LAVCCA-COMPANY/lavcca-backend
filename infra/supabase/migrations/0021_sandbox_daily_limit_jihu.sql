-- 0021_sandbox_daily_limit_jihu.sql — Sandbox 일일 한도: 이지후(jihu)만 3 → 10건 (PM 최종 결정 2026-12-22, 상시 개발용)
-- 왜: AI-05 동시 시험·반복 개발에 1인 3건이 모자람. 다른 소유자(minkyu 등)는 3건 그대로. 공용 lane 한도(0010·0019·0020)와 무관.
-- 변경: lavcca_create_sandbox_job 의 상수 한 줄만(create or replace → 소유자·권한(service_role 만)·search_path·INVOKER 그대로).
--   세는 방식(상태 무관, 오늘 KST created_at)·소유자별 advisory lock(동시 제출 직렬화)·허용 팀원 검사·기존 행 모두 그대로. 카운터 초기화 없음.
-- 적용: psql -1 -v ON_ERROR_STOP=1 (한 트랜잭션). 되돌리기 = rollback/0021_sandbox_daily_limit_jihu_down.sql.
do $$ begin   -- 기대한 기존 정의(0012, 상수 3) 위에서만 적용 — 다른 변경과 겹치면 멈춤
  if position('c_daily_limit constant integer := 3;' in pg_get_functiondef('public.lavcca_create_sandbox_job(text,text,text,text)'::regprocedure)) = 0 then
    raise exception '0021: lavcca_create_sandbox_job 가 0012 정의가 아님(이미 적용됐거나 다른 변경) — 중단';
  end if;
end $$;

create or replace function public.lavcca_create_sandbox_job(p_id text, p_principal text, p_input_key text, p_input_name text)
returns boolean language plpgsql set search_path = '' as $$
declare c_daily_limit constant integer := case when p_principal = 'jihu' then 10 else 3 end;   -- 0021: 이지후만 10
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
