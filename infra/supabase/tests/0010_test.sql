-- 0010_test.sql — 내부 작업 생성 함수와 1인 일일 한도의 DB 동작. 끝에서 ROLLBACK.
-- 실행: postgres 로 파일 전체(psql -v ON_ERROR_STOP=1). 끝까지 오면 마지막 SELECT 가 'PASS', 0.
-- 동시 요청 한도는 run_isolated_0010.sh 가 따로 본다(트랜잭션 하나 안에서는 재현할 수 없다).
begin;

insert into auth.users (id, aud, role, email) values
  ('00000000-0000-4000-8000-000000010a00', 'authenticated', 'authenticated', 't10-a@test.invalid');

set local role service_role;
do $$
declare f constant text := 'public.lavcca_create_internal_job';
begin
  -- 팀원(member) 1인 3건까지, 4건째 거부
  assert public.lavcca_create_internal_job('t10_j1', 'jihu', 'uploads/t10_j1/a.mp4', 'a.mp4', true), 'jihu 1';
  assert public.lavcca_create_internal_job('t10_j2', 'jihu', 'uploads/t10_j2/a.mp4', 'a.mp4', false), 'jihu 2';
  assert public.lavcca_create_internal_job('t10_j3', 'jihu', 'uploads/t10_j3/a.mp4', 'a.mp4', null), 'jihu 3';
  assert not public.lavcca_create_internal_job('t10_j4', 'jihu', 'uploads/t10_j4/a.mp4', 'a.mp4', true), 'jihu 4건째는 false';
  assert not exists (select 1 from public.jobs where id = 't10_j4'), '거부된 작업은 행이 없음';
  -- PM(admin)도 같은 한도(PM 결정: PM 포함 1인 3건)
  assert public.lavcca_create_internal_job('t10_m1', 'minkyu', 'uploads/t10_m1/a.mp4', 'a.mp4', true), 'minkyu 1';
  assert public.lavcca_create_internal_job('t10_m2', 'minkyu', 'uploads/t10_m2/a.mp4', 'a.mp4', true), 'minkyu 2';
  assert public.lavcca_create_internal_job('t10_m3', 'minkyu', 'uploads/t10_m3/a.mp4', 'a.mp4', true), 'minkyu 3';
  assert not public.lavcca_create_internal_job('t10_m4', 'minkyu', 'uploads/t10_m4/a.mp4', 'a.mp4', true), 'admin 도 4건째 false';
  -- 다른 팀원의 한도는 따로
  assert public.lavcca_create_internal_job('t10_g1', 'gyuntak', 'uploads/t10_g1/a.mp4', 'a.mp4', true), 'gyuntak 은 jihu 와 무관';

  -- 만들어진 행: 고객 칸(user_id) 없음, 소유자·상태·키·옵션
  assert (select count(*) = 3 from public.jobs where owner_principal = 'jihu' and user_id is null and status = 'uploading'), 'jihu 행 3';
  assert (select input_key = 'uploads/t10_j1/a.mp4' and input_name = 'a.mp4' and include_copyright
          from public.jobs where id = 't10_j1'), '키·이름·옵션';
  assert (select not include_copyright from public.jobs where id = 't10_j2'), 'include_copyright false 그대로';
  assert (select include_copyright from public.jobs where id = 't10_j3'), 'include_copyright null 이면 기본 true';

  -- 어제(KST) 작업은 오늘 한도에 안 센다
  insert into public.internal_principals (principal_id, sso_username, permission_sets) values ('t10p', 'T10User', array['AI-Dev']);
  insert into public.jobs (id, owner_principal, status, input_key, created_at)
    select 't10_old' || g, 't10p', 'ok', 'uploads/t10_old' || g || '/a.mp4', now() - interval '1 day' from generate_series(1, 3) g;
  assert public.lavcca_create_internal_job('t10_p1', 't10p', 'uploads/t10_p1/a.mp4', 'a.mp4', true), '어제 3건이 있어도 오늘 1건째는 true';

  -- KST 자정 기준: 오늘(KST) 00:01 에 만든 3건은 오늘 한도에 센다(UTC 자정 기준이면 KST 09:00 이후에 잘못 true 가 된다)
  insert into public.internal_principals (principal_id, sso_username, permission_sets) values ('t10k', 'T10Kst', array['Data']);
  insert into public.jobs (id, owner_principal, status, input_key, created_at)
    select 't10_k' || g, 't10k', 'ok', 'uploads/t10_k' || g || '/a.mp4',
           (date_trunc('day', now() at time zone 'Asia/Seoul') + interval '1 minute') at time zone 'Asia/Seoul'
    from generate_series(1, 3) g;
  assert not public.lavcca_create_internal_job('t10_k4', 't10k', 'uploads/t10_k4/a.mp4', 'a.mp4', true), 'KST 오늘 00:01 작업 3건이면 4건째 false';
  -- 반대쪽 경계: UTC 오늘 00:01 에 만든 3건은 그 시각이 KST 로 어제일 때만 안 센다(KST 09:00 전에 돌리면 어제 09:01).
  -- 두 경계를 함께 보면 하루 중 언제 돌려도 UTC 기준으로 잘못 바꾼 함수를 잡는다
  insert into public.internal_principals (principal_id, sso_username, permission_sets) values ('t10u', 'T10Utc', array['Data']);
  insert into public.jobs (id, owner_principal, status, input_key, created_at)
    select 't10_u' || g, 't10u', 'ok', 'uploads/t10_u' || g || '/a.mp4',
           (date_trunc('day', now() at time zone 'UTC') + interval '1 minute') at time zone 'UTC'
    from generate_series(1, 3) g;
  assert public.lavcca_create_internal_job('t10_u4', 't10u', 'uploads/t10_u4/a.mp4', 'a.mp4', true)
         = ((date_trunc('day', now() at time zone 'UTC') + interval '1 minute') at time zone 'UTC'
            < date_trunc('day', now() at time zone 'Asia/Seoul') at time zone 'Asia/Seoul'),
         'UTC 00:01 작업은 KST 로 어제일 때만 한도에 안 센다';

  -- 비활성·없는 팀원은 오류(행 없음)
  update public.internal_principals set active = false, updated_at = now() where principal_id = 't10p';
  begin
    perform public.lavcca_create_internal_job('t10_p2', 't10p', 'uploads/t10_p2/a.mp4', 'a.mp4', true);
    raise exception '비활성 팀원이 통과하면 안 됨' using errcode = 'P0001';
  exception when insufficient_privilege then null;
  end;
  begin
    perform public.lavcca_create_internal_job('t10_x1', 'ghost', 'uploads/t10_x1/a.mp4', 'a.mp4', true);
    raise exception '없는 팀원이 통과하면 안 됨' using errcode = 'P0001';
  exception when insufficient_privilege then null;
  end;
  begin
    perform public.lavcca_create_internal_job('t10_x2', null, 'uploads/t10_x2/a.mp4', 'a.mp4', true);
    raise exception '팀원 null 이 통과하면 안 됨' using errcode = 'P0001';
  exception when insufficient_privilege then null;
  end;
  assert not exists (select 1 from public.jobs where id in ('t10_p2', 't10_x1', 't10_x2')), '거부된 호출은 행 없음';

  -- 고객 함수·고객 한도는 내부 작업과 무관(내부 작업은 user_id 가 null 이라 고객 수에 안 들어감)
  assert public.lavcca_create_job('t10_c1', '00000000-0000-4000-8000-000000010a00', 'uploads/t10_c1/a.mp4', 'a.mp4', true, 1), '고객 1건째';
  assert not public.lavcca_create_job('t10_c2', '00000000-0000-4000-8000-000000010a00', 'uploads/t10_c2/a.mp4', 'a.mp4', true, 1), '고객 한도 그대로';
  assert (select user_id is not null and owner_principal is null from public.jobs where id = 't10_c1'), '고객 행은 고객 소유';
