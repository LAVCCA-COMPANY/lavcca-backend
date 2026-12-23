-- 0022_test.sql — 공용 길이 비례 상한(결정적). 끝에서 ROLLBACK. 마지막 SELECT 가 'PASS', 0. 앞서 0001~0018 적용.
begin;
create function pg_temp.code(j jsonb) returns text language sql as $$ select j->>'code' $$;
create function pg_temp.cid(n int) returns text language sql as $$ select '00000000-0000-4000-8000-' || lpad(n::text, 12, '0') $$;
create function pg_temp.att(n int) returns text language sql as $$ select 'cccccccc-0000-4000-8000-' || lpad(n::text, 12, '0') $$;
-- 작업 만들기 → 제출 → running → bind. 반환 = 예약 응답
create function pg_temp.job(n int, p_lane text, p_who text) returns jsonb language plpgsql as $$
declare id text := 't22_' || n; r jsonb;
begin
  insert into public.jobs (id, owner_principal, status, input_key, input_name, include_copyright, lane)
    values (id, p_who, 'uploading', case p_lane when 'sandbox' then 'internal/' || p_who || '/' else 'uploads/' end || id || '/a.mp4', 'a.mp4', false, p_lane);
  r := public.lavcca_budget_submit(id, p_who, null, 1);
  assert pg_temp.code(r) = 'RESERVED', 'submit: ' || r::text;
  update public.jobs set status = 'running', attempt_id = pg_temp.att(n)::uuid, started_at = now() where jobs.id = 't22_' || n;
  assert pg_temp.code(public.lavcca_budget_bind(id, pg_temp.att(n))) = 'BOUND', 'bind';
  return r;
end $$;
create function pg_temp.cap(n int) returns numeric language plpgsql as $$   -- plpgsql: 같은 문장에서 방금 넣은 길이를 보게
begin return (public.lavcca_public_authorize('t22_' || n, pg_temp.att(n), true, 0.0001, 'risk')->>'cap_usd')::numeric; end $$;

