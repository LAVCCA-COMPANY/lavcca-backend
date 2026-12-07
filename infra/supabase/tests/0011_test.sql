-- 0011_test.sql — 비용 원장 RPC 의 DB 동작(결정적). 끝에서 ROLLBACK.
-- 실행: postgres 로 파일 전체(psql -v ON_ERROR_STOP=1). 끝까지 오면 마지막 SELECT 가 'PASS', 0.
-- 동시 제출·직렬화·복원은 run_isolated_0011.sh 가 따로 본다(트랜잭션 하나 안에서는 재현할 수 없다).
-- 구역마다 savepoint 로 되돌려 서로의 원장 행이 섞이지 않게 한다.
begin;

insert into auth.users (id, aud, role, email) values
  ('00000000-0000-4000-8000-000000011a00', 'authenticated', 'authenticated', 't11-a@test.invalid');

-- 시험 작업 만들기(postgres). 내부 작업은 owner_principal, 고객 작업은 user_id
create function pg_temp.mk(p_id text, p_owner text, p_copy boolean default true) returns void language sql as $$
  insert into public.jobs (id, owner_principal, user_id, status, input_key, include_copyright)
  values (p_id, case when p_owner like '%-%' then null else p_owner end,
          case when p_owner like '%-%' then p_owner::uuid end, 'uploading', 'uploads/' || p_id || '/a.mp4', p_copy)
$$;
-- 이번 달 버킷 사용액을 원장에서 직접(도우미 함수와 독립된 계산 — service_role 은 도우미를 실행할 수 없다)
create function pg_temp.used(p_bucket text) returns numeric language sql as $$
  select coalesce(sum(case kind when 'release' then -amount_usd when 'bind' then 0 else amount_usd end), 0)
  from public.cost_ledger where bucket = p_bucket and month = date_trunc('month', now() at time zone 'Asia/Seoul')::date
$$;
create function pg_temp.is_open(p_job text) returns boolean language sql as $$
  select exists (select 1 from public.cost_ledger r where r.job_id = p_job and r.kind = 'reserve'
                 and not exists (select 1 from public.cost_ledger x where x.job_id = r.job_id and x.seq = r.seq and x.kind = 'release'))
$$;
create function pg_temp.code(j jsonb) returns text language sql as $$ select j->>'code' $$;
create function pg_temp.run(p_id text, p_attempt text) returns void language sql as $$   -- dispatcher 의 claim 흉내
  update public.jobs set status = 'running', attempt_id = p_attempt::uuid, started_at = now() where id = p_id
$$;

-- ── 1. 월 경계(KST) ──────────────────────────────────────────────
do $$
begin
  assert public.lavcca_budget_month('2026-11-30 14:59:59+00') = '2026-11-01', 'KST 11-30 23:59:59 은 11월';
  assert public.lavcca_budget_month('2026-11-30 15:00:00+00') = '2026-12-01', 'KST 12-01 00:00 은 12월';
  assert public.lavcca_budget_month('2026-12-31 15:00:00+00') = '2027-01-01', '연 경계';
  assert public.lavcca_budget_month('2027-02-28 14:59:59+00') = '2027-02-01', '2월 말';
end $$;

