-- 0025_ledger_check.sql — 로그에 남지 않는 원장 불일치를 정리 Lambda(reconciler)가 10분마다 세게 한다 (PM 70차 5절·71차 6절, 초안 — PM 승인 전 적용 금지)
-- 왜: 알람(lavcca-settle-fault)은 Lambda 로그만 본다. 원장 자체가 어긋난 것은 점검 SQL 을 사람이 돌려야 알 수 있었다.
-- 읽기만 한다. 기존 표·함수·행은 바꾸지 않는다. 0011 만 있으면 되고 0012~0024 와는 어느 쪽을 먼저 적용해도 된다. 되돌리기: rollback/0025_ledger_check_down.sql
-- 기간: 닫힌 예약은 최근 24시간에 닫힌 것만(고칠 수 없는 과거 행이 알람을 계속 켜 두지 않게, 지난 기간은 점검 SQL 로),
--       아직 열린 예약은 나이와 상관없이 모두 본다(돈이 묶여 있고, 닫으면 풀리는 상태라서).
begin;
create function public.lavcca_ledger_check() returns jsonb
language sql stable security definer set search_path = '' as $$
  with opened as (
    select r.created_at, j.status, greatest(r.created_at, coalesce(j.finished_at, r.created_at)) as idle_from
    from public.cost_ledger r left join public.jobs j on j.id = r.job_id
    where r.kind = 'reserve'
      and not exists (select 1 from public.cost_ledger x where x.job_id = r.job_id and x.seq = r.seq and x.kind = 'release')),
  closed as (
    select distinct job_id, seq from public.cost_ledger
    where kind in ('release', 'settle') and created_at > now() - interval '24 hours'),
  c as (
    select r.job_id, r.created_at as reserved_at, r.amount_usd,
           (select x.created_at from public.cost_ledger x where x.job_id = r.job_id and x.seq = r.seq and x.kind = 'release') as released_at,
           (select x.amount_usd from public.cost_ledger x where x.job_id = r.job_id and x.seq = r.seq and x.kind = 'settle') as settled_usd
    from closed join public.cost_ledger r on r.job_id = closed.job_id and r.seq = closed.seq and r.kind = 'reserve')
  select jsonb_build_object(
    -- 끝난 작업의 예약이 100분 넘게(sweep 은 95분에 닫는다), 또는 작업 상태와 상관없이 하루 넘게 열려 있다
    'open_too_long', (select count(*) from opened where created_at < now() - interval '24 hours'
                        or ((status is null or status not in ('uploading', 'queued', 'running')) and idle_from < now() - interval '100 minutes')),
    -- 워커가 실행된 증거(단계 기록)가 있는데 정산 없이 풀렸다. started_at 은 보지 않는다: 예산 확인에서 거부된 작업도 값이 있고 해제가 맞다
    'ran_not_settled', (select count(*) from c where released_at is not null and settled_usd is null
                          and exists (select 1 from public.job_steps s where s.job_id = c.job_id and s.created_at > c.reserved_at)),
    'settled_not_released', (select count(*) from c where settled_usd is not null and released_at is null),
    -- 정산 함수가 허용하는 초과(overrun_hold_ratio, 기본 1.2배)까지는 정상이다
    'settled_over_reserve', (select count(*) from c where settled_usd > amount_usd
                               * coalesce((select (params->>'overrun_hold_ratio')::numeric from public.estimate_params where active), 1.2)))
$$;
revoke execute on function public.lavcca_ledger_check() from public, anon, authenticated;
grant execute on function public.lavcca_ledger_check() to service_role;
commit;
