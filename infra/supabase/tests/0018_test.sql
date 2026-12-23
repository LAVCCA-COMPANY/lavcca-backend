-- 0018_test.sql — 공용 Proxy 함수·역할(결정적). 끝에서 ROLLBACK. 실행: supabase_admin(두 Proxy 역할로 SET ROLE 하려면 필요).
-- 끝까지 오면 마지막 SELECT 가 'PASS', 0. 동시 gate·정산 경합은 run_isolated_0018.sh 가 따로 본다.
begin;

create function pg_temp.code(j jsonb) returns text language sql as $$ select j->>'code' $$;
create function pg_temp.cid(n int) returns text language sql as $$ select '00000000-0000-4000-8000-' || lpad(n::text, 12, '0') $$;

-- 공용 작업 p1(시도 a1)과 Sandbox 작업 s1(시도 b1): 생성 → 제출(예약) → claim → bind
set local role service_role;
do $$ begin
  assert public.lavcca_create_internal_job('t18_p1', 'minkyu', 'uploads/t18_p1/a.mp4', 'a.mp4', false), 'p1 생성';
  assert pg_temp.code(public.lavcca_budget_submit('t18_p1', 'minkyu', null, 1)) = 'RESERVED', 'p1 예약';
  assert public.lavcca_create_sandbox_job('t18_s1', 'jihu', 'internal/jihu/t18_s1/a.mp4', 'a.mp4'), 's1 생성';
  assert pg_temp.code(public.lavcca_budget_submit('t18_s1', 'jihu', null, 1)) = 'RESERVED', 's1 예약';
end $$;
reset role;
update public.jobs set status = 'running', attempt_id = 'aaaaaaaa-0000-4000-8000-000000000181', started_at = now() where id = 't18_p1';
update public.jobs set status = 'running', attempt_id = 'bbbbbbbb-0000-4000-8000-000000000181', started_at = now() where id = 't18_s1';
set local role service_role;
do $$ begin
  assert pg_temp.code(public.lavcca_budget_bind('t18_p1', 'aaaaaaaa-0000-4000-8000-000000000181')) = 'BOUND', 'p1 bind';
  assert pg_temp.code(public.lavcca_budget_bind('t18_s1', 'bbbbbbbb-0000-4000-8000-000000000181')) = 'BOUND', 's1 bind';
  -- service_role 은 Proxy 함수를 못 부른다(정산만)
  begin perform public.lavcca_public_llm_gate('t18_p1', 'aaaaaaaa-0000-4000-8000-000000000181', pg_temp.cid(1), 'gemini-2.5-pro', 0.1, 'tier2');
    assert false, 'service_role gate';
  exception when insufficient_privilege then null; end;
end $$;
reset role;

