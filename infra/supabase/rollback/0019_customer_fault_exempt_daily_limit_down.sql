-- 0019 되돌리기: lavcca_create_job_v2 삭제. 데이터 변경 없음. 한 트랜잭션(psql -1).
-- 먼저 API Lambda 의 DAILY_FAULT_EXEMPT_MAX 를 지운다(함수가 없는데 켜져 있으면 작업 생성이 실패한다).
do $$
begin
  if to_regprocedure('public.lavcca_create_job_v2(text, uuid, text, text, boolean, integer, integer, text[], text[])') is null then
    raise exception '0019 롤백 거부: lavcca_create_job_v2 없음';
  end if;
end $$;
drop function public.lavcca_create_job_v2(text, uuid, text, text, boolean, integer, integer, text[], text[]);
