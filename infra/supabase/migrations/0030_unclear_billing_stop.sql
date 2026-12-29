-- 0030_unclear_billing_stop.sql — 과금을 모르는 호출이 있는 작업의 새 유료 요청을 DB 에서도 막는다 (PM 95차 C44·C50, 초안 — PM 승인 전 적용 금지)
-- 지금: 중단 상태는 워커 옆 signer 의 기억에만 있다. 워커가 죽고 같은 작업이 다시 돌면 사라져, 앞 시도의 응답 유실 뒤에도 새 유료 요청이 나간다.
-- 바꾸는 것: 보내기 전 확인이 이 작업의 모든 시도를 본다.
--   LLM·임베딩 응답 유실(failed, 또는 앞 시도에서 결과를 못 적은 pending) → 모든 유료 요청 거절 BILLING_UNCLEAR(scope job)
--   Vision 응답 유실                                                      → Vision 만 거절(scope copyright). LLM 은 예산 확인을 거쳐 계속
--   이미 보낸 요청의 기록·정산·상태 기록은 그대로다. 답을 받았지만 토큰 수가 없던 호출(http 200)은 응답 유실이 아니다.
-- 켜는 때: 한 번만 보내는 신규 엔진과 함께. 스스로 다시 보내던 옛 엔진(v2.4.2)은 첫 503 뒤에 나머지 판정이 모두 거절된다.
-- 0018·0024 뒤에 적용한다. 되돌리기: rollback/0030_unclear_billing_stop_down.sql
begin;
do $$
begin
  if to_regclass('public.vision_calls') is null then   -- 이 파일이 lavcca_public_vision_gate 를 먼저 만들면 0024 가 실패한다
    raise exception '0030: 0024 먼저(vision_calls 없음)';
  end if;
end $$;
create function public.lavcca_llm_unclear(p_job_id text, p_attempt_id text) returns boolean
language sql stable set search_path = '' as $$
  select exists (select 1 from public.llm_calls where job_id = p_job_id
                 and (status = 'failed' and detail->>'http' is distinct from '200' or status = 'pending' and attempt_id <> p_attempt_id))
$$;
revoke execute on function public.lavcca_llm_unclear(text, text) from public, anon, authenticated, service_role;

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
  if p_llm and public.lavcca_llm_unclear(p_job_id, p_attempt_id) then
    return jsonb_build_object('ok', false, 'code', 'BILLING_UNCLEAR', 'scope', 'job');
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
  if p_llm and public.lavcca_llm_unclear(p_job_id, p_attempt_id) then
    return jsonb_build_object('ok', false, 'code', 'BILLING_UNCLEAR', 'scope', 'job');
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
  if exists (select 1 from public.vision_calls where job_id = p_job_id
             and (status = 'failed' and http is distinct from 200 or status = 'pending' and attempt_id <> p_attempt_id)) then
    return jsonb_build_object('ok', false, 'code', 'BILLING_UNCLEAR', 'scope', 'copyright');   -- 그림 하나의 오류(200)는 답을 받은 것이다
  end if;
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
commit;
