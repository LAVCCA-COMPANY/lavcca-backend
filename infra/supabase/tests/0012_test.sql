-- 0012_test.sql — Sandbox 작업 구분·LLM 계량·Proxy 전용 역할의 DB 동작(결정적). 끝에서 ROLLBACK.
-- 실행: supabase_admin 으로 파일 전체(psql -v ON_ERROR_STOP=1) — lavcca_llm_proxy 로 SET ROLE 하려면 필요(운영 postgres 는 그 역할의 소속이 아니다).
-- 끝까지 오면 마지막 SELECT 가 'PASS', 0. 동시 gate·정산×gate 경합은 run_isolated_0012.sh 가 따로 본다.
begin;

insert into auth.users (id, aud, role, email) values
  ('00000000-0000-4000-8000-000000012a00', 'authenticated', 'authenticated', 't12-a@test.invalid');

create function pg_temp.code(j jsonb) returns text language sql as $$ select j->>'code' $$;
create function pg_temp.run(p_id text, p_attempt text) returns void language sql as $$   -- dispatcher 의 claim 흉내
  update public.jobs set status = 'running', attempt_id = p_attempt::uuid, started_at = now() where id = p_id
$$;
create function pg_temp.cid(n int) returns text language sql as $$   -- 시험용 call_id
  select '00000000-0000-4000-8000-' || lpad(n::text, 12, '0')
$$;

-- ── 1. 작업 구분: 기존 행은 public, 고객 작업은 sandbox 불가 ─────────
do $$
begin
  assert not exists (select 1 from public.jobs where lane <> 'public'), '기존 행 전부 public';
  begin
    insert into public.jobs (id, user_id, status, input_key, lane)
      values ('t12_cust', '00000000-0000-4000-8000-000000012a00', 'uploading', 'uploads/t12_cust/a.mp4', 'sandbox');
    assert false, '고객 sandbox 작업';
  exception when check_violation then null; end;
  begin
    insert into public.jobs (id, owner_principal, status, input_key, lane) values ('t12_bad', 'jihu', 'uploading', 'k', 'other');
    assert false, 'lane 값';
  exception when check_violation then null; end;
end $$;

-- ── 2. 일일 한도: 공용 3 + Sandbox 3 따로, Sandbox 는 허용 팀원만·저작권 끔 ──
savepoint s2;
set local role service_role;
do $$
declare i int;
begin
  for i in 1..3 loop
    assert public.lavcca_create_internal_job('t12_pub' || i, 'jihu', 'uploads/t12_pub' || i || '/a.mp4', 'a.mp4', true), 'jihu 공용 ' || i;
  end loop;
  assert not public.lavcca_create_internal_job('t12_pub4', 'jihu', 'uploads/t12_pub4/a.mp4', 'a.mp4', true), '공용 4건째 false';
  for i in 1..3 loop
    assert public.lavcca_create_sandbox_job('t12_sb' || i, 'jihu', 'internal/jihu/t12_sb' || i || '/a.mp4', 'a.mp4'), 'jihu sandbox ' || i;
  end loop;
  assert not public.lavcca_create_sandbox_job('t12_sb4', 'jihu', 'internal/jihu/t12_sb4/a.mp4', 'a.mp4'), 'sandbox 4건째 false';
  assert (select bool_and(lane = 'sandbox' and include_copyright = false and status = 'uploading') from public.jobs where id like 't12\_sb%'),
         'sandbox 작업: lane·저작권 끔·uploading';
  assert (select bool_and(lane = 'public') from public.jobs where id like 't12\_pub%'), '공용 작업은 public';
  begin perform public.lavcca_create_sandbox_job('t12_g1', 'gyuntak', 'internal/gyuntak/t12_g1/a.mp4', 'a.mp4'); assert false, 'gyuntak';
  exception when insufficient_privilege then null; end;
  begin perform public.lavcca_create_sandbox_job('t12_x1', 'nobody', 'k', 'a.mp4'); assert false, '없는 팀원';
  exception when insufficient_privilege then null; end;
end $$;
reset role;
update public.sandbox_principals set active = false where principal_id = 'jihu';
set local role service_role;
do $$ begin
  begin perform public.lavcca_create_sandbox_job('t12_sb5', 'jihu', 'k', 'a.mp4'); assert false, '비활성 jihu';
  exception when insufficient_privilege then null; end;
