-- 0015 되돌리기: gate·authorize 를 0014 본문으로, Sandbox 예약을 0011 본문으로, llm_calls 가드를 0012 본문으로 되돌리고 0015 객체를 지운다.
-- 지워지는 것: 정책 표, 영상 길이 표, risk 호출 수 신고 표, llm_calls.stage 열(단계 표시만 — 금액·상태·토큰은 그대로). 이미 1.50 으로 잡힌 열린 예약은 그 금액대로 정산된다.
-- 1차 되돌리기는 이 파일이 아니라 정책 비활성(update public.sandbox_llm_policy set active = false)이다.
begin;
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

create or replace function public.lavcca_budget_reserve_locked(p_job_id text, p_attempt_id text) returns jsonb
language plpgsql set search_path = '' as $$
declare j record; b record; pl record; est jsonb; amt numeric; m date; s smallint; lim numeric; prog numeric;
begin
  select id, owner_principal, user_id, include_copyright into j from public.jobs where id = p_job_id;
  if not found then return jsonb_build_object('ok', false, 'code', 'JOB_NOT_FOUND'); end if;
  if exists (select 1 from public.control_flags where key = 'halt' and active) then
    return jsonb_build_object('ok', false, 'code', 'HALTED');
  end if;
  if j.owner_principal is not null then
    select bb.* into b from public.principal_budget pb
      join public.internal_principals ip on ip.principal_id = pb.principal_id and ip.active
      join public.budget_buckets bb on bb.bucket = pb.bucket
      where pb.principal_id = j.owner_principal;
  else
    select * into b from public.budget_buckets where bucket = 'customer_beta';   -- shortcut: 고객 전체 1버킷, 고객별 한도가 필요해지면 대응 테이블 추가
  end if;
  if b.bucket is null or not b.reservable then
    return jsonb_build_object('ok', false, 'code', 'BUDGET_UNAVAILABLE', 'reason', 'no reservable bucket');
  end if;
  select * into pl from public.budget_pools where pool = b.pool;
  select cap_usd into prog from public.budget_program;
  if pl.pool is null or prog is null then
    return jsonb_build_object('ok', false, 'code', 'BUDGET_UNAVAILABLE', 'reason', 'pool/program missing');
  end if;
  if exists (select 1 from public.control_flags where active and key in ('hold:program', 'hold:bucket:' || b.bucket)) then
    return jsonb_build_object('ok', false, 'code', 'BUDGET_HOLD', 'bucket', b.bucket);
  end if;
  est := public.lavcca_budget_estimate(j.include_copyright);
  if est is null then return jsonb_build_object('ok', false, 'code', 'BUDGET_UNAVAILABLE', 'reason', 'no estimate params'); end if;
  amt := (est->>'reserve_usd')::numeric;
  m := public.lavcca_budget_month(now());
  if public.lavcca_budget_used(m, b.bucket, null, false) + amt > b.default_limit_usd then
    return jsonb_build_object('ok', false, 'code', 'BUDGET_EXCEEDED', 'scope', 'bucket', 'bucket', b.bucket);
  end if;
  if public.lavcca_budget_used(m, null, pl.pool, false) + amt > pl.default_limit_usd then
    return jsonb_build_object('ok', false, 'code', 'BUDGET_EXCEEDED', 'scope', 'pool', 'bucket', b.bucket);
  end if;
  if pl.counts_toward_program and public.lavcca_budget_used(m, null, null, true) + amt > prog then
    return jsonb_build_object('ok', false, 'code', 'BUDGET_EXCEEDED', 'scope', 'program', 'bucket', b.bucket);
  end if;
  select coalesce(max(seq), 0) + 1 into s from public.cost_ledger where job_id = p_job_id and kind = 'reserve';
  if s > 5 then return jsonb_build_object('ok', false, 'code', 'BUDGET_UNAVAILABLE', 'reason', 'too many reservations'); end if;
  insert into public.cost_ledger (month, pool, bucket, principal_id, user_id, job_id, seq, kind, amount_usd, basis, detail)
    values (m, b.pool, b.bucket, j.owner_principal, j.user_id, p_job_id, s, 'reserve', amt, 'estimate_reserve',
            est - 'params' || jsonb_build_object('include_copyright', coalesce(j.include_copyright, true)));
  if p_attempt_id is not null then
    insert into public.cost_ledger (month, pool, bucket, principal_id, user_id, job_id, seq, attempt_id, kind, amount_usd, basis)
      values (m, b.pool, b.bucket, j.owner_principal, j.user_id, p_job_id, s, p_attempt_id, 'bind', 0, 'bind');
  end if;
  return jsonb_build_object('ok', true, 'code', 'RESERVED', 'seq', s, 'reserved_usd', amt, 'bucket', b.bucket, 'month', m);
end $$;

create or replace function public.lavcca_llm_calls_guard() returns trigger language plpgsql set search_path = '' as $$
begin
  if tg_op <> 'UPDATE' or old.status <> 'pending' or new.status = 'pending'
     or (new.call_id, new.job_id, new.attempt_id, new.seq, new.model, new.max_usd, new.created_at)
        is distinct from (old.call_id, old.job_id, old.attempt_id, old.seq, old.model, old.max_usd, old.created_at) then
    raise exception 'llm_calls: pending → done|failed 한 번만(% 불가)', tg_op using errcode = '55000';
  end if;
  return new;
end $$;

drop function public.lavcca_sandbox_set_video_sec(text, text, numeric);
drop function public.lavcca_llm_gate_v2(text, text, text, text, numeric, text, integer);
drop function public.lavcca_sandbox_authorize_v2(text, text, boolean, numeric, text);
drop function public.lavcca_llm_budget_check(text, text, smallint, numeric, numeric, text);
drop function public.lavcca_sandbox_llm_cap(text, text, numeric, jsonb);
drop function public.lavcca_sandbox_estimate(jsonb);
drop function public.lavcca_llm_stage(text);
drop function public.lavcca_sandbox_llm_policy();
drop table public.sandbox_job_video;
drop table public.sandbox_job_plan;
drop table public.sandbox_llm_policy;
drop function public.lavcca_sandbox_policy_valid(jsonb);
alter table public.llm_calls drop column stage;
commit;