-- ── 1. 공용 역할: 정상 흐름(authorize → gate → record → 상태·단계) ───────
set local role lavcca_llm_proxy_public;
do $$
declare a text := 'aaaaaaaa-0000-4000-8000-000000000181'; r jsonb;
begin
  r := public.lavcca_public_authorize('t18_p1', a, true, 0.01, 'tier2');
  assert pg_temp.code(r) = 'LIVE' and r->>'stage' = 'tier2', 'authorize LIVE: ' || r::text;
  assert (r->>'cap_usd')::numeric > 0, '공용 예약의 LLM 상한(0011 llm_cap_usd)';
  assert pg_temp.code(public.lavcca_public_authorize('t18_p1', a, false, null, null)) = 'LIVE', '소유 확인만';
  r := public.lavcca_public_llm_gate('t18_p1', a, pg_temp.cid(1), 'gemini-2.5-pro', 0.1, 'tier2');
  assert pg_temp.code(r) = 'GRANTED', 'gate: ' || r::text;
  assert pg_temp.code(public.lavcca_public_llm_gate('t18_p1', a, pg_temp.cid(1), 'gemini-2.5-pro', 0.1, 'tier2')) = 'DUPLICATE', '같은 call_id';
  assert pg_temp.code(public.lavcca_public_llm_record(pg_temp.cid(1), 'done', 0.02, 100, 50, '{}')) = 'RECORDED', 'record';
  assert pg_temp.code(public.lavcca_public_llm_record(pg_temp.cid(1), 'done', 0.05, 100, 50, '{}')) = 'ALREADY_RECORDED', 'record 멱등';
  -- 상한: 남은 몫보다 큰 호출은 거부(공용 예약엔 Sandbox 정책 사본이 없어 보호 몫 0, 상한 = 예약 LLM 몫)
  r := public.lavcca_public_llm_gate('t18_p1', a, pg_temp.cid(2), 'gemini-2.5-pro', 1.0, 'risk');
  assert (r->>'ok')::boolean or pg_temp.code(r) in ('LLM_BUDGET_EXCEEDED', 'LLM_BUDGET_BUSY'), 'gate 1.0';
  -- PM 73차 2절: 거부된 요청은 행도 예약도 남기지 않는다
  assert pg_temp.code(r) = 'LLM_BUDGET_EXCEEDED', 'gate 1.0 거부(행 0 은 아래에서 표를 읽을 수 있는 역할로 확인): ' || r::text;
  if (r->>'ok')::boolean then perform public.lavcca_public_llm_record(pg_temp.cid(2), 'failed', null, null, null, null); end if;
  assert public.lavcca_public_job_update('t18_p1', a, jsonb_build_object('report_prefix',
           's3://lavcca-dev-datalake/ai-output/t18_p1/attempts/' || a || '/')) = 1, 'report_prefix(ai-output)';
  begin perform public.lavcca_public_job_update('t18_p1', a, jsonb_build_object('report_prefix',
           's3://lavcca-dev-datalake/sandbox-output/minkyu/t18_p1/attempts/' || a || '/')); assert false, 'sandbox 폴더';
  exception when invalid_parameter_value then null; end;
  begin perform public.lavcca_public_job_update('t18_p1', a, '{"lane": "sandbox"}'); assert false, 'lane 열';
  exception when invalid_parameter_value then null; end;
  assert public.lavcca_public_add_steps('t18_p1', a, '[{"job_id": "t18_p1", "name": "probe", "sec": 1.5}]') = 1, 'steps';
end $$;
reset role;
do $$ begin
  assert (select count(*) || '/' || count(*) filter (where status = 'pending') from public.llm_calls where job_id = 't18_p1') = '1/0', '거부된 요청(cid 2)은 행도 진행 중 예약도 없음';
end $$;

-- ── 2. 교차 lane 차단 ─────────────────────────────────────────────
set local role lavcca_llm_proxy_public;
do $$
declare b text := 'bbbbbbbb-0000-4000-8000-000000000181';
begin
  -- 공용 함수로 Sandbox 작업: 작업이 없는 것과 같은 응답
  assert pg_temp.code(public.lavcca_public_authorize('t18_s1', b, true, 0.01, 'tier2')) = 'NOT_CURRENT_ATTEMPT', 'sandbox 작업 authorize';
  assert pg_temp.code(public.lavcca_public_llm_gate('t18_s1', b, pg_temp.cid(10), 'gemini-2.5-pro', 0.1, 'tier2')) = 'NOT_CURRENT_ATTEMPT', 'sandbox 작업 gate';
  assert public.lavcca_public_job_update('t18_s1', b, '{"status": "failed"}') = 0, 'sandbox 작업 update 0행';
  assert public.lavcca_public_add_steps('t18_s1', b, '[{"name": "x"}]') = 0, 'sandbox 작업 steps 0행';
  -- 공용 역할은 Sandbox 함수·0012 record·도우미를 못 부른다
  begin perform public.lavcca_llm_gate_v2('t18_s1', b, pg_temp.cid(11), 'gemini-2.5-pro', 0.1, 'tier2', null); assert false, 'gate_v2';
  exception when insufficient_privilege then null; end;
  begin perform public.lavcca_sandbox_job_update('t18_s1', b, '{"status": "failed"}'); assert false, 'sandbox_job_update';
  exception when insufficient_privilege then null; end;
  begin perform public.lavcca_llm_record(pg_temp.cid(1), 'done', 0, 0, 0, null); assert false, 'llm_record';
  exception when insufficient_privilege then null; end;
  begin perform public.lavcca_public_live('t18_p1', 'aaaaaaaa-0000-4000-8000-000000000181', false); assert false, 'live 도우미';
  exception when insufficient_privilege then null; end;
  begin perform public.lavcca_public_settle('t18_p1', 'aaaaaaaa-0000-4000-8000-000000000181', 1, null); assert false, 'proxy settle';
  exception when insufficient_privilege then null; end;
