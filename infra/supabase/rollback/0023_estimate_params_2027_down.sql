-- 0023 되돌리기: 버전 2 를 지우고 버전 1 을 활성으로. 켜기 전·뒤 모두 쓴다. 버전 2 로 잡힌 예약은 자기 사본대로 끝난다.
-- 켠 뒤라면 워커·Proxy 단가를 먼저 되돌린다.
begin;
do $$ begin
  if not exists (select 1 from public.estimate_params where version = 2) then
    raise exception '0023 되돌리기: 버전 2 가 없음';
  end if;
end $$;
delete from public.estimate_params where version = 2;
update public.estimate_params set active = true where version = 1;
commit;
