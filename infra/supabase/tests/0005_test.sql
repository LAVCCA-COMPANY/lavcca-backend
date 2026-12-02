-- 0005_test.sql — 일일 한도·날짜 경계·재시도·늦은 제출·대기열 시간 초과·권한 경계 동작 테스트. 끝에서 ROLLBACK(남는 것 없음).
-- 실행: postgres 로 파일 전체(psql -v ON_ERROR_STOP=1). 끝까지 오면 마지막 SELECT 가 'PASS', 0.
-- 동시성(여러 연결)은 한 트랜잭션 안에서 못 보므로 run_isolated.sh 의 병렬 테스트가 맡는다.
-- 사용자 ...5a0~5e0 (가짜, ROLLBACK 으로 사라짐). 한도는 5(api.py DAILY_JOB_LIMIT 기본값).

begin;

insert into auth.users (id, aud, role, email) values
  ('00000000-0000-4000-8000-0000000005a0', 'authenticated', 'authenticated', 't5-a@test.invalid'),
  ('00000000-0000-4000-8000-0000000005b0', 'authenticated', 'authenticated', 't5-b@test.invalid'),
  ('00000000-0000-4000-8000-0000000005c0', 'authenticated', 'authenticated', 't5-c@test.invalid'),
  ('00000000-0000-4000-8000-0000000005d0', 'authenticated', 'authenticated', 't5-d@test.invalid'),
  ('00000000-0000-4000-8000-0000000005e0', 'authenticated', 'authenticated', 't5-e@test.invalid');

-- ── 1. 한도: 5건까지 true, 6번째 false(행 안 생김), 다른 사용자는 무관 ──────────────
set local role service_role;
do $$
declare i int;
begin
  for i in 1..5 loop
    assert public.lavcca_create_job('t5a_' || i, '00000000-0000-4000-8000-0000000005a0', 'uploads/t5a_' || i || '/a.mp4', 'a.mp4', true, 5),
           format('%s번째는 만들어야 함', i);
  end loop;
  assert not public.lavcca_create_job('t5a_6', '00000000-0000-4000-8000-0000000005a0', 'uploads/t5a_6/a.mp4', 'a.mp4', true, 5), '6번째 거부';
  assert not exists (select 1 from public.jobs where id = 't5a_6'), '거부된 호출은 행을 만들지 않는다';
  assert public.lavcca_create_job('t5b_1', '00000000-0000-4000-8000-0000000005b0', 'uploads/t5b_1/a.mp4', 'a.mp4', false, 5), '다른 사용자는 별도 한도';
  assert (select status = 'uploading' and include_copyright = false and input_name = 'a.mp4' and submitted_at is null
          from public.jobs where id = 't5b_1'), '만든 행 = 기존 API insert 와 같은 값';
end $$;
reset role;

-- ── 2. 날짜 경계(KST 0시): 어제 23:59:59 는 세지 않고, 오늘 0시 정각은 센다 ─────────────
insert into public.jobs (id, user_id, status, input_key, created_at)
  select 't5c_' || d || i, '00000000-0000-4000-8000-0000000005c0', 'ok', 'uploads/t5c/a.mp4',
         (date_trunc('day', now() at time zone 'Asia/Seoul') at time zone 'Asia/Seoul') - case d when 'y' then interval '1 second' else interval '0' end
  from (values ('y', 5), ('t', 4)) v(d, n), generate_series(1, n) i;   -- 어제 끝 5건, 오늘 0시 정각 4건
set local role service_role;
do $$
begin
  assert public.lavcca_create_job('t5c_n1', '00000000-0000-4000-8000-0000000005c0', 'uploads/t5c_n1/a.mp4', 'a.mp4', true, 5),
         '어제 5건 + 오늘 4건 → 오늘 5번째는 허용';
  assert not public.lavcca_create_job('t5c_n2', '00000000-0000-4000-8000-0000000005c0', 'uploads/t5c_n2/a.mp4', 'a.mp4', true, 5),
         '오늘 6번째(0시 정각 포함) 거부';
end $$;
reset role;