-- ── 2. 예약액·제출·중복 제출·소유권 ──────────────────────────────
savepoint s2;
select pg_temp.mk('t11_a', 'jihu'), pg_temp.mk('t11_b', 'jihu', false), pg_temp.mk('t11_c', '00000000-0000-4000-8000-000000011a00');
set local role service_role;
do $$
declare r jsonb;
begin
  r := public.lavcca_budget_submit('t11_a', 'jihu', null, 1024);
  assert pg_temp.code(r) = 'RESERVED' and (r->>'reserved_usd')::numeric = 1.40 and r->>'bucket' = 'ai_dev', 'jihu 저작권 1.40: ' || r::text;
  assert (select (detail->>'video_sec_basis')::numeric = 1801 and (detail->>'llm_cap_usd')::numeric = 0.89433 from public.cost_ledger
          where job_id = 't11_a' and kind = 'reserve'), '예약 근거: 1800초 + 허용 1초, LLM 상한 0.89433';
  assert (select status = 'queued' and input_bytes = 1024 and submitted_at is not null from public.jobs where id = 't11_a'), 'queued·input_bytes·submitted_at';
  r := public.lavcca_budget_submit('t11_b', 'jihu', null, 1024);
  assert (r->>'reserved_usd')::numeric = 1.30, '저작권 없음 1.30: ' || r::text;
  -- 같은 작업을 다시 제출: 진 쪽은 아무것도 만들거나 지우지 않는다
  r := public.lavcca_budget_submit('t11_a', 'jihu', null, 1024);
  assert pg_temp.code(r) = 'ALREADY_SUBMITTED', '두 번째 제출: ' || r::text;
  assert (select count(*) = 2 from public.cost_ledger), '원장 2행 그대로';
  assert pg_temp.used('ai_dev') = 2.70, 'ai_dev 사용 2.70';
  -- 남의 작업·없는 작업
  assert pg_temp.code(public.lavcca_budget_submit('t11_b', 'gyuntak', null, 1)) = 'JOB_NOT_FOUND', '다른 팀원';
  assert pg_temp.code(public.lavcca_budget_submit('nope', 'jihu', null, 1)) = 'JOB_NOT_FOUND', '없는 작업';
  assert pg_temp.code(public.lavcca_budget_submit('t11_c', null, '00000000-0000-4000-8000-0000000fffff', 1)) = 'JOB_NOT_FOUND', '다른 고객';
  -- 고객: 베타 전 $0 → 402
  r := public.lavcca_budget_submit('t11_c', null, '00000000-0000-4000-8000-000000011a00', 1);
  assert pg_temp.code(r) = 'BUDGET_EXCEEDED' and r->>'bucket' = 'customer_beta', '고객 $0: ' || r::text;
  assert (select status = 'uploading' from public.jobs where id = 't11_c'), '거부되면 uploading 그대로';
  -- 인자 검사
  begin perform public.lavcca_budget_submit('t11_c', 'jihu', '00000000-0000-4000-8000-000000011a00', 1); assert false, '둘 다';
  exception when invalid_parameter_value then null; end;
  begin perform public.lavcca_budget_submit('t11_a', 'jihu', null, 0); assert false, 'bytes 0';
  exception when invalid_parameter_value then null; end;
  begin perform public.lavcca_budget_submit('bad id!', 'jihu', null, 1); assert false, 'id 형식';
  exception when invalid_parameter_value then null; end;
end $$;
reset role;
rollback to savepoint s2;

-- ── 3. 버킷·풀·프로그램 한도, 지난달은 이번 달 한도에 안 센다 ─────
savepoint s3;
-- 지난달 PM 버킷에 $100 사용(adjust) — 이번 달 제출에 영향 없어야 한다
insert into public.cost_ledger (month, pool, bucket, kind, amount_usd, basis)
  values ((public.lavcca_budget_month(now()) - interval '1 month')::date, 'internal', 'pm', 'adjust', 100, 'pm_adjust');
select pg_temp.mk('t11_p' || g, 'minkyu') from generate_series(1, 8) g;
set local role service_role;
do $$
declare i int; r jsonb;
begin
  for i in 1..7 loop
    r := public.lavcca_budget_submit('t11_p' || i, 'minkyu', null, 1);
    assert pg_temp.code(r) = 'RESERVED', 'pm ' || i || ': ' || r::text;
  end loop;
  assert pg_temp.used('pm') = 9.80, 'pm 9.80';
  r := public.lavcca_budget_submit('t11_p8', 'minkyu', null, 1);
  assert pg_temp.code(r) = 'BUDGET_EXCEEDED' and r->>'scope' = 'bucket', 'pm 8건째(11.20 > 10): ' || r::text;
  assert (select status = 'uploading' from public.jobs where id = 't11_p8'), '거부된 작업은 uploading';
  assert (select count(*) = 7 from public.cost_ledger where kind = 'reserve' and bucket = 'pm'), '예약 7행';
end $$;
reset role;
-- 풀·프로그램 한도(값만 잠시 바꿈 — 롤백됨)
update public.budget_buckets set default_limit_usd = 100 where bucket = 'pm';
update public.budget_pools set default_limit_usd = 10 where pool = 'internal';
set local role service_role;
do $$ declare r jsonb; begin
  r := public.lavcca_budget_submit('t11_p8', 'minkyu', null, 1);
  assert pg_temp.code(r) = 'BUDGET_EXCEEDED' and r->>'scope' = 'pool', '풀: ' || r::text;
end $$;
reset role;
update public.budget_pools set default_limit_usd = 100 where pool = 'internal';
update public.budget_program set cap_usd = 10;
set local role service_role;
do $$ declare r jsonb; begin
  r := public.lavcca_budget_submit('t11_p8', 'minkyu', null, 1);
  assert pg_temp.code(r) = 'BUDGET_EXCEEDED' and r->>'scope' = 'program', '프로그램: ' || r::text;
end $$;
reset role;
rollback to savepoint s3;

-- ── 4. 실패 시 닫힘(fail-closed): 중단·보류·파라미터·대응 없음 ──────
savepoint s4;
select pg_temp.mk('t11_f1', 'jihu'), pg_temp.mk('t11_f2', 'gyuntak');
update public.control_flags set active = true where key = 'halt';
set local role service_role;
do $$ begin
  assert pg_temp.code(public.lavcca_budget_submit('t11_f1', 'jihu', null, 1)) = 'HALTED', 'halt';
