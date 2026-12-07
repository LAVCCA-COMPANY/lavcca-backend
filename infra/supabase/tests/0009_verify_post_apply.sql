-- 0009_verify_post_apply.sql — 0009 를 적용한 직후에만 돌리는 점검. 읽기 전용. 모든 행의 ok 가 true 여야 한다.
-- 0009 는 데이터를 바꾸지 않으므로, 적용 직후에는 기존 jobs 가 전부 고객 소유여야 한다. 내부 작업이 생긴 뒤(0010 이후 운영·그 백업)에는
-- 성립하지 않는 조건이라 복원 판정(verify_backup.sh)과 회귀에는 쓰지 않는다 — 그쪽은 0009_verify.sql(상시 점검)만 본다.
select '0009 적용 직후: 기존 jobs 행 전부 고객 소유(user_id 있음, owner_principal null)' as check,
       not exists (select 1 from public.jobs where owner_principal is not null) as ok, (select count(*)::text from public.jobs) as detail;
