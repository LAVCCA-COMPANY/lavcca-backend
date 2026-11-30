-- 0003_rls_auto_enable_revoke.sql — public.rls_auto_enable() 의 외부 실행 권한 철회 (PM 승인 후 dev 에 SQL Editor 로 실행)
--
-- 배경(2026-11-30 읽기 전용 감사): dev 에 저장소 밖에서 만들어진 이벤트 트리거 함수 public.rls_auto_enable() 이 있다.
--   SECURITY DEFINER 이고 anon·authenticated 에 EXECUTE 가 있어 Security Advisor 가 경고한다
--   (0028/0029 *_security_definer_function_executable). 새 public 테이블에 RLS 를 자동으로 켜는 이벤트 트리거용이다.
-- 변경: EXECUTE 를 PUBLIC·anon·authenticated 에서만 걷어낸다. 함수·이벤트 트리거·소유자·service_role 권한은 그대로.
--   이벤트 트리거는 발동할 때 EXECUTE 권한을 검사하지 않으므로 RLS 자동 활성화는 계속 동작한다
--   (격리 DB 회귀 테스트: tests/0003_0004_rls_test.sql).
--   반환형이 event_trigger 여도 직접 호출은 된다: 격리 DB 에서 anon 의 `select pg_typeof(public.rls_auto_enable())` 가
--   오류 없이 소유자 권한으로 본문을 실행했다(2026-11-30). 0003 뒤에는 42501.
-- 재실행: REVOKE 는 몇 번 실행해도 결과가 같다. 함수가 없으면 아무것도 하지 않는다.
-- 실패 시: 철회 뒤에도 anon/authenticated 가 실행 가능하면(예: 함수 소유자가 postgres 가 아님) 예외로 전체 취소.
-- 되돌리기: infra/supabase/rollback/0003_rls_auto_enable_revoke_down.sql (경고 상태로 돌아간다)

do $$
declare
  fn regprocedure := to_regprocedure('public.rls_auto_enable()');
begin
  if fn is null then
    raise notice '0003: public.rls_auto_enable() 없음 — 변경 없음';
    return;
  end if;
  revoke execute on function public.rls_auto_enable() from public, anon, authenticated;
  if has_function_privilege('anon', fn, 'EXECUTE') or has_function_privilege('authenticated', fn, 'EXECUTE') then
    raise exception '0003: 철회 후에도 anon/authenticated 가 실행 가능(소유자 %) — 소유자 권한으로 다시 실행',
      (select pg_get_userbyid(proowner) from pg_proc where oid = fn);
  end if;
end $$;
