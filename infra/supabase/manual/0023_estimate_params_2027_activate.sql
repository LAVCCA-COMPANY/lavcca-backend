-- 0023 켜기: 예약 계수를 버전 1 → 2 로 바꾼다. 마이그레이션이 아니다 — 2027-01-01 단가 적용 때 PM 승인을 받고 손으로 한 번 실행한다.
-- 앞 조건·순서: docs/PRICE_CHANGE_20270101.md 3절(실행 중 0건 확인 뒤, Proxy·워커 단가보다 먼저).
begin;
do $$ begin
  if not exists (select 1 from public.estimate_params where version = 1 and active)
     or not exists (select 1 from public.estimate_params where version = 2 and not active and params->>'llm_a' = '0.30' and params->>'llm_b' = '0.00033') then
    raise exception '0023 켜기: 버전 1 활성 + 버전 2(0.30·0.00033) 비활성 상태가 아님 — 중단하고 값부터 비교한다';
  end if;
end $$;
update public.estimate_params set active = false where version = 1;
update public.estimate_params set active = true where version = 2;
commit;
