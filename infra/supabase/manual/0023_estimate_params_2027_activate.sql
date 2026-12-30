-- 0023 켜기: 예약 계수를 버전 1 → 2 로 바꾼다. 마이그레이션이 아니다 — 2027-01-01 단가 적용 때 PM 승인을 받고 손으로 한 번 실행한다.
-- 앞 조건·순서: docs/PRICE_CHANGE_20270101.md 3절(접수를 닫고 실행 중 0건 확인 뒤).
-- 실행 직전에 두 Proxy 함수의 LLM_PRICES_PER_1M 을 읽어 아래 두 칸에 그대로 붙인다. 비었거나 새 단가와 다르면 아무것도 바꾸지 않고 멈춘다(PM116).
begin;
do $$
declare
  proxy_public  constant text := '<공용 Proxy LLM_PRICES_PER_1M>';
  proxy_sandbox constant text := '<Sandbox Proxy LLM_PRICES_PER_1M>';
  want constant jsonb := '{"gemini-3.8-flash":{"in":1.5,"out":7.5},"gemini-3.6-flash":{"in":1.5,"out":7.5}}';
  t text; n int;
begin
  if left(proxy_public, 1) = '<' or left(proxy_sandbox, 1) = '<' then
    raise exception '0023 켜기: Proxy 단가를 붙이지 않음 — 지금 값을 읽어 붙인 뒤 다시 실행한다';
  end if;
  if proxy_public::jsonb is distinct from want or proxy_sandbox::jsonb is distinct from want then
    raise exception '0023 켜기: Proxy 단가가 2027년 단가와 다름 — 중단한다';
  end if;
  if exists (select 1 from public.jobs where status in ('queued', 'running')) then
    raise exception '0023 켜기: 대기·실행 중인 작업이 있음 — 끝나거나 취소된 뒤 실행한다';
  end if;
  foreach t in array array['public.sandbox_llm_policy', 'public.public_llm_policy'] loop
    if to_regclass(t) is not null then
      execute format('select count(*) from %s where active', t) into n;
      if n > 0 then raise exception '0023 켜기: % 가 켜져 있음 — 이 정책의 상한은 0023 으로 바뀌지 않는다. PM 이 새 상한을 정한다', t; end if;
    end if;
  end loop;
  if not exists (select 1 from public.estimate_params where version = 1 and active)
     or not exists (select 1 from public.estimate_params where version = 2 and not active and params->>'llm_a' = '0.30' and params->>'llm_b' = '0.00033') then
    raise exception '0023 켜기: 버전 1 활성 + 버전 2(0.30·0.00033) 비활성 상태가 아님 — 중단하고 값부터 비교한다';
  end if;
end $$;
update public.estimate_params set active = false where version = 1;
update public.estimate_params set active = true where version = 2;
commit;