end $$;
reset role;
rollback to savepoint s2;

-- ── 3. gate·record·정산 흐름(gate·record 는 Proxy 역할, 제출·bind·정산은 service_role) ──
savepoint s3;
set local role service_role;
select public.lavcca_create_sandbox_job('t12_s1', 'jihu', 'internal/jihu/t12_s1/a.mp4', 'a.mp4'),
       public.lavcca_create_internal_job('t12_p1', 'jihu', 'uploads/t12_p1/a.mp4', 'a.mp4', false);
do $$
declare r jsonb;
begin
  r := public.lavcca_budget_submit('t12_s1', 'jihu', null, 1);   -- 0011 그대로: 이지후 버킷(ai_dev)에 예약
  assert pg_temp.code(r) = 'RESERVED' and (r->>'reserved_usd')::numeric = 1.30 and r->>'bucket' = 'ai_dev', 'sandbox 예약 1.30: ' || r::text;
  assert pg_temp.code(public.lavcca_budget_submit('t12_p1', 'jihu', null, 1)) = 'RESERVED', '공용 예약';
  -- service_role 은 Proxy RPC 를 부를 수 없다(최소 권한: Proxy 전용 역할만)
  begin perform public.lavcca_llm_gate('t12_s1', 'aaaaaaaa-0000-4000-8000-000000000001', pg_temp.cid(1), 'gemini-2.5-pro', 0.1);
    assert false, 'service_role gate';
  exception when insufficient_privilege then null; end;
end $$;
reset role;
select pg_temp.run('t12_s1', 'aaaaaaaa-0000-4000-8000-000000000001'), pg_temp.run('t12_p1', 'aaaaaaaa-0000-4000-8000-000000000009');
set local role lavcca_llm_proxy;
do $$ begin   -- 묶이기 전(RunTask 전)에는 호출·상태 기록 불가
  assert pg_temp.code(public.lavcca_llm_gate('t12_s1', 'aaaaaaaa-0000-4000-8000-000000000001', pg_temp.cid(1), 'gemini-2.5-pro', 0.1))
         = 'NO_BOUND_RESERVATION', '묶기 전';
  assert pg_temp.code(public.lavcca_sandbox_authorize('t12_s1', 'aaaaaaaa-0000-4000-8000-000000000001', false, null)) = 'NO_BOUND_RESERVATION', '묶기 전 authorize';
end $$;
reset role;
set local role service_role;
do $$ begin
  assert pg_temp.code(public.lavcca_budget_bind('t12_s1', 'aaaaaaaa-0000-4000-8000-000000000001')) = 'BOUND', 'bind';
  assert pg_temp.code(public.lavcca_budget_bind('t12_p1', 'aaaaaaaa-0000-4000-8000-000000000009')) = 'BOUND', '공용 bind';
