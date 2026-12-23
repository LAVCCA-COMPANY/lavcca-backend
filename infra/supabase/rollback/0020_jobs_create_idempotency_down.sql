-- 0020 되돌리기: lavcca_create_job_keyed·색인·제약·컬럼 2개 삭제. 한 트랜잭션(psql -1).
-- 먼저 API Lambda 의 CREATE_IDEMPOTENCY_ENABLED 를 지운다(함수가 없는데 켜져 있으면 키 있는 작업 생성이 실패한다).
-- 잃는 것: 작업별 요청 키 기록(이후 같은 키 재요청은 새 작업이 된다). 다른 행·기존 함수·권한은 그대로.
do $$
begin
  if not exists (select 1 from pg_attribute where attrelid = 'public.jobs'::regclass and attname = 'idempotency_key' and not attisdropped) then
    raise exception '0020 롤백 거부: jobs.idempotency_key 없음';
  end if;
end $$;
drop function public.lavcca_create_job_keyed(text, uuid, text, text, boolean, integer, text, text, integer, text[], text[]);
drop index public.jobs_user_idempotency_key_uidx;
alter table public.jobs drop constraint jobs_request_hash_with_key, drop constraint jobs_idempotency_key_format,
  drop column request_hash, drop column idempotency_key;