end $$;
reset role;
update public.control_flags set active = false where key = 'halt';
insert into public.control_flags (key, active, reason) values ('hold:bucket:ai_dev', true, 't');
set local role service_role;
do $$ begin
  assert pg_temp.code(public.lavcca_budget_submit('t11_f1', 'jihu', null, 1)) = 'BUDGET_HOLD', '버킷 보류';
  assert pg_temp.code(public.lavcca_budget_submit('t11_f2', 'gyuntak', null, 1)) = 'RESERVED', '다른 버킷은 통과';
end $$;
reset role;
delete from public.control_flags where key = 'hold:bucket:ai_dev';
insert into public.control_flags (key, active, reason) values ('hold:program', true, 't');
set local role service_role;
do $$ begin
  assert pg_temp.code(public.lavcca_budget_submit('t11_f1', 'jihu', null, 1)) = 'BUDGET_HOLD', '프로그램 보류';
end $$;
reset role;
delete from public.control_flags where key = 'hold:program';
update public.estimate_params set active = false;
set local role service_role;
do $$ begin
  assert pg_temp.code(public.lavcca_budget_submit('t11_f1', 'jihu', null, 1)) = 'BUDGET_UNAVAILABLE', '활성 파라미터 없음';
end $$;
reset role;
update public.estimate_params set active = true, params = params - 'fargate_usd_per_hour';
set local role service_role;
do $$ begin
  assert pg_temp.code(public.lavcca_budget_submit('t11_f1', 'jihu', null, 1)) = 'BUDGET_UNAVAILABLE', '요율 없음';
end $$;
reset role;
update public.estimate_params set params = params || '{"fargate_usd_per_hour": 0.27054, "k": "x"}';
set local role service_role;
do $$ begin
  assert pg_temp.code(public.lavcca_budget_submit('t11_f1', 'jihu', null, 1)) = 'BUDGET_UNAVAILABLE', '숫자 아닌 값';
end $$;
reset role;
update public.estimate_params set params = params || '{"k": 2.0}';
delete from public.principal_budget where principal_id = 'jihu';
set local role service_role;
do $$ begin
  assert pg_temp.code(public.lavcca_budget_submit('t11_f1', 'jihu', null, 1)) = 'BUDGET_UNAVAILABLE', '버킷 대응 없음';
end $$;
reset role;
insert into public.principal_budget values ('jihu', 'ai_dev');
update public.internal_principals set active = false, updated_at = now() where principal_id = 'jihu';
set local role service_role;
do $$ begin
  assert pg_temp.code(public.lavcca_budget_submit('t11_f1', 'jihu', null, 1)) = 'BUDGET_UNAVAILABLE', '비활성 팀원';
end $$;
reset role;
update public.internal_principals set active = true, updated_at = now() where principal_id = 'jihu';
update public.principal_budget set bucket = 'reserve' where principal_id = 'jihu';
set local role service_role;
do $$ begin
  assert pg_temp.code(public.lavcca_budget_submit('t11_f1', 'jihu', null, 1)) = 'BUDGET_UNAVAILABLE', '예비비 버킷은 예약 불가';
  assert (select count(*) = 1 from public.cost_ledger), '거부들은 원장에 아무것도 안 씀(gyuntak 1행만)';
end $$;
reset role;
rollback to savepoint s4;

-- ── 5. 실행 주기: prepare_run → bind → settle, 멱등·범위·해제 거부 ──
savepoint s5;
select pg_temp.mk('t11_l', 'jihu'), pg_temp.mk('t11_n', 'jihu');
set local role service_role;
do $$ begin
  assert pg_temp.code(public.lavcca_budget_submit('t11_l', 'jihu', null, 1)) = 'RESERVED';
  assert pg_temp.code(public.lavcca_budget_submit('t11_n', 'jihu', null, 1)) = 'RESERVED';