end $$;
reset role;
set local role lavcca_llm_proxy;
do $$
declare a constant text := 'aaaaaaaa-0000-4000-8000-000000000001'; r jsonb;
begin
  -- 소유권: 다른 시도·공용 작업·없는 작업
  assert pg_temp.code(public.lavcca_llm_gate('t12_s1', 'aaaaaaaa-0000-4000-8000-000000000002', pg_temp.cid(1), 'gemini-2.5-pro', 0.1))
         = 'NOT_CURRENT_ATTEMPT', '다른 시도';
  assert pg_temp.code(public.lavcca_llm_gate('t12_p1', 'aaaaaaaa-0000-4000-8000-000000000009', pg_temp.cid(1), 'gemini-2.5-pro', 0.1))
         = 'NOT_CURRENT_ATTEMPT', '공용 작업은 Proxy 사용 불가';
  assert pg_temp.code(public.lavcca_llm_gate('t12_none', a, pg_temp.cid(1), 'gemini-2.5-pro', 0.1)) = 'NOT_CURRENT_ATTEMPT', '없는 작업';
  r := public.lavcca_sandbox_authorize('t12_s1', a, true, 0.1);
  assert pg_temp.code(r) = 'LIVE' and (r->>'spent_usd')::numeric = 0, 'authorize: ' || r::text;
  assert pg_temp.code(public.lavcca_sandbox_authorize('t12_s1', a, true, 0.9)) = 'LLM_BUDGET_EXCEEDED', 'authorize 최소 비용 > 상한';
  assert pg_temp.code(public.lavcca_sandbox_authorize('t12_p1', 'aaaaaaaa-0000-4000-8000-000000000009', false, null)) = 'NOT_CURRENT_ATTEMPT', '공용 authorize';
  -- 허용 + 같은 call_id 재요청은 DUPLICATE(두 번째 호출 없음)
  r := public.lavcca_llm_gate('t12_s1', a, pg_temp.cid(1), 'gemini-2.5-pro', 0.1);
  assert pg_temp.code(r) = 'GRANTED' and (r->>'cap_usd')::numeric = 0.89433, 'c1: ' || r::text;
  assert pg_temp.code(public.lavcca_llm_gate('t12_s1', a, pg_temp.cid(1), 'gemini-2.5-pro', 0.1)) = 'DUPLICATE', 'c1 중복';
  -- 동시 호출 4건까지
  assert pg_temp.code(public.lavcca_llm_gate('t12_s1', a, pg_temp.cid(2), 'gemini-2.5-pro', 0.1)) = 'GRANTED', 'c2';
  assert pg_temp.code(public.lavcca_llm_gate('t12_s1', a, pg_temp.cid(3), 'gemini-2.5-pro', 0.1)) = 'GRANTED', 'c3';
  assert pg_temp.code(public.lavcca_llm_gate('t12_s1', a, pg_temp.cid(4), 'gemini-2.5-flash', 0.1)) = 'GRANTED', 'c4';
  assert pg_temp.code(public.lavcca_llm_gate('t12_s1', a, pg_temp.cid(5), 'gemini-2.5-pro', 0.1)) = 'TOO_MANY_INFLIGHT', 'c5 동시 5번째';
  assert pg_temp.code(public.lavcca_sandbox_authorize('t12_s1', a, true, 0.001)) = 'TOO_MANY_INFLIGHT', 'authorize 포화';
  -- 기록: done 실비, failed 상한, 재기록은 바뀌지 않음
  assert pg_temp.code(public.lavcca_llm_record(pg_temp.cid(1), 'done', 0.02, 1000, 200, null)) = 'RECORDED', 'rec c1';
  assert pg_temp.code(public.lavcca_llm_record(pg_temp.cid(2), 'failed', null, null, null, '{"http": 500}')) = 'RECORDED', 'rec c2';
  assert pg_temp.code(public.lavcca_llm_record(pg_temp.cid(3), 'done', 0.03, 1000, 300, null)) = 'RECORDED', 'rec c3';
  assert pg_temp.code(public.lavcca_llm_record(pg_temp.cid(1), 'done', 0.5, 1, 1, null)) = 'ALREADY_RECORDED', '재기록';
  assert pg_temp.code(public.lavcca_llm_record(pg_temp.cid(2), 'done', 0.0, 1, 1, null)) = 'ALREADY_RECORDED', 'failed 뒤 done 불가';
  assert pg_temp.code(public.lavcca_llm_record(pg_temp.cid(99), 'done', 0.01, 1, 1, null)) = 'NOT_FOUND', '없는 호출';
  -- LLM 상한(0.89433): 사용 0.25(0.02 + failed 0.1 + 0.03 + c4 pending 0.1) + 0.64 = 0.89 통과, 그 뒤 0.01 은 초과
  assert pg_temp.code(public.lavcca_llm_gate('t12_s1', a, pg_temp.cid(5), 'gemini-2.5-pro', 0.64)) = 'GRANTED', 'c5 0.64';
  r := public.lavcca_llm_gate('t12_s1', a, pg_temp.cid(6), 'gemini-2.5-pro', 0.01);
  assert pg_temp.code(r) = 'LLM_BUDGET_EXCEEDED' and (r->>'spent_usd')::numeric = 0.89, 'c6 초과: ' || r::text;
  -- 인자 검사
  begin perform public.lavcca_llm_gate('t12_s1', a, 'not-a-uuid', 'gemini-2.5-pro', 0.1); assert false, 'call_id';
  exception when invalid_parameter_value then null; end;
  begin perform public.lavcca_llm_gate('t12_s1', a, pg_temp.cid(7), 'gemini-2.5-pro', 1.5); assert false, 'max > 1';
  exception when invalid_parameter_value then null; end;
  begin perform public.lavcca_llm_gate('t12_s1', a, pg_temp.cid(7), 'Gemini Pro!', 0.1); assert false, 'model';
  exception when invalid_parameter_value then null; end;
  begin perform public.lavcca_llm_record(pg_temp.cid(4), 'done', 25, 1, 1, null); assert false, 'cost > 20';
  exception when invalid_parameter_value then null; end;
  -- Proxy 역할의 직접 접근은 전부 거부(고객·공용·다른 팀원 작업·원장·계량 표)
  begin perform count(*) from public.jobs; assert false, 'proxy jobs 읽기';
  exception when insufficient_privilege then null; end;
  begin perform count(*) from public.cost_ledger; assert false, 'proxy 원장 읽기';
  exception when insufficient_privilege then null; end;
  begin perform count(*) from auth.users; assert false, 'proxy auth.users';
  exception when insufficient_privilege then null; end;
  begin insert into public.llm_calls (call_id, job_id, attempt_id, seq, model, max_usd) values (pg_temp.cid(8), 't12_s1', a, 1, 'x', 0.1);
    assert false, 'proxy 계량 직접 쓰기';
  exception when insufficient_privilege then null; end;
  begin update public.jobs set status = 'ok' where id = 't12_p1'; assert false, 'proxy jobs 직접 수정';
  exception when insufficient_privilege then null; end;
  begin perform public.lavcca_sandbox_settle('t12_s1', a, 1, null); assert false, 'proxy settle';
  exception when insufficient_privilege then null; end;
  begin perform public.lavcca_budget_submit('t12_s1', 'jihu', null, 1); assert false, 'proxy submit';
  exception when insufficient_privilege then null; end;
  begin perform public.lavcca_create_sandbox_job('t12_z', 'jihu', 'k', 'a'); assert false, 'proxy create';
  exception when insufficient_privilege then null; end;
