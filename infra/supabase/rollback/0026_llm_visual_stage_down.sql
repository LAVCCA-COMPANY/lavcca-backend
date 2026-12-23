-- 0026 되돌리기: 함수 두 개를 0015 본문으로. 이미 'visual' 로 적힌 행이 있으면 제약은 넓은 채로 둔다(계량 행은 고치거나 지우지 않는다).
begin;
create or replace function public.lavcca_llm_stage(p text) returns text language sql immutable set search_path = '' as $$
  select case when p in ('transcribe', 'refine', 'ocr', 'stage1', 'tier2', 'genre', 'risk', 'other') then p else 'other' end
$$;
create or replace function public.lavcca_llm_budget_check(p_job_id text, p_attempt_id text, p_seq smallint, p_reserved numeric,
                                               p_usd numeric, p_stage text) returns jsonb
language plpgsql stable set search_path = '' as $$
declare pol jsonb; cap numeric; spent numeric; fresh numeric; risk_used numeric; risk_fresh numeric; risk_n integer;
        risk_maxres numeric; risk_maxcost numeric; declared integer; n_need integer; n_left integer; hold numeric; hold_opt numeric;
begin
  -- 정책 = 이 예약의 사본(없으면 정책 없이 예약된 작업 → 0014 와 같은 판단)
  select detail->'sandbox_policy_params' into pol from public.cost_ledger
    where job_id = p_job_id and seq = p_seq and kind = 'reserve';
  cap := public.lavcca_sandbox_llm_cap(p_job_id, p_attempt_id, p_reserved, pol);
  select coalesce(sum(case status when 'done' then cost_usd when 'failed' then greatest(cost_usd, max_usd) else max_usd end), 0),
         coalesce(sum(max_usd) filter (where status = 'pending' and created_at > now() - interval '15 minutes'), 0),
         coalesce(sum(case status when 'done' then cost_usd when 'failed' then greatest(cost_usd, max_usd) else max_usd end)
                    filter (where stage = 'risk'), 0),
         coalesce(sum(max_usd) filter (where stage = 'risk' and status = 'pending' and created_at > now() - interval '15 minutes'), 0),
         count(*) filter (where stage = 'risk'),
         coalesce(max(max_usd) filter (where stage = 'risk'), 0),
         coalesce(max(cost_usd) filter (where stage = 'risk' and status = 'done'), 0)
    into spent, fresh, risk_used, risk_fresh, risk_n, risk_maxres, risk_maxcost
    from public.llm_calls where job_id = p_job_id and seq = p_seq;
  if p_stage = 'risk' or p_stage is null or pol is null then   -- null = 옛 Proxy 경로(스위치 꺼짐): 보호 몫 없이 0014 판단(상한만 사본)
    hold := 0; hold_opt := 0;
  elsif pol ? 'risk_protect_usd' then
    hold := greatest(0, (pol->>'risk_protect_usd')::numeric - risk_used);
    hold_opt := greatest(0, (pol->>'risk_protect_usd')::numeric - (risk_used - risk_fresh));
  else
    select risk_calls into declared from public.sandbox_job_plan where job_id = p_job_id and attempt_id = p_attempt_id;
    n_need := least((pol->>'risk_max_calls')::integer, greatest((pol->>'risk_min_calls')::integer, coalesce(declared, 0)));
    n_left := greatest(0, n_need - risk_n);
    hold := case when n_left = 0 then 0
                 else (n_left - 1) * greatest((pol->>'risk_call_est_usd')::numeric, risk_maxcost)
                      + greatest((pol->>'risk_call_reserve_usd')::numeric, risk_maxres) end;
    hold_opt := hold;   -- 진행 중 호출이 끝나도 남은 호출 수는 그대로(관측 실비는 커질 수만 있다)
  end if;
  if cap is not null and spent + p_usd + hold <= cap then
    return jsonb_build_object('ok', true, 'cap_usd', cap, 'spent_usd', spent, 'risk_hold_usd', round(hold, 6));
  end if;
  return jsonb_build_object('ok', false,
    'code', case when cap is not null and spent - fresh + p_usd + hold_opt <= cap then 'LLM_BUDGET_BUSY' else 'LLM_BUDGET_EXCEEDED' end,
    'scope', case when cap is not null and spent + p_usd <= cap then 'risk_reserved' else 'job_cap' end,
    'cap_usd', cap, 'spent_usd', spent, 'pending_usd', fresh, 'risk_hold_usd', round(hold, 6), 'stage', coalesce(p_stage, 'other'));
end $$;
do $$ begin
  if not exists (select 1 from public.llm_calls where stage = 'visual') then
    alter table public.llm_calls drop constraint llm_calls_stage_check,
      add constraint llm_calls_stage_check check (stage in ('transcribe', 'refine', 'ocr', 'stage1', 'tier2', 'genre', 'risk', 'other'));
  end if;
end $$;
commit;