do $$
declare r jsonb; flat numeric; sb numeric; i int;
begin
  -- 1. 비활성(시드 그대로): 예약·상한이 0018 과 같다. 길이를 보고해도 상한은 그대로
  assert (select count(*) from public.public_llm_policy where active) = 0, '시드는 비활성';
  r := pg_temp.job(1, 'public', 'minkyu'); flat := (r->>'reserved_usd')::numeric;
  assert pg_temp.cap(1) = 0.89433, '꺼짐 상한';
  assert pg_temp.code(public.lavcca_public_set_video_sec('t22_1', pg_temp.att(1), 1800)) = 'SET' and pg_temp.cap(1) = 0.89433, '꺼짐 + 길이';
  sb := (pg_temp.job(2, 'sandbox', 'jihu')->>'reserved_usd')::numeric;

  -- 2. 활성: 공용 예약만 커지고 Sandbox 예약은 그대로. 이미 잡힌 작업(1)도 그대로
  update public.public_llm_policy set active = true where version = 1;
  r := pg_temp.job(3, 'public', 'minkyu');
  assert (r->>'reserved_usd')::numeric = 2.40 and flat = 1.30, '예약 1.30 → 2.40(저작권 제외): ' || r::text;
  assert (pg_temp.job(4, 'sandbox', 'jihu')->>'reserved_usd')::numeric = sb, 'Sandbox 예약 무변경';
  assert pg_temp.cap(1) = 0.89433, '정책 전에 잡힌 작업';
  assert pg_temp.cap(3) = 1.99284, '길이 미보고 = 예약 몫';

  -- 3. 길이별 상한: 짧으면 하한, 길면 비례, 30분·초과 보고는 예약 몫에서 멈춘다. 시도당 1번
  assert pg_temp.code(public.lavcca_public_set_video_sec('t22_3', pg_temp.att(3), 900)) = 'SET' and pg_temp.cap(3) = 1.23684, '15분';
  assert pg_temp.code(public.lavcca_public_set_video_sec('t22_3', pg_temp.att(3), 900)) = 'SET', '같은 값 재보고';
  assert pg_temp.code(public.lavcca_public_set_video_sec('t22_3', pg_temp.att(3), 1800)) = 'ALREADY_SET' and pg_temp.cap(3) = 1.23684, '나중 값 무시';
  perform pg_temp.job(5, 'public', 'minkyu');
  assert pg_temp.code(public.lavcca_public_set_video_sec('t22_5', pg_temp.att(5), 57)) = 'SET' and pg_temp.cap(5) = 0.89433, '짧은 영상 하한';
  perform pg_temp.job(6, 'public', 'minkyu');
  assert pg_temp.code(public.lavcca_public_set_video_sec('t22_6', pg_temp.att(6), 3600)) = 'SET' and pg_temp.cap(6) = 1.99284, '부풀린 길이는 예약 몫까지';

  -- 4. 단계 보호: 보호 몫(2 x 0.03 + 0.28 = 0.34)을 남기지 못하는 tier2 는 막히고 risk 는 통과. 임베딩(other)도 같은 규칙
  for i in 1..5 loop
    assert pg_temp.code(public.lavcca_public_llm_gate('t22_5', pg_temp.att(5), pg_temp.cid(i), 'gemini-3.8-flash', 0.10, 'tier2')) = 'GRANTED', 'tier2 ' || i;
    assert pg_temp.code(public.lavcca_public_llm_record(pg_temp.cid(i), 'done', 0.10, 1, 1, null)) = 'RECORDED', 'record';
  end loop;
  r := public.lavcca_public_llm_gate('t22_5', pg_temp.att(5), pg_temp.cid(6), 'gemini-3.8-flash', 0.10, 'tier2');
  assert pg_temp.code(r) = 'LLM_BUDGET_EXCEEDED' and r->>'scope' = 'risk_reserved', '보호 몫: ' || r::text;
  assert pg_temp.code(public.lavcca_public_llm_gate('t22_5', pg_temp.att(5), pg_temp.cid(7), 'gemini-embedding-2', 0.000073, null)) = 'GRANTED', '임베딩 소액';
  assert pg_temp.code(public.lavcca_public_llm_record(pg_temp.cid(7), 'done', 0.000008, 40, 0, null)) = 'RECORDED', '임베딩 기록(출력 0)';
  assert pg_temp.code(public.lavcca_public_llm_gate('t22_5', pg_temp.att(5), pg_temp.cid(8), 'gemini-3.8-flash', 0.25, 'risk')) = 'GRANTED', 'risk 는 보호 몫 사용';
  r := public.lavcca_public_settle('t22_5', pg_temp.att(5), 600, null);
  assert pg_temp.code(r) = 'SETTLED' and (r->>'llm_meter_usd')::numeric = 0.750008, '정산 = 계량 합계(임베딩 포함): ' || r::text;

  -- 5. 잘못된 작업·값
  assert pg_temp.code(public.lavcca_public_set_video_sec('t22_4', pg_temp.att(4), 60)) = 'NOT_CURRENT_ATTEMPT', 'Sandbox 작업';
  assert pg_temp.code(public.lavcca_public_set_video_sec('t22_6', pg_temp.att(9), 60)) = 'NOT_CURRENT_ATTEMPT', '다른 시도';
  begin perform public.lavcca_public_set_video_sec('t22_6', pg_temp.att(6), 0); assert false, '0초'; exception when invalid_parameter_value then null; end;
  begin insert into public.public_llm_policy (version, params) select 2, params || '{"llm_b": 0.001}' from public.public_llm_policy where version = 1;
    assert false, '30분 $2 초과 정책'; exception when check_violation then null; end;
  begin insert into public.public_llm_policy (version, params) values (2, '{"risk_protect_usd": 0.3}');
    assert false, '길이 없는 공용 정책'; exception when check_violation then null; end;

  -- 6. 끄면 새 예약부터 원래대로
  update public.public_llm_policy set active = false;
  assert (pg_temp.job(7, 'public', 'minkyu')->>'reserved_usd')::numeric = flat and pg_temp.cap(7) = 0.89433, '비활성 복귀';
end $$;
select 'PASS', 0;
rollback;