end $$;
reset role;
-- 중단·보류: LLM 은 거부, 상태 기록 확인(p_llm=false)은 통과(중단 중에도 작업을 정상 종료할 수 있게)
update public.control_flags set active = true where key = 'halt';
set local role lavcca_llm_proxy;
do $$ begin
  assert pg_temp.code(public.lavcca_llm_gate('t12_s1', 'aaaaaaaa-0000-4000-8000-000000000001', pg_temp.cid(7), 'gemini-2.5-pro', 0.001)) = 'HALTED', 'halt';
  assert pg_temp.code(public.lavcca_sandbox_authorize('t12_s1', 'aaaaaaaa-0000-4000-8000-000000000001', true, 0.001)) = 'HALTED', 'halt authorize';
  assert pg_temp.code(public.lavcca_sandbox_authorize('t12_s1', 'aaaaaaaa-0000-4000-8000-000000000001', false, null)) = 'LIVE', 'halt 중 상태 기록 확인';
end $$;
reset role;
update public.control_flags set active = false where key = 'halt';
insert into public.control_flags (key, active, reason) values ('hold:bucket:ai_dev', true, 't');
set local role lavcca_llm_proxy;
do $$ begin
  assert pg_temp.code(public.lavcca_llm_gate('t12_s1', 'aaaaaaaa-0000-4000-8000-000000000001', pg_temp.cid(7), 'gemini-2.5-pro', 0.001)) = 'BUDGET_HOLD', 'hold';
end $$;
reset role;
delete from public.control_flags where key = 'hold:bucket:ai_dev';
-- 계량 행: pending→done|failed 한 번만, 다른 열·삭제·TRUNCATE 거부(관리자도)
do $$
begin
  begin update public.llm_calls set cost_usd = 0 where call_id = pg_temp.cid(1); assert false, 'done 행 수정';
  exception when object_not_in_prerequisite_state then null; end;
  begin update public.llm_calls set max_usd = 0.5 where call_id = pg_temp.cid(4); assert false, 'pending 의 max 변경';
  exception when object_not_in_prerequisite_state then null; end;
  begin delete from public.llm_calls where call_id = pg_temp.cid(1); assert false, '삭제';
  exception when object_not_in_prerequisite_state then null; end;
  begin truncate public.llm_calls; assert false, 'truncate';
  exception when object_not_in_prerequisite_state then null; end;
