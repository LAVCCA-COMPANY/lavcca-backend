-- 0004_versions_agent_runs.sql — 모델·데이터셋 버전 추적 + 에이전트 실행 이력 (PM 승인 후 dev 에 SQL Editor 로 실행)
--
-- 설계: docs/SUPABASE_FINAL_ERD.md, 계약: docs/SUPABASE_SCHEMA_CONTRACT.md
-- 원칙: 기존 5개 테이블은 jobs 에 null 허용 FK 컬럼 2개만 더한다(기존 행·API·워커 쓰기 경로 그대로).
--       analysis_jobs 는 만들지 않는다 — jobs 가 분석 작업 1건이다(재분석 = 새 jobs 행).
--       새 테이블은 전부 RLS 켜고 정책 0개, anon/authenticated 권한 없음, service_role 만 필요한 권한.
--       버전 식별 컬럼은 트리거로 변경 불가, 참조는 ON DELETE RESTRICT(과거 결과의 참조가 사라지지 않는다).
--       에이전트 실행 이력은 오케스트레이터 원장의 사본(읽기 모델)이다 — 원장이 권위 있는 기록, 쓰기는 서버 수집기만.
-- 트랜잭션: SQL Editor 는 파일 전체를 한 트랜잭션으로 실행한다(psql 은 -1). 중간 실패 시 전부 취소.
-- 재실행: 아래 가드가 막는다(부분 적용 없음).
-- 검증: tests/0003_0004_verify.sql(읽기 전용) → tests/0003_0004_rls_test.sql(ROLLBACK)
-- 되돌리기: rollback/0004_versions_agent_runs_down.sql (새 테이블이 비어 있을 때만)

do $$
begin
  if to_regclass('public.jobs') is null then
    raise exception '0004: public.jobs 없음 — 0001 먼저';
  end if;
  if to_regclass('public.model_versions') is not null then
    raise exception '0004 이미 적용됨(public.model_versions 존재) — 재실행하지 않는다';
  end if;
end $$;

-- ── 공통 트리거 함수 (SECURITY INVOKER, 실행 권한은 아래에서 걷어낸다) ──────────
-- 인자로 받은 컬럼이 바뀌면 거부한다. 인자가 없으면 UPDATE 자체를 거부한다.
create function public.lavcca_immutable_columns() returns trigger
language plpgsql set search_path = '' as $$
declare c text;
begin
  if tg_nargs = 0 then
    raise exception '%.%: 변경 불가 행', tg_table_schema, tg_table_name using errcode = '55000';
  end if;
  foreach c in array tg_argv loop
    if (to_jsonb(old) -> c) is distinct from (to_jsonb(new) -> c) then
      raise exception '%.%.%: 변경 불가 컬럼', tg_table_schema, tg_table_name, c using errcode = '55000';
    end if;
  end loop;
  return new;
end $$;

-- ── 데이터셋 버전 (학습·평가·검색 인덱스 원천, 전부 변경 불가) ────────────────
create table public.dataset_versions (
  id               uuid primary key default gen_random_uuid(),
  dataset_family   text not null check (dataset_family ~ '^[a-z0-9][a-z0-9_.-]{0,63}$'),   -- controversy / casedb ...
  version          text not null check (version ~ '^[A-Za-z0-9][A-Za-z0-9_.+-]{0,63}$'),
  manifest_uri     text not null check (manifest_uri ~ '^s3://[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]/.+' and char_length(manifest_uri) <= 1024),
  manifest_sha256  text not null check (manifest_sha256 ~ '^[0-9a-f]{64}$'),
  taxonomy_version text check (char_length(taxonomy_version) <= 64),   -- config/controversy_labels.yaml 버전
  record_count     bigint check (record_count >= 0),
  notes            text check (char_length(notes) <= 2000),
  created_at       timestamptz not null default now(),
  unique (dataset_family, version)
);
create trigger dataset_versions_immutable before update on public.dataset_versions
  for each row execute function public.lavcca_immutable_columns();

