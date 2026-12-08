-- 0012_sandbox_llm_meter_down.sql — 0012 되돌리기 (PM 승인 후, dev 전용, 한 트랜잭션)
-- 순서: ① Sandbox Lambda(Proxy·sandbox 경로)를 끄거나 0012 이전으로  ② 이 파일.
-- Sandbox 작업이나 계량 행이 하나라도 있으면 거부한다(증적 보존 — 테스트 작업도 지우지 않는다). 그때는 되돌리지 말고 PM 판단.
do $$
begin
  if to_regclass('public.llm_calls') is null then
    raise exception '0012 가 적용되어 있지 않음(llm_calls 없음)';
  end if;
  if exists (select 1 from public.llm_calls) or exists (select 1 from public.jobs where lane = 'sandbox') then
    raise exception '0012 되돌리기 거부: Sandbox 작업 또는 LLM 계량 행이 있음(증적 보존)';
  end if;
end $$;

drop function public.lavcca_llm_job_summary(text);
drop function public.lavcca_sandbox_add_steps(text, text, jsonb);
drop function public.lavcca_sandbox_job_update(text, text, jsonb);
drop function public.lavcca_sandbox_authorize(text, text, boolean, numeric);
drop function public.lavcca_sandbox_settle(text, text, integer, jsonb);
drop function public.lavcca_llm_record(text, text, numeric, integer, integer, jsonb);
drop function public.lavcca_llm_gate(text, text, text, text, numeric);
drop function public.lavcca_llm_spent(text, smallint);
drop function public.lavcca_sandbox_live(text, text, boolean);
drop function public.lavcca_create_sandbox_job(text, text, text, text);
drop table public.llm_calls;
drop function public.lavcca_llm_calls_guard();
drop table public.sandbox_principals;
revoke usage on schema public from lavcca_llm_proxy;
drop role lavcca_llm_proxy;   -- 함수가 먼저 지워져 남은 권한·소유 객체 없음. 접속 중이면 실패 → Proxy 를 먼저 끈다

-- 0010 본문으로(권한은 create or replace 라 그대로)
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
      where owner_principal = p_principal
        and created_at >= date_trunc('day', now() at time zone 'Asia/Seoul') at time zone 'Asia/Seoul') >= c_daily_limit then
    return false;
  end if;
  insert into public.jobs (id, owner_principal, status, input_key, input_name, include_copyright)
    values (p_id, p_principal, 'uploading', p_input_key, p_input_name, coalesce(p_include_copyright, true));
  return true;
end $$;

alter table public.jobs drop constraint jobs_sandbox_internal_only;
alter table public.jobs drop column lane;
