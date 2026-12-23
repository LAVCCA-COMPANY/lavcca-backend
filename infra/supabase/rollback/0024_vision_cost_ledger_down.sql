-- 0024 되돌리기: 예약 계산·정산 함수를 0011 본문으로, Vision 표 2개·함수 6개를 지운다. 1차 되돌리기는 정책 비활성이다.
-- Vision 호출 기록이 있으면 거부한다(비용 증적). 정책으로 이미 잡힌 예약은 옛 정산 함수가 상한 전액으로 정산한다(과소 기록 없음).
begin;
do $$ begin
  if exists (select 1 from public.vision_calls) then raise exception '0024 되돌리기: 호출 기록이 있음 — 정책 비활성으로 멈춘다'; end if;
  if exists (select 1 from public.vision_policy where active) then raise exception '0024 되돌리기: 정책을 먼저 끈다'; end if;
end $$;
create or replace function public.lavcca_budget_estimate(p_include_copyright boolean) returns jsonb
language plpgsql stable set search_path = '' as $$
declare p jsonb; k numeric; a numeric; b numeric; maxsec numeric; tol numeric; rate numeric; cap numeric; vis numeric; rnd numeric;
        llm numeric; fg numeric; v numeric; total numeric;
begin
  select params into p from public.estimate_params where active;
  if p is null then return null; end if;
  begin
    k := (p->>'k')::numeric; a := (p->>'llm_a')::numeric; b := (p->>'llm_b')::numeric;
    maxsec := (p->>'max_video_sec')::numeric; tol := (p->>'video_tolerance_sec')::numeric; rate := (p->>'fargate_usd_per_hour')::numeric;
    cap := (p->>'fargate_cap_sec')::numeric; vis := (p->>'vision_usd')::numeric; rnd := (p->>'round_to')::numeric;
  exception when others then return null;
  end;
  if k is null or a is null or b is null or maxsec is null or tol is null or rate is null or cap is null or vis is null or rnd is null
     or k < 1 or a < 0 or b < 0 or maxsec <= 0 or tol < 0 or tol > 10 or rate <= 0 or cap <= 0 or vis < 0 or rnd <= 0 then
    return null;
  end if;
  -- 워커는 max_video_sec + video_tolerance_sec(인코더 패딩, 1초)까지 받는다 → LLM 상한도 같은 길이로 잡는다(worker.py VIDEO_TOLERANCE_SEC 와 같아야 함)
  llm := k * (a + b * (maxsec + tol));
  fg := rate * cap / 3600;
  v := case when coalesce(p_include_copyright, true) then vis else 0 end;
  total := ceil((llm + fg + v) / rnd) * rnd;
  return jsonb_build_object('reserve_usd', total, 'llm_cap_usd', round(llm, 6), 'fargate_cap_usd', round(fg, 6), 'video_sec_basis', maxsec + tol,
                            'vision_usd', v, 'fargate_usd_per_hour', rate, 'params', p);
end $$;

create or replace function public.lavcca_budget_settle(p_job_id text, p_attempt_id text, p_fargate_sec integer, p_llm_usd numeric, p_detail jsonb)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare s smallint; r record; p jsonb; fg numeric; llm numeric; vis numeric; total numeric; maxsec integer; maxllm numeric;
        ratio numeric; overrun boolean;
begin
  if p_job_id is null or p_job_id !~ '^[A-Za-z0-9_-]{1,64}$'
     or p_attempt_id is null or p_attempt_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' then
    raise exception 'lavcca_budget_settle: 잘못된 인자' using errcode = '22023';
  end if;
  if p_detail is not null and pg_column_size(p_detail) > 2000 then
    raise exception 'lavcca_budget_settle: detail 이 너무 큼' using errcode = '22023';
  end if;
  perform pg_advisory_xact_lock(hashtextextended('lavcca_budget', 0));
  select seq into s from public.cost_ledger where attempt_id = p_attempt_id and kind = 'bind' and job_id = p_job_id;
  if s is null then   -- bind 가 유실됐으면 열린 미묶음 예약을 지금 묶는다
    select o.seq into s from public.lavcca_budget_open(p_job_id) o where o.bound_attempt is null;
    if s is null then return jsonb_build_object('ok', false, 'code', 'NO_RESERVATION'); end if;
    insert into public.cost_ledger (month, pool, bucket, principal_id, user_id, job_id, seq, attempt_id, kind, amount_usd, basis, detail)
      select month, pool, bucket, principal_id, user_id, job_id, seq, p_attempt_id, 'bind', 0, 'bind', '{"late": true}'::jsonb
      from public.cost_ledger where job_id = p_job_id and seq = s and kind = 'reserve';
  end if;
  if exists (select 1 from public.cost_ledger where job_id = p_job_id and seq = s and kind = 'settle') then
    return jsonb_build_object('ok', true, 'code', 'ALREADY_SETTLED', 'seq', s);
  end if;
  select * into r from public.cost_ledger where job_id = p_job_id and seq = s and kind = 'reserve';
  select params into p from public.estimate_params where active;
  maxsec := coalesce((p->>'max_fargate_sec')::integer, 86400);
  maxllm := coalesce((p->>'settle_llm_max_usd')::numeric, 20);
  if p_fargate_sec is null or p_fargate_sec < 0 or p_fargate_sec > maxsec
     or (p_llm_usd is not null and (p_llm_usd < 0 or p_llm_usd > maxllm)) then
    raise exception 'lavcca_budget_settle: 금액 범위 밖(fargate_sec %, llm %)', p_fargate_sec, p_llm_usd using errcode = '22003';
  end if;
  fg := round((r.detail->>'fargate_usd_per_hour')::numeric * p_fargate_sec / 3600, 6);
  llm := coalesce(p_llm_usd, (r.detail->>'llm_cap_usd')::numeric);
  vis := (r.detail->>'vision_usd')::numeric;
  total := fg + llm + vis;
  perform public.lavcca_budget_close_locked(p_job_id, s, total, 'settle_measured',
    jsonb_build_object('attempt_id', p_attempt_id, 'fargate_sec', p_fargate_sec, 'fargate_usd', fg, 'llm_usd', llm,
                       'llm_source', case when p_llm_usd is null then 'reserve_cap' else 'engine_estimate' end,
                       'vision_usd', vis, 'after_release', exists (select 1 from public.cost_ledger
                          where job_id = p_job_id and seq = s and kind = 'release'),
                       'event', coalesce(p_detail, '{}'::jsonb)));   -- 호출자 정보는 event 아래에만(계산 값을 덮지 못한다)
  ratio := coalesce((p->>'overrun_hold_ratio')::numeric, 1.2);
  overrun := total > r.amount_usd * ratio;
  if overrun then
    insert into public.control_flags (key, active, reason) values ('hold:bucket:' || r.bucket, true,
      format('정산 %s > 예약 %s × %s (job %s)', total, r.amount_usd, ratio, p_job_id))
    on conflict (key) do update set active = true, reason = excluded.reason, set_by = current_user, set_at = now();
  end if;
  return jsonb_build_object('ok', true, 'code', 'SETTLED', 'seq', s, 'settled_usd', total, 'reserved_usd', r.amount_usd,
                            'overrun_hold', overrun);
end $$;

drop function public.lavcca_public_vision_gate(text, text, text, text), public.lavcca_public_vision_record(text, text, integer),
  public.lavcca_vision_summary(text, smallint, jsonb);
drop table public.vision_calls, public.vision_policy;
drop function public.lavcca_vision_calls_guard(), public.lavcca_vision_policy_valid(jsonb), public.lavcca_vision_cap(jsonb);
commit;