end $$;
-- 정산: 계량 합계(c4·c5 pending 은 상한)가 0011 정산의 LLM 몫으로
set local role service_role;
do $$
declare r jsonb; d jsonb;
begin
  r := public.lavcca_sandbox_settle('t12_s1', 'aaaaaaaa-0000-4000-8000-000000000001', 600, '{"source": "test"}');
  assert pg_temp.code(r) = 'SETTLED' and (r->>'llm_meter_usd')::numeric = 0.89, '정산: ' || r::text;
  select detail into d from public.cost_ledger where job_id = 't12_s1' and kind = 'settle';
  assert (d->>'llm_usd')::numeric = 0.89 and d->>'llm_source' = 'engine_estimate' and (d->>'fargate_sec')::int = 600
         and (d->'event'->>'llm_meter')::boolean and (d->'event'->>'llm_pending')::int = 2, '정산 근거: ' || d::text;
  assert (r->>'settled_usd')::numeric = 0.89 + 0.04509, 'Fargate 600초 0.04509 + LLM 0.89';
  assert pg_temp.code(public.lavcca_sandbox_settle('t12_s1', 'aaaaaaaa-0000-4000-8000-000000000001', 600, null)) = 'ALREADY_SETTLED', '재정산';
  assert pg_temp.code(public.lavcca_sandbox_settle('t12_p1', 'aaaaaaaa-0000-4000-8000-000000000009', 60, null)) = 'NOT_SANDBOX_JOB', '공용 정산';
end $$;
reset role;
-- 정산 직후: 작업이 아직 running 이어도 토큰으로 하는 모든 일이 즉시 거부(예약 닫힘)
set local role lavcca_llm_proxy;
do $$
declare a constant text := 'aaaaaaaa-0000-4000-8000-000000000001';
begin
  assert pg_temp.code(public.lavcca_llm_gate('t12_s1', a, pg_temp.cid(7), 'gemini-2.5-pro', 0.001)) = 'NO_BOUND_RESERVATION', '정산 뒤 gate';
  assert pg_temp.code(public.lavcca_sandbox_authorize('t12_s1', a, false, null)) = 'NO_BOUND_RESERVATION', '정산 뒤 authorize';
  assert public.lavcca_sandbox_job_update('t12_s1', a, '{"status": "ok"}') = 0, '정산 뒤 상태 기록 0행';
  assert public.lavcca_sandbox_add_steps('t12_s1', a, '[{"name": "x"}]') = 0, '정산 뒤 단계 0행';
  -- 늦게 온 기록은 계량 행만 채운다(원장은 이미 상한으로 셈)
  assert pg_temp.code(public.lavcca_llm_record(pg_temp.cid(4), 'done', 0.01, 1, 1, null)) = 'RECORDED', '늦은 기록';
end $$;
reset role;
do $$ begin
  assert (select status from public.jobs where id = 't12_s1') = 'running', '정산 뒤 상태 기록은 반영 안 됨';
  assert (select count(*) = 1 from public.cost_ledger where job_id = 't12_s1' and kind = 'settle'), '정산 1행';
  assert not exists (select 1 from public.cost_ledger where job_id = 't12_p1' and kind = 'settle'), '공용 원장 그대로';
end $$;
rollback to savepoint s3;

-- ── 4. 상태 기록 중계(PM 조건부 승인): 그 작업·그 시도·허용 열·값만, 종료·attempt 변경 즉시 무효 ──
savepoint s4;
set local role service_role;
select public.lavcca_create_sandbox_job('t12_u1', 'jihu', 'internal/jihu/t12_u1/a.mp4', 'a.mp4'),
       public.lavcca_create_sandbox_job('t12_u2', 'jihu', 'internal/jihu/t12_u2/a.mp4', 'a.mp4'),
       public.lavcca_create_internal_job('t12_m1', 'minkyu', 'uploads/t12_m1/a.mp4', 'a.mp4', false);
