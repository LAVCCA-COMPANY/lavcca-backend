-- post_restore.sql — 논리 백업(pg_dump) 복원 직후 권한·이벤트 트리거를 마이그레이션 상태로 되돌린다 (PM 승인 후)
--
-- 왜: 복원 대상 DB 의 기본 권한(ALTER DEFAULT PRIVILEGES)이 복원으로 새로 만든 테이블·함수에 붙는다.
--   덤프의 GRANT/REVOKE 는 그것을 걷지 않으므로 anon/authenticated 가 테이블 전체 권한·특권 함수 EXECUTE 를 다시 얻는다
--   (격리 테스트 run_isolated.sh 6단계에서 재현: 0001_jobs_verify 의 권한 검사 실패, anon 이 jobs 를 읽음).
--   또 이벤트 트리거는 클러스터 객체라 `pg_dump -n public` 에 없다 → RLS 자동 활성화가 조용히 사라진다.
-- 내용: 0001·0002·0003·0004·0005·0009·0010·0011·0017 의 권한 부분을 다시 실행하고, rls_auto_enable() 이 있는데 이벤트 트리거가 없으면 만든다
--   (데이터·테이블 구조 변경 없음). 몇 번 실행해도 결과가 같다. postgres 로 실행(SQL Editor).
-- 다음: tests/0001_jobs_verify.sql 8/8(0017 표식이 있으면 + tests/0017_verify.sql 전부 ok), tests/0003_0004_verify.sql 전부 ok 를 확인한 뒤에만 서비스를 다시 연다.
--
-- 고객(authenticated)의 jobs·copyright_matches 조회 권한(I4): 근거는 0017 표식(jobs 표 주석)뿐이다.
--   열 권한(ACL)은 권한 없는 덤프(pg_dump -x·--no-privileges)에서 사라지므로 근거로 쓰지 않는다.
--   · 표식 있음 → 0017 상태(허용 열만).
--   · 표식 없음 → 0017 전 백업인지, 표식이 빠진 덤프(--no-comments 등)인지 알 수 없다 → 조회 권한을 주지 않는다(fail closed).
--     경고를 남기고 0001_jobs_verify 가 실패한다 = 서비스 재개 금지. PM 이 마이그레이션 기록으로 "0017 전 백업"임을 확인한 경우에만
--     이 파일 맨 앞에 다음 한 줄을 붙여 다시 실행한다(0001 상태 = 표 전체 SELECT):
--       select set_config('lavcca.restore_without_0017', 'confirmed', true);   -- true = 이 트랜잭션만(세션에 남아 다음 복원에 새지 않게)
--     0017 을 쓰기로 하면 표식 없이 막힌 이 상태에 migrations/0017 을 그대로 적용하면 된다.

-- 0017 표식을 먼저 읽는다(아래는 권한만 바꾸고 주석은 건드리지 않는다)
select set_config('lavcca.m0017', (coalesce(obj_description('public.jobs'::regclass, 'pg_class'), '') like 'lavcca:migration=0017%')::text, false);

-- 0001 + 0002: 기존 5개 테이블
revoke all on table public.jobs, public.job_steps, public.feedback, public.copyright_matches, public.labels
  from public, anon, authenticated;   -- service_role 은 0001 처럼 기본 권한 유지
revoke all on sequence public.job_steps_id_seq, public.feedback_id_seq, public.copyright_matches_id_seq,
  public.labels_id_seq from public, anon, authenticated;
grant select on table public.feedback to authenticated;
grant insert (job_id, target, target_ref, verdict, comment) on table public.feedback to authenticated;
-- jobs·copyright_matches 고객 조회: 0017 표식 → 허용 열만 / PM 확인한 0017 전 백업 → 0001 상태 / 그 밖 → 주지 않음(위 설명)
do $$
begin
  if current_setting('lavcca.m0017') = 'true' then
    grant select (id, status, input_name, include_copyright, created_at, submitted_at, started_at, finished_at)
      on table public.jobs to authenticated;
    if exists (select 1 from pg_attribute where attrelid = 'public.jobs'::regclass and attname = 'risk_genre' and not attisdropped) then
      grant select (risk_genre) on table public.jobs to authenticated;
    end if;
  elsif current_setting('lavcca.restore_without_0017', true) = 'confirmed' then
    grant select on table public.jobs, public.copyright_matches to authenticated;   -- 0001 상태(PM 확인: 0017 전 백업)
  else
    raise warning 'post_restore: 0017 표식 없음 — 고객 jobs·copyright_matches 조회 권한을 복구하지 않았다. PM 확인 전 서비스 재개 금지(파일 머리말 참고)';
  end if;
end $$;
grant select, insert, update, delete
  on table public.jobs, public.job_steps, public.feedback, public.copyright_matches, public.labels
  to service_role;

-- 0003: 특권 함수 + 이벤트 트리거(함수가 있을 때만)
do $$
begin
  if to_regprocedure('public.rls_auto_enable()') is not null then
    revoke execute on function public.rls_auto_enable() from public, anon, authenticated;
    if not exists (select 1 from pg_event_trigger where evtfoid = 'public.rls_auto_enable()'::regprocedure) then
      create event trigger ensure_rls on ddl_command_end
        when tag in ('CREATE TABLE', 'CREATE TABLE AS', 'SELECT INTO')
        execute function public.rls_auto_enable();
    end if;
  end if;