end $$;
reset role;
select pg_temp.run('t11_l', '11111111-1111-4111-8111-111111111111');
set local role service_role;
do $$
declare r jsonb; a constant text := '11111111-1111-4111-8111-111111111111';
begin
  assert pg_temp.code(public.lavcca_budget_prepare_run('t11_l', '22222222-2222-4222-8222-222222222222')) = 'NOT_CURRENT_ATTEMPT', '현재 시도 아님';
  r := public.lavcca_budget_prepare_run('t11_l', a);
  assert pg_temp.code(r) = 'RESERVED' and (r->>'reused')::boolean and (r->>'seq')::int = 1, 'prepare 는 제출 예약을 쓴다: ' || r::text;
  assert pg_temp.code(public.lavcca_budget_bind('t11_l', a)) = 'BOUND', 'bind';
  assert pg_temp.code(public.lavcca_budget_bind('t11_l', a)) = 'ALREADY_BOUND', 'bind 멱등';
  assert pg_temp.code(public.lavcca_budget_prepare_run('t11_l', a)) = 'RESERVED', '같은 시도 prepare 재호출은 그대로';
  -- 묶인 예약은 해제 불가(태스크가 떴을 수 있다)
  assert pg_temp.code(public.lavcca_budget_release('t11_l', 'x')) = 'BOUND', '묶인 예약 해제 거부';
  -- 금액 범위 밖은 예외(임의 금액 기록 불가)
  begin perform public.lavcca_budget_settle('t11_l', a, -1, 0, null); assert false, 'fargate -1';
  exception when numeric_value_out_of_range then null; end;
  begin perform public.lavcca_budget_settle('t11_l', a, 86401, 0, null); assert false, 'fargate 86401';
  exception when numeric_value_out_of_range then null; end;
  begin perform public.lavcca_budget_settle('t11_l', a, 60, 20.01, null); assert false, 'llm 20.01';
  exception when numeric_value_out_of_range then null; end;
  begin perform public.lavcca_budget_settle('t11_l', a, 60, -0.01, null); assert false, 'llm 음수';
  exception when numeric_value_out_of_range then null; end;
  begin perform public.lavcca_budget_settle('t11_l', a, null, 0, null); assert false, 'fargate null';
  exception when numeric_value_out_of_range then null; end;
  begin perform public.lavcca_budget_settle('t11_l', a, 60, 0, jsonb_build_object('x', repeat('y', 3000))); assert false, 'detail 크기';
  exception when invalid_parameter_value then null; end;
  -- 정산: 600초 × 0.27054/h + LLM 0.5 + Vision 0.1 = 0.64509. 호출자 detail 은 계산 값을 덮지 못한다
  r := public.lavcca_budget_settle('t11_l', a, 600, 0.5, '{"fargate_usd": 999, "exit_code": 0}');
  assert pg_temp.code(r) = 'SETTLED' and (r->>'settled_usd')::numeric = 0.64509 and not (r->>'overrun_hold')::boolean, '정산: ' || r::text;
  assert (select (detail->>'fargate_usd')::numeric = 0.04509 and detail->'event'->>'exit_code' = '0'
          from public.cost_ledger where job_id = 't11_l' and kind = 'settle'), 'detail 계산 값 유지·event 분리';
  -- 중복 이벤트: 두 번째 정산은 아무것도 안 쓴다(다른 금액이어도)
  assert pg_temp.code(public.lavcca_budget_settle('t11_l', a, 4000, 3, null)) = 'ALREADY_SETTLED', '중복 정산';
  assert (select count(*) = 1 from public.cost_ledger where job_id = 't11_l' and kind = 'settle'), 'settle 1행';
  assert (select count(*) = 1 from public.cost_ledger where job_id = 't11_l' and kind = 'release'), 'release 1행(예약 닫힘)';
  -- 사용액 = 정산 0.64509 + 열린 예약(t11_n) 1.40
  assert pg_temp.used('ai_dev') = 2.04509, 'ai_dev 사용: ' || pg_temp.used('ai_dev');
end $$;
reset role;
-- LLM 값이 없으면(시도 불일치 등) 예약의 LLM 몫 전액, bind 가 유실됐으면 정산 때 묶는다
select pg_temp.run('t11_n', '33333333-3333-4333-8333-333333333333');
set local role service_role;
do $$
declare r jsonb;
begin
  r := public.lavcca_budget_settle('t11_n', '33333333-3333-4333-8333-333333333333', 0, null, null);
  assert pg_temp.code(r) = 'SETTLED' and (r->>'settled_usd')::numeric = 0.99433, 'LLM null → 상한 0.89433(1801초 기준) + vision 0.1: ' || r::text;
  assert (select detail->>'late' = 'true' from public.cost_ledger where job_id = 't11_n' and kind = 'bind'), '늦은 bind';
  assert pg_temp.code(public.lavcca_budget_settle('t11_l', '44444444-4444-4444-8444-444444444444', 60, 0, null)) = 'NO_RESERVATION',
         '열린 예약 없는 다른 시도는 정산 없음';
end $$;
reset role;
rollback to savepoint s5;

-- ── 6. 초과 보류·해제 규칙·재제출·시도 교체·예약 횟수 상한 ────────
savepoint s6;
select pg_temp.mk('t11_o', 'gyuntak'), pg_temp.mk('t11_o2', 'gyuntak'), pg_temp.mk('t11_r', 'jihu'), pg_temp.mk('t11_s', 'jihu');
set local role service_role;
do $$
declare r jsonb; a constant text := '55555555-5555-4555-8555-555555555555';
begin
  assert pg_temp.code(public.lavcca_budget_submit('t11_o', 'gyuntak', null, 1)) = 'RESERVED';
  assert pg_temp.code(public.lavcca_budget_submit('t11_r', 'jihu', null, 1)) = 'RESERVED';
