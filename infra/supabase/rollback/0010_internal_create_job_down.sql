-- 0010_internal_create_job_down.sql — 0010 되돌리기 (PM 승인 후, dev 전용, 한 트랜잭션)
-- 먼저 api Lambda 를 0010 이전 버전으로 되돌린다(새 코드는 이 함수를 부른다). 함수만 지운다 — 이미 만들어진 내부 작업 행은 그대로 둔다.
drop function public.lavcca_create_internal_job(text, text, text, text, boolean);
