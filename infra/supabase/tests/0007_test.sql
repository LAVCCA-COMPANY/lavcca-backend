-- 0007_test.sql — 데이터팀 역할의 최소 권한. 끝에서 ROLLBACK.
-- 실행: postgres 로 파일 전체(psql -v ON_ERROR_STOP=1). 끝까지 오면 마지막 SELECT 가 'PASS', 0.
begin;

-- PG16+: postgres(CREATEROLE, superuser 아님)는 만든 역할에 ADMIN 만 받아 set role 이 거부된다. 이 트랜잭션에서만 SET·INHERIT 도 받게 한다.
do $$ begin
  if current_setting('server_version_num')::int >= 160000 then
    perform set_config('createrole_self_grant', 'set, inherit', true);
  end if;
end $$;

create role t7_minkyu login in role lavcca_data_writer;
create role t7_viewer login in role lavcca_data_reader;
insert into public.dataset_versions (dataset_family, version, manifest_uri, manifest_sha256)
  values ('t7-seed', '1', 's3://lavcca-dev-datalake/datasets/t7-seed/1/manifest.json', repeat('a', 64));

-- writer: 조회·등록 가능, 수정·삭제·고객 테이블·DDL 불가
set local role t7_minkyu;
do $$
begin
  assert (select count(*) from public.dataset_versions where dataset_family = 't7-seed') = 1, 'writer 조회';
  insert into public.dataset_versions (dataset_family, version, manifest_uri, manifest_sha256, record_count)
    values ('t7-new', '0.1.0', 's3://lavcca-dev-datalake/datasets/t7-new/0.1.0/manifest.json', repeat('b', 64), 3);
  begin
    update public.dataset_versions set notes = 'x' where dataset_family = 't7-new';
    raise exception 'writer UPDATE 가 되면 안 됨' using errcode = 'P0001';
  exception when insufficient_privilege then null;
  end;
  begin
    delete from public.dataset_versions where dataset_family = 't7-new';
    raise exception 'writer DELETE 가 되면 안 됨' using errcode = 'P0001';
  exception when insufficient_privilege then null;
  end;
  begin
    perform 1 from public.jobs limit 1;
    raise exception 'writer 가 jobs(고객 데이터)를 읽으면 안 됨' using errcode = 'P0001';
  exception when insufficient_privilege then null;
  end;
  begin
    perform 1 from public.agent_runs limit 1;
    raise exception 'writer 가 agent_runs 를 읽으면 안 됨' using errcode = 'P0001';
  exception when insufficient_privilege then null;
  end;
  begin
    perform 1 from auth.users limit 1;
    raise exception 'writer 가 auth.users 를 읽으면 안 됨' using errcode = 'P0001';
  exception when insufficient_privilege then null;
  end;
  begin
    execute 'create table public.t7_x (i int)';
    raise exception 'writer 가 테이블을 만들면 안 됨' using errcode = 'P0001';
  exception when insufficient_privilege then null;
  end;
  begin
    insert into public.model_versions (model_family, version, artifact_uri, artifact_sha256)
      values ('t7', '1', 's3://lavcca-dev-datalake/x', repeat('c', 64));
    raise exception 'writer 가 model_versions 에 쓰면 안 됨' using errcode = 'P0001';
  exception when insufficient_privilege then null;
  end;
end $$;
reset role;

-- reader: 조회만
set local role t7_viewer;
do $$
begin
  assert (select count(*) from public.dataset_versions where dataset_family in ('t7-seed', 't7-new')) = 2, 'reader 조회';
  perform 1 from public.model_versions limit 1;
  perform 1 from public.model_status_history limit 1;
  begin
    insert into public.dataset_versions (dataset_family, version, manifest_uri, manifest_sha256)
      values ('t7-r', '1', 's3://lavcca-dev-datalake/datasets/t7-r/1/manifest.json', repeat('d', 64));
    raise exception 'reader INSERT 가 되면 안 됨' using errcode = 'P0001';
  exception when insufficient_privilege then null;
  end;
end $$;
reset role;

-- 기존 역할은 그대로: authenticated 는 여전히 dataset_versions 를 볼 수 없다
set local role authenticated;
do $$
begin
  perform 1 from public.dataset_versions limit 1;
  raise exception 'authenticated 가 dataset_versions 를 읽으면 안 됨' using errcode = 'P0001';
exception when insufficient_privilege then null;
end $$;
reset role;

-- 역할 속성: 로그인 불가 그룹, RLS 우회·슈퍼유저·DDL 없음, 시간 제한
do $$
begin
  assert (select bool_and(not rolcanlogin and not rolbypassrls and not rolsuper and not rolcreaterole and not rolcreatedb)
          from pg_roles where rolname in ('lavcca_data_reader', 'lavcca_data_writer')), '그룹 역할 속성';
  assert (select count(*) from pg_db_role_setting s join pg_roles r on r.oid = s.setrole
          where r.rolname like 'lavcca_data_%' and 'statement_timeout=60s' = any(s.setconfig)) = 2, 'statement_timeout';
end $$;

rollback;

select 'PASS' as result, (select count(*) from pg_roles where rolname like 't7_%') as leftover_roles;
