-- 0015_test.sql — Sandbox 위험 판정 보호 몫·길이 비례 상한·stage 검증(결정적). 끝에서 ROLLBACK.
-- 실행: supabase_admin 으로 파일 전체(psql -v ON_ERROR_STOP=1). 끝까지 오면 마지막 SELECT 가 'PASS', 0.
-- 동시 예약 겹침·14건 재생·되돌리기는 run_isolated_0015.sh 가 따로 본다.
begin;

create function pg_temp.code(j jsonb) returns text language sql as $$ select j->>'code' $$;
create function pg_temp.cid(n int) returns text language sql as $$ select '00000000-0000-4000-8000-' || lpad(n::text, 12, '0') $$;
create function pg_temp.att(n int) returns text language sql as $$ select 'eeeeeeee-0000-4000-8000-' || lpad(n::text, 12, '0') $$;
-- Sandbox 작업 1건: 생성(하루 3건 한도를 피하려고 직접 insert) → 예약 → running → bind. 반환: 예약 결과
create function pg_temp.mk(p_id text, p_att text) returns jsonb language plpgsql as $$
declare r jsonb;
begin
  insert into public.jobs (id, owner_principal, status, input_key, input_name, include_copyright, lane)
    values (p_id, 'jihu', 'uploading', 'internal/jihu/' || p_id || '/a.mp4', 'a.mp4', false, 'sandbox');
  r := public.lavcca_budget_submit(p_id, 'jihu', null, 1);
  update public.jobs set status = 'running', attempt_id = p_att::uuid, started_at = now() where id = p_id;
  perform public.lavcca_budget_bind(p_id, p_att);
  return r;
end $$;
create function pg_temp.gate(p_job text, p_att int, p_call int, p_usd numeric, p_stage text) returns jsonb language sql as $$
  select public.lavcca_llm_gate_v2(p_job, pg_temp.att(p_att), pg_temp.cid(p_call), 'gemini-3.8-flash', p_usd, p_stage, null)
$$;
create function pg_temp.gate(p_job text, p_att int, p_call int, p_usd numeric, p_stage text, p_rc int) returns jsonb language sql as $$
  select public.lavcca_llm_gate_v2(p_job, pg_temp.att(p_att), pg_temp.cid(p_call), 'gemini-3.8-flash', p_usd, p_stage, p_rc)
$$;
create function pg_temp.done(p_call int, p_cost numeric) returns void language sql as $$
  select public.lavcca_llm_record(pg_temp.cid(p_call), 'done', p_cost, 1, 1, null)
$$;

-- ── 1. 정책 형식: 잘못된 정책은 저장조차 안 된다, 활성은 1개까지 ──
do $$
declare bad jsonb;
begin
  assert (select count(*) from public.sandbox_llm_policy where active) = 0, '시드는 비활성';
  assert public.lavcca_sandbox_llm_policy() is null, '활성 정책 없음';
  foreach bad in array array[
    '{"risk_protect_usd": 0.7}', '{"risk_protect_usd": "0.3"}', '{"risk_protect_usd": 0.3, "x": 1}', '{}',
    '{"risk_protect_usd": 0.3, "llm_a": 0.489, "llm_b": 0.000698}',                                             -- 길이 항목 일부만
    '{"risk_protect_usd": 0.3, "llm_a": 0.489, "llm_b": 0.002, "llm_floor_usd": 0.9, "max_video_sec": 900, "video_tolerance_sec": 1}',  -- 2.29 > $2
    '{"risk_protect_usd": 0.3, "llm_a": 0.489, "llm_b": 0.000698, "llm_floor_usd": 0.9, "max_video_sec": 2000, "video_tolerance_sec": 1}',
    -- 동적 보호: 두 방식 섞기·일부만·범위 밖
    '{"risk_protect_usd": 0.3, "risk_min_calls": 3, "risk_max_calls": 12, "risk_call_reserve_usd": 0.28, "risk_call_est_usd": 0.03}',
    '{"risk_min_calls": 3, "risk_max_calls": 12, "risk_call_reserve_usd": 0.28}',
    '{"risk_min_calls": 0, "risk_max_calls": 12, "risk_call_reserve_usd": 0.28, "risk_call_est_usd": 0.03}',
    '{"risk_min_calls": 3, "risk_max_calls": 2, "risk_call_reserve_usd": 0.28, "risk_call_est_usd": 0.03}',
    '{"risk_min_calls": 3, "risk_max_calls": 25, "risk_call_reserve_usd": 0.28, "risk_call_est_usd": 0.03}',
    '{"risk_min_calls": 3, "risk_max_calls": 12.5, "risk_call_reserve_usd": 0.28, "risk_call_est_usd": 0.03}',
    '{"risk_min_calls": 3, "risk_max_calls": 12, "risk_call_reserve_usd": 0.01, "risk_call_est_usd": 0.03}',
    '{"risk_min_calls": 3, "risk_max_calls": 12, "risk_call_reserve_usd": 0.28, "risk_call_est_usd": -1}'
  ]::jsonb[] loop
    begin
      insert into public.sandbox_llm_policy (version, params) values (90, bad);
      assert false, '잘못된 정책 저장됨: ' || bad::text;
    exception when check_violation then null; end;
  end loop;
  insert into public.sandbox_llm_policy (version, params, active) values (2, '{"risk_protect_usd": 0.3}', true);
  begin
    update public.sandbox_llm_policy set active = true where version = 1;
    assert false, '활성 2개';
  exception when unique_violation then null; end;
  delete from public.sandbox_llm_policy where version = 2;
