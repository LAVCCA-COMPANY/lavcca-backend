-- 0032_program_hold_release.sql — PM 이 푼 프로그램 보류가 다음 정리 때 다시 걸리지 않게 한다 (N-039, 초안 — PM 승인 전 적용 금지)
-- 지금(0011): 정리 함수가 이번 달 전액 정산 건수만 본다. 원장은 지울 수 없어 건수가 줄지 않으므로, 3건이 쌓인 달에는 풀어도 10분 안에 다시 걸린다.
-- 바꾸는 것: 보류를 푼 적이 있으면 그 시각(control_flags.set_at) 뒤에 생긴 전액 정산만 센다. 그 밖은 0011 본문 그대로다. 테이블·행·권한 변경 없음.
-- 풀 때 set_at 을 now() 로 함께 바꿔야 한다(docs/COST_CONTROL_RUNBOOK.md 6절). 빠뜨리면 전처럼 다시 걸린다(막는 쪽).
-- 적용: 0011 뒤. 되돌리기: rollback/0032_program_hold_release_down.sql(0011 본문)
begin;
create or replace function public.lavcca_budget_sweep() returns jsonb
language plpgsql security definer set search_path = '' as $$
declare o record; p jsonb; grace integer; holdn integer; nrel integer := 0; nfull integer := 0; held boolean := false; m date;
begin
  perform pg_advisory_xact_lock(hashtextextended('lavcca_budget', 0));
  select params into p from public.estimate_params where active;
  grace := coalesce((p->>'settle_grace_sec')::integer, 5700);
  holdn := coalesce((p->>'fullcharge_hold_count')::integer, 3);
  for o in
    select r.job_id, r.seq, r.amount_usd, r.created_at, j.status, j.attempt_id::text as job_attempt, j.started_at,
           (select b.attempt_id from public.cost_ledger b where b.job_id = r.job_id and b.seq = r.seq and b.kind = 'bind') as bound,
           (select b.created_at from public.cost_ledger b where b.job_id = r.job_id and b.seq = r.seq and b.kind = 'bind') as bound_at
    from public.cost_ledger r left join public.jobs j on j.id = r.job_id
    where r.kind = 'reserve'
      and not exists (select 1 from public.cost_ledger x where x.job_id = r.job_id and x.seq = r.seq and x.kind = 'release')
    order by r.id
  loop
    if o.bound is null then
      if o.status is null or (o.status not in ('queued', 'running') and o.started_at is null) or o.status = 'uploading' then
        perform public.lavcca_budget_close_locked(o.job_id, o.seq, null, 'release', '{"reason": "sweep_never_ran"}');
        nrel := nrel + 1;
      elsif o.status not in ('queued', 'running') and o.created_at < now() - make_interval(secs => grace) then
        -- claim 은 있었는데 묶임이 없다(bind·정산 모두 유실 가능) → 보수적 전액
        perform public.lavcca_budget_close_locked(o.job_id, o.seq, o.amount_usd, 'unsettled_fullcharge', '{"reason": "sweep_claimed_unbound"}');
        nfull := nfull + 1;
      end if;
    elsif (o.status is distinct from 'running' or o.job_attempt is distinct from o.bound)
          and o.bound_at < now() - make_interval(secs => grace) then
      perform public.lavcca_budget_close_locked(o.job_id, o.seq, o.amount_usd, 'unsettled_fullcharge', '{"reason": "sweep_settle_missing"}');
      nfull := nfull + 1;
    end if;
  end loop;
  m := public.lavcca_budget_month(now());
  if (select count(*) from public.cost_ledger where month = m and kind = 'settle' and basis = 'unsettled_fullcharge'
        and created_at > coalesce((select set_at from public.control_flags where key = 'hold:program' and not active), '-infinity')) >= holdn
     and not exists (select 1 from public.control_flags where key = 'hold:program' and active) then
    insert into public.control_flags (key, active, reason) values ('hold:program', true, format('이번 달(해제한 뒤로) 전액 정산 %s건 이상 — 정산 경로 점검', holdn))
    on conflict (key) do update set active = true, reason = excluded.reason, set_by = current_user, set_at = now();
    held := true;
  end if;
  return jsonb_build_object('released', nrel, 'fullcharged', nfull, 'program_hold_set', held);
end $$;
commit;
