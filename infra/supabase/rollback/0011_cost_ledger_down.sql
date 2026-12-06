-- 0011_cost_ledger_down.sql — 0011 되돌리기 (PM 승인 후, dev 전용, 한 트랜잭션)
-- 순서: ① api·dispatcher·task-stopped·reconciler Lambda 를 0011 이전 버전으로(새 코드는 이 RPC 들을 부른다)
--       ② 원장을 보관: \copy (select * from public.cost_ledger order by id) to 'cost_ledger-<날짜>.csv' csv header
--          (cost_external_snapshots·control_flags·estimate_params 도 같은 방법). 지우면 되돌릴 수 없다.
--       ③ 이 파일. jobs·internal_principals 등 기존 테이블과 행은 건드리지 않는다.
do $$
begin
  if to_regclass('public.cost_ledger') is null then
    raise exception '0011 이 적용되어 있지 않음(cost_ledger 없음)';
  end if;
end $$;

drop function public.lavcca_budget_status(text);
drop function public.lavcca_budget_sweep();
drop function public.lavcca_budget_release(text, text);
drop function public.lavcca_budget_settle(text, text, integer, numeric, jsonb);
drop function public.lavcca_budget_bind(text, text);
drop function public.lavcca_budget_prepare_run(text, text);
drop function public.lavcca_budget_submit(text, text, uuid, bigint);
drop function public.lavcca_budget_close_locked(text, smallint, numeric, text, jsonb);
drop function public.lavcca_budget_open(text);
drop function public.lavcca_budget_reserve_locked(text, text);
drop function public.lavcca_budget_estimate(boolean);
drop function public.lavcca_budget_used(date, text, text, boolean);
drop function public.lavcca_budget_month(timestamptz);
drop table public.cost_external_snapshots;   -- 트리거도 함께 지워진다(DROP 은 추가 전용 트리거 대상이 아님)
drop table public.cost_ledger;
drop table public.estimate_params;
drop table public.control_flags;
drop table public.principal_budget;
drop table public.budget_program;
drop table public.budget_buckets;
drop table public.budget_pools;
drop function public.lavcca_append_only();
