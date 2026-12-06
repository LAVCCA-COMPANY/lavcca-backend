-- 0009_internal_principals_down.sql — 0009 되돌리기 (PM 승인 후, dev 전용, 한 트랜잭션)
--
-- 먼저 Permission Set 의 execute-api 권한과 API GW 내부 라우트를 제거하고 api Lambda 를 이전 버전으로 되돌린다.
-- 내부 작업 행(owner_principal 이 있는 jobs)이 하나라도 있으면 거부한다 — user_id NOT NULL 을 되살릴 수 없고, 지우면 기록을 잃는다.
-- 그 경우: 행을 CSV 로 내보내 PM 이 보관 여부를 정한 뒤, 하위 행(job_steps 등)과 함께 직접 삭제하고 다시 실행한다.

do $$
begin
  if exists (select 1 from public.jobs where owner_principal is not null) then
    raise exception '0009 되돌리기 거부: 내부 작업 행 % 건 — 내보내기·삭제 후 다시',
      (select count(*) from public.jobs where owner_principal is not null);
  end if;
end $$;

drop index public.jobs_owner_principal_created_idx;
alter table public.jobs drop constraint jobs_exactly_one_owner;
alter table public.jobs alter column user_id set not null;
alter table public.jobs drop column owner_principal;
drop table public.internal_principals;