end $$;
reset role;
set local role lavcca_llm_proxy;
do $$
declare b text := 'bbbbbbbb-0000-4000-8000-000000000181';
begin
  -- Sandbox 역할: Sandbox 흐름 그대로, 공용 함수는 못 부름
  assert pg_temp.code(public.lavcca_llm_gate_v2('t18_s1', b, pg_temp.cid(20), 'gemini-2.5-pro', 0.1, 'tier2', null)) = 'GRANTED', 'sandbox gate';
  begin perform public.lavcca_public_llm_gate('t18_p1', 'aaaaaaaa-0000-4000-8000-000000000181', pg_temp.cid(21), 'gemini-2.5-pro', 0.1, 'tier2');
    assert false, 'sandbox 역할 → 공용 gate';
  exception when insufficient_privilege then null; end;
  begin perform public.lavcca_public_llm_record(pg_temp.cid(1), 'done', 0, 0, 0, null); assert false, 'sandbox 역할 → 공용 record';
  exception when insufficient_privilege then null; end;
  -- Sandbox 함수로 공용 작업: 0012 그대로 거부
  assert pg_temp.code(public.lavcca_llm_gate_v2('t18_p1', 'aaaaaaaa-0000-4000-8000-000000000181', pg_temp.cid(22), 'gemini-2.5-pro', 0.1, 'tier2', null))
         = 'NOT_CURRENT_ATTEMPT', 'sandbox gate → 공용 작업';
end $$;
reset role;
set local role lavcca_llm_proxy_public;
do $$ begin
  -- Sandbox 의 call_id 는 공용 record 로 못 닫는다(NOT_FOUND), 그 행은 pending 그대로
  assert pg_temp.code(public.lavcca_public_llm_record(pg_temp.cid(20), 'done', 0, 0, 0, null)) = 'NOT_FOUND', '공용 record → sandbox call';
end $$;
reset role;
do $$ begin
  assert (select status from public.llm_calls where call_id = pg_temp.cid(20)) = 'pending', 'sandbox 호출 그대로';
end $$;

-- ── 3. 중단·보류 ───────────────────────────────────────────────────
update public.control_flags set active = true where key = 'halt';
set local role lavcca_llm_proxy_public;
do $$ begin
  assert pg_temp.code(public.lavcca_public_llm_gate('t18_p1', 'aaaaaaaa-0000-4000-8000-000000000181', pg_temp.cid(3), 'gemini-2.5-pro', 0.01, 'tier2')) = 'HALTED', 'halt';
end $$;
reset role;
update public.control_flags set active = false where key = 'halt';