end $$;

-- ── 2. 정책 꺼짐: 예약·상한·코드 = 0014 와 같다 ──────────────────
do $$
declare r jsonb;
begin
  r := pg_temp.mk('t15_off', pg_temp.att(1));
  assert (r->>'reserved_usd')::numeric = 1.30, '꺼짐 예약 1.30: ' || r::text;
  r := pg_temp.gate('t15_off', 1, 1, 0.25, 'tier2');
  assert pg_temp.code(r) = 'GRANTED' and (r->>'cap_usd')::numeric = 0.89433, 'c0: ' || r::text;
  perform pg_temp.done(1, 0.60);
  -- 0.60 + 0.25 + (보호 없음) = 0.85 통과 — 꺼져 있으면 risk 몫을 남기지 않는다(0014 그대로)
  assert pg_temp.code(pg_temp.gate('t15_off', 1, 2, 0.25, 'tier2')) = 'GRANTED', '꺼짐: 보호 없음';
  -- 진행 중 0.25 가 끝나면 들어갈 몫 → BUSY, 확정 사용액만으로 넘치면 EXCEEDED(0014 와 같음)
  assert pg_temp.code(pg_temp.gate('t15_off', 1, 3, 0.25, 'risk')) = 'LLM_BUDGET_BUSY', '꺼짐 BUSY';
  assert pg_temp.code(pg_temp.gate('t15_off', 1, 4, 0.30, 'risk')) = 'LLM_BUDGET_EXCEEDED', '꺼짐 EXCEEDED(0.60+0.30 > 상한)';
  -- 옛 5인자 gate 도 같은 판단(stage='other')
  assert pg_temp.code(public.lavcca_llm_gate('t15_off', pg_temp.att(1), pg_temp.cid(5), 'gemini-3.8-flash', 0.25)) = 'LLM_BUDGET_BUSY', '옛 gate';
  assert (select stage from public.llm_calls where call_id = pg_temp.cid(1)) = 'tier2', 'stage 기록';
end $$;

-- ── 3. 정책 켬: Sandbox 예약 1.50(15분 기준), 공용 예약 그대로 ────
update public.sandbox_llm_policy set active = true where version = 1;
do $$
declare r jsonb; pub1 jsonb; pub2 jsonb;
begin
  r := pg_temp.mk('t15_a', pg_temp.att(10));
  assert (r->>'reserved_usd')::numeric = 1.50, '켬 예약 1.50: ' || r::text;
  assert (select (detail->>'llm_cap_usd')::numeric from public.cost_ledger where job_id = 't15_a' and kind = 'reserve') = 1.117898, 'LLM 몫 15분';
  assert (select (detail->>'sandbox_policy')::int from public.cost_ledger where job_id = 't15_a' and kind = 'reserve') = 1, '정책 버전 기록';
  -- 공용 내부 작업(저작권 포함): 정책과 무관하게 1.40
  insert into public.jobs (id, owner_principal, status, input_key, input_name, include_copyright)
    values ('t15_pub', 'minkyu', 'uploading', 'uploads/t15_pub/a.mp4', 'a.mp4', true);
  pub1 := public.lavcca_budget_submit('t15_pub', 'minkyu', null, 1);
  assert (pub1->>'reserved_usd')::numeric = 1.40, '공용 예약 그대로: ' || pub1::text;
  assert (select (detail->>'llm_cap_usd')::numeric from public.cost_ledger where job_id = 't15_pub' and kind = 'reserve') = 0.89433, '공용 LLM 몫 그대로';
  assert (select detail ? 'sandbox_policy' from public.cost_ledger where job_id = 't15_pub' and kind = 'reserve') = false, '공용에 정책 표시 없음';
  -- 공용 작업에는 길이·gate 가 닿지 않는다
  update public.jobs set status = 'running', attempt_id = pg_temp.att(11)::uuid where id = 't15_pub';
  assert pg_temp.code(public.lavcca_sandbox_set_video_sec('t15_pub', pg_temp.att(11), 60)) = 'NOT_CURRENT_ATTEMPT', '공용 길이 거부';
  assert pg_temp.code(pg_temp.gate('t15_pub', 11, 19, 0.1, 'risk')) = 'NOT_CURRENT_ATTEMPT', '공용 gate 거부';
