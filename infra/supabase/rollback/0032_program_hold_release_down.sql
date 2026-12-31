-- 0032 되돌리기: 정리 함수를 0011 본문으로.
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
  if (select count(*) from public.cost_ledger where month = m and kind = 'settle' and basis = 'unsettled_fullcharge') >= holdn
     and not exists (select 1 from public.control_flags where key = 'hold:program' and active) then
    insert into public.control_flags (key, active, reason) values ('hold:program', true, format('이번 달 전액 정산 %s건 이상 — 정산 경로 점검', holdn))
    on conflict (key) do update set active = true, reason = excluded.reason, set_by = current_user, set_at = now();
    held := true;
  end if;
  return jsonb_build_object('released', nrel, 'fullcharged', nfull, 'program_hold_set', held);
end $$;
commit;
