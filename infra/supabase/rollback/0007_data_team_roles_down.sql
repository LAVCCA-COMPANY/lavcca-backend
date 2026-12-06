-- 0007_data_team_roles_down.sql — 0007 되돌리기. 사람별 로그인 역할(그룹 멤버)이 남아 있으면 거부한다.
-- 데이터는 바꾸지 않는다(데이터팀이 등록한 dataset_versions 행은 그대로 남는다 — 0004 에서 변경 불가).

do $$
begin
  if exists (select 1 from pg_auth_members m join pg_roles r on r.oid = m.roleid
             join pg_roles u on u.oid = m.member
             where r.rolname in ('lavcca_data_reader', 'lavcca_data_writer')
               and u.rolname not in ('lavcca_data_reader', 'lavcca_data_writer')
               -- PG16+: 역할을 만든 postgres 는 ADMIN 만 가진 멤버로 자동 등록된다(SET·INHERIT 없음) — 사람 역할이 아니다
               and (m.inherit_option or m.set_option)) then
    raise exception '0007 되돌리기: 데이터팀 로그인 역할이 남아 있음 — 먼저 drop role <사람 역할>';
  end if;
end $$;

drop policy data_team_read on public.dataset_versions;
drop policy data_team_insert on public.dataset_versions;
drop policy data_team_read on public.model_versions;
drop policy data_team_read on public.model_status_history;
revoke all on table public.dataset_versions, public.model_versions, public.model_status_history
  from lavcca_data_reader, lavcca_data_writer;
revoke usage on schema public from lavcca_data_reader, lavcca_data_writer;
drop role lavcca_data_writer;
drop role lavcca_data_reader;
