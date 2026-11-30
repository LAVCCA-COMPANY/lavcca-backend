-- 0003_0004_rls_test.sql — 0003·0004 권한·RLS·무결성 동작 테스트. 끝에서 ROLLBACK 하므로 DB 에 아무것도 남지 않는다.
-- 실행: postgres 로 파일 전체(SQL Editor 또는 psql -v ON_ERROR_STOP=1). 0001_jobs_rls_test.sql 과 같은 방식.
-- 각 검사는 기대 SQLSTATE 를 적는다: 42501 권한/RLS 거부, 55000 변경 불가 트리거, 23503 FK RESTRICT,
--   23505 UNIQUE, 23514 CHECK. 다른 오류이거나 성공하면 예외로 멈춘다. 끝까지 오면 마지막 SELECT 가 'PASS', 0, 0.
-- 사용자 A = ...0a, B = ...0b, 버전 계열 rlstest_* (가짜, ROLLBACK 으로 사라짐 — 실제 데이터와 겹치지 않게)

begin;

-- ── 픽스처 (postgres = 테이블 소유자 → RLS 미적용) ──────────────────────
insert into auth.users (id, aud, role, email) values
  ('00000000-0000-4000-8000-00000000000a', 'authenticated', 'authenticated', 'rls-a@test.invalid'),
  ('00000000-0000-4000-8000-00000000000b', 'authenticated', 'authenticated', 'rls-b@test.invalid');
insert into public.jobs (id, user_id, status, input_key) values
  ('rlsA_run', '00000000-0000-4000-8000-00000000000a', 'running', 'uploads/rlsA_run/a.mp4'),
  ('rlsB_ok',  '00000000-0000-4000-8000-00000000000b', 'ok',      'uploads/rlsB_ok/b.mp4');
insert into public.dataset_versions (id, dataset_family, version, manifest_uri, manifest_sha256) values
  ('00000000-0000-4000-8000-0000000000d1', 'rlstest_casedb', '2026.11.0', 's3://lavcca-dev-datalake/datasets/casedb/2026.11.0/manifest.json',
   repeat('a', 64));
insert into public.model_versions (id, model_family, version, artifact_uri, artifact_sha256, training_dataset_version_id) values
  ('00000000-0000-4000-8000-0000000000e1', 'rlstest_controversy', '1.9.3', 's3://lavcca-dev-datalake/models/controversy/1.9.3/model.tar.gz',
   repeat('b', 64), '00000000-0000-4000-8000-0000000000d1');
update public.jobs set model_version_id = '00000000-0000-4000-8000-0000000000e1' where id = 'rlsB_ok';  -- 끝난 작업이지만 null→값(백필)은 허용
insert into public.agent_runs (run_id, task_id, agent_id, agent_role, status) values
  ('rlsRun1', 'rls-task-1', 'claude-code', 'implementer', 'running');

-- 소유자 상태: 0004 트리거가 처음 기록을 막지 않아야 하고 문자열 버전을 채운다
do $$
begin
  assert (select model_version from public.jobs where id = 'rlsB_ok') = '1.9.3', 'jobs.model_version 자동 채움';
  assert (select count(*) from public.model_status_history
          where model_version_id = '00000000-0000-4000-8000-0000000000e1' and to_status = 'registered') = 1,
         '등록 시 상태 이력 1건';
end $$;

-- ── 1. anon: 새 테이블·특권 함수 모두 거부 ────────────────────────────────
set local role anon;
do $$
declare q text;
begin
  foreach q in array array[
    'select 1 from public.dataset_versions', 'select 1 from public.model_versions',
    'select 1 from public.model_status_history', 'select 1 from public.agent_runs', 'select 1 from public.agent_artifacts',
    'insert into public.agent_runs (run_id, task_id, agent_id, agent_role, status) values (''x'', ''t'', ''a'', ''r'', ''queued'')',
    'truncate public.model_versions', 'truncate public.agent_runs',
    'select public.rls_auto_enable()']                         -- 0003: EXECUTE 없음 → 42501(호출 형식 오류보다 먼저)
  loop
    begin
      execute q;
      raise exception 'anon 성공하면 안 됨: %', q using errcode = 'P0001';
    exception when insufficient_privilege then null;
    end;
  end loop;
end $$;
reset role;

-- ── 2. authenticated(A): 새 테이블 거부, jobs 는 자기 것만 ──────────────────
set local role authenticated;
select set_config('request.jwt.claims', '{"sub":"00000000-0000-4000-8000-00000000000a","role":"authenticated"}', true);
do $$
declare q text;
begin
  assert (select count(*) from public.jobs) = 1, 'A: jobs 는 자기 것 1건만';
  assert not exists (select 1 from public.jobs where id = 'rlsB_ok'), 'A: B 의 작업(버전 포함)이 보임';
  foreach q in array array[
    'select 1 from public.dataset_versions', 'select 1 from public.model_versions',
    'select 1 from public.model_status_history', 'select 1 from public.agent_runs', 'select 1 from public.agent_artifacts',
    'insert into public.model_versions (model_family, version, artifact_uri, artifact_sha256) values (''x'', ''1'', ''s3://bkt/x'', repeat(''c'', 64))',
    'update public.model_versions set status = ''active''',
    'delete from public.agent_runs',
    'truncate public.dataset_versions',
    'update public.jobs set model_version_id = null where id = ''rlsA_run''',   -- 버전 기록은 서버만
    'select public.rls_auto_enable()']
  loop
    begin
      execute q;
      raise exception 'authenticated 성공하면 안 됨: %', q using errcode = 'P0001';
    exception when insufficient_privilege then null;
    end;
  end loop;