end $$;

-- ── 4. 길이 보고·실효 상한 ───────────────────────────────────────
-- 4~9 절은 고정 보호(0.30) 비교 정책 v2 로 예약한다(t15_a 는 3절의 v1 동적 사본을 그대로 쓴다)
update public.sandbox_llm_policy set active = false where version = 1;
insert into public.sandbox_llm_policy (version, active, params) values (2, true,
  '{"risk_protect_usd": 0.30, "llm_a": 0.489, "llm_b": 0.000698, "llm_floor_usd": 0.89433, "max_video_sec": 900, "video_tolerance_sec": 1}');
do $$
declare r jsonb;
begin
  -- 미보고: 예약 LLM 몫(1.117898)이 상한
  assert (pg_temp.gate('t15_a', 10, 20, 0.01, 'transcribe')->>'cap_usd')::numeric = 1.117898, '미보고 = 예약 몫';
  assert pg_temp.code(public.lavcca_sandbox_set_video_sec('t15_a', pg_temp.att(10), 868.9)) = 'SET', '길이 보고';
  assert pg_temp.code(public.lavcca_sandbox_set_video_sec('t15_a', pg_temp.att(10), 868.9)) = 'SET', '같은 값 재보고 멱등';
  r := public.lavcca_sandbox_set_video_sec('t15_a', pg_temp.att(10), 30);
  assert pg_temp.code(r) = 'ALREADY_SET' and (r->>'video_sec')::numeric = 868.9, '다른 값은 무시: ' || r::text;
  assert (pg_temp.gate('t15_a', 10, 21, 0.01, 'transcribe')->>'cap_usd')::numeric = 1.096190, '868.9초 → 1.096190';
  -- 짧은 영상: 하한 0.89433(현행보다 낮아지지 않음), 15분 경계: 900.2초는 예약 몫으로 잘림
  perform pg_temp.mk('t15_s', pg_temp.att(12));
  perform public.lavcca_sandbox_set_video_sec('t15_s', pg_temp.att(12), 57);
  assert (pg_temp.gate('t15_s', 12, 22, 0.01, 'transcribe')->>'cap_usd')::numeric = 0.89433, '57초 → 하한';
  perform pg_temp.mk('t15_l', pg_temp.att(13));
  perform public.lavcca_sandbox_set_video_sec('t15_l', pg_temp.att(13), 900.2);
  assert (pg_temp.gate('t15_l', 13, 23, 0.01, 'transcribe')->>'cap_usd')::numeric = 1.117898, '900.2초 → 예약 몫';
  -- 15분 초과를 보고해도(워커는 거부하지만) 예약 몫을 넘지 않는다
  perform pg_temp.mk('t15_x', pg_temp.att(14));
  perform public.lavcca_sandbox_set_video_sec('t15_x', pg_temp.att(14), 3600);
  assert (pg_temp.gate('t15_x', 14, 24, 0.01, 'transcribe')->>'cap_usd')::numeric = 1.117898, '과장 길이 → 예약 몫';
  -- 잘못된 값·다른 시도
  begin perform public.lavcca_sandbox_set_video_sec('t15_x', pg_temp.att(14), 0); assert false, '0초';
  exception when sqlstate '22023' then null; end;
  begin perform public.lavcca_sandbox_set_video_sec('t15_x', pg_temp.att(14), 3601); assert false, '3601초';
  exception when sqlstate '22023' then null; end;
  assert pg_temp.code(public.lavcca_sandbox_set_video_sec('t15_x', pg_temp.att(99), 60)) = 'NOT_CURRENT_ATTEMPT', '다른 시도';
  begin update public.sandbox_job_video set video_sec = 10 where job_id = 't15_x'; assert false, '길이 수정';
  exception when sqlstate '55000' then null; end;
