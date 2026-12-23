-- 0025 되돌리기: 읽기 함수 하나만 지운다. 데이터에는 영향이 없다. reconciler 는 "원장 점검 못 함"만 찍고 나머지 정리는 그대로 한다.
begin;
drop function public.lavcca_ledger_check();
commit;