end $$;

-- 0004: 새 테이블·트리거 함수(있을 때만 — 0004 전 백업 복원이면 건너뛴다)
do $$
begin
  if to_regclass('public.model_versions') is null then
    return;
  end if;
  revoke all on table public.dataset_versions, public.model_versions, public.model_status_history,
    public.agent_runs, public.agent_artifacts from public, anon, authenticated, service_role;
  revoke all on sequence public.model_status_history_id_seq, public.agent_artifacts_id_seq
    from public, anon, authenticated, service_role;
  grant select, insert on table public.dataset_versions, public.model_status_history, public.agent_artifacts,
    public.model_versions, public.agent_runs to service_role;
  grant update (status, status_approval_ref, notes) on table public.model_versions to service_role;
  grant update (status, started_at, ended_at, environment, model, model_version_id, input_tokens, output_tokens,
                cost_usd, error_code, retry_count, approval_ref, ledger_sha256)
    on table public.agent_runs to service_role;
  revoke execute on function public.lavcca_immutable_columns(), public.lavcca_model_status_log(),
    public.lavcca_jobs_version_guard() from public, anon, authenticated;
end $$;

-- 0005: 작업 생성 함수(있을 때만). 복원 대상 기본 권한이 anon/authenticated 에 EXECUTE 를 다시 준다
do $$
begin
  if to_regprocedure('public.lavcca_create_job(text,uuid,text,text,boolean,integer)') is null then
    return;
  end if;
  revoke execute on function public.lavcca_create_job(text, uuid, text, text, boolean, integer),
    public.lavcca_jobs_submitted_at() from public, anon, authenticated;
  grant execute on function public.lavcca_create_job(text, uuid, text, text, boolean, integer) to service_role;
end $$;

-- 0009: 내부 팀원 신원 테이블(있을 때만). 복원 대상 기본 권한이 anon/authenticated 에 전체 권한을 다시 준다 → service_role 읽기·등록·수정만
do $$
begin
  if to_regclass('public.internal_principals') is null then
    return;
  end if;
  revoke all on table public.internal_principals from public, anon, authenticated, service_role;
  grant select, insert, update on table public.internal_principals to service_role;
end $$;

-- 0010: 내부 작업 생성 함수(있을 때만). 복원 대상 기본 권한이 anon/authenticated 에 EXECUTE 를 다시 준다 → service_role 만
do $$
begin
  if to_regprocedure('public.lavcca_create_internal_job(text,text,text,text,boolean)') is null then
    return;
  end if;
  revoke execute on function public.lavcca_create_internal_job(text, text, text, text, boolean) from public, anon, authenticated;
  grant execute on function public.lavcca_create_internal_job(text, text, text, text, boolean) to service_role;
end $$;

-- 0011: 비용 원장(있을 때만). 복원 대상 기본 권한이 anon/authenticated/service_role 에 테이블 전체 권한과 함수 EXECUTE 를 다시 준다
--   → 0011 과 같게: 테이블은 service_role 읽기만(외부 스냅숏은 없음), 원장 RPC 7개만 service_role 실행, 도우미는 실행 불가
do $$
begin
  if to_regclass('public.cost_ledger') is null then
    return;
  end if;
  revoke all on table public.budget_pools, public.budget_buckets, public.budget_program, public.principal_budget,
    public.control_flags, public.estimate_params, public.cost_ledger, public.cost_external_snapshots
    from public, anon, authenticated, service_role;
  revoke all on sequence public.cost_ledger_id_seq, public.cost_external_snapshots_id_seq from public, anon, authenticated, service_role;
  grant select on table public.budget_pools, public.budget_buckets, public.budget_program, public.principal_budget,
    public.control_flags, public.estimate_params, public.cost_ledger to service_role;
  revoke execute on function public.lavcca_append_only(), public.lavcca_budget_month(timestamptz),
    public.lavcca_budget_used(date, text, text, boolean), public.lavcca_budget_estimate(boolean),
    public.lavcca_budget_reserve_locked(text, text), public.lavcca_budget_open(text),
    public.lavcca_budget_close_locked(text, smallint, numeric, text, jsonb),
    public.lavcca_budget_submit(text, text, uuid, bigint), public.lavcca_budget_prepare_run(text, text),
    public.lavcca_budget_bind(text, text), public.lavcca_budget_settle(text, text, integer, numeric, jsonb),
    public.lavcca_budget_release(text, text), public.lavcca_budget_sweep(), public.lavcca_budget_status(text)
    from public, anon, authenticated, service_role;
  grant execute on function public.lavcca_budget_submit(text, text, uuid, bigint), public.lavcca_budget_prepare_run(text, text),
    public.lavcca_budget_bind(text, text), public.lavcca_budget_settle(text, text, integer, numeric, jsonb),
    public.lavcca_budget_release(text, text), public.lavcca_budget_sweep(), public.lavcca_budget_status(text)
    to service_role;
end $$;