end $$;
reset role;

-- ── 3. service_role: 서버 쓰기 경로 + 무결성 ─────────────────────────────
set local role service_role;
select set_config('request.jwt.claims', '', true);
do $$
declare
  c text[];
  cases text[] := array[
    -- 권한 경계(컬럼 GRANT·추가 전용)
    ['update public.model_versions set artifact_uri = ''s3://bkt/y''', '42501'],
    ['update public.model_versions set version = ''9''', '42501'],
    ['delete from public.model_versions', '42501'],
    ['update public.dataset_versions set notes = ''x''', '42501'],
    ['delete from public.dataset_versions', '42501'],
    ['update public.model_status_history set to_status = ''x''', '42501'],
    ['delete from public.model_status_history', '42501'],
    ['update public.agent_runs set task_id = ''other''', '42501'],
    ['delete from public.agent_runs', '42501'],
    ['update public.agent_artifacts set uri = ''x''', '42501'],
    ['truncate public.agent_runs', '42501'],
    -- 무결성
    ['insert into public.model_versions (model_family, version, artifact_uri, artifact_sha256) values (''rlstest_controversy'', ''1.9.3'', ''s3://bkt/z'', repeat(''d'', 64))', '23505'],
    ['insert into public.model_versions (model_family, version, artifact_uri, artifact_sha256) values (''rlstest_controversy'', ''2.0'', ''http://x/z'', repeat(''d'', 64))', '23514'],
    ['insert into public.model_versions (model_family, version, artifact_uri, artifact_sha256) values (''rlstest_controversy'', ''2.0'', ''s3://bkt/z'', ''nothex'')', '23514'],
    ['insert into public.agent_runs (run_id, task_id, agent_id, agent_role, status) values (''rlsRun1'', ''t'', ''a'', ''r'', ''queued'')', '23505'],
    ['insert into public.agent_runs (run_id, task_id, agent_id, agent_role, status, started_at, ended_at) values (''rlsRun2'', ''t'', ''a'', ''r'', ''failed'', now(), now() - interval ''1 min'')', '23514'],
    ['insert into public.agent_runs (run_id, task_id, agent_id, agent_role, status) values (''rlsRun3'', ''t'', ''a'', ''r'', ''bogus'')', '23514'],
    ['insert into public.agent_artifacts (run_id, direction, kind, uri) values (''no-such-run'', ''output'', ''diff'', ''s3://bkt/d'')', '23503'],
    ['update public.jobs set model_version_id = gen_random_uuid() where id = ''rlsSvc''', '23503'],
    ['update public.jobs set model_version = ''other'', model_version_id = ''00000000-0000-4000-8000-0000000000e1'' where id = ''rlsA_run''', '23514'],
    ['update public.jobs set model_version_id = null where id = ''rlsB_ok''', '55000']];  -- 끝난 작업의 버전 참조 고정
