-- 0015_replay.sql — 14건 실측 호출을 실제 gate_v2·record·정산 함수에 순서대로 다시 넣는다(호출마다 기록 뒤 다음 호출 — 순차). 끝에서 ROLLBACK.
-- 실행: psql -v fx="$(cat fixtures/sandbox_14jobs_20261215.json)" -v policy=on|off < 0015_replay.sql (supabase_admin)
-- 출력: 작업|길이|추정포함|상한|예약|통과수|거부(단계별)|계량합계|정산LLM|정산합계
begin;
update public.sandbox_llm_policy set active = (:'policy' = 'on') where version = 1;
create temp table fx as select (:'fx')::jsonb as d;
create temp table rp_out (job text, video_sec numeric, est boolean, cap numeric, reserve numeric, granted int, denied jsonb,
                          spent numeric, settled_llm numeric, settled_total numeric);
do $$
declare j jsonb; c jsonb; i int; k int := 0; r jsonb; jid text; att text; cid text; den jsonb; g int; res jsonb; st jsonb; cap numeric;
begin
  for j in select jsonb_array_elements(d->'jobs') from fx loop
    k := k + 1; jid := 'rp_' || (j->>'job'); att := 'ffffffff-0000-4000-8000-' || lpad(k::text, 12, '0');
    insert into public.jobs (id, owner_principal, status, input_key, input_name, include_copyright, lane)
      values (jid, 'jihu', 'uploading', 'internal/jihu/' || jid || '/a.mp4', 'a.mp4', false, 'sandbox');
    res := public.lavcca_budget_submit(jid, 'jihu', null, 1);
    if res->>'code' <> 'RESERVED' then raise exception 'reserve %: %', jid, res; end if;
    update public.jobs set status = 'running', attempt_id = att::uuid, started_at = now() where id = jid;
    perform public.lavcca_budget_bind(jid, att);
    perform public.lavcca_sandbox_set_video_sec(jid, att, (j->>'video_sec')::numeric);
    den := '{}'; g := 0; i := 0; cap := null;
    for c in select jsonb_array_elements(j->'calls') loop
      i := i + 1; cid := '00000000-0000-4000-8' || lpad(k::text, 3, '0') || '-' || lpad(i::text, 12, '0');
      r := public.lavcca_llm_gate_v2(jid, att, cid, 'gemini-3.8-flash', (c->>1)::numeric, c->>0);
      if r->>'code' = 'GRANTED' then
        g := g + 1; cap := coalesce(cap, (r->>'cap_usd')::numeric);
        perform public.lavcca_llm_record(cid, 'done', (c->>2)::numeric, 1, 1, null);
      else
        if r->>'code' not in ('LLM_BUDGET_EXCEEDED', 'LLM_BUDGET_BUSY') then raise exception 'gate %: %', jid, r; end if;
        den := jsonb_set(den, array[c->>0], to_jsonb(coalesce((den->>(c->>0))::int, 0) + 1));
      end if;
    end loop;
    st := public.lavcca_sandbox_settle(jid, att, 3600, null);
    insert into rp_out values (j->>'job', (j->>'video_sec')::numeric, exists (select 1 from jsonb_array_elements(j->'calls') e where e->>3 = 'est'),
      cap, (res->>'reserved_usd')::numeric, g, den, public.lavcca_llm_spent(jid, 1::smallint), (st->>'llm_meter_usd')::numeric,
      (select amount_usd from public.cost_ledger where job_id = jid and kind = 'settle'));
  end loop;
end $$;
select job, video_sec, est, cap, reserve, granted, denied, round(spent, 6), round(settled_llm, 6), round(settled_total, 6) from rp_out order by video_sec, job;
rollback;
