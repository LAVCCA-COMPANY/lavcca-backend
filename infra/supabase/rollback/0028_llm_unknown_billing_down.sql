-- 0028 되돌리기: 세 함수를 0012·0018 본문으로. 이미 적힌 정산 행은 고치지 않는다.
begin;
create or replace function public.lavcca_sandbox_settle(p_job_id text, p_attempt_id text, p_fargate_sec integer, p_detail jsonb)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare s smallint; llm numeric; res jsonb;
begin
  if p_job_id is null or p_job_id !~ '^[A-Za-z0-9_-]{1,64}$'
     or p_attempt_id is null or p_attempt_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' then
    raise exception 'lavcca_sandbox_settle: 잘못된 인자' using errcode = '22023';
  end if;
  perform pg_advisory_xact_lock(hashtextextended('lavcca_budget', 0));
  if not exists (select 1 from public.jobs where id = p_job_id and lane = 'sandbox') then
    return jsonb_build_object('ok', false, 'code', 'NOT_SANDBOX_JOB');
  end if;
  -- 이 시도에 묶인 예약 번호(bind 유실이면 0011 settle 이 열린 예약을 늦게 묶는다 → 그때는 열린 예약 번호)
  select seq into s from public.cost_ledger where attempt_id = p_attempt_id and kind = 'bind' and job_id = p_job_id;
  if s is null then select o.seq into s from public.lavcca_budget_open(p_job_id) o where o.bound_attempt is null; end if;
  llm := case when s is null then null else public.lavcca_llm_spent(p_job_id, s) end;
  res := public.lavcca_budget_settle(p_job_id, p_attempt_id, p_fargate_sec, llm,
           coalesce(p_detail, '{}'::jsonb) || jsonb_build_object('llm_meter', true,
             'llm_calls', (select count(*) from public.llm_calls where job_id = p_job_id and seq = s),
             'llm_pending', (select count(*) from public.llm_calls where job_id = p_job_id and seq = s and status = 'pending')));
  return res || jsonb_build_object('llm_meter_usd', llm);
end $$;

create or replace function public.lavcca_public_settle(p_job_id text, p_attempt_id text, p_fargate_sec integer, p_detail jsonb)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare s smallint; llm numeric; res jsonb;
begin
  if p_job_id is null or p_job_id !~ '^[A-Za-z0-9_-]{1,64}$'
     or p_attempt_id is null or p_attempt_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' then
    raise exception 'lavcca_public_settle: 잘못된 인자' using errcode = '22023';
  end if;
  perform pg_advisory_xact_lock(hashtextextended('lavcca_budget', 0));
  if not exists (select 1 from public.jobs where id = p_job_id and lane = 'public') then
    return jsonb_build_object('ok', false, 'code', 'NOT_PUBLIC_JOB');
  end if;
  select seq into s from public.cost_ledger where attempt_id = p_attempt_id and kind = 'bind' and job_id = p_job_id;
  if s is null then select o.seq into s from public.lavcca_budget_open(p_job_id) o where o.bound_attempt is null; end if;
  llm := case when s is null then null else public.lavcca_llm_spent(p_job_id, s) end;
  res := public.lavcca_budget_settle(p_job_id, p_attempt_id, p_fargate_sec, llm,
           coalesce(p_detail, '{}'::jsonb) || jsonb_build_object('llm_meter', true,
             'llm_calls', (select count(*) from public.llm_calls where job_id = p_job_id and seq = s),
             'llm_pending', (select count(*) from public.llm_calls where job_id = p_job_id and seq = s and status = 'pending')));
  return res || jsonb_build_object('llm_meter_usd', llm);
end $$;

create or replace function public.lavcca_llm_job_summary(p_job_id text) returns jsonb
language sql stable security definer set search_path = '' as $$
  select jsonb_build_object('job_id', p_job_id,
    'calls', count(*), 'pending', count(*) filter (where status = 'pending'), 'failed', count(*) filter (where status = 'failed'),
    'spent_usd', coalesce(sum(case status when 'done' then cost_usd when 'failed' then greatest(cost_usd, max_usd) else max_usd end), 0))
  from public.llm_calls where job_id = p_job_id
$$;
drop function public.lavcca_llm_split(text, smallint);
commit;
