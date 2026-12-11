-- 0014 되돌리기: gate·authorize 를 0012 본문으로(BUSY 없음). 권한은 그대로.
begin;
create or replace function public.lavcca_sandbox_authorize(p_job_id text, p_attempt_id text, p_llm boolean, p_min_usd numeric)
returns jsonb language plpgsql stable security definer set search_path = '' as $$
declare v jsonb; spent numeric; inflight integer;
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
    return jsonb_build_object('ok', false, 'code', 'LLM_BUDGET_EXCEEDED', 'cap_usd', v->'cap_usd', 'spent_usd', spent);
  end if;
  return v || jsonb_build_object('spent_usd', spent);
end $$;

create or replace function public.lavcca_llm_gate(p_job_id text, p_attempt_id text, p_call_id text, p_model text, p_max_usd numeric)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare v jsonb; s smallint; cap numeric; spent numeric; inflight integer;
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
    return jsonb_build_object('ok', false, 'code', 'LLM_BUDGET_EXCEEDED', 'cap_usd', cap, 'spent_usd', spent);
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
