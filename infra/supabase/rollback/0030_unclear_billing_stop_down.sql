-- 0030 되돌리기: 세 함수를 0012·0018·0024 본문으로.
begin;
create or replace function public.lavcca_sandbox_live(p_job_id text, p_attempt_id text, p_llm boolean) returns jsonb
language plpgsql stable set search_path = '' as $$
declare o record; r record;
begin
  if p_llm and exists (select 1 from public.control_flags where key = 'halt' and active) then
    return jsonb_build_object('ok', false, 'code', 'HALTED');
  end if;
  if not exists (select 1 from public.jobs where id = p_job_id and lane = 'sandbox' and status = 'running'
                 and attempt_id::text = p_attempt_id) then
    return jsonb_build_object('ok', false, 'code', 'NOT_CURRENT_ATTEMPT');
  end if;
  select * into o from public.lavcca_budget_open(p_job_id);
  if not found or o.bound_attempt is distinct from p_attempt_id then
    return jsonb_build_object('ok', false, 'code', 'NO_BOUND_RESERVATION');
  end if;
  select * into r from public.cost_ledger where job_id = p_job_id and seq = o.seq and kind = 'reserve';
  if p_llm and exists (select 1 from public.control_flags where active and key in ('hold:program', 'hold:bucket:' || r.bucket)) then
    return jsonb_build_object('ok', false, 'code', 'BUDGET_HOLD', 'bucket', r.bucket);
  end if;
  return jsonb_build_object('ok', true, 'code', 'LIVE', 'seq', o.seq, 'cap_usd', (r.detail->>'llm_cap_usd')::numeric);
end $$;

create or replace function public.lavcca_public_live(p_job_id text, p_attempt_id text, p_llm boolean) returns jsonb
language plpgsql stable set search_path = '' as $$
declare o record; r record;
begin
  if p_llm and exists (select 1 from public.control_flags where key = 'halt' and active) then
    return jsonb_build_object('ok', false, 'code', 'HALTED');
  end if;
  if not exists (select 1 from public.jobs where id = p_job_id and lane = 'public' and status = 'running'
                 and attempt_id::text = p_attempt_id) then
    return jsonb_build_object('ok', false, 'code', 'NOT_CURRENT_ATTEMPT');
  end if;
  select * into o from public.lavcca_budget_open(p_job_id);
  if not found or o.bound_attempt is distinct from p_attempt_id then
    return jsonb_build_object('ok', false, 'code', 'NO_BOUND_RESERVATION');
  end if;
  select * into r from public.cost_ledger where job_id = p_job_id and seq = o.seq and kind = 'reserve';
  if p_llm and exists (select 1 from public.control_flags where active and key in ('hold:program', 'hold:bucket:' || r.bucket)) then
    return jsonb_build_object('ok', false, 'code', 'BUDGET_HOLD', 'bucket', r.bucket);
  end if;
  return jsonb_build_object('ok', true, 'code', 'LIVE', 'seq', o.seq, 'cap_usd', (r.detail->>'llm_cap_usd')::numeric);
end $$;

create or replace function public.lavcca_public_vision_gate(p_job_id text, p_attempt_id text, p_call_id text, p_kind text) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare v jsonb; s smallint; p jsonb; n integer; lim integer;
begin
  if p_job_id is null or p_job_id !~ '^[A-Za-z0-9_-]{1,64}$'
     or p_attempt_id is null or p_attempt_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
     or p_call_id is null or p_call_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
     or p_kind is null or p_kind not in ('logo', 'web') then
    raise exception 'lavcca_public_vision_gate: 잘못된 인자' using errcode = '22023';
  end if;
  perform pg_advisory_xact_lock(hashtextextended('lavcca_budget', 0));
  if exists (select 1 from public.vision_calls where call_id = p_call_id) then
    return jsonb_build_object('ok', false, 'code', 'DUPLICATE');
  end if;
  v := public.lavcca_public_live(p_job_id, p_attempt_id, true);   -- 중단·보류·현재 시도·묶인 예약
  if not (v->>'ok')::boolean then return v; end if;
  s := (v->>'seq')::smallint;
  select detail->'vision_params' into p from public.cost_ledger where job_id = p_job_id and seq = s and kind = 'reserve';
  if p is null or not (p->>'via_proxy')::boolean then
    return jsonb_build_object('ok', false, 'code', 'VISION_NOT_RESERVED');   -- 저작권 끈 작업, 정책 켜기 전 예약
  end if;
  lim := (p->>(p_kind || '_max'))::integer;
  select count(*) into n from public.vision_calls where job_id = p_job_id and seq = s and kind = p_kind;
  if n >= lim then
    return jsonb_build_object('ok', false, 'code', 'VISION_BUDGET_EXCEEDED', 'kind', p_kind, 'limit', lim);
  end if;
  insert into public.vision_calls (call_id, job_id, attempt_id, seq, kind, usd)
    values (p_call_id, p_job_id, p_attempt_id, s, p_kind,
            case p_kind when 'logo' then (p->>'logo_usd')::numeric else (p->>'web_usd')::numeric + (p->>'text_usd')::numeric end);
  return jsonb_build_object('ok', true, 'code', 'GRANTED', 'kind', p_kind, 'sent', n + 1, 'limit', lim);
end $$;
drop function public.lavcca_llm_unclear(text, text);
commit;
