-- 0007_data_team_roles.sql — 데이터팀(DataGrip·라벨링 도구) 최소 권한 역할 (PM 승인 후 dev 에 SQL Editor 로 실행)
--
-- 목적: 최민규·고균탁이 DataGrip 과 data 저장소 도구(datainfra)로 데이터셋 버전을 조회·등록할 때
--       service_role(전체 권한)이나 postgres 비밀번호를 쓰지 않게 한다.
-- 만드는 것: 로그인할 수 없는 그룹 역할 2개. 사람별 로그인 역할은 비밀번호가 필요하므로 이 파일에 넣지 않는다
--       (data 저장소 docs/data-infra/supabase-roles.md 의 절차로 PM 이 SQL Editor 에서 만든다).
--   lavcca_data_reader : dataset_versions·model_versions·model_status_history 읽기
--   lavcca_data_writer : reader + dataset_versions 추가(INSERT)만. 수정·삭제 없음(0004 트리거로도 변경 불가)
-- 만들지 않는 것: 고객 테이블(jobs·job_steps·feedback·copyright_matches·labels)·auth·storage·agent_runs 접근 일체.
--       BYPASSRLS·CREATE·스키마 변경 권한 없음. 기존 역할(anon·authenticated·service_role) 권한은 그대로.
-- RLS: 0004 가 RLS 를 켜고 정책 0개로 두었다(service_role 만 우회). 이 역할들만 대상으로 정책을 더한다.
-- 트랜잭션: SQL Editor 는 파일 전체를 한 트랜잭션으로 실행한다(psql 은 -1). 중간 실패 시 전부 취소.
-- 재실행: 아래 가드가 막는다. 되돌리기: rollback/0007_data_team_roles_down.sql (로그인 역할을 먼저 지운 뒤)
-- 검증: tests/0007_test.sql (끝에서 ROLLBACK)

do $$
begin
  if to_regclass('public.dataset_versions') is null then
    raise exception '0007: public.dataset_versions 없음 — 0004 먼저';
  end if;
  if exists (select 1 from pg_roles where rolname in ('lavcca_data_reader', 'lavcca_data_writer')) then
    raise exception '0007 이미 적용됨(lavcca_data_* 역할 존재) — 재실행하지 않는다';
  end if;
end $$;

-- 두 역할은 서로 독립(상속 없음). 권한은 아래에서 각각 직접 준다.
create role lavcca_data_reader nologin nosuperuser nocreatedb nocreaterole nobypassrls;
create role lavcca_data_writer nologin nosuperuser nocreatedb nocreaterole nobypassrls;

grant usage on schema public to lavcca_data_reader, lavcca_data_writer;
grant select on table public.dataset_versions, public.model_versions, public.model_status_history
  to lavcca_data_reader, lavcca_data_writer;
grant insert (dataset_family, version, manifest_uri, manifest_sha256, taxonomy_version, record_count, notes)
  on table public.dataset_versions to lavcca_data_writer;

create policy data_team_read on public.dataset_versions for select
  to lavcca_data_reader, lavcca_data_writer using (true);
create policy data_team_insert on public.dataset_versions for insert
  to lavcca_data_writer with check (true);
create policy data_team_read on public.model_versions for select
  to lavcca_data_reader, lavcca_data_writer using (true);
create policy data_team_read on public.model_status_history for select
  to lavcca_data_reader, lavcca_data_writer using (true);

-- 사람 계정이 실수로 오래 붙잡는 쿼리·잠금을 막는다(사람별 로그인 역할은 이 그룹 역할의 멤버로 만든다)
alter role lavcca_data_reader set statement_timeout = '60s';
alter role lavcca_data_writer set statement_timeout = '60s';
alter role lavcca_data_reader set idle_in_transaction_session_timeout = '60s';
alter role lavcca_data_writer set idle_in_transaction_session_timeout = '60s';
