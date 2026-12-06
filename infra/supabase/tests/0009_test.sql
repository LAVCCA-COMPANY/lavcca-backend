-- 0009_test.sql — 내부 소유권 구조의 DB 동작. 끝에서 ROLLBACK.
-- 실행: postgres 로 파일 전체(psql -v ON_ERROR_STOP=1). 끝까지 오면 마지막 SELECT 가 'PASS', 0.
begin;

insert into auth.users (id, aud, role, email) values
  ('00000000-0000-4000-8000-0000000009a0', 'authenticated', 'authenticated', 't9-a@test.invalid');

set local role service_role;
do $$
begin
  -- 고객 작업(기존 방식) 그대로
  insert into public.jobs (id, user_id, status, input_key) values ('t9_cust', '00000000-0000-4000-8000-0000000009a0', 'uploading', 'uploads/t9_cust/a.mp4');
  -- 내부 작업: owner_principal 만
  insert into public.jobs (id, owner_principal, status, input_key) values ('t9_int', 'jihu', 'uploading', 'internal/jihu/t9_int/a.mp4');
  -- 둘 다 없음 / 둘 다 있음 → 거부
  begin
    insert into public.jobs (id, status, input_key) values ('t9_none', 'uploading', 'x');
    raise exception '소유자 없는 행이 통과하면 안 됨' using errcode = 'P0001';
  exception when check_violation then null;
  end;
  begin
    insert into public.jobs (id, user_id, owner_principal, status, input_key)
      values ('t9_both', '00000000-0000-4000-8000-0000000009a0', 'jihu', 'uploading', 'x');
    raise exception '소유자 둘인 행이 통과하면 안 됨' using errcode = 'P0001';
  exception when check_violation then null;
  end;
  -- 없는 principal → FK 거부
  begin
    insert into public.jobs (id, owner_principal, status, input_key) values ('t9_ghost', 'ghost', 'uploading', 'x');
    raise exception '없는 principal 이 통과하면 안 됨' using errcode = 'P0001';
  exception when foreign_key_violation then null;
  end;
  -- 작업이 있는 principal 은 지울 수 없다(service_role 에 DELETE 권한도 없음)
  begin
    delete from public.internal_principals where principal_id = 'jihu';
    raise exception 'principal 삭제가 통과하면 안 됨' using errcode = 'P0001';
  exception when insufficient_privilege then null;
  end;
  -- 비활성화는 UPDATE 로
  update public.internal_principals set active = false, updated_at = now() where principal_id = 'gyuntak';
  assert (select not active from public.internal_principals where principal_id = 'gyuntak'), '비활성화';
  -- 시드 형식 검사: sso_username 은 계정당 하나
  begin
    insert into public.internal_principals (principal_id, sso_username, permission_sets) values ('dup', 'Leejihu', array['AI-Dev']);
    raise exception '같은 SSO 사용자 두 번이 통과하면 안 됨' using errcode = 'P0001';
  exception when unique_violation then null;
  end;
end $$;
reset role;

-- 고객(authenticated) 은 자기 작업만 — 내부 작업·principal 테이블은 보이지 않는다
set local role authenticated;
set local request.jwt.claims = '{"sub": "00000000-0000-4000-8000-0000000009a0", "role": "authenticated"}';
set local request.jwt.claim.sub = '00000000-0000-4000-8000-0000000009a0';
do $$
begin
  assert (select count(*) = 1 from public.jobs), '고객은 자기 작업 1건만(t9_cust)';
  assert not exists (select 1 from public.jobs where id = 't9_int'), '내부 작업은 고객에게 안 보임';
  begin
    perform 1 from public.internal_principals;
    raise exception '고객이 internal_principals 를 읽으면 안 됨' using errcode = 'P0001';
  exception when insufficient_privilege then null;
  end;
end $$;
reset role;

set local role anon;
do $$
begin
  begin
    perform 1 from public.internal_principals;
    raise exception 'anon 이 internal_principals 를 읽으면 안 됨' using errcode = 'P0001';
  exception when insufficient_privilege then null;
  end;
end $$;
reset role;

select 'PASS', 0;
rollback;