end $$;

-- ── 5. 위험 판정 보호 몫(0.30) ───────────────────────────────────
do $$
declare r jsonb;
begin
  -- t15_s: 상한 0.89433. 앞 단계가 0.40 을 씀
  perform pg_temp.done(22, 0.40);   -- c22(예약 0.01) 실비 0.40 으로 기록(over_max 표시만)
  -- other 0.25: 0.40 + 0.25 + 보호 0.30 = 0.95 > 0.894 → 거부. 대기해도 안 됨 → EXCEEDED, 보호 때문 → scope risk_reserved
  r := pg_temp.gate('t15_s', 12, 30, 0.25, 'tier2');
  assert pg_temp.code(r) = 'LLM_BUDGET_EXCEEDED' and r->>'scope' = 'risk_reserved' and (r->>'risk_hold_usd')::numeric = 0.30, 'c30: ' || r::text;
  -- 같은 금액의 risk 호출은 보호 몫을 쓴다
  r := pg_temp.gate('t15_s', 12, 31, 0.25, 'risk');
  assert pg_temp.code(r) = 'GRANTED' and r->>'stage' = 'risk', 'c31: ' || r::text;
  -- 진행 중 risk 0.25 가 보호 몫을 차지 → 남은 보호 0.05. other 0.10: 0.65 + 0.10 + 0.05 = 0.80 통과
  r := pg_temp.gate('t15_s', 12, 32, 0.10, 'tier2');
  assert pg_temp.code(r) = 'GRANTED', 'c32: ' || r::text;
  perform pg_temp.done(31, 0.03);
  perform pg_temp.done(32, 0.02);
  -- 지금: 실비 0.45(=0.40+0.03+0.02), risk 사용 0.03 → 보호 0.27. other 0.20: 0.45+0.20+0.27 = 0.92 > 0.894 → EXCEEDED(risk_reserved)
  r := pg_temp.gate('t15_s', 12, 33, 0.20, 'ocr');
  assert pg_temp.code(r) = 'LLM_BUDGET_EXCEEDED' and r->>'scope' = 'risk_reserved', 'c33: ' || r::text;
  -- 다음 risk 0.27: 0.45 + 0.27 = 0.72 통과(보호 덕분에 남아 있음)
  assert pg_temp.code(pg_temp.gate('t15_s', 12, 34, 0.27, 'risk')) = 'GRANTED', 'c34';
  -- risk 라도 작업 상한은 못 넘는다: 0.72 + 0.20 = 0.92 > 0.894 → 진행 중 0.27 이 끝나면 들어감 → BUSY, scope job_cap
  r := pg_temp.gate('t15_s', 12, 35, 0.20, 'risk');
  assert pg_temp.code(r) = 'LLM_BUDGET_BUSY' and r->>'scope' = 'job_cap', 'c35: ' || r::text;
  r := pg_temp.gate('t15_s', 12, 36, 0.50, 'risk');
  assert pg_temp.code(r) = 'LLM_BUDGET_EXCEEDED' and r->>'scope' = 'job_cap', 'c36(0.45+0.50 > 상한): ' || r::text;
end $$;

