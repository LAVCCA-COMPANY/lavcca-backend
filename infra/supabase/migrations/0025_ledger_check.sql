-- 0025_ledger_check.sql — 로그에 남지 않는 원장 불일치를 정리 Lambda(reconciler)가 10분마다 세게 한다 (PM 70차 5절, 초안 — PM 승인 전 적용 금지)
-- 왜: 알람(lavcca-settle-fault)은 Lambda 로그만 본다. 원장 자체가 어긋난 것은 점검 SQL 을 사람이 돌려야 알 수 있었다.
-- 읽기만 한다. 기존 표·함수·행은 바꾸지 않는다. 0011 만 있으면 된다. 되돌리기: rollback/0025_ledger_check_down.sql
-- shortcut: 최근 24시간에 생긴 것만 센다(고쳐지지 않는 과거 행이 알람을 계속 켜 두지 않게), 지난 기간은 점검 SQL 로 본다
begin;
create function public.lavcca_ledger_check() returns jsonb
language sql stable security definer set search_path = '' as $$
  with r as (
    select l.job_id, l.seq, l.amount_usd, l.created_at as reserved_at, j.status,
           coalesce(j.finished_at, l.created_at) as ended_at,
           (select max(x.created_at) from public.cost_ledger x where x.job_id = l.job_id and x.seq = l.seq and x.kind = 'release') as released_at,
           (select max(x.created_at) from public.cost_ledger x where x.job_id = l.job_id and x.seq = l.seq and x.kind = 'settle') as settled_at,
           (select sum(x.amount_usd) from public.cost_ledger x where x.job_id = l.job_id and x.seq = l.seq and x.kind = 'settle') as settled_usd
    from public.cost_ledger l left join public.jobs j on j.id = l.job_id
    where l.kind = 'reserve')
  select jsonb_build_object(
    -- 끝난 작업의 예약이 100분 넘게 열려 있다(sweep 은 95분에 닫는다 → sweep 이 돌지 않거나 닫지 못한다)
    'open_too_long', count(*) filter (where released_at is null and (status is null or status not in ('uploading', 'queued', 'running'))
                       and greatest(reserved_at, ended_at) between now() - interval '24 hours' and now() - interval '100 minutes'),
    -- 워커가 실행된 증거(단계 기록)가 있는데 정산 없이 풀렸다. started_at 은 보지 않는다: 예산 확인에서 거부된 작업도 값이 있고 해제가 맞다
    'ran_not_settled', count(*) filter (where released_at > now() - interval '24 hours' and settled_at is null
                         and exists (select 1 from public.job_steps s where s.job_id = r.job_id and s.created_at > r.reserved_at)),
    'settled_not_released', count(*) filter (where settled_at > now() - interval '24 hours' and released_at is null),
    'settled_over_reserve', count(*) filter (where settled_at > now() - interval '24 hours' and settled_usd > amount_usd))
  from r
$$;
revoke execute on function public.lavcca_ledger_check() from public, anon, authenticated;
grant execute on function public.lavcca_ledger_check() to service_role;
commit;