-- ── 모델 버전 (S3 아티팩트 + 상태; 상태 변경은 model_status_history 에 자동 기록) ──
create table public.model_versions (
  id                          uuid primary key default gen_random_uuid(),
  model_family                text not null check (model_family ~ '^[a-z0-9][a-z0-9_.-]{0,63}$'),
  version                     text not null check (version ~ '^[A-Za-z0-9][A-Za-z0-9_.+-]{0,63}$'),
  artifact_uri                text not null check (artifact_uri ~ '^s3://[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]/.+' and char_length(artifact_uri) <= 1024),
  artifact_sha256             text not null check (artifact_sha256 ~ '^[0-9a-f]{64}$'),
  training_dataset_version_id uuid references public.dataset_versions (id) on delete restrict,
  status                      text not null default 'registered'
                              check (status in ('registered', 'shadow', 'active', 'retired', 'rolled_back')),
  status_approval_ref         text check (char_length(status_approval_ref) <= 200),   -- PM 승인 식별자(OTP·토큰 아님)
  notes                       text check (char_length(notes) <= 2000),
  created_at                  timestamptz not null default now(),
  unique (model_family, version)
);
create unique index model_versions_one_active_idx on public.model_versions (model_family) where status = 'active';
create index model_versions_training_dataset_idx on public.model_versions (training_dataset_version_id)
  where training_dataset_version_id is not null;
create trigger model_versions_immutable before update on public.model_versions
  for each row execute function public.lavcca_immutable_columns(
    'id', 'model_family', 'version', 'artifact_uri', 'artifact_sha256', 'training_dataset_version_id', 'created_at');

-- 상태 이력(배포·섀도·롤백). 추가만 한다(서버에 UPDATE/DELETE 권한 없음).
create table public.model_status_history (
  id               bigint generated always as identity primary key,
  model_version_id uuid not null references public.model_versions (id) on delete restrict,
  from_status      text,
  to_status        text not null,
  approval_ref     text check (char_length(approval_ref) <= 200),
  changed_by       text not null default current_user,
  changed_at       timestamptz not null default now()
);
create index model_status_history_model_idx on public.model_status_history (model_version_id, changed_at);

create function public.lavcca_model_status_log() returns trigger
language plpgsql set search_path = '' as $$
begin
  if tg_op = 'INSERT' or old.status is distinct from new.status then
    insert into public.model_status_history (model_version_id, from_status, to_status, approval_ref)
    values (new.id, case when tg_op = 'UPDATE' then old.status end, new.status, new.status_approval_ref);
  end if;
  return null;
end $$;
create trigger model_versions_status_log after insert or update of status on public.model_versions
  for each row execute function public.lavcca_model_status_log();

-- ── jobs ↔ 버전 (기존 문자열 model_version 유지) ─────────────────────────
-- dataset_version_id = 추론 시 쓴 데이터셋(사례 인덱스 등). 학습 데이터셋은 model_versions 쪽.
alter table public.jobs
  add column model_version_id   uuid references public.model_versions (id) on delete restrict,
  add column dataset_version_id uuid references public.dataset_versions (id) on delete restrict;
create index jobs_model_version_idx on public.jobs (model_version_id) where model_version_id is not null;
create index jobs_dataset_version_idx on public.jobs (dataset_version_id) where dataset_version_id is not null;

-- model_version_id 가 있으면 문자열 model_version 을 채우고(없을 때) 다르면 거부한다.
-- 끝난 작업(ok/partial/failed)에 한 번 기록된 버전 참조는 바꿀 수 없다(비어 있던 것의 검증된 백필만 허용).
create function public.lavcca_jobs_version_guard() returns trigger
language plpgsql set search_path = '' as $$
declare v text;
begin
  if tg_op = 'UPDATE' and old.status in ('ok', 'partial', 'failed')
     and ((old.model_version_id is not null and old.model_version_id is distinct from new.model_version_id)
          or (old.dataset_version_id is not null and old.dataset_version_id is distinct from new.dataset_version_id)) then
    raise exception 'jobs %: 끝난 작업의 버전 참조는 바꿀 수 없음', old.id using errcode = '55000';
  end if;
  if new.model_version_id is not null then
    select version into v from public.model_versions where id = new.model_version_id;
    if new.model_version is null then
      new.model_version := v;
    elsif v is not null and new.model_version <> v then
      raise exception 'jobs %: model_version(%)이 model_version_id 의 버전(%)과 다름', new.id, new.model_version, v
        using errcode = '23514';
    end if;
  end if;
  return new;
end $$;
create trigger jobs_version_guard before insert or update of model_version_id, dataset_version_id, model_version, status
  on public.jobs for each row execute function public.lavcca_jobs_version_guard();