-- ── 6. stage 누락·위조 ───────────────────────────────────────────
do $$
declare r jsonb;
begin
  perform pg_temp.mk('t15_f', pg_temp.att(15));
  perform public.lavcca_sandbox_set_video_sec('t15_f', pg_temp.att(15), 57);
  -- 누락(새 Proxy 는 헤더가 없으면 빈 값·other 로 보냄)·목록 밖·대소문자 → 'other'(보호 몫을 못 씀)
  r := pg_temp.gate('t15_f', 15, 40, 0.60, '');
  assert pg_temp.code(r) = 'LLM_BUDGET_EXCEEDED' and r->>'scope' = 'risk_reserved' and r->>'stage' = 'other', '누락: ' || r::text;
  r := pg_temp.gate('t15_f', 15, 41, 0.60, 'RISK');
  assert pg_temp.code(r) = 'LLM_BUDGET_EXCEEDED' and r->>'stage' = 'other', '대문자: ' || r::text;
  r := pg_temp.gate('t15_f', 15, 42, 0.60, 'risk; drop table x');
  assert pg_temp.code(r) = 'LLM_BUDGET_EXCEEDED' and r->>'stage' = 'other', '목록 밖: ' || r::text;
  assert pg_temp.code(pg_temp.gate('t15_f', 15, 43, 0.10, 'bogus')) = 'GRANTED', '목록 밖이라도 몫 안이면 통과';
  assert (select stage from public.llm_calls where call_id = pg_temp.cid(43)) = 'other', '목록 밖 → other 로 기록';
  -- 위조(risk 로 속임): 보호 몫은 쓰지만 작업 상한은 못 넘는다. 이 작업 합계 ≤ 상한
  perform pg_temp.done(43, 0.10);
  assert pg_temp.code(pg_temp.gate('t15_f', 15, 44, 0.79, 'risk')) = 'GRANTED', '위조 risk: 상한까지만';
  assert pg_temp.code(pg_temp.gate('t15_f', 15, 45, 0.01, 'risk')) = 'LLM_BUDGET_BUSY', '위조 risk: 상한에서 멈춤';
  assert public.lavcca_llm_spent('t15_f', 1::smallint) <= 0.89433, '합계 ≤ 상한';
  -- stage 는 기록 뒤 바꿀 수 없다
  begin
    update public.llm_calls set stage = 'tier2', status = 'done', cost_usd = 0.01, finished_at = now() where call_id = pg_temp.cid(44);
    assert false, 'stage 변경';
  exception when sqlstate '55000' then null; end;
end $$;

-- ── 7. 실패·미정산·오래된 pending, 403 반복 ───────────────────────
do $$
declare r jsonb; n int;
begin
  perform pg_temp.mk('t15_g', pg_temp.att(16));
  perform public.lavcca_sandbox_set_video_sec('t15_g', pg_temp.att(16), 57);
  -- failed risk 호출은 최악값(0.25)으로 risk 사용·합계에 들어간다
  perform pg_temp.gate('t15_g', 16, 50, 0.25, 'risk');
  perform public.lavcca_llm_record(pg_temp.cid(50), 'failed', null, null, null, null);
  r := pg_temp.gate('t15_g', 16, 51, 0.30, 'tier2');   -- 0.25 + 0.30 + 보호(0.30-0.25=0.05) = 0.60 통과
  assert pg_temp.code(r) = 'GRANTED', 'failed 는 최악값으로 보호 몫을 씀: ' || r::text;
  -- 15분 넘은 pending(멈춘 호출): 최악값으로 남고, 그것 때문에 모자라면 BUSY 가 아니라 EXCEEDED(기다려도 안 풀림)
  insert into public.llm_calls (call_id, job_id, attempt_id, seq, model, max_usd, stage, created_at)
    values (pg_temp.cid(52), 't15_g', pg_temp.att(16), 1, 'gemini-3.8-flash', 0.30, 'tier2', now() - interval '20 minutes');
  r := pg_temp.gate('t15_g', 16, 53, 0.10, 'risk');    -- 0.25 + 0.30(진행 중) + 0.30(멈춤) + 0.10 = 0.95 > 0.894
  assert pg_temp.code(r) = 'LLM_BUDGET_BUSY', '진행 중 0.30 이 끝나면 들어감: ' || r::text;
  perform pg_temp.done(51, 0.05);
  r := pg_temp.gate('t15_g', 16, 54, 0.40, 'risk');    -- 0.25 + 0.05 + 0.30(멈춤) + 0.40 = 1.00 → 진행 중 없음 → EXCEEDED
  assert pg_temp.code(r) = 'LLM_BUDGET_EXCEEDED', '멈춘 pending 은 BUSY 아님: ' || r::text;
  -- 403 반복: 거부는 행을 남기지 않는다(같은·다른 call_id 로 계속 불러도 계량 그대로)
  n := (select count(*) from public.llm_calls where job_id = 't15_g');
  for i in 60..69 loop
    assert pg_temp.code(pg_temp.gate('t15_g', 16, i, 0.40, 'risk')) = 'LLM_BUDGET_EXCEEDED', '반복 ' || i;
  end loop;
  assert (select count(*) from public.llm_calls where job_id = 't15_g') = n, '거부는 행 없음';
  -- 정산: LLM 몫 = 계량 합계(멈춘 pending 은 최악값), 예약 1.50 안
  r := public.lavcca_sandbox_settle('t15_g', pg_temp.att(16), 600, null);
  assert pg_temp.code(r) = 'SETTLED' and (r->>'llm_meter_usd')::numeric = 0.25 + 0.05 + 0.30, 'settle: ' || r::text;