end $$;
reset role;

-- 고객(authenticated)은 함수를 부를 수 없고, 내부 작업도 보이지 않는다
set local role authenticated;
set local request.jwt.claims = '{"sub": "00000000-0000-4000-8000-000000010a00", "role": "authenticated"}';
set local request.jwt.claim.sub = '00000000-0000-4000-8000-000000010a00';
do $$
begin
  begin
    perform public.lavcca_create_internal_job('t10_a1', 'jihu', 'uploads/t10_a1/a.mp4', 'a.mp4', true);
    raise exception '고객이 내부 작업을 만들면 안 됨' using errcode = 'P0001';
  exception when insufficient_privilege then null;
  end;
  assert (select count(*) = 1 from public.jobs), '고객은 자기 작업 1건만(t10_c1)';
  assert not exists (select 1 from public.jobs where owner_principal is not null), '내부 작업은 고객에게 안 보임';
end $$;
reset role;

set local role anon;
do $$
begin
  begin
    perform public.lavcca_create_internal_job('t10_n1', 'jihu', 'uploads/t10_n1/a.mp4', 'a.mp4', true);
    raise exception 'anon 이 내부 작업을 만들면 안 됨' using errcode = 'P0001';
  exception when insufficient_privilege then null;
  end;
end $$;
reset role;

-- 데이터팀 역할(0007, 있으면)도 실행 불가
do $$
begin
  assert not exists (select 1 from pg_roles r where r.rolname in ('lavcca_data_reader', 'lavcca_data_writer')
                     and has_function_privilege(r.oid, 'public.lavcca_create_internal_job(text, text, text, text, boolean)', 'EXECUTE')),
         '데이터팀 역할은 실행 불가';
end $$;

select 'PASS', 0;
rollback;
