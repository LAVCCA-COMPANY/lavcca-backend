-- 0016_jobs_canceled.sql — 사용자 작업 취소 상태(AI-04, 2026-12-15 PM 방향 승인). 초안: PM 승인 전 적용 금지.
-- jobs.status 허용 목록에 'canceled' 하나를 더한다. 기존 행·다른 컬럼·권한·함수는 그대로.
-- 예산(0011): release·sweep 은 'queued'·'running' 이 아닌 작업의 미묶음 예약을 풀고, 묶인 예약은 task_stopped 정산을 기다린다 → canceled 도 같은 경로.
-- 롤백: rollback/0016_jobs_canceled_down.sql (canceled 행이 있으면 거부 — 데이터를 바꾸지 않는다).
do $$
begin
  if exists (select 1 from pg_constraint where conrelid = 'public.jobs'::regclass and conname = 'jobs_status_check'
             and pg_get_constraintdef(oid) like '%canceled%') then
    raise exception '0016 이미 적용됨(jobs_status_check 에 canceled 있음) — 재실행하지 않는다';
  end if;
end $$;

alter table public.jobs drop constraint jobs_status_check;
alter table public.jobs add constraint jobs_status_check
  check (status in ('uploading', 'queued', 'running', 'ok', 'partial', 'failed', 'retry_later', 'canceled'));
