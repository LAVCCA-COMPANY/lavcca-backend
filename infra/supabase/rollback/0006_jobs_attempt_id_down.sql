-- 0006_jobs_attempt_id_down.sql — 0006 되돌리기 (PM 승인 후, dev 전용)
--
-- 먼저 dispatcher·task_stopped Lambda 와 워커 이미지를 0006 이전 것으로 되돌리고, 새 코드로 띄운 태스크가 없는지 확인한다
-- (새 워커·task_stopped 는 attempt_id 조건으로 쓰므로 컬럼이 없으면 상태 기록이 전부 실패한다).
-- 잃는 것: 각 작업의 마지막 시도 식별자(결과 폴더 이름은 jobs.report_prefix 에 그대로 남는다). 한 트랜잭션으로.

alter table public.jobs drop column attempt_id;