end $$;

-- ── 8. authorize_v2(countTokens 전 최소 비용)도 같은 보호 몫 ───────
do $$
declare r jsonb;
begin
  perform pg_temp.mk('t15_h', pg_temp.att(17));
  perform public.lavcca_sandbox_set_video_sec('t15_h', pg_temp.att(17), 57);
  perform pg_temp.gate('t15_h', 17, 70, 0.40, 'tier2');
  perform pg_temp.done(70, 0.40);
  r := public.lavcca_sandbox_authorize_v2('t15_h', pg_temp.att(17), true, 0.24576, 'tier2');   -- 0.40+0.246+0.30 > 0.894
  assert pg_temp.code(r) = 'LLM_BUDGET_EXCEEDED' and r->>'scope' = 'risk_reserved', 'auth other: ' || r::text;
  r := public.lavcca_sandbox_authorize_v2('t15_h', pg_temp.att(17), true, 0.24576, 'risk');
  assert pg_temp.code(r) = 'LIVE' and (r->>'cap_usd')::numeric = 0.89433 and r->>'stage' = 'risk', 'auth risk: ' || r::text;
  -- 옛 authorize(스위치 꺼짐 경로): 보호 몫 없음, 상한은 사본 그대로(0.40 + 0.246 ≤ 0.894)
  assert pg_temp.code(public.lavcca_sandbox_authorize('t15_h', pg_temp.att(17), true, 0.24576)) = 'LIVE', '옛 authorize = 보호 없음';
  assert pg_temp.code(public.lavcca_sandbox_authorize_v2('t15_h', pg_temp.att(17), false, null, null)) = 'LIVE', 'LLM 아님: 소유 확인만';
end $$;

-- ── 9. 사용자별 예산: 1.50 이 안 남으면 예약 거부(1.30 이면 됐을 것) ──
do $$
declare used numeric; r jsonb;
begin
  used := public.lavcca_budget_used(public.lavcca_budget_month(now()), 'ai_dev', null, false);
  update public.budget_buckets set default_limit_usd = used + 1.40 where bucket = 'ai_dev';
  insert into public.jobs (id, owner_principal, status, input_key, input_name, include_copyright, lane)
    values ('t15_b', 'jihu', 'uploading', 'internal/jihu/t15_b/a.mp4', 'a.mp4', false, 'sandbox');
  r := public.lavcca_budget_submit('t15_b', 'jihu', null, 1);
  assert pg_temp.code(r) = 'BUDGET_EXCEEDED' and r->>'scope' = 'bucket', '켬: 1.50 > 남은 1.40: ' || r::text;
  update public.sandbox_llm_policy set active = false where version = 2;
  r := public.lavcca_budget_submit('t15_b', 'jihu', null, 1);
  assert (r->>'reserved_usd')::numeric = 1.30, '꺼짐: 1.30 은 들어감: ' || r::text;
  update public.sandbox_llm_policy set active = true where version = 2;
  update public.budget_buckets set default_limit_usd = 1000 where bucket = 'ai_dev';
end $$;