end $$;
reset role;
select pg_temp.run('t11_o', '55555555-5555-4555-8555-555555555555');
set local role service_role;
do $$
declare r jsonb;
begin
  -- 4800초 + LLM 1.5 + 0.1 = 1.96072 > 1.40 × 1.2 → 데이터 버킷 보류
  r := public.lavcca_budget_settle('t11_o', '55555555-5555-4555-8555-555555555555', 4800, 1.5, null);
  assert (r->>'overrun_hold')::boolean and (r->>'settled_usd')::numeric = 1.96072, '초과: ' || r::text;
  assert exists (select 1 from public.control_flags where key = 'hold:bucket:data' and active), '보류 플래그';
  assert pg_temp.code(public.lavcca_budget_submit('t11_o2', 'gyuntak', null, 1)) = 'BUDGET_HOLD', '보류 뒤 제출 거부';
  -- 해제: queued 인 작업은 거부(다른 제출이 쓰는 예약), uploading 으로 되돌린 뒤에만 해제
  assert pg_temp.code(public.lavcca_budget_release('t11_r', 'sqs')) = 'JOB_ACTIVE', 'queued 작업 해제 거부';
end $$;
reset role;
update public.jobs set status = 'uploading' where id = 't11_r';   -- API 의 조건부 되돌림
set local role service_role;
do $$
declare r jsonb;
begin
  -- 해제 전에 같은 작업이 다시 제출되면 열린 예약을 이어받는다(이중 예약 없음)
  r := public.lavcca_budget_submit('t11_r', 'jihu', null, 1);
  assert pg_temp.code(r) = 'RESERVED' and (r->>'reused')::boolean, '재제출은 예약 재사용: ' || r::text;
  assert (select count(*) = 1 from public.cost_ledger where job_id = 't11_r' and kind = 'reserve'), '예약 1행';
  -- 앞선(실패한) 요청의 늦은 해제는 거부 → 성공한 재제출의 예약이 남는다
  assert pg_temp.code(public.lavcca_budget_release('t11_r', 'late')) = 'JOB_ACTIVE', '늦은 해제 거부';
  assert pg_temp.is_open('t11_r'), '예약 열림 유지';
end $$;
reset role;
update public.jobs set status = 'failed' where id = 't11_r';
set local role service_role;
do $$ begin
  assert pg_temp.code(public.lavcca_budget_release('t11_r', 'deny')) = 'RELEASED', '실패 작업 해제';
  assert pg_temp.code(public.lavcca_budget_release('t11_r', 'deny')) = 'NO_OPEN_RESERVATION', '해제 멱등';
  assert (select count(*) = 1 from public.cost_ledger where job_id = 't11_r' and kind = 'release'), 'release 1행';
end $$;
reset role;
-- 시도 교체: 시도 A 에 묶인 채 열린 예약 → 시도 B 의 prepare 는 A 를 전액 정산하고 새 예약
update public.jobs set status = 'queued' where id = 't11_s';
insert into public.cost_ledger (month, pool, bucket, principal_id, job_id, seq, kind, amount_usd, basis, detail)
  select public.lavcca_budget_month(now()), 'internal', 'ai_dev', 'jihu', 't11_s', 1, 'reserve', 1.40, 'estimate_reserve',
         public.lavcca_budget_estimate(true) - 'params';
insert into public.cost_ledger (month, pool, bucket, principal_id, job_id, seq, attempt_id, kind, amount_usd, basis)
  values (public.lavcca_budget_month(now()), 'internal', 'ai_dev', 'jihu', 't11_s', 1, '66666666-6666-4666-8666-666666666661', 'bind', 0, 'bind');
select pg_temp.run('t11_s', '66666666-6666-4666-8666-666666666662');
set local role service_role;
do $$
declare r jsonb; i int; b text;
begin
  r := public.lavcca_budget_prepare_run('t11_s', '66666666-6666-4666-8666-666666666662');
  assert pg_temp.code(r) = 'RESERVED' and (r->>'seq')::int = 2, '새 예약 seq 2: ' || r::text;
  assert (select amount_usd = 1.40 and basis = 'unsettled_fullcharge' from public.cost_ledger where job_id = 't11_s' and seq = 1 and kind = 'settle'),
         '밀려난 시도는 전액 정산';
  -- 예약 횟수 상한 5: seq 3..5 를 같은 방식으로 만들고 6번째는 거부
  for i in 3..5 loop
    b := '66666666-6666-4666-8666-66666666666' || (i - 1);
    perform public.lavcca_budget_bind('t11_s', b);
    b := '66666666-6666-4666-8666-66666666666' || i;
    perform pg_temp.run('t11_s', b);   -- service_role 은 jobs UPDATE 권한이 있다(0002)
    r := public.lavcca_budget_prepare_run('t11_s', b);
    assert (r->>'seq')::int = i, 'seq ' || i || ': ' || r::text;
  end loop;
  perform public.lavcca_budget_bind('t11_s', '66666666-6666-4666-8666-666666666665');
  perform pg_temp.run('t11_s', '66666666-6666-4666-8666-666666666666');
  r := public.lavcca_budget_prepare_run('t11_s', '66666666-6666-4666-8666-666666666666');
  assert pg_temp.code(r) = 'BUDGET_UNAVAILABLE' and r->>'reason' = 'too many reservations', '6번째 거부: ' || r::text;
