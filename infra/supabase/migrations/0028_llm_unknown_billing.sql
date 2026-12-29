-- 0028_llm_unknown_billing.sql — 정산 기록에서 확인된 LLM 비용과 과금을 모르는 예약액을 나눠 적는다 (PM 88차·89차 1절, 초안 — PM 승인 전 적용 금지)
-- 지금: 정산액(llm_usd)은 응답을 받은 호출의 실비와, 결과를 몰라 최악값으로 남긴 호출을 한 숫자로 적는다 → 실제 쓴 돈으로 읽힌다.
-- 바꾸는 것: 정산 detail.event 와 작업 요약에 아래 세 칸을 더한다. 금액 합계·상한·예약 판단은 그대로다(llm_known_usd + llm_unknown_usd = 정산한 LLM 몫).
--   llm_known_usd     응답의 토큰 수로 계산한 비용(공급자 청구서가 아니라 단가표로 계산한 값) + 과금 없음으로 본 거절 0
--   llm_unknown_usd   과금을 모르는 호출(failed·pending)에 남긴 최악값   llm_unknown_calls  그 호출 수
-- 0012·0018 이 먼저 있어야 한다. 되돌리기: rollback/0028_llm_unknown_billing_down.sql
begin;
create function public.lavcca_llm_split(p_job_id text, p_seq smallint) returns jsonb
language sql stable security definer set search_path = '' as $$
  select jsonb_build_object('llm_known_usd', coalesce(sum(cost_usd) filter (where status = 'done'), 0),
    'llm_unknown_usd', coalesce(sum(greatest(cost_usd, max_usd)) filter (where status <> 'done'), 0),
    'llm_unknown_calls', count(*) filter (where status <> 'done'))
  from public.llm_calls where job_id = p_job_id and (p_seq is null or seq = p_seq)
$$;
revoke execute on function public.lavcca_llm_split(text, smallint) from public, anon, authenticated, service_role;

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
           coalesce(p_detail, '{}'::jsonb) || public.lavcca_llm_split(p_job_id, s) || jsonb_build_object('llm_meter', true,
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
           coalesce(p_detail, '{}'::jsonb) || public.lavcca_llm_split(p_job_id, s) || jsonb_build_object('llm_meter', true,
             'llm_calls', (select count(*) from public.llm_calls where job_id = p_job_id and seq = s),
             'llm_pending', (select count(*) from public.llm_calls where job_id = p_job_id and seq = s and status = 'pending')));
  return res || jsonb_build_object('llm_meter_usd', llm);
end $$;

create or replace function public.lavcca_llm_job_summary(p_job_id text) returns jsonb
language sql stable security definer set search_path = '' as $$
  select jsonb_build_object('job_id', p_job_id,
    'calls', count(*), 'pending', count(*) filter (where status = 'pending'), 'failed', count(*) filter (where status = 'failed'),
    'spent_usd', coalesce(sum(case status when 'done' then cost_usd when 'failed' then greatest(cost_usd, max_usd) else max_usd end), 0))
 || public.lavcca_llm_split(p_job_id, null)
  from public.llm_calls where job_id = p_job_id
$$;
commit;
