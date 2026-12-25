-- 0027 되돌리기: 함수 두 개를 0011 본문으로. 칸과 값은 증거라 남긴다(남아 있어도 아무도 읽지 않는다). dispatcher 를 먼저 되돌린다.
begin;
create or replace function public.lavcca_budget_release(p_job_id text, p_reason text) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare o record;
begin
  if p_job_id is null or p_job_id !~ '^[A-Za-z0-9_-]{1,64}$' then
    raise exception 'lavcca_budget_release: 잘못된 인자' using errcode = '22023';
  end if;
  perform pg_advisory_xact_lock(hashtextextended('lavcca_budget', 0));
  select * into o from public.lavcca_budget_open(p_job_id);
  if not found then return jsonb_build_object('ok', true, 'code', 'NO_OPEN_RESERVATION'); end if;
  if o.bound_attempt is not null then return jsonb_build_object('ok', false, 'code', 'BOUND'); end if;
  if exists (select 1 from public.jobs where id = p_job_id and status in ('queued', 'running')) then
    return jsonb_build_object('ok', false, 'code', 'JOB_ACTIVE');
  end if;
  perform public.lavcca_budget_close_locked(p_job_id, o.seq, null, 'release',
                                            jsonb_build_object('reason', left(coalesce(p_reason, 'release'), 200)));
  return jsonb_build_object('ok', true, 'code', 'RELEASED', 'seq', o.seq);
end $$;
-- 83차: 실행 준비 함수도 원래 정의로
create or replace function public.lavcca_budget_prepare_run(p_job_id text, p_attempt_id text) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare o record; b text; est jsonb;
begin
  if p_job_id is null or p_job_id !~ '^[A-Za-z0-9_-]{1,64}$'
     or p_attempt_id is null or p_attempt_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' then
    raise exception 'lavcca_budget_prepare_run: 잘못된 인자' using errcode = '22023';
  end if;
  perform pg_advisory_xact_lock(hashtextextended('lavcca_budget', 0));
  if not exists (select 1 from public.jobs where id = p_job_id and status = 'running' and attempt_id::text = p_attempt_id) then
    return jsonb_build_object('ok', false, 'code', 'NOT_CURRENT_ATTEMPT');
  end if;
  if exists (select 1 from public.control_flags where key = 'halt' and active) then
    return jsonb_build_object('ok', false, 'code', 'HALTED');
  end if;
  select * into o from public.lavcca_budget_open(p_job_id);
  if found then
    select bucket into b from public.cost_ledger where job_id = p_job_id and seq = o.seq and kind = 'reserve';
    if exists (select 1 from public.control_flags where active and key in ('hold:program', 'hold:bucket:' || b)) then
      return jsonb_build_object('ok', false, 'code', 'BUDGET_HOLD', 'bucket', b);
    end if;
    if o.bound_attempt is null or o.bound_attempt = p_attempt_id then
      return jsonb_build_object('ok', true, 'code', 'RESERVED', 'seq', o.seq, 'reused', true);
    end if;
    -- 다른 시도에 묶인 채 열린 예약: 그 시도의 태스크가 떴는지 알 수 없다 → 해제하지 않고 전액 정산(보수적)
    perform public.lavcca_budget_close_locked(p_job_id, o.seq, o.amount_usd, 'unsettled_fullcharge',
                                              jsonb_build_object('reason', 'superseded', 'superseded_by', p_attempt_id));
  end if;
  return public.lavcca_budget_reserve_locked(p_job_id, null);
end $$;
commit;
