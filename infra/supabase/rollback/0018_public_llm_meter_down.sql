-- 0018 되돌리기: 공용 Proxy 함수 7개·역할만 지운다. Sandbox 함수·권한, 기록된 llm_calls·cost_ledger 행은 그대로.
-- 먼저: 공용 Proxy·dispatcher 의 공용 계량을 끈다(부르는 쪽이 없어야 한다). 역할에 접속이 남아 있으면 drop role 이 실패한다(안전).
begin;
drop function public.lavcca_public_settle(text, text, integer, jsonb);
drop function public.lavcca_public_add_steps(text, text, jsonb);
drop function public.lavcca_public_job_update(text, text, jsonb);
drop function public.lavcca_public_llm_record(text, text, numeric, integer, integer, jsonb);
drop function public.lavcca_public_llm_gate(text, text, text, text, numeric, text);
drop function public.lavcca_public_authorize(text, text, boolean, numeric, text);
drop function public.lavcca_public_live(text, text, boolean);
revoke usage on schema public from lavcca_llm_proxy_public;
drop role lavcca_llm_proxy_public;
commit;