-- ── 에이전트 실행 이력 (오케스트레이터 원장의 사본) ─────────────────────────
create table public.agent_runs (
  run_id           text primary key check (run_id ~ '^[A-Za-z0-9_.:-]{1,128}$'),
  task_id          text not null check (task_id ~ '^[A-Za-z0-9_.:-]{1,128}$'),
  parent_task_id   text check (parent_task_id ~ '^[A-Za-z0-9_.:-]{1,128}$'),
  agent_id         text not null check (agent_id ~ '^[a-z0-9][a-z0-9_.-]{0,63}$'),
  agent_role       text not null check (agent_role ~ '^[a-z0-9][a-z0-9_.-]{0,63}$'),
  status           text not null
                   check (status in ('queued', 'running', 'succeeded', 'failed', 'cancelled', 'blocked')),
  started_at       timestamptz,
  ended_at         timestamptz check (ended_at >= started_at),
  environment      text check (char_length(environment) <= 100),
  model            text check (char_length(model) <= 100),        -- 외부 LLM 모델 id
  model_version_id uuid references public.model_versions (id) on delete restrict,   -- 자체 모델이면
  input_tokens     bigint check (input_tokens >= 0),
  output_tokens    bigint check (output_tokens >= 0),
  cost_usd         numeric(12, 6) check (cost_usd >= 0),
  error_code       text check (char_length(error_code) <= 100),
  retry_count      int not null default 0 check (retry_count >= 0),
  approval_ref     text check (char_length(approval_ref) <= 200), -- 원장의 PM 승인 식별자(OTP·토큰 아님)
  ledger_sha256    text check (ledger_sha256 ~ '^[0-9a-f]{64}$'), -- 원장 레코드 digest(사본 대조용)
  created_at       timestamptz not null default now()
);
create index agent_runs_task_idx on public.agent_runs (task_id);
create index agent_runs_parent_task_idx on public.agent_runs (parent_task_id) where parent_task_id is not null;
create index agent_runs_agent_started_idx on public.agent_runs (agent_id, started_at desc);
create index agent_runs_model_version_idx on public.agent_runs (model_version_id) where model_version_id is not null;
create trigger agent_runs_immutable before update on public.agent_runs
  for each row execute function public.lavcca_immutable_columns(
    'run_id', 'task_id', 'parent_task_id', 'agent_id', 'agent_role', 'created_at');

create table public.agent_artifacts (
  id         bigint generated always as identity primary key,
  run_id     text not null references public.agent_runs (run_id) on delete restrict,
  direction  text not null check (direction in ('input', 'output')),
  kind       text not null check (kind ~ '^[a-z0-9][a-z0-9_.-]{0,31}$'),   -- diff / log / report / patch ...
  uri        text not null check (char_length(uri) between 1 and 1024),
  sha256     text check (sha256 ~ '^[0-9a-f]{64}$'),
  bytes      bigint check (bytes >= 0),
  created_at timestamptz not null default now(),
  unique (run_id, direction, uri)
);
create trigger agent_artifacts_immutable before update on public.agent_artifacts
  for each row execute function public.lavcca_immutable_columns();

-- ── RLS: 켜고 정책 없음 = 로그인 사용자에게 닫힘(service_role 만) ─────────────
alter table public.dataset_versions     enable row level security;
alter table public.model_versions       enable row level security;
alter table public.model_status_history enable row level security;
alter table public.agent_runs           enable row level security;
alter table public.agent_artifacts      enable row level security;

-- ── 권한 (최소 권한) ─────────────────────────────────────────────────
-- 기본 권한이 무엇이든(TRUNCATE·REFERENCES·TRIGGER·MAINTAIN 포함) 먼저 전부 걷고 필요한 것만 준다.
revoke all on table public.dataset_versions, public.model_versions, public.model_status_history,
  public.agent_runs, public.agent_artifacts from public, anon, authenticated, service_role;
revoke all on sequence public.model_status_history_id_seq, public.agent_artifacts_id_seq
  from public, anon, authenticated, service_role;
grant select, insert on table public.dataset_versions, public.model_status_history, public.agent_artifacts
  to service_role;
grant select, insert on table public.model_versions, public.agent_runs to service_role;
grant update (status, status_approval_ref, notes) on table public.model_versions to service_role;
grant update (status, started_at, ended_at, environment, model, model_version_id, input_tokens, output_tokens,
              cost_usd, error_code, retry_count, approval_ref, ledger_sha256)
  on table public.agent_runs to service_role;

revoke execute on function public.lavcca_immutable_columns(), public.lavcca_model_status_log(),
  public.lavcca_jobs_version_guard() from public, anon, authenticated;