begin
  -- 정상 경로: 버전 등록·상태 전환(섀도 → 활성 → 롤백)·이력 자동 기록
  insert into public.model_versions (id, model_family, version, artifact_uri, artifact_sha256)
    values ('00000000-0000-4000-8000-0000000000e2', 'rlstest_controversy', '2.0.0', 's3://lavcca-dev-datalake/models/controversy/2.0.0/m.tar.gz', repeat('c', 64));
  update public.model_versions set status = 'shadow', status_approval_ref = 'PM-APPROVAL-1' where id = '00000000-0000-4000-8000-0000000000e2';
  update public.model_versions set status = 'active', status_approval_ref = 'PM-APPROVAL-2' where id = '00000000-0000-4000-8000-0000000000e2';
  begin
    update public.model_versions set status = 'active' where id = '00000000-0000-4000-8000-0000000000e1';
    raise exception '같은 계열 활성 모델 2개가 허용됨' using errcode = 'P0001';
  exception when unique_violation then null;
  end;
  update public.model_versions set status = 'rolled_back', status_approval_ref = 'PM-APPROVAL-3' where id = '00000000-0000-4000-8000-0000000000e2';
  update public.model_versions set status = 'active' where id = '00000000-0000-4000-8000-0000000000e1';
  assert (select string_agg(coalesce(from_status, '-') || '>' || to_status || ':' || coalesce(approval_ref, '-'), ',' order by id)
          from public.model_status_history where model_version_id = '00000000-0000-4000-8000-0000000000e2')
         = '->registered:-,registered>shadow:PM-APPROVAL-1,shadow>active:PM-APPROVAL-2,active>rolled_back:PM-APPROVAL-3',
         '상태 이력';

  -- 워커 경로: 실행 중 작업에 버전 기록 → 문자열 호환 → 종료
  update public.jobs set model_version_id = '00000000-0000-4000-8000-0000000000e1',
                         dataset_version_id = '00000000-0000-4000-8000-0000000000d1' where id = 'rlsA_run';
  assert (select model_version from public.jobs where id = 'rlsA_run') = '1.9.3', '워커: 문자열 model_version 채움';
  update public.jobs set status = 'ok', finished_at = now() where id = 'rlsA_run';
  update public.jobs set error = null, report_prefix = 's3://x/' where id = 'rlsA_run';   -- 기존 워커 PATCH 는 그대로 된다
  assert (select m.version || '/' || d.version from public.jobs j
          join public.model_versions m on m.id = j.model_version_id
          join public.dataset_versions d on d.id = j.dataset_version_id where j.id = 'rlsA_run') = '1.9.3/2026.11.0',
         '분석 결과 → 사용 버전 추적';
  -- 버전 없는 기존 쓰기 경로(api insert)도 그대로
  insert into public.jobs (id, user_id, input_key) values ('rlsSvc', '00000000-0000-4000-8000-00000000000a', 'uploads/rlsSvc/a.mp4');
  update public.jobs set model_version = 'legacy-string' where id = 'rlsSvc';

  -- 에이전트 실행 이력: 수집기 경로
  update public.agent_runs set status = 'succeeded', started_at = now() - interval '5 min', ended_at = now(),
         model = 'claude-opus-5-5', input_tokens = 1000, output_tokens = 200, cost_usd = 0.012345,
         retry_count = 1, approval_ref = 'PM-APPROVAL-4', ledger_sha256 = repeat('e', 64) where run_id = 'rlsRun1';
  insert into public.agent_runs (run_id, task_id, parent_task_id, agent_id, agent_role, status, error_code)
    values ('rlsRun2', 'rls-task-2', 'rls-task-1', 'codex', 'reviewer', 'failed', 'AGENT_ERROR');
  insert into public.agent_artifacts (run_id, direction, kind, uri, sha256, bytes) values
    ('rlsRun1', 'input', 'task', 'git:lavcca-backend@abc123', null, null),
    ('rlsRun1', 'output', 'diff', 's3://lavcca-dev-datalake/experiments/runs/rlsRun1/diff.patch', repeat('f', 64), 1234);
  assert (select count(*) from public.agent_runs where parent_task_id = 'rls-task-1') = 1, '부모 작업 추적';

  foreach c slice 1 in array cases loop
    begin
      execute c[1];
      raise exception 'service_role 성공하면 안 됨: %', c[1] using errcode = 'P0001';
    exception when others then
      if sqlstate <> c[2] then
        raise exception 'service_role 기대 % 인데 %: % (%)', c[2], sqlstate, c[1], sqlerrm;
      end if;
    end;
  end loop;
end $$;
reset role;

-- ── 4. 소유자(postgres, SQL Editor)도 식별 컬럼·참조된 버전은 못 바꾼다 ──────────
do $$
declare
  c text[];
  cases text[] := array[
    ['update public.model_versions set artifact_sha256 = repeat(''0'', 64)', '55000'],
    ['update public.dataset_versions set notes = ''x''', '55000'],
    ['update public.agent_runs set agent_id = ''other''', '55000'],
    ['update public.agent_artifacts set bytes = 0', '55000'],
    ['delete from public.model_versions where id = ''00000000-0000-4000-8000-0000000000e1''', '23503'],
    ['delete from public.dataset_versions', '23503'],
    ['delete from public.agent_runs where run_id = ''rlsRun1''', '23503']];
begin
  foreach c slice 1 in array cases loop
    begin
      execute c[1];
      raise exception '소유자 성공하면 안 됨: %', c[1] using errcode = 'P0001';
    exception when others then
      if sqlstate <> c[2] then
        raise exception '소유자 기대 % 인데 %: % (%)', c[2], sqlstate, c[1], sqlerrm;
      end if;
    end;
  end loop;
end $$;

-- ── 5. 0003 뒤에도 이벤트 트리거가 새 public 테이블에 RLS 를 켠다 ────────────────
do $$
begin
  if to_regprocedure('public.rls_auto_enable()') is null then
    raise notice 'rls_auto_enable 없음 — 5번 검사 생략';
    return;
  end if;
  create table public.zz_rls_probe (id int);
  assert (select relrowsecurity from pg_class where oid = 'public.zz_rls_probe'::regclass), '이벤트 트리거: RLS 자동 활성화 안 됨';
  drop table public.zz_rls_probe;
end $$;

rollback;

select 'PASS' as result,
       (select count(*) from auth.users where email like 'rls-_@test.invalid') as leftover_users,
       (select count(*) from public.agent_runs where run_id like 'rlsRun%') as leftover_runs;
