-- 0031_llm_genre_reserve_scope.sql — 장르 몫을 실제로 장르 판정을 할 작업에만, 전사를 뺀 단계에만 남긴다 (PM 99차 C20·C21, 초안 — PM 승인 전 적용 금지)
-- 지금(0029): 장르를 직접 고른 작업과 전사 단계에서도 0.04달러를 남겨, 상한에 가까운 작업이 그만큼 일찍 거절되거나 기다린다.
-- 바꾸는 것: 남기는 조건 두 가지뿐이다. 금액 0.04, 위험 판정 몫, 전체 상한은 그대로다. 테이블·행·권한 변경 없음.
-- 적용: 0013·0026 뒤. 0029 가 있어도 없어도 된다(같은 함수를 통째로 바꾼다). 이지후 제출본 0027 과는 함께 쓰지 않는다.
-- 되돌리기: 0029 가 적용된 곳 → rollback/0031_llm_genre_reserve_scope_down.sql(0029 본문), 아닌 곳 → rollback/0029_llm_genre_reserve_down.sql(0026 본문)
begin;
do $$
begin
  if not exists (select 1 from pg_attribute where attrelid = 'public.jobs'::regclass and attname = 'risk_genre' and not attisdropped) then
    raise exception '0031: 0013 먼저(jobs.risk_genre 없음)';
  end if;
  if exists (select 1 from public.sandbox_llm_policy where params ? 'genre_reserve_usd') then
    raise exception '0031: 정책에 genre_reserve_usd 가 있다(0027 제출본) — 함께 쓰지 않는다';
  end if;
end $$;
create or replace function public.lavcca_llm_budget_check(p_job_id text, p_attempt_id text, p_seq smallint, p_reserved numeric,
                                               p_usd numeric, p_stage text) returns jsonb
language plpgsql stable set search_path = '' as $$
declare pol jsonb; cap numeric; spent numeric; fresh numeric; risk_used numeric; risk_fresh numeric; risk_n integer;
        risk_maxres numeric; risk_maxcost numeric; declared integer; n_need integer; n_left integer; hold numeric; hold_opt numeric;
        genre_n integer; genre_due boolean; genre_usd constant numeric := 0.04;   -- shortcut: 단가 1.5/7.5·출력 1,024(예약 2배) 기준 최댓값, 단가나 장르 질문 길이가 바뀌면 다시 계산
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
  -- 장르 판정은 위험 판정의 라벨을 정하는 필수 앞 단계다. 앞으로 부를 작업(장르를 고르지 않음·auto)에서만 그 몫까지 남긴다
  -- 전사는 빼도 보통 장르 몫이 남는다: 저장된 14건에서 전사 1건의 예약(최악값 약 0.25)이 실비(약 0.015)보다 훨씬 크다
  -- shortcut: 전사 실비 합이 (상한 - 위험 몫)에 가까우면 장르가 거절돼 미판정으로 끝난다. 그런 작업이 실제로 나오면 전사에도 몫을 남긴다
  select coalesce(j.risk_genre, 'auto') = 'auto' into genre_due from public.jobs j where j.id = p_job_id;
  if hold + hold_opt > 0 and p_stage not in ('genre', 'transcribe') and genre_due and genre_n = 0 and risk_n = 0 then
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
