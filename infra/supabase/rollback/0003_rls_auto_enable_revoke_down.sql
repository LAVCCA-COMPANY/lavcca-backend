-- 0003_rls_auto_enable_revoke_down.sql — 0003 되돌리기 (PM 승인 후, dev 전용)
--
-- 감사 시점(2026-11-30) 상태로 돌린다: anon·authenticated 에 EXECUTE. Security Advisor 경고가 다시 생긴다.
-- 0003 이 RLS 자동 활성화를 깨뜨렸다는 증거가 있을 때만 쓴다(격리 테스트에서는 깨지지 않음).
-- 재실행해도 결과가 같다. 함수가 없으면 아무것도 하지 않는다.

do $$
begin
  if to_regprocedure('public.rls_auto_enable()') is not null then
    grant execute on function public.rls_auto_enable() to anon, authenticated;
  end if;
end $$;
