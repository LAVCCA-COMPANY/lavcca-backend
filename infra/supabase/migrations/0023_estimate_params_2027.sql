-- 0023_estimate_params_2027.sql — 2027-01-01 Gemini 단가 인상에 맞춘 예약 계수(초안, 번호는 후보, PM 승인 전 적용 금지)
-- 왜: gemini-3.8-flash·3.6-flash 의 입력·출력 단가가 모두 두 배가 된다(공식 가격표, 2026-12-23 확인). LLM 추정은 두 단가에 비례하므로
--   llm_a·llm_b 만 두 배로 한다. Fargate·Vision·여유 배수 k 는 그대로다. 그대로 두면 30분 영상의 예상 비용이 작업 상한과 같아져 여유가 없다.
-- 무엇: estimate_params 에 버전 2 를 **비활성으로** 넣는다(PM 64차: 적용 시점과 분리). 이 파일만으로는 예약이 바뀌지 않는다.
--   켜기 = manual/0023_estimate_params_2027_activate.sql(PM 승인 뒤). 버전 1 행, 원장, 이미 잡힌 예약(계수 사본을 detail 에 가진다)은 그대로다.
--   켠 뒤 예약: 저작권 포함 1.40 → 2.25, 제외 1.30 → 2.15. 작업당 LLM 상한 0.89433 → 1.78866. 월·버킷 예산은 늘리지 않는다 → 들어가는 작업 수가 준다.
-- 넣지 않은 것: sandbox_llm_policy·public_llm_policy(0015·0022, 비활성 시드). 두 배로 하면 15분·30분 상한이 형식 검사의 절대 한도 $2 를 넘는다 → PM 이 따로 정한다.
-- 순서: 이 파일(미리 넣어도 됨) → 실행 중 0건 → 켜기 → Proxy·워커 단가. 되돌리기는 반대. 검증: tests/run_isolated_0023.sh
begin;
do $$ begin
  if not exists (select 1 from public.estimate_params where version = 1 and active and params->>'llm_a' = '0.15' and params->>'llm_b' = '0.000165') then
    raise exception '0023: 활성 계수가 버전 1(0.15·0.000165)이 아님 — 중단하고 값부터 비교한다';
  end if;
end $$;
insert into public.estimate_params (version, active, params)
  select 2, false, params || jsonb_build_object('llm_a', 0.30, 'llm_b', 0.00033, 'source', 'v1 + Gemini 3.8·3.6 Flash 2027-01-01 단가(입력·출력 2배)')
  from public.estimate_params where version = 1;
commit;
