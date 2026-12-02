-- 0005_jobs_daily_limit_submitted_at.sql — 일일 작업 수 원자적 제한 + 제출 시각 (초안, PM 승인 전 적용 금지)
--
-- 왜:
--   1. api.py 가 count → insert 를 따로 불러 동시 요청이 둘 다 한도 안으로 보고 함께 넣는다(한도 초과, run_isolated.sh 에서 재현).
--      → lavcca_create_job(): 사용자별 트랜잭션 잠금 아래에서 세고 넣는다. API 는 이 함수 하나만 부른다(PostgREST RPC).
--   2. reconcile 의 queued 시간 초과(QUEUED_MAX_SEC)가 created_at 기준이라, 만든 지 오래된 작업을 늦게 제출하면 바로 failed.
--      → jobs.submitted_at: uploading → queued 로 바뀔 때 트리거가 now() 로 채운다(옛 API 그대로여도 채워진다).
-- 기존 행·컬럼·권한은 그대로. jobs 에 null 허용 컬럼 1개 + 트리거 1개 + 함수 2개. 기존 queued 이후 행은 submitted_at 을 채운다(백필).
-- 배포 순서: 이 마이그레이션 → dispatcher·API Lambda. 되돌리기는 그 반대(rollback/0005_…_down.sql).
-- 트랜잭션: SQL Editor 는 파일 전체를 한 트랜잭션으로(psql 은 -1). 재실행: 가드가 막는다.
-- 검증: tests/0005_verify.sql(읽기 전용) → tests/0005_test.sql(ROLLBACK)

do $$
begin
  if to_regclass('public.model_versions') is null then
    raise exception '0005: 0004 먼저(public.model_versions 없음)';
  end if;
  if exists (select 1 from pg_attribute where attrelid = 'public.jobs'::regclass and attname = 'submitted_at') then
    raise exception '0005 이미 적용됨(jobs.submitted_at 존재) — 재실행하지 않는다';
  end if;
end $$;

-- ── 제출 시각 ─────────────────────────────────────────────────────────
alter table public.jobs add column submitted_at timestamptz;   -- 처음 queued 가 된 시각(대기열 시간 초과 기준)

-- 기존 행: 제출된 적 있는 작업은 알 수 있는 가장 이른 시각으로(started_at 이 없으면 created_at — 기존 판정과 같다)
update public.jobs set submitted_at = coalesce(started_at, created_at) where status <> 'uploading';

create function public.lavcca_jobs_submitted_at() returns trigger
language plpgsql set search_path = '' as $$
begin
  -- 제출(uploading→queued)마다 새로. reconcile 의 running→queued 재투입은 원래 제출 시각을 유지한다
  if new.status = 'queued' and (tg_op = 'INSERT' or old.status = 'uploading') then
    new.submitted_at := now();
  end if;
  return new;
end $$;
create trigger jobs_submitted_at before insert or update of status on public.jobs
  for each row execute function public.lavcca_jobs_submitted_at();

create index jobs_queued_submitted_idx on public.jobs (submitted_at) where status = 'queued';   -- reconcile 조회

-- ── 일일 한도 안에서만 작업 생성 ───────────────────────────────────────
-- 반환: true = 만들었음, false = 오늘(KST) 이미 p_daily_limit 건. 같은 사용자의 호출은 잠금으로 한 줄로 선다(다른 사용자와는 무관).
-- SECURITY INVOKER: service_role 의 jobs INSERT 권한(0002)으로 쓴다. anon/authenticated 는 실행 권한이 없다.
create function public.lavcca_create_job(p_id text, p_user_id uuid, p_input_key text, p_input_name text,
                                         p_include_copyright boolean, p_daily_limit integer)
returns boolean
language plpgsql set search_path = '' as $$
begin
  if p_daily_limit is null or p_daily_limit < 1 then
    raise exception 'p_daily_limit 는 1 이상: %', p_daily_limit using errcode = '22023';
  end if;
  -- 트랜잭션 끝(커밋·롤백)에 풀린다. 키는 사용자별 — count 와 insert 사이에 같은 사용자의 다른 호출이 끼지 못한다
  perform pg_advisory_xact_lock(hashtextextended('lavcca_create_job:' || p_user_id::text, 0));
  if (select count(*) from public.jobs
      where user_id = p_user_id
        and created_at >= date_trunc('day', now() at time zone 'Asia/Seoul') at time zone 'Asia/Seoul') >= p_daily_limit then
    return false;
  end if;
  insert into public.jobs (id, user_id, status, input_key, input_name, include_copyright)
    values (p_id, p_user_id, 'uploading', p_input_key, p_input_name, coalesce(p_include_copyright, true));
  return true;
end $$;

-- Supabase 기본 권한이 새 함수에 PUBLIC/anon/authenticated EXECUTE 를 준다 → 걷어내고 서버에만
revoke execute on function public.lavcca_create_job(text, uuid, text, text, boolean, integer),
  public.lavcca_jobs_submitted_at() from public, anon, authenticated;
grant execute on function public.lavcca_create_job(text, uuid, text, text, boolean, integer) to service_role;
