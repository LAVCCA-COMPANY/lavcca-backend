-- 0005_jobs_daily_limit_submitted_at_down.sql — 0005 되돌리기 (PM 승인 후, dev 전용)
--
-- 먼저 API·dispatcher Lambda 를 0005 이전 코드로 되돌린다(새 API 는 lavcca_create_job 을, 새 dispatcher 는 submitted_at 을 쓴다).
-- 0005 가 만든 것만 지운다. 잃는 것: jobs.submitted_at 값(파생 값 — 되돌린 뒤 reconcile 은 다시 created_at 기준).
-- CASCADE 를 쓰지 않는다: 예상 밖 의존 객체가 있으면 오류로 전체 취소된다. 한 트랜잭션으로 실행(SQL Editor / psql -1).

drop function public.lavcca_create_job(text, uuid, text, text, boolean, integer);
drop trigger jobs_submitted_at on public.jobs;
drop function public.lavcca_jobs_submitted_at();
drop index public.jobs_queued_submitted_idx;
alter table public.jobs drop column submitted_at;