select public.lavcca_budget_submit(j, p, null, 1) from (values ('t12_u1', 'jihu'), ('t12_u2', 'jihu'), ('t12_m1', 'minkyu')) v(j, p);
reset role;
select pg_temp.run('t12_u1', 'bbbbbbbb-0000-4000-8000-000000000001'), pg_temp.run('t12_u2', 'bbbbbbbb-0000-4000-8000-000000000002'),
       pg_temp.run('t12_m1', 'bbbbbbbb-0000-4000-8000-000000000003');
set local role service_role;
select public.lavcca_budget_bind('t12_u1', 'bbbbbbbb-0000-4000-8000-000000000001'),
       public.lavcca_budget_bind('t12_u2', 'bbbbbbbb-0000-4000-8000-000000000002'),
       public.lavcca_budget_bind('t12_m1', 'bbbbbbbb-0000-4000-8000-000000000003');
reset role;
set local role lavcca_llm_proxy;
do $$
declare a1 constant text := 'bbbbbbbb-0000-4000-8000-000000000001'; a2 constant text := 'bbbbbbbb-0000-4000-8000-000000000002';
        pre constant text := 's3://lavcca-dev-datalake/sandbox-output/jihu/t12_u1/attempts/bbbbbbbb-0000-4000-8000-000000000001/';
        f jsonb;
begin
  assert public.lavcca_sandbox_job_update('t12_u1', a1, '{"status": "running"}') = 1, 'running 1행';
  assert public.lavcca_sandbox_add_steps('t12_u1', a1, '[{"job_id": "t12_u1", "name": "analyze", "sec": 1.5, "maxrss_mb": null}, {"name": "load"}]') = 2, '단계 2행';
  -- 다른 작업(같은 팀원)·다른 시도·공용 작업(다른 팀원)은 0행
  assert public.lavcca_sandbox_job_update('t12_u2', a1, '{"status": "ok"}') = 0, '다른 작업 + 내 시도';
  assert public.lavcca_sandbox_job_update('t12_u1', a2, '{"status": "ok"}') = 0, '내 작업 + 다른 시도';
  assert public.lavcca_sandbox_job_update('t12_m1', 'bbbbbbbb-0000-4000-8000-000000000003', '{"status": "ok"}') = 0, '공용·다른 팀원 작업';
  assert public.lavcca_sandbox_add_steps('t12_m1', 'bbbbbbbb-0000-4000-8000-000000000003', '[{"name": "x"}]') = 0, '공용 작업 단계';
  -- 허용 밖 열·값은 오류(아무것도 안 바뀜)
  foreach f in array array['{"lane": "public"}', '{"owner_principal": "minkyu"}', '{"attempt_id": "bbbbbbbb-0000-4000-8000-000000000002"}',
      '{"include_copyright": true}', '{"input_key": "uploads/x/a.mp4"}', '{"user_id": null}', '{"status": "queued"}', '{"status": "uploading"}',
      '{"status": null}', '{"report_prefix": "s3://lavcca-dev-datalake/ai-output/t12_u1/"}',
      '{"report_prefix": "s3://lavcca-dev-datalake/sandbox-output/jihu/t12_u2/attempts/bbbbbbbb-0000-4000-8000-000000000001/"}',
      '{"llm_cost_usd": -1}', '{"llm_cost_usd": "1"}', '{"error": 5}', '{}', '[]']::jsonb[] loop
    begin perform public.lavcca_sandbox_job_update('t12_u1', a1, f); assert false, '허용됨: ' || f::text;
    exception when invalid_parameter_value then null; end;
  end loop;
  foreach f in array array['[{"job_id": "t12_u2", "name": "x"}]', '[{"name": "x", "id": 1}]', '[{"name": ""}]', '[{"name": "x", "sec": "1"}]',
      '[]', '{"name": "x"}', '[1]']::jsonb[] loop
    begin perform public.lavcca_sandbox_add_steps('t12_u1', a1, f); assert false, '단계 허용됨: ' || f::text;
    exception when invalid_parameter_value then null; end;
  end loop;
  -- 최종 기록(허용 열 전부)
  assert public.lavcca_sandbox_job_update('t12_u1', a1, jsonb_build_object('status', 'ok', 'finished_at', '2026-12-08T00:00:00Z', 'error', null,
           'report_prefix', pre, 'llm_cost_usd', 0.01)) = 1, '최종 기록';
  -- 작업 종료 즉시: 같은 토큰(작업·시도)으로 더는 아무것도 못 한다
  assert public.lavcca_sandbox_job_update('t12_u1', a1, '{"status": "running"}') = 0, '종료 뒤 상태 되돌리기 불가';
  assert pg_temp.code(public.lavcca_sandbox_authorize('t12_u1', a1, true, 0.001)) = 'NOT_CURRENT_ATTEMPT', '종료 뒤 authorize';
  assert pg_temp.code(public.lavcca_llm_gate('t12_u1', a1, pg_temp.cid(11), 'gemini-2.5-pro', 0.01)) = 'NOT_CURRENT_ATTEMPT', '종료 뒤 gate';
