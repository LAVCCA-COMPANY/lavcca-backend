-- 0027_jobs_launch_attempt.sql — 태스크 시작 요청을 보낸 시도를 작업 행에 남긴다 (PM 84차 5절, 후보 — PM 승인 전 적용 금지)
-- 지금: 떴다는 증거(jobs.error 문구, 원장의 묶음)가 모두 사라지면 lavcca_budget_release 가 실제 비용이 걸린 예약을 비용 없이 푼다.
-- 0011 만 있으면 된다(0025·0026 과 무관). 옛 행(null)은 지금과 같다. 이 파일만 먼저 적용해도 동작은 같다(dispatcher 가 쓰기 전에는 늘 null).
-- 배포 순서: 이 파일 → dispatcher. 되돌릴 때는 거꾸로. 되돌리기: rollback/0027_jobs_launch_attempt_down.sql
begin;
alter table public.jobs add column launch_attempt_id uuid;
comment on column public.jobs.launch_attempt_id is 'RunTask 요청을 보낸 시도. dispatcher 가 요청 직전에 쓰고, 확실히 거부되면 비운다';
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
  -- 띄우기 요청을 보낸 시도가 원장에 묶이지 않았다 = 태스크가 떴을 수 있다 → 비용 없이 풀지 않는다(sweep 이 유예 뒤 전액으로 닫는다)
  if exists (select 1 from public.jobs j where j.id = p_job_id and j.launch_attempt_id is not null and not exists (
               select 1 from public.cost_ledger b where b.job_id = j.id and b.kind = 'bind' and b.attempt_id::text = j.launch_attempt_id::text)) then
    return jsonb_build_object('ok', false, 'code', 'MAY_HAVE_LAUNCHED');
  end if;
  perform public.lavcca_budget_close_locked(p_job_id, o.seq, null, 'release',
                                            jsonb_build_object('reason', left(coalesce(p_reason, 'release'), 200)));
  return jsonb_build_object('ok', true, 'code', 'RELEASED', 'seq', o.seq);
end $$;
-- 83차: 재실행이 앞 시도의 띄움 기록을 덮어쓰지 않게 실행 준비가 먼저 정리한다
create or replace function public.lavcca_budget_prepare_run(p_job_id text, p_attempt_id text) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare o record; b text; est jsonb; launched text;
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
    -- 앞 시도가 띄우기 요청을 보냈는데 묶이지 않았다 = 그 태스크의 비용이 이 예약에 걸려 있을 수 있다 → 물려받지 않는다(아래에서 전액 정산)
    select j.launch_attempt_id::text into launched from public.jobs j where j.id = p_job_id;
    if launched is not null and launched <> p_attempt_id and o.bound_attempt is null then
      o.bound_attempt := launched;
    end if;
    if o.bound_attempt is null or o.bound_attempt = p_attempt_id then
      return jsonb_build_object('ok', true, 'code', 'RESERVED', 'seq', o.seq, 'reused', true);
    end if;
    -- 다른 시도에 묶인 채 열린 예약: 그 시도의 태스크가 떴는지 알 수 없다 → 해제하지 않고 전액 정산(보수적)
    perform public.lavcca_budget_close_locked(p_job_id, o.seq, o.amount_usd, 'unsettled_fullcharge',
                                              jsonb_build_object('reason', 'superseded', 'superseded_by', p_attempt_id));
  end if;
  update public.jobs set launch_attempt_id = null where id = p_job_id and launch_attempt_id is not null;   -- 남은 값은 늘 지금 열린 예약의 것
  return public.lavcca_budget_reserve_locked(p_job_id, null);
end $$;
commit;
