-- 0029_llm_genre_reserve.sql — 장르 판정 몫을 필수 판정 예산에 넣는다 (PM 91차 C26, 초안 — PM 승인 전 적용 금지)
-- 지금: 장르 호출은 위험 판정 보호 몫(hold)을 남겨야 하는 '다른 단계'라, 앞 단계가 예산을 채우면 risk_reserved 로 거절된다.
--   그러면 위험 판정을 돌려도 장르별 라벨이 빠져 A·B 가 판정되지 않는다.
-- 바꾸는 것: 장르 판정 전에는 다른 단계가 보호 몫 + 장르 몫을 함께 남긴다. 장르 호출은 장르 몫을 쓰고 위험 몫은 건드리지 않는다. 전체 상한은 그대로다.
-- 0026 뒤에 적용한다. 되돌리기: rollback/0029_llm_genre_reserve_down.sql (0026 본문)
begin;
do $$
begin
  if public.lavcca_llm_stage('visual') <> 'visual' then   -- 0026 이 나중에 들어오면 이 파일의 함수를 옛 본문으로 덮는다
    raise exception '0029: 0026 먼저';
  end if;
end $$;
create or replace function public.lavcca_llm_budget_check(p_job_id text, p_attempt_id text, p_seq smallint, p_reserved numeric,
                                               p_usd numeric, p_stage text) returns jsonb
language plpgsql stable set search_path = '' as $$
declare pol jsonb; cap numeric; spent numeric; fresh numeric; risk_used numeric; risk_fresh numeric; risk_n integer;
        risk_maxres numeric; risk_maxcost numeric; declared integer; n_need integer; n_left integer; hold numeric; hold_opt numeric;
        genre_n integer; genre_usd constant numeric := 0.04;   -- shortcut: 단가 1.5/7.5·출력 1,024(예약 2배) 기준 최댓값, 단가나 장르 질문 길이가 바뀌면 다시 계산
begin
  -- 정책 = 이 예약의 사본(없으면 정책 없이 예약된 작업 → 0014 와 같은 판단)
  select detail->'sandbox_policy_params' into pol from public.cost_ledger
    where job_id = p_job_id and seq = p_seq and kind = 'reserve';
  cap := public.lavcca_sandbox_llm_cap(p_job_id, p_attempt_id, p_reserved, pol);
  select coalesce(sum(case status when 'done' then cost_usd when 'failed' then greatest(cost_usd, max_usd) else max_usd end), 0),
         coalesce(sum(max_usd) filter (where status = 'pending' and created_at > now() - interval '15 minutes'), 0),
         coalesce(sum(case status when 'done' then cost_usd when 'failed' then greatest(cost_usd, max_usd) else max_usd end)
                    filter (where stage in ('risk', 'visual')), 0),
         coalesce(sum(max_usd) filter (where stage in ('risk', 'visual') and status = 'pending' and created_at > now() - interval '15 minutes'), 0),
         count(*) filter (where stage in ('risk', 'visual')),
         coalesce(max(max_usd) filter (where stage in ('risk', 'visual')), 0),
         coalesce(max(cost_usd) filter (where stage in ('risk', 'visual') and status = 'done'), 0),
         count(*) filter (where stage = 'genre')
    into spent, fresh, risk_used, risk_fresh, risk_n, risk_maxres, risk_maxcost, genre_n
    from public.llm_calls where job_id = p_job_id and seq = p_seq;
  if p_stage in ('risk', 'visual') or p_stage is null or pol is null then   -- null = 옛 Proxy 경로(스위치 꺼짐): 보호 몫 없이 0014 판단(상한만 사본)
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
  -- 장르 판정은 위험 판정의 라벨을 정하는 필수 앞 단계다. 아직 안 했으면 다른 단계는 그 몫까지 남긴다 → 장르가 위험 몫을 줄이지 않는다
  if hold + hold_opt > 0 and p_stage is distinct from 'genre' and genre_n = 0 and risk_n = 0 then
    hold := hold + genre_usd; hold_opt := hold_opt + genre_usd;
  end if;
  if cap is not null and spent + p_usd + hold <= cap then
    return jsonb_build_object('ok', true, 'cap_usd', cap, 'spent_usd', spent, 'risk_hold_usd', round(hold, 6));
  end if;
  return jsonb_build_object('ok', false,
    'code', case when cap is not null and spent - fresh + p_usd + hold_opt <= cap then 'LLM_BUDGET_BUSY' else 'LLM_BUDGET_EXCEEDED' end,
    'scope', case when cap is not null and spent + p_usd <= cap then 'risk_reserved' else 'job_cap' end,
    'cap_usd', cap, 'spent_usd', spent, 'pending_usd', fresh, 'risk_hold_usd', round(hold, 6), 'stage', coalesce(p_stage, 'other'));
end $$;
commit;