end $$;
reset role;
do $$ begin
  assert (select status = 'ok' and report_prefix like 's3://lavcca-dev-datalake/sandbox-output/jihu/t12_u1/%' and llm_cost_usd = 0.01
          and lane = 'sandbox' and owner_principal = 'jihu' from public.jobs where id = 't12_u1'), 't12_u1 최종 값';
  assert (select status = 'running' from public.jobs where id = 't12_u2') and (select status = 'running' from public.jobs where id = 't12_m1'),
         '다른 작업 그대로';
  assert (select count(*) = 2 from public.job_steps where job_id = 't12_u1') and not exists (select 1 from public.job_steps where job_id = 't12_m1'), '단계';
end $$;
-- attempt 변경(dispatcher 재claim) 즉시: 옛 시도는 거부
update public.jobs set attempt_id = 'bbbbbbbb-0000-4000-8000-0000000000f2' where id = 't12_u2';
set local role lavcca_llm_proxy;
do $$ begin
  assert pg_temp.code(public.lavcca_sandbox_authorize('t12_u2', 'bbbbbbbb-0000-4000-8000-000000000002', false, null)) = 'NOT_CURRENT_ATTEMPT', '옛 attempt';
  assert public.lavcca_sandbox_job_update('t12_u2', 'bbbbbbbb-0000-4000-8000-000000000002', '{"status": "failed"}') = 0, '옛 attempt 상태 기록';
  assert pg_temp.code(public.lavcca_llm_gate('t12_u2', 'bbbbbbbb-0000-4000-8000-000000000002', pg_temp.cid(12), 'gemini-2.5-pro', 0.01))
         = 'NOT_CURRENT_ATTEMPT', '옛 attempt gate';
end $$;
reset role;
rollback to savepoint s4;

-- ── 5. 권한: anon·authenticated·데이터팀 ─────────────────────────
set local role authenticated;
do $$
begin
  begin perform public.lavcca_llm_gate('t12_s1', 'aaaaaaaa-0000-4000-8000-000000000001', pg_temp.cid(1), 'gemini-2.5-pro', 0.1);
    assert false, 'authenticated gate';
  exception when insufficient_privilege then null; end;
  begin perform public.lavcca_sandbox_job_update('t12_s1', 'aaaaaaaa-0000-4000-8000-000000000001', '{"status": "ok"}'); assert false, 'authenticated update';
  exception when insufficient_privilege then null; end;
  begin perform count(*) from public.llm_calls; assert false, 'authenticated 계량';
  exception when insufficient_privilege then null; end;
end $$;
reset role;
set local role anon;
do $$
begin
  begin perform public.lavcca_llm_record(pg_temp.cid(1), 'done', 0, 0, 0, null); assert false, 'anon record';
  exception when insufficient_privilege then null; end;
  begin perform public.lavcca_sandbox_settle('t12_s1', 'aaaaaaaa-0000-4000-8000-000000000001', 1, null); assert false, 'anon settle';
  exception when insufficient_privilege then null; end;
end $$;
reset role;
do $$
begin
  assert not exists (select 1 from pg_roles r where r.rolname in ('lavcca_data_reader', 'lavcca_data_writer')
                     and (has_table_privilege(r.oid, 'public.llm_calls', 'SELECT')
                          or has_function_privilege(r.oid, 'public.lavcca_llm_job_summary(text)', 'EXECUTE'))), '데이터팀 역할 차단';
end $$;

select 'PASS', 0;
rollback;
