-- 0006_test.sql — 시도 소유권 조건부 갱신의 DB 동작(워커·task_stopped 가 PostgREST 로 보내는 것과 같은 WHERE). 끝에서 ROLLBACK.
-- 실행: postgres 로 파일 전체(psql -v ON_ERROR_STOP=1). 끝까지 오면 마지막 SELECT 가 'PASS', 0.
begin;

insert into auth.users (id, aud, role, email) values
  ('00000000-0000-4000-8000-0000000006a0', 'authenticated', 'authenticated', 't6-a@test.invalid');
insert into public.jobs (id, user_id, status, input_key) values
  ('t6_job', '00000000-0000-4000-8000-0000000006a0', 'queued', 'uploads/t6_job/a.mp4');

set local role service_role;
do $$
declare n int;
begin
  -- dispatcher: 잡기(시도 A)
  update public.jobs set status = 'running', started_at = now(), attempt_id = '0b7f2a3e-1111-4c1a-9d2e-00000000000a'
    where id = 't6_job' and status = 'queued';
  get diagnostics n = row_count; assert n = 1, '잡기';
  -- reconcile 재투입 → 시도 B 가 잡음
  update public.jobs set status = 'queued' where id = 't6_job' and status = 'running';
  update public.jobs set status = 'running', attempt_id = '0b7f2a3e-2222-4c1a-9d2e-00000000000b'
    where id = 't6_job' and status = 'queued';
  -- 밀려난 시도 A 의 최종 기록·task_stopped → 0행
  update public.jobs set status = 'ok', report_prefix = 's3://lake/ai-output/t6_job/attempts/0b7f2a3e-1111-4c1a-9d2e-00000000000a/'
    where id = 't6_job' and status = 'running' and attempt_id = '0b7f2a3e-1111-4c1a-9d2e-00000000000a';
  get diagnostics n = row_count; assert n = 0, '이전 시도의 최종 기록은 0행';
  update public.jobs set status = 'failed' where id = 't6_job' and status = 'running' and attempt_id = '0b7f2a3e-1111-4c1a-9d2e-00000000000a';
  get diagnostics n = row_count; assert n = 0, '이전 시도의 STOPPED 는 0행';
  -- 현재 시도 B 의 최종 기록 → 1행, 끝난 뒤 B 의 늦은 STOPPED → 0행(status 조건)
  update public.jobs set status = 'ok', report_prefix = 's3://lake/ai-output/t6_job/attempts/0b7f2a3e-2222-4c1a-9d2e-00000000000b/'
    where id = 't6_job' and status = 'running' and attempt_id = '0b7f2a3e-2222-4c1a-9d2e-00000000000b';
  get diagnostics n = row_count; assert n = 1, '현재 시도의 최종 기록';
  update public.jobs set status = 'failed' where id = 't6_job' and status = 'running' and attempt_id = '0b7f2a3e-2222-4c1a-9d2e-00000000000b';
  get diagnostics n = row_count; assert n = 0, '끝난 뒤 STOPPED 는 0행';
  assert (select status = 'ok' and report_prefix like '%0b7f2a3e-2222%' from public.jobs where id = 't6_job'), '공개된 결과 = 시도 B';
  begin   -- uuid 형이 아닌 값은 거부(PostgREST 는 400)
    perform 1 from public.jobs where attempt_id = '2026-12-02T05:00:00+00:00';
    raise exception 'uuid 아닌 값이 통과하면 안 됨' using errcode = 'P0001';
  exception when invalid_text_representation then null;
  end;
end $$;
reset role;

set local role authenticated;
set local request.jwt.claims = '{"sub": "00000000-0000-4000-8000-0000000006a0", "role": "authenticated"}';
set local request.jwt.claim.sub = '00000000-0000-4000-8000-0000000006a0';
do $$
begin
  assert (select attempt_id is not null from public.jobs where id = 't6_job'), '자기 작업의 attempt_id 읽기';
  begin
    update public.jobs set attempt_id = gen_random_uuid() where id = 't6_job';
    raise exception 'authenticated 가 attempt_id 를 바꾸면 안 됨' using errcode = 'P0001';
  exception when insufficient_privilege then null;
  end;
end $$;
reset role;

rollback;

select 'PASS' as result, (select count(*) from auth.users where email = 't6-a@test.invalid') as leftover_users;