-- ── 4. 정산(service_role): LLM 몫 = 계량, 두 번째 정산 없음, 정산 뒤 토큰 무효 ──
set local role service_role;
do $$
declare a text := 'aaaaaaaa-0000-4000-8000-000000000181'; r jsonb; d jsonb; m numeric;
begin
  assert pg_temp.code(public.lavcca_public_settle('t18_s1', 'bbbbbbbb-0000-4000-8000-000000000181', 60, null)) = 'NOT_PUBLIC_JOB', 'sandbox 작업 공용 정산';
  r := public.lavcca_public_settle('t18_p1', a, 120, '{"source": "test"}');
  assert pg_temp.code(r) = 'SETTLED', '공용 정산: ' || r::text;
  select detail into d from public.cost_ledger where job_id = 't18_p1' and kind = 'settle';
  select sum(case status when 'done' then cost_usd else greatest(coalesce(cost_usd, 0), max_usd) end) into m
    from public.llm_calls where job_id = 't18_p1';
  assert (d->>'llm_usd')::numeric = m and (d->'event'->>'llm_meter')::boolean, '정산 LLM = 계량 합계 ' || d::text || ' / ' || m;
  assert pg_temp.code(public.lavcca_public_settle('t18_p1', a, 120, null)) <> 'SETTLED', '두 번째 정산 없음';
  assert (select count(*) from public.cost_ledger where job_id = 't18_p1' and kind = 'settle') = 1, '정산 1행';
  -- Sandbox 정산 함수로 공용 작업: 0012 그대로 거부
  assert pg_temp.code(public.lavcca_sandbox_settle('t18_p1', a, 1, null)) = 'NOT_SANDBOX_JOB', 'sandbox_settle → 공용';
end $$;
reset role;
set local role lavcca_llm_proxy_public;
do $$ declare a text := 'aaaaaaaa-0000-4000-8000-000000000181'; begin
  assert pg_temp.code(public.lavcca_public_llm_gate('t18_p1', a, pg_temp.cid(4), 'gemini-2.5-pro', 0.01, 'tier2')) = 'NO_BOUND_RESERVATION', '정산 뒤 gate';
  assert public.lavcca_public_job_update('t18_p1', a, '{"status": "ok"}') = 0, '정산 뒤 update 0행';
end $$;
reset role;

-- ── 5. 재시도: 새 시도(a2) = 새 예약, 옛 시도(a1) 토큰은 아무것도 못 함 ─────
update public.jobs set attempt_id = 'aaaaaaaa-0000-4000-8000-000000000182', started_at = now() where id = 't18_p1';
set local role service_role;
do $$ begin
  assert pg_temp.code(public.lavcca_budget_prepare_run('t18_p1', 'aaaaaaaa-0000-4000-8000-000000000182')) = 'RESERVED', '새 예약';
  assert pg_temp.code(public.lavcca_budget_bind('t18_p1', 'aaaaaaaa-0000-4000-8000-000000000182')) = 'BOUND', '새 bind';
end $$;
reset role;
set local role lavcca_llm_proxy_public;
do $$ begin
  assert pg_temp.code(public.lavcca_public_llm_gate('t18_p1', 'aaaaaaaa-0000-4000-8000-000000000181', pg_temp.cid(5), 'gemini-2.5-pro', 0.01, 'tier2'))
         = 'NOT_CURRENT_ATTEMPT', '옛 시도 gate';
  assert public.lavcca_public_job_update('t18_p1', 'aaaaaaaa-0000-4000-8000-000000000181', '{"status": "ok"}') = 0, '옛 시도 update';
  assert pg_temp.code(public.lavcca_public_llm_gate('t18_p1', 'aaaaaaaa-0000-4000-8000-000000000182', pg_temp.cid(6), 'gemini-2.5-pro', 0.01, 'tier2'))
         = 'GRANTED', '새 시도 gate';
  assert (public.lavcca_public_llm_gate('t18_p1', 'aaaaaaaa-0000-4000-8000-000000000182', pg_temp.cid(7), 'gemini-2.5-pro', 0.01, 'tier2')->>'seq')::int = 2,
         '새 시도는 2번 예약에 계량';
end $$;
reset role;
do $$ begin
  assert (select count(*) from public.llm_calls where job_id = 't18_p1' and seq = 2) = 2, '시도별 계량 분리';
  assert (select bool_and(stage = 'tier2' or stage = 'risk') from public.llm_calls where job_id = 't18_p1'), 'stage 기록';
end $$;

select 'PASS', 0;
rollback;