-- ── 10. 권한: 새 함수는 Proxy 역할만, 표는 직접 못 건드림 ───────────
do $$
begin
  assert has_function_privilege('lavcca_llm_proxy', 'public.lavcca_llm_gate_v2(text, text, text, text, numeric, text, integer)', 'execute'), 'proxy gate_v2';
  assert has_function_privilege('lavcca_llm_proxy', 'public.lavcca_sandbox_authorize_v2(text, text, boolean, numeric, text)', 'execute'), 'proxy auth_v2';
  assert has_function_privilege('lavcca_llm_proxy', 'public.lavcca_sandbox_set_video_sec(text, text, numeric)', 'execute'), 'proxy video';
  assert not has_function_privilege('lavcca_llm_proxy', 'public.lavcca_llm_budget_check(text, text, smallint, numeric, numeric, text)', 'execute'), '도우미 직접 불가';
  assert not has_table_privilege('lavcca_llm_proxy', 'public.sandbox_llm_policy', 'update'), 'proxy 정책 변경 불가';
  assert not has_table_privilege('lavcca_llm_proxy', 'public.sandbox_job_video', 'insert'), 'proxy 길이 직접 쓰기 불가';
  assert not has_table_privilege('service_role', 'public.sandbox_llm_policy', 'update'), 'service_role 정책 변경 불가';
  assert has_table_privilege('service_role', 'public.sandbox_llm_policy', 'select'), 'service_role 읽기';
  assert not has_function_privilege('service_role', 'public.lavcca_llm_gate_v2(text, text, text, text, numeric, text, integer)', 'execute'), 'service_role gate 불가';
  assert not has_function_privilege('anon', 'public.lavcca_sandbox_set_video_sec(text, text, numeric)', 'execute'), 'anon';
  assert not has_function_privilege('authenticated', 'public.lavcca_sandbox_authorize_v2(text, text, boolean, numeric, text)', 'execute'), 'authenticated';
end $$;

-- ── 11. 동적 보호(v1): 남은 risk 호출 수 × 관측 실비 + 마지막 1건 최악 예약 ──
update public.sandbox_llm_policy set active = false where version = 2;
update public.sandbox_llm_policy set active = true where version = 1;
do $$
declare r jsonb;
begin
  perform pg_temp.mk('t15_d', pg_temp.att(20));
  perform public.lavcca_sandbox_set_video_sec('t15_d', pg_temp.att(20), 57);       -- 상한 0.89433
  -- 신고 없음: 최소 3건 → 보호 = 2×0.03 + 0.28 = 0.34
  assert pg_temp.code(pg_temp.gate('t15_d', 20, 100, 0.30, 'tier2')) = 'GRANTED', 'c100';
  perform pg_temp.done(100, 0.30);
  r := pg_temp.gate('t15_d', 20, 101, 0.26, 'tier2');                               -- 0.30+0.26+0.34 = 0.90 > 상한(고정 0.30 이면 통과)
  assert pg_temp.code(r) = 'LLM_BUDGET_EXCEEDED' and r->>'scope' = 'risk_reserved' and (r->>'risk_hold_usd')::numeric = 0.34, 'c101: ' || r::text;
  -- 엔진 신고 6건(2묶음 × 3축): 보호 = 5×0.03 + 0.28 = 0.43. 첫 신고만 남는다
  assert pg_temp.code(pg_temp.gate('t15_d', 20, 102, 0.05, 'tier2', 6)) = 'GRANTED', 'c102';
  perform pg_temp.done(102, 0.05);
  assert pg_temp.code(pg_temp.gate('t15_d', 20, 103, 0.01, 'tier2', 1)) = 'GRANTED', 'c103';
  perform pg_temp.done(103, 0.01);
  assert (select risk_calls from public.sandbox_job_plan where job_id = 't15_d') = 6, '첫 신고만(줄여 신고 무시)';
  begin update public.sandbox_job_plan set risk_calls = 1 where job_id = 't15_d'; assert false, '신고 수정';
  exception when sqlstate '55000' then null; end;
  r := pg_temp.gate('t15_d', 20, 109, 0.20, 'tier2');                               -- 0.36+0.20+0.43 = 0.99 > 상한
  assert pg_temp.code(r) = 'LLM_BUDGET_EXCEEDED' and (r->>'risk_hold_usd')::numeric = 0.43, '신고 6 보호: ' || r::text;
  -- 고비용 risk(호출당 실비 0.15 ≥ 0.11): 관측값이 추정을 대신한다
  assert pg_temp.code(pg_temp.gate('t15_d', 20, 104, 0.26, 'risk')) = 'GRANTED', 'c104 risk';
  perform pg_temp.done(104, 0.15);                                                   -- 실비 0.51, 남은 risk 5 → 보호 4×0.15 + 0.28 = 0.88
  r := pg_temp.gate('t15_d', 20, 105, 0.01, 'tier2');
  assert pg_temp.code(r) = 'LLM_BUDGET_EXCEEDED' and (r->>'risk_hold_usd')::numeric = 0.88, '고비용 관측 반영: ' || r::text;
  -- 물리적으로 부족(0.51 + 5×0.15 = 1.26 > 0.894): risk 는 상한까지 진행하고 그다음은 명시적 EXCEEDED(job_cap) — 숨기지 않는다
  assert pg_temp.code(pg_temp.gate('t15_d', 20, 106, 0.26, 'risk')) = 'GRANTED', 'c106';
  perform pg_temp.done(106, 0.15);
  r := pg_temp.gate('t15_d', 20, 107, 0.26, 'risk');
  assert pg_temp.code(r) = 'LLM_BUDGET_EXCEEDED' and r->>'scope' = 'job_cap', '예산 부족은 명시적 실패: ' || r::text;
  assert public.lavcca_llm_spent('t15_d', 1::smallint) <= 0.89433, '합계 ≤ 상한';
  -- 과장 신고(24): 정책 상한 12 로 잘림 → 보호 11×0.03 + 0.28 = 0.61, 자기 다른 단계만 막힌다
  perform pg_temp.mk('t15_d2', pg_temp.att(21));
  perform public.lavcca_sandbox_set_video_sec('t15_d2', pg_temp.att(21), 57);
  r := pg_temp.gate('t15_d2', 21, 110, 0.30, 'tier2', 24);
  assert pg_temp.code(r) = 'LLM_BUDGET_EXCEEDED' and (r->>'risk_hold_usd')::numeric = 0.61, '과장 신고 잘림: ' || r::text;
  begin perform pg_temp.gate('t15_d2', 21, 111, 0.01, 'tier2', 25); assert false, '25건 신고';
  exception when sqlstate '22023' then null; end;
  -- risk 3건이 시작되면 보호 0(신고 없음 = 최소 3)
  perform pg_temp.mk('t15_d3', pg_temp.att(22));
  for i in 120..122 loop perform pg_temp.gate('t15_d3', 22, i, 0.05, 'risk'); perform pg_temp.done(i, 0.02); end loop;
  assert pg_temp.code(pg_temp.gate('t15_d3', 22, 123, 0.80, 'tier2')) = 'GRANTED', 'risk 끝나면 보호 없음';
