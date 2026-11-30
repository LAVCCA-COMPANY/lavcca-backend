-- seed_existing_data.sql — 격리 DB 전용. 0003/0004 적용 "전" 기존 데이터가 있는 상태를 만든다(가짜 사용자·작업).
-- run_isolated.sh 가 postgres 로 0001·0002 뒤에 실행하고, 적용 전후 checksum 으로 데이터 보존을 판정한다.
insert into auth.users (id, aud, role, email) values
  ('00000000-0000-4000-8000-0000000000c1', 'authenticated', 'authenticated', 'seed-c1@test.invalid'),
  ('00000000-0000-4000-8000-0000000000c2', 'authenticated', 'authenticated', 'seed-c2@test.invalid');
insert into public.jobs (id, user_id, status, input_key, model_version, pipeline_version, llm_cost_usd, finished_at) values
  ('seed_ok',   '00000000-0000-4000-8000-0000000000c1', 'ok',        'uploads/seed_ok/a.mp4',   'legacy-1.9.2', 'p1', 0.110000, now()),
  ('seed_fail', '00000000-0000-4000-8000-0000000000c1', 'failed',    'uploads/seed_fail/a.mp4', null,           null, null,     now()),
  ('seed_q',    '00000000-0000-4000-8000-0000000000c2', 'queued',    'uploads/seed_q/b.mp4',    null,           null, null,     null);
insert into public.job_steps (job_id, name, sec, maxrss_mb) values ('seed_ok', 'analyze', 12.5, 900.0);
insert into public.feedback (job_id, user_id, target, verdict, comment)
  values ('seed_ok', '00000000-0000-4000-8000-0000000000c1', 'overall', 'correct', 'seed');
insert into public.copyright_matches (job_id, type, raw) values ('seed_ok', 'music', '{"k":1}');
insert into public.labels (job_id, text, labels) values ('seed_ok', 'seed', '{L01}');