-- ── 3. 재시도: 실패한 호출은 한도를 쓰지 않는다, 잘못된 한도는 거부 ──────────────────
set local role service_role;
do $$
declare lim int;
begin
  perform public.lavcca_create_job('t5d_' || i, '00000000-0000-4000-8000-0000000005d0', 'uploads/t5d_' || i || '/a.mp4', 'a.mp4', true, 5)
    from generate_series(1, 4) i;
  begin   -- 같은 id 재시도(응답을 못 받고 다시 보낸 경우) → PK 위반
    perform public.lavcca_create_job('t5d_1', '00000000-0000-4000-8000-0000000005d0', 'uploads/t5d_1/a.mp4', 'a.mp4', true, 5);
    raise exception '중복 id 가 성공하면 안 됨' using errcode = 'P0001';
  exception when unique_violation then null;
  end;
  begin   -- CHECK 위반(끝 줄바꿈 id)
    perform public.lavcca_create_job(E't5d_x\n', '00000000-0000-4000-8000-0000000005d0', 'uploads/x/a.mp4', 'a.mp4', true, 5);
    raise exception '줄바꿈 id 가 성공하면 안 됨' using errcode = 'P0001';
  exception when check_violation then null;
  end;
  foreach lim in array array[0, -1, null] loop
    begin
      perform public.lavcca_create_job('t5d_bad', '00000000-0000-4000-8000-0000000005d0', 'uploads/t5d_bad/a.mp4', 'a.mp4', true, lim);
      raise exception '한도 % 가 통과하면 안 됨', lim using errcode = 'P0001';
    exception when invalid_parameter_value then null;
    end;
  end loop;
  assert (select count(*) from public.jobs where user_id = '00000000-0000-4000-8000-0000000005d0') = 4, '실패한 호출 뒤 행 수 그대로(4)';
  assert public.lavcca_create_job('t5d_5', '00000000-0000-4000-8000-0000000005d0', 'uploads/t5d_5/a.mp4', 'a.mp4', null, 5),
         '실패 뒤 정상 재시도는 5번째로 허용';
  assert (select include_copyright from public.jobs where id = 't5d_5'), 'include_copyright null → 기본값 true(0001 과 같음)';
end $$;
reset role;

-- ── 4. 제출 시각: 늦은 제출·정상 대기·재투입·되돌림 ─────────────────────────────
-- reconcile 판정(QUEUED_MAX_SEC 6시간): 새 = submitted_at, 옛 = created_at
create temp view t5_timed_out as
  select id, submitted_at < now() - interval '6 hours' as new_rule, created_at < now() - interval '6 hours' as old_rule
  from public.jobs where status = 'queued';
insert into public.jobs (id, user_id, status, input_key, created_at) values
  ('t5e_late', '00000000-0000-4000-8000-0000000005e0', 'uploading', 'uploads/t5e_late/a.mp4', now() - interval '7 hours'),
  ('t5e_wait', '00000000-0000-4000-8000-0000000005e0', 'uploading', 'uploads/t5e_wait/a.mp4', now() - interval '7 hours'),
  ('t5e_rq',   '00000000-0000-4000-8000-0000000005e0', 'uploading', 'uploads/t5e_rq/a.mp4',   now() - interval '1 hour');
set local role service_role;   -- API·dispatcher 와 같은 역할로 같은 조건부 갱신
update public.jobs set status = 'queued', input_bytes = 9 where id in ('t5e_late', 't5e_wait', 't5e_rq') and status = 'uploading';
reset role;
do $$
begin
  assert (select bool_and(submitted_at = now()) from public.jobs where id like 't5e_%'), 'uploading→queued 에 submitted_at = now()';
  -- 7시간 전에 만들고 지금 제출: 옛 규칙은 바로 시간 초과(결함), 새 규칙은 아니다
  assert (select old_rule and not new_rule from t5_timed_out where id = 't5e_late'), '늦은 제출은 시간 초과 아님';
end $$;
-- 정상 대기 시간 처리: 제출 후 7시간 대기열에 있으면 새 규칙도 시간 초과(submitted_at 을 과거로 — 시계 대신)
update public.jobs set submitted_at = now() - interval '7 hours' where id = 't5e_wait';
update public.jobs set submitted_at = now() - interval '5 hours' where id = 't5e_rq';
do $$
begin
  assert (select new_rule from t5_timed_out where id = 't5e_wait'), '제출 후 7시간 대기 → 시간 초과';
  assert (select not new_rule from t5_timed_out where id = 't5e_rq'), '제출 후 5시간 → 아직 아님';
