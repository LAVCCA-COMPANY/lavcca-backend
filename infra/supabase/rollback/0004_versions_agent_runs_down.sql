-- 0004_versions_agent_runs_down.sql — 0004 되돌리기 (PM 승인 후, dev 전용)
--
-- 0004 가 만든 것만 지운다. 기존 5개 테이블의 행·컬럼·정책·권한은 건드리지 않는다(jobs 에 더한 컬럼 2개와 트리거만 제거).
-- 새 테이블에 행이 하나라도 있거나 jobs 가 버전을 참조하면 멈춘다 — 버전·이력은 되살릴 수 없다. 지워야 하면 먼저 백업.
-- CASCADE 를 쓰지 않는다: 예상 밖 의존 객체가 있으면 오류로 전체 취소된다. 한 트랜잭션으로 실행(SQL Editor / psql -1).

do $$
begin
  if exists (select 1 from public.agent_artifacts) or exists (select 1 from public.agent_runs)
     or exists (select 1 from public.model_status_history) or exists (select 1 from public.model_versions)
     or exists (select 1 from public.dataset_versions) then
    raise exception '0004 되돌리기 중단: 새 테이블에 데이터가 있음';
  end if;
  if exists (select 1 from public.jobs where model_version_id is not null or dataset_version_id is not null) then
    raise exception '0004 되돌리기 중단: jobs 가 버전을 참조함';
  end if;
end $$;

drop trigger jobs_version_guard on public.jobs;
drop index public.jobs_model_version_idx;
drop index public.jobs_dataset_version_idx;
alter table public.jobs drop column model_version_id, drop column dataset_version_id;
drop table public.agent_artifacts;
drop table public.agent_runs;
drop table public.model_status_history;
drop table public.model_versions;
drop table public.dataset_versions;
drop function public.lavcca_jobs_version_guard();
drop function public.lavcca_model_status_log();
drop function public.lavcca_immutable_columns();
