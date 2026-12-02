-- 0006_jobs_attempt_id.sql — 실행 시도 식별자 (초안, PM 승인 전 적용 금지)
--
-- 왜: 같은 작업이 재투입되면 ECS 태스크(시도)가 둘 이상 생길 수 있다. 상태·결과를 쓸 권한은 "현재 시도"에만 있어야 한다.
--   started_at 은 시각이라(시계에 의존, 다른 기록자가 바꿀 수 있음, S3 키로 쓰기 어려움) 식별자로 쓰지 않는다.
--   dispatcher 가 queued→running 으로 잡을 때마다 새 uuid 를 여기에 쓰고, 같은 값을 ECS 커맨드(--attempt-id)·
--   결과 폴더(ai-output/{id}/attempts/{attempt_id}/)·ECS STOPPED 이벤트(커맨드)로 넘긴다. 워커·task_stopped 의 갱신은
--   전부 id + status=running + attempt_id 조건(PostgREST 필터)이라 밀려난 시도는 0행 → 아무것도 못 바꾼다.
-- 변경: jobs 에 null 허용 uuid 컬럼 1개. 기존 행·권한·정책 그대로(service_role 은 테이블 UPDATE 로, 웹은 테이블 SELECT 로 읽기만).
-- 배포 순서: 이 마이그레이션 → dispatcher·task_stopped Lambda + 워커 이미지(같은 커밋). 되돌리기는 그 반대(rollback/0006_…_down.sql).
-- 검증: tests/0006_verify.sql(읽기 전용) → tests/0006_test.sql(ROLLBACK)

do $$
begin
  if not exists (select 1 from pg_attribute where attrelid = 'public.jobs'::regclass and attname = 'submitted_at') then
    raise exception '0006: 0005 먼저(jobs.submitted_at 없음)';
  end if;
  if exists (select 1 from pg_attribute where attrelid = 'public.jobs'::regclass and attname = 'attempt_id') then
    raise exception '0006 이미 적용됨(jobs.attempt_id 존재) — 재실행하지 않는다';
  end if;
end $$;

alter table public.jobs add column attempt_id uuid;
comment on column public.jobs.attempt_id is
  '현재 실행 시도(dispatcher 가 잡을 때마다 새 uuid). 워커·task_stopped 는 이 값이 같을 때만 상태를 쓴다';