end $$;

-- ── 12. 실행 중 정책·스위치 변경: 작업은 예약 때 사본을 따른다 ──────
do $$
declare r jsonb;
begin
  perform pg_temp.mk('t15_e', pg_temp.att(23));                                     -- v1(동적) 사본
  perform public.lavcca_sandbox_set_video_sec('t15_e', pg_temp.att(23), 57);
  update public.sandbox_llm_policy set active = false where version = 1;
  perform pg_temp.mk('t15_o', pg_temp.att(24));                                     -- 정책 없음
  update public.sandbox_llm_policy set active = true where version = 2;               -- 실행 중 고정 정책으로 교체
  r := pg_temp.gate('t15_e', 23, 130, 0.57, 'tier2');                               -- 동적 0.34 → 0.91 거부(고정 0.30 이면 0.87 통과)
  assert pg_temp.code(r) = 'LLM_BUDGET_EXCEEDED' and (r->>'risk_hold_usd')::numeric = 0.34, '사본 유지: ' || r::text;
  -- 정책 없이 예약된 작업: 나중에 정책을 켜도 0014 판단(상한 0.89433, 보호 없음)
  r := pg_temp.gate('t15_o', 24, 131, 0.85, 'tier2');
  assert pg_temp.code(r) = 'GRANTED' and (r->>'cap_usd')::numeric = 0.89433, '정책 없던 작업: ' || r::text;
  -- 스위치 꺼짐(옛 gate): 보호 없음, 상한은 사본
  r := public.lavcca_llm_gate('t15_e', pg_temp.att(23), pg_temp.cid(132), 'gemini-3.8-flash', 0.57);
  assert pg_temp.code(r) = 'GRANTED' and (r->>'cap_usd')::numeric = 0.89433 and (select stage from public.llm_calls where call_id = pg_temp.cid(132)) = 'other', '옛 gate: ' || r::text;
  -- 사본 = 예약 LLM 몫과 같은 행: 상한이 예약을 넘는 조합 없음
  assert not exists (select 1 from public.cost_ledger where kind = 'reserve' and detail ? 'llm_cap_usd'
                       and (detail->>'llm_cap_usd')::numeric + (detail->>'fargate_cap_usd')::numeric + (detail->>'vision_usd')::numeric > amount_usd), '상한 ≤ 예약';
end $$;

select 'PASS', 0;
rollback;