end $$;
set local role service_role;
-- dispatcher 가 잡음 → reconcile 이 running→queued 재투입: 원래 제출 시각 유지
update public.jobs set status = 'running', started_at = now() where id = 't5e_rq' and status = 'queued';
update public.jobs set status = 'queued' where id = 't5e_rq' and status = 'running';
reset role;
do $$
begin
  assert (select submitted_at = now() - interval '5 hours' from public.jobs where id = 't5e_rq'), '재투입은 submitted_at 유지';
end $$;
set local role service_role;
-- API 의 SQS 실패 되돌림(queued→uploading) 뒤 다시 제출 → 새 제출 시각
update public.jobs set status = 'uploading' where id = 't5e_wait' and status = 'queued';
update public.jobs set status = 'queued' where id = 't5e_wait' and status = 'uploading';
-- 워커 종료 갱신은 submitted_at 을 바꾸지 않는다
update public.jobs set status = 'running' where id = 't5e_late';
update public.jobs set status = 'ok', finished_at = now() where id = 't5e_late';
reset role;
do $$
begin
  assert (select submitted_at = now() from public.jobs where id = 't5e_wait'), '다시 제출하면 새 submitted_at';
  assert (select submitted_at = now() from public.jobs where id = 't5e_late'), '워커 갱신 후에도 submitted_at 그대로';
end $$;
-- 클라이언트가 queued 로 넣어도(INSERT) 채워진다 — reconcile 이 못 잡는 null 행이 생기지 않게
insert into public.jobs (id, user_id, status, input_key) values ('t5e_ins', '00000000-0000-4000-8000-0000000005e0', 'queued', 'uploads/t5e_ins/a.mp4');
do $$ begin assert (select submitted_at is not null from public.jobs where id = 't5e_ins'), 'queued INSERT 도 채움'; end $$;

-- ── 5. 권한 경계: 작업 생성 함수는 서버만, 사용자는 submitted_at 을 읽기만 ──────────────
set local role authenticated;
set local request.jwt.claims = '{"sub": "00000000-0000-4000-8000-0000000005e0", "role": "authenticated"}';
set local request.jwt.claim.sub = '00000000-0000-4000-8000-0000000005e0';
do $$
declare q text;
begin
  assert (select count(*) from public.jobs where submitted_at is not null) = 4, '자기 작업 4건의 submitted_at 을 읽는다(RLS)';
  assert (select count(*) from public.jobs) = 4, '다른 사용자 작업은 안 보인다';
  foreach q in array array[
    $q$select public.lavcca_create_job('t5x', '00000000-0000-4000-8000-0000000005e0', 'uploads/t5x/a.mp4', 'a.mp4', true, 100)$q$,
    $q$update public.jobs set submitted_at = now() - interval '1 day' where id = 't5e_wait'$q$,
    $q$update public.jobs set status = 'queued' where id = 't5e_late'$q$,
    $q$insert into public.jobs (id, user_id, status, input_key) values ('t5x', '00000000-0000-4000-8000-0000000005e0', 'uploading', 'uploads/t5x/a.mp4')$q$]
  loop
    begin
      execute q;
      raise exception 'authenticated 가 성공하면 안 됨: %', q using errcode = 'P0001';
    exception when insufficient_privilege then null;
    end;
  end loop;
end $$;
reset role;
set local role anon;
do $$
begin
  perform public.lavcca_create_job('t5x', '00000000-0000-4000-8000-0000000005e0', 'uploads/t5x/a.mp4', 'a.mp4', true, 100);
  raise exception 'anon 이 성공하면 안 됨' using errcode = 'P0001';
exception when insufficient_privilege then null;
end $$;
reset role;

-- ── 6. 기존 API 경로 호환: 0005 전 API(count → insert)도 그대로 동작 ────────────────
set local role service_role;
do $$
begin
  insert into public.jobs (id, user_id, status, input_key, input_name, include_copyright)
    values ('t5e_old', '00000000-0000-4000-8000-0000000005e0', 'uploading', 'uploads/t5e_old/a.mp4', 'a.mp4', true);
  assert (select count(*) from public.jobs where user_id = '00000000-0000-4000-8000-0000000005e0'
          and created_at >= date_trunc('day', now() at time zone 'Asia/Seoul') at time zone 'Asia/Seoul') >= 1, '옛 count 질의';
end $$;
reset role;

rollback;

select 'PASS' as result, (select count(*) from auth.users where email like 't5-_@test.invalid') as leftover_users;
