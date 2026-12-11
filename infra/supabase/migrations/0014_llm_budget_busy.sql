-- 0014_llm_budget_busy.sql — Sandbox LLM 예약: 일시 부족(BUSY)과 실제 소진(EXCEEDED) 구분 (P3-6 D8, PM 승인 전 적용 금지)
-- 왜: gate·authorize 의 spent 는 진행 중(pending) 호출을 최악값으로 더한다. 출력 상한 16384 × 2배 예약이면 호출 1건이 약 $0.25 라
--   동시 4건이 상한 $0.89433 을 넘고, 4번째 호출이 403(재시도 없음)으로 끝나 6분 넘는 영상의 전사가 실패했다(엔진 전사 동시 4).
-- 무엇: 상한을 넘을 때 "15분 안의 진행 중 예약이 끝나면 들어가는가"를 같은 잠금 안에서 보고, 그렇다면 LLM_BUDGET_BUSY.
--   그 밖(확정 사용액·오래된 pending 만으로 넘침)은 그대로 LLM_BUDGET_EXCEEDED. 상한·예약 배수·통과 조건은 바뀌지 않는다
--   (GRANTED 되는 경우는 0012 와 정확히 같다 — 거부 코드만 둘로 나뉜다). 응답에 pending_usd 추가.
-- 호환: 시그니처·반환형·권한 그대로. 옛 Proxy 는 BUSY 를 모르는 코드로 보고 403(지금과 같음). 새 Proxy + 옛 DB 도 지금과 같음.
-- 되돌리기: rollback/0014_llm_budget_busy_down.sql (0012 본문 복원)
begin;
do $$ begin
  if to_regprocedure('public.lavcca_llm_gate(text, text, text, text, numeric)') is null
     or to_regprocedure('public.lavcca_sandbox_authorize(text, text, boolean, numeric)') is null then
    raise exception '0014: 0012 가 먼저 적용돼 있어야 한다';
  end if;
end $$;

create or replace function public.lavcca_sandbox_authorize(p_job_id text, p_attempt_id text, p_llm boolean, p_min_usd numeric)
returns jsonb language plpgsql stable security definer set search_path = '' as $$
declare v jsonb; spent numeric; inflight integer; fresh numeric;
begin
  if p_job_id is null or p_job_id !~ '^[A-Za-z0-9_-]{1,64}$'
     or p_attempt_id is null or p_attempt_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
     or p_llm is null or (p_llm and (p_min_usd is null or p_min_usd < 0 or p_min_usd > 1)) then
    raise exception 'lavcca_sandbox_authorize: 잘못된 인자' using errcode = '22023';
  end if;
  v := public.lavcca_sandbox_live(p_job_id, p_attempt_id, p_llm);
  if not (v->>'ok')::boolean or not p_llm then return v; end if;
  select count(*) into inflight from public.llm_calls where job_id = p_job_id and seq = (v->>'seq')::smallint
    and status = 'pending' and created_at > now() - interval '15 minutes';
  if inflight >= 4 then return jsonb_build_object('ok', false, 'code', 'TOO_MANY_INFLIGHT'); end if;
  spent := public.lavcca_llm_spent(p_job_id, (v->>'seq')::smallint);
  if spent + p_min_usd > (v->>'cap_usd')::numeric then
    select coalesce(sum(max_usd), 0) into fresh from public.llm_calls where job_id = p_job_id and seq = (v->>'seq')::smallint
      and status = 'pending' and created_at > now() - interval '15 minutes';
    return jsonb_build_object('ok', false,
      'code', case when spent - fresh + p_min_usd <= (v->>'cap_usd')::numeric then 'LLM_BUDGET_BUSY' else 'LLM_BUDGET_EXCEEDED' end,
      'cap_usd', v->'cap_usd', 'spent_usd', spent, 'pending_usd', fresh);
  end if;
  return v || jsonb_build_object('spent_usd', spent);
end $$;

create or replace function public.lavcca_llm_gate(p_job_id text, p_attempt_id text, p_call_id text, p_model text, p_max_usd numeric)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare v jsonb; s smallint; cap numeric; spent numeric; inflight integer; fresh numeric;
        c_inflight constant integer := 4; c_stale constant interval := '15 minutes';
begin
  if p_job_id is null or p_job_id !~ '^[A-Za-z0-9_-]{1,64}$'
     or p_attempt_id is null or p_attempt_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
     or p_call_id is null or p_call_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
     or p_model is null or p_model !~ '^[a-z0-9][a-z0-9.-]{0,63}$'
     or p_max_usd is null or p_max_usd <= 0 or p_max_usd > 1 then
    raise exception 'lavcca_llm_gate: 잘못된 인자' using errcode = '22023';
  end if;
  perform pg_advisory_xact_lock(hashtextextended('lavcca_budget', 0));
  if exists (select 1 from public.llm_calls where call_id = p_call_id) then
    return jsonb_build_object('ok', false, 'code', 'DUPLICATE');
  end if;
  v := public.lavcca_sandbox_live(p_job_id, p_attempt_id, true);
  if not (v->>'ok')::boolean then return v; end if;
  s := (v->>'seq')::smallint;
  select count(*) into inflight from public.llm_calls
    where job_id = p_job_id and seq = s and status = 'pending' and created_at > now() - c_stale;
  if inflight >= c_inflight then
    return jsonb_build_object('ok', false, 'code', 'TOO_MANY_INFLIGHT');
  end if;
  cap := (v->>'cap_usd')::numeric;
  spent := public.lavcca_llm_spent(p_job_id, s);
  if cap is null or spent + p_max_usd > cap then
    -- 0014: 진행 중(15분 안) 예약이 끝나면 들어갈 몫이면 BUSY(일시 부족 — Proxy 가 기다렸다 다시), 아니면 EXCEEDED(실제 소진)
    select coalesce(sum(max_usd), 0) into fresh from public.llm_calls
      where job_id = p_job_id and seq = s and status = 'pending' and created_at > now() - c_stale;
    return jsonb_build_object('ok', false,
      'code', case when cap is not null and spent - fresh + p_max_usd <= cap then 'LLM_BUDGET_BUSY' else 'LLM_BUDGET_EXCEEDED' end,
      'cap_usd', cap, 'spent_usd', spent, 'pending_usd', fresh);
  end if;
  insert into public.llm_calls (call_id, job_id, attempt_id, seq, model, max_usd)
    values (p_call_id, p_job_id, p_attempt_id, s, p_model, p_max_usd);
  return jsonb_build_object('ok', true, 'code', 'GRANTED', 'seq', s, 'cap_usd', cap, 'spent_usd', spent + p_max_usd);
end $$;

-- 권한은 create or replace 가 그대로 둔다(0012 의 grant: lavcca_llm_proxy 만 execute). 확인:
do $$ begin
  if not has_function_privilege('lavcca_llm_proxy', 'public.lavcca_llm_gate(text, text, text, text, numeric)', 'execute')
     or has_function_privilege('anon', 'public.lavcca_llm_gate(text, text, text, text, numeric)', 'execute')
     or has_function_privilege('authenticated', 'public.lavcca_sandbox_authorize(text, text, boolean, numeric)', 'execute') then
    raise exception '0014: 권한이 0012 와 다르다';
  end if;
end $$;
commit;