end $$;
-- 중단·보류는 실행 직전(prepare)에도 본다
reset role;
update public.control_flags set active = true where key = 'halt';
set local role service_role;
do $$ begin
  assert pg_temp.code(public.lavcca_budget_prepare_run('t11_s', '66666666-6666-4666-8666-666666666666')) = 'HALTED', 'prepare 도 halt 확인';
end $$;
reset role;
update public.control_flags set active = false where key = 'halt';
insert into public.control_flags (key, active, reason) values ('hold:bucket:ai_dev', true, 't');
set local role service_role;
do $$ begin
  assert pg_temp.code(public.lavcca_budget_prepare_run('t11_s', '66666666-6666-4666-8666-666666666666')) = 'BUDGET_HOLD', 'prepare 도 보류 확인';
end $$;
reset role;
rollback to savepoint s6;

-- 열린(제출) 예약이 있어도 실행 직전에 중단·보류를 본다(reserve 경로의 검사에 기대지 않는다)
savepoint s6h;
select pg_temp.mk('t11_h', 'jihu');
set local role service_role;
do $$ begin assert pg_temp.code(public.lavcca_budget_submit('t11_h', 'jihu', null, 1)) = 'RESERVED'; end $$;
reset role;
select pg_temp.run('t11_h', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa');
update public.control_flags set active = true where key = 'halt';
set local role service_role;
do $$ begin
  assert pg_temp.code(public.lavcca_budget_prepare_run('t11_h', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa')) = 'HALTED', '열린 예약 + halt';
end $$;
reset role;
update public.control_flags set active = false where key = 'halt';
insert into public.control_flags (key, active, reason) values ('hold:program', true, 't');
set local role service_role;
do $$ begin
  assert pg_temp.code(public.lavcca_budget_prepare_run('t11_h', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa')) = 'BUDGET_HOLD', '열린 예약 + 프로그램 보류';
  assert (select count(*) = 1 from public.cost_ledger where job_id = 't11_h'), '거부는 원장에 안 씀';
end $$;
reset role;
rollback to savepoint s6h;

-- ── 7. 정산은 예약한 달로(월 경계를 넘긴 작업) ─────────────────────
savepoint s7;
select pg_temp.mk('t11_m', 'minkyu');
insert into public.cost_ledger (month, pool, bucket, principal_id, job_id, seq, kind, amount_usd, basis, detail, created_at)
  select (public.lavcca_budget_month(now()) - interval '1 month')::date, 'internal', 'pm', 'minkyu', 't11_m', 1, 'reserve', 1.40,
         'estimate_reserve', public.lavcca_budget_estimate(true) - 'params', now() - interval '40 days';
select pg_temp.run('t11_m', '77777777-7777-4777-8777-777777777777');
set local role service_role;
do $$
declare prev date := (date_trunc('month', now() at time zone 'Asia/Seoul') - interval '1 month')::date;
begin
  assert pg_temp.code(public.lavcca_budget_bind('t11_m', '77777777-7777-4777-8777-777777777777')) = 'BOUND';
  assert pg_temp.code(public.lavcca_budget_settle('t11_m', '77777777-7777-4777-8777-777777777777', 3600, 0.3, null)) = 'SETTLED';
  assert (select bool_and(month = prev) from public.cost_ledger where job_id = 't11_m'), 'bind·settle·release 모두 예약한 달';
  assert pg_temp.used('pm') = 0, '이번 달 사용 0';
  assert (select sum(case kind when 'release' then -amount_usd when 'bind' then 0 else amount_usd end)
          from public.cost_ledger where bucket = 'pm' and month = prev) = 0.67054, '지난달 사용 = 정산액';
end $$;
reset role;
rollback to savepoint s7;

-- ── 8. 정리(sweep): 고아 해제·정산 누락 전액·누락 반복 시 프로그램 보류 ──
savepoint s8;
select pg_temp.mk('t11_w' || g, 'jihu') from generate_series(1, 6) g;
-- w1: 제출됐다가 잡히기 전에 실패(started_at 없음) → 해제
-- w2: 잡혔고(started_at) 묶임 없음, 예약 오래됨 → 전액
-- w3: 묶였고 작업은 끝났는데 정산 없음, 묶인 지 오래됨 → 전액
-- w4: 묶였고 아직 running(현재 시도) → 그대로
-- w5: 묶였고 끝났지만 묶인 지 얼마 안 됨 → 그대로(정산 대기)
-- w6: 잡혔고 묶임 없음, 예약 최근 → 그대로
insert into public.cost_ledger (month, pool, bucket, principal_id, job_id, seq, kind, amount_usd, basis, detail, created_at)
  select public.lavcca_budget_month(now()), 'internal', 'ai_dev', 'jihu', 't11_w' || g, 1, 'reserve', 1.40, 'estimate_reserve',
         public.lavcca_budget_estimate(true) - 'params', now() - case when g in (2, 3, 4) then interval '3 hours' else interval '1 minute' end
  from generate_series(1, 6) g;
insert into public.cost_ledger (month, pool, bucket, principal_id, job_id, seq, attempt_id, kind, amount_usd, basis, created_at)
  values (public.lavcca_budget_month(now()), 'internal', 'ai_dev', 'jihu', 't11_w3', 1, '88888888-8888-4888-8888-888888888883', 'bind', 0, 'bind', now() - interval '3 hours'),
         (public.lavcca_budget_month(now()), 'internal', 'ai_dev', 'jihu', 't11_w4', 1, '88888888-8888-4888-8888-888888888884', 'bind', 0, 'bind', now() - interval '3 hours'),
         (public.lavcca_budget_month(now()), 'internal', 'ai_dev', 'jihu', 't11_w5', 1, '88888888-8888-4888-8888-888888888885', 'bind', 0, 'bind', now() - interval '1 minute');
update public.jobs set status = 'failed' where id = 't11_w1';
update public.jobs set status = 'failed', started_at = now() - interval '3 hours' where id in ('t11_w2', 't11_w6');
update public.jobs set status = 'ok', started_at = now() - interval '3 hours', attempt_id = '88888888-8888-4888-8888-888888888883' where id = 't11_w3';
update public.jobs set status = 'running', started_at = now() - interval '3 hours', attempt_id = '88888888-8888-4888-8888-888888888884' where id = 't11_w4';
update public.jobs set status = 'ok', started_at = now(), attempt_id = '88888888-8888-4888-8888-888888888885' where id = 't11_w5';
set local role service_role;
do $$
declare r jsonb;
begin
  r := public.lavcca_budget_sweep();
  assert (r->>'released')::int = 1 and (r->>'fullcharged')::int = 2 and not (r->>'program_hold_set')::boolean, 'sweep 1: ' || r::text;
  assert exists (select 1 from public.cost_ledger where job_id = 't11_w1' and kind = 'release')
     and not exists (select 1 from public.cost_ledger where job_id = 't11_w1' and kind = 'settle'), 'w1 해제';
  assert (select amount_usd = 1.40 and basis = 'unsettled_fullcharge' from public.cost_ledger where job_id = 't11_w2' and kind = 'settle'), 'w2 전액';
  assert (select amount_usd = 1.40 and basis = 'unsettled_fullcharge' from public.cost_ledger where job_id = 't11_w3' and kind = 'settle'), 'w3 전액';
  assert pg_temp.is_open('t11_w4') and pg_temp.is_open('t11_w5') and pg_temp.is_open('t11_w6'), 'w4·w5·w6 그대로';
  -- 늦게 온 정산은 전액 정산 뒤라 ALREADY_SETTLED(이중 집계 없음)
  assert pg_temp.code(public.lavcca_budget_settle('t11_w3', '88888888-8888-4888-8888-888888888883', 600, 0.2, null)) = 'ALREADY_SETTLED', 'w3 늦은 정산';
  -- 다시 돌려도 바뀌는 것 없음(멱등)
  r := public.lavcca_budget_sweep();
  assert (r->>'released')::int = 0 and (r->>'fullcharged')::int = 0, 'sweep 멱등: ' || r::text;
end $$;
reset role;
-- 묶인 지 오래된 w4 가 끝남(정산 없음) → 세 번째 전액 → 프로그램 보류
update public.jobs set status = 'failed' where id = 't11_w4';
set local role service_role;
do $$
declare r jsonb;
begin
  r := public.lavcca_budget_sweep();
  assert (r->>'fullcharged')::int = 1 and (r->>'program_hold_set')::boolean, 'sweep 3건째 → 프로그램 보류: ' || r::text;
  assert exists (select 1 from public.control_flags where key = 'hold:program' and active), 'hold:program';
end $$;
reset role;
rollback to savepoint s8;

-- ── 9. 조회 ─────────────────────────────────────────────────────
set local role service_role;
do $$
declare r jsonb;
begin
  r := public.lavcca_budget_status('jihu');
  assert jsonb_array_length(r->'buckets') = 1 and r->'buckets'->0->>'bucket' = 'ai_dev'
     and (r->'buckets'->0->>'limit_usd')::numeric = 25 and (r->>'halt')::boolean = false, '본인 버킷만: ' || r::text;
  r := public.lavcca_budget_status(null);
  assert jsonb_array_length(r->'buckets') = 5 and (r->'program'->>'cap_usd')::numeric = 60, '전체: ' || r::text;
  r := public.lavcca_budget_status('nobody');
  assert jsonb_array_length(r->'buckets') = 0, '대응 없는 사람은 버킷 없음';
end $$;
reset role;

-- ── 10. 권한: 원장 직접 쓰기 불가, 추가 전용, 역할별 차단 ───────────
do $$
begin
  insert into public.cost_ledger (month, pool, bucket, kind, amount_usd, basis) values (public.lavcca_budget_month(now()), 'internal', 'pm', 'adjust', 1, 'pm_adjust');
  begin update public.cost_ledger set amount_usd = 0; assert false, 'update 거부';
  exception when object_not_in_prerequisite_state then null; end;
  begin delete from public.cost_ledger; assert false, 'delete 거부';
  exception when object_not_in_prerequisite_state then null; end;
  begin truncate public.cost_ledger; assert false, 'truncate 거부';
  exception when object_not_in_prerequisite_state then null; end;
  insert into public.cost_external_snapshots (month, source, scope, amount_usd) values (public.lavcca_budget_month(now()), 'aws', 'total', 1);
  begin delete from public.cost_external_snapshots; assert false, '스냅숏 delete 거부';
  exception when object_not_in_prerequisite_state then null; end;
  -- 형식 검사: adjust 아닌 행은 음수 불가, bind 는 attempt 필수
  begin insert into public.cost_ledger (month, pool, bucket, job_id, seq, kind, amount_usd, basis)
          values (public.lavcca_budget_month(now()), 'internal', 'pm', 'x', 1, 'settle', -1, 'settle_measured'); assert false, '음수 settle';
  exception when check_violation then null; end;
end $$;
set local role service_role;
do $$
begin
  begin insert into public.cost_ledger (month, pool, bucket, kind, amount_usd, basis) values ('2026-12-01', 'internal', 'pm', 'adjust', -100, 'pm_adjust');
        assert false, 'service_role 원장 insert';
  exception when insufficient_privilege then null; end;
  begin update public.control_flags set active = false; assert false, 'service_role 플래그 변경';
  exception when insufficient_privilege then null; end;
  begin update public.budget_buckets set default_limit_usd = 1000; assert false, 'service_role 한도 변경';
  exception when insufficient_privilege then null; end;
  begin insert into public.estimate_params (version, params, active) values (99, '{}', false); assert false, 'service_role 파라미터';
  exception when insufficient_privilege then null; end;
  begin perform public.lavcca_budget_reserve_locked('t11_a', null); assert false, 'service_role 도우미 실행';
  exception when insufficient_privilege then null; end;
  begin perform public.lavcca_budget_close_locked('t11_a', 1::smallint, 100, 'settle_measured', '{}'); assert false, 'service_role close_locked';
  exception when insufficient_privilege then null; end;
  begin perform count(*) from public.cost_external_snapshots; assert false, 'service_role 스냅숏 읽기';
  exception when insufficient_privilege then null; end;
end $$;
reset role;
set local role authenticated;
do $$
begin
  begin perform public.lavcca_budget_status(null); assert false, 'authenticated status';
  exception when insufficient_privilege then null; end;
  begin perform public.lavcca_budget_submit('t11_a', 'jihu', null, 1); assert false, 'authenticated submit';
  exception when insufficient_privilege then null; end;
  begin perform count(*) from public.cost_ledger; assert false, 'authenticated 원장';
  exception when insufficient_privilege then null; end;
end $$;
reset role;
set local role anon;
do $$
begin
  begin perform public.lavcca_budget_settle('t11_a', '11111111-1111-4111-8111-111111111111', 1, 0, null); assert false, 'anon settle';
  exception when insufficient_privilege then null; end;
end $$;
reset role;
do $$
begin
  assert not exists (select 1 from pg_roles r where r.rolname in ('lavcca_data_reader', 'lavcca_data_writer')
                     and (has_table_privilege(r.oid, 'public.cost_ledger', 'SELECT')
                          or has_function_privilege(r.oid, 'public.lavcca_budget_status(text)', 'EXECUTE'))), '데이터팀 역할 차단';
end $$;

select 'PASS', 0;
rollback;
