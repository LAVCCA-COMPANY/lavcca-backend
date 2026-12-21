-- 0018_public_llm_meter.sql — 공용(lane=public) 작업용 LLM Proxy 진입 함수·전용 역할 (AI-06, Draft, PM 승인 전 적용 금지)
-- 왜: 공용 워커는 Gemini 키를 직접 갖고 엔진 추정치로 정산한다. Sandbox 처럼 Proxy 계량(llm_calls)으로 상한·정산을 하려면
--   공용 작업을 받는 DB 함수가 필요하다. 0012~0015 Sandbox 함수는 lane='sandbox' 고정이라 그대로 두고(무수정), 공용 전용을 따로 만든다.
-- 무엇(PM 결정 2026-12-21: 공용 전용 진입 함수·권한 분리):
--   1) lavcca_public_live        — 도우미(누구도 직접 실행 불가). sandbox_live 와 같은 판단, lane='public' 고정
--   2) lavcca_public_authorize   — 호출 전 확인(행 없음). authorize_v2 와 같은 판단(단계 기록, 공용 예약엔 Sandbox 정책 사본이 없어 보호 몫 0)
--   3) lavcca_public_llm_gate    — 호출 전 예약 1행(pending). gate_v2 와 같은 판단(risk 호출 수 신고 없음)
--   4) lavcca_public_llm_record  — 호출 뒤 실비. 그 call_id 의 작업이 공용일 때만 0012 llm_record 에 위임
--   5) lavcca_public_job_update  — 워커 상태 기록. 결과 폴더 = s3://<bucket>/ai-output/<job>/attempts/<attempt>/
--   6) lavcca_public_add_steps   — 워커 단계 기록
--   7) lavcca_public_settle      — 정산(공용 task-stopped, service_role). LLM 몫 = 계량 합계(엔진 추정 아님)
--   역할 lavcca_llm_proxy_public: 2~6 만 실행(표 권한 없음). Sandbox Proxy 역할(lavcca_llm_proxy)은 공용 함수를 못 부르고,
--   공용 역할은 Sandbox 함수를 못 부른다 → 한쪽 Proxy·자격이 새도 다른 lane 작업에 닿지 않는다(교차 lane 차단은 함수 lane 조건과 2중).
-- 공통 로직 재사용: 예산 판단 lavcca_llm_budget_check(0015), 계량 합계 lavcca_llm_spent(0012), 단계 정규화 lavcca_llm_stage(0015),
--   예약·묶음·정산 lavcca_budget_open·lavcca_budget_settle(0011). 공용 예약·버킷(customer_beta·팀원 버킷)은 그대로 — Sandbox 와 섞이지 않는다.
-- 동작 변화: 이 마이그레이션만으로는 없음(아무도 공용 함수를 부르지 않는다). 공용 Proxy·dispatcher 배포·켜기는 별도 PM 승인.
-- 되돌리기: rollback/0018_public_llm_meter_down.sql (새 함수·역할만 지운다. 기록된 llm_calls·원장 행은 남는다)
begin;
do $$ begin
  if to_regprocedure('public.lavcca_llm_budget_check(text, text, smallint, numeric, numeric, text)') is null
     or to_regprocedure('public.lavcca_llm_record(text, text, numeric, integer, integer, jsonb)') is null
     or to_regprocedure('public.lavcca_budget_settle(text, text, integer, numeric, jsonb)') is null then
    raise exception '0018: 0011·0012·0015 가 먼저 적용돼 있어야 한다';
  end if;
  if to_regprocedure('public.lavcca_public_live(text, text, boolean)') is not null then
    raise exception '0018: 이미 적용됨';
  end if;
end $$;

-- 1) 공용 작업·현재 시도·묶인 예약·중단·보류 (sandbox_live 와 같은 판단, lane 만 public)
create function public.lavcca_public_live(p_job_id text, p_attempt_id text, p_llm boolean) returns jsonb
language plpgsql stable set search_path = '' as $$
declare o record; r record;
begin
  if p_llm and exists (select 1 from public.control_flags where key = 'halt' and active) then
    return jsonb_build_object('ok', false, 'code', 'HALTED');
  end if;
  if not exists (select 1 from public.jobs where id = p_job_id and lane = 'public' and status = 'running'
                 and attempt_id::text = p_attempt_id) then
    return jsonb_build_object('ok', false, 'code', 'NOT_CURRENT_ATTEMPT');
  end if;
  select * into o from public.lavcca_budget_open(p_job_id);
  if not found or o.bound_attempt is distinct from p_attempt_id then
    return jsonb_build_object('ok', false, 'code', 'NO_BOUND_RESERVATION');
  end if;
  select * into r from public.cost_ledger where job_id = p_job_id and seq = o.seq and kind = 'reserve';
  if p_llm and exists (select 1 from public.control_flags where active and key in ('hold:program', 'hold:bucket:' || r.bucket)) then
    return jsonb_build_object('ok', false, 'code', 'BUDGET_HOLD', 'bucket', r.bucket);
  end if;
  return jsonb_build_object('ok', true, 'code', 'LIVE', 'seq', o.seq, 'cap_usd', (r.detail->>'llm_cap_usd')::numeric);
end $$;

-- 2) 호출 전 확인(행 없음)
create function public.lavcca_public_authorize(p_job_id text, p_attempt_id text, p_llm boolean, p_min_usd numeric, p_stage text)
returns jsonb language plpgsql stable security definer set search_path = '' as $$
declare v jsonb; inflight integer; b jsonb; st text := public.lavcca_llm_stage(p_stage);
begin
  if p_job_id is null or p_job_id !~ '^[A-Za-z0-9_-]{1,64}$'
     or p_attempt_id is null or p_attempt_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
     or p_llm is null or (p_llm and (p_min_usd is null or p_min_usd < 0 or p_min_usd > 1)) then
    raise exception 'lavcca_public_authorize: 잘못된 인자' using errcode = '22023';
  end if;
  v := public.lavcca_public_live(p_job_id, p_attempt_id, p_llm);
  if not (v->>'ok')::boolean or not p_llm then return v; end if;
  select count(*) into inflight from public.llm_calls where job_id = p_job_id and seq = (v->>'seq')::smallint
    and status = 'pending' and created_at > now() - interval '15 minutes';
  if inflight >= 4 then return jsonb_build_object('ok', false, 'code', 'TOO_MANY_INFLIGHT'); end if;
  b := public.lavcca_llm_budget_check(p_job_id, p_attempt_id, (v->>'seq')::smallint, (v->>'cap_usd')::numeric, p_min_usd, st);
  if not (b->>'ok')::boolean then return b; end if;
  return v || jsonb_build_object('cap_usd', b->'cap_usd', 'spent_usd', b->'spent_usd', 'stage', st);
end $$;

-- 3) 호출 전 예약(pending 1행). code → Proxy HTTP 는 Sandbox 와 같다(GRANTED 200 / DUPLICATE 409 / TOO_MANY_INFLIGHT 429 / 나머지 403)
create function public.lavcca_public_llm_gate(p_job_id text, p_attempt_id text, p_call_id text, p_model text, p_max_usd numeric, p_stage text)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare v jsonb; s smallint; inflight integer; b jsonb; st text := public.lavcca_llm_stage(p_stage);
        c_inflight constant integer := 4; c_stale constant interval := '15 minutes';
begin
  if p_job_id is null or p_job_id !~ '^[A-Za-z0-9_-]{1,64}$'
     or p_attempt_id is null or p_attempt_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
     or p_call_id is null or p_call_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
     or p_model is null or p_model !~ '^[a-z0-9][a-z0-9.-]{0,63}$'
     or p_max_usd is null or p_max_usd <= 0 or p_max_usd > 1 then
    raise exception 'lavcca_public_llm_gate: 잘못된 인자' using errcode = '22023';
  end if;
  perform pg_advisory_xact_lock(hashtextextended('lavcca_budget', 0));
  if exists (select 1 from public.llm_calls where call_id = p_call_id) then
    return jsonb_build_object('ok', false, 'code', 'DUPLICATE');
  end if;
  v := public.lavcca_public_live(p_job_id, p_attempt_id, true);
  if not (v->>'ok')::boolean then return v; end if;
  s := (v->>'seq')::smallint;
  select count(*) into inflight from public.llm_calls
    where job_id = p_job_id and seq = s and status = 'pending' and created_at > now() - c_stale;
  if inflight >= c_inflight then
    return jsonb_build_object('ok', false, 'code', 'TOO_MANY_INFLIGHT');
  end if;
  b := public.lavcca_llm_budget_check(p_job_id, p_attempt_id, s, (v->>'cap_usd')::numeric, p_max_usd, st);
  if not (b->>'ok')::boolean then return b; end if;
  insert into public.llm_calls (call_id, job_id, attempt_id, seq, model, max_usd, stage)
    values (p_call_id, p_job_id, p_attempt_id, s, p_model, p_max_usd, st);
  return jsonb_build_object('ok', true, 'code', 'GRANTED', 'seq', s, 'cap_usd', b->'cap_usd',
                            'spent_usd', (b->>'spent_usd')::numeric + p_max_usd, 'stage', st);
end $$;

-- 4) 호출 뒤 실비. 공용 작업의 호출만(Sandbox call_id 는 NOT_FOUND — 0012 와 같은 응답이라 존재 여부도 새지 않는다)
create function public.lavcca_public_llm_record(p_call_id text, p_status text, p_cost_usd numeric, p_in_tokens integer,
                                                p_out_tokens integer, p_detail jsonb)
returns jsonb language plpgsql security definer set search_path = '' as $$
begin
  if not exists (select 1 from public.llm_calls c join public.jobs j on j.id = c.job_id
                 where c.call_id = p_call_id and j.lane = 'public') then
    return jsonb_build_object('ok', false, 'code', 'NOT_FOUND');
  end if;
  return public.lavcca_llm_record(p_call_id, p_status, p_cost_usd, p_in_tokens, p_out_tokens, p_detail);
end $$;

-- 5) 워커 상태 기록(Proxy 중계): 그 작업·그 시도·running·묶인 예약일 때만, 허용 열·값만. 반환 = 바뀐 행 수(0 = 소유권 잃음)
create function public.lavcca_public_job_update(p_job_id text, p_attempt_id text, p_fields jsonb) returns integer
language plpgsql security definer set search_path = '' as $$
declare v jsonb; k text; st text; n integer;
begin
  if p_job_id is null or p_job_id !~ '^[A-Za-z0-9_-]{1,64}$'
     or p_attempt_id is null or p_attempt_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
     or p_fields is null or jsonb_typeof(p_fields) <> 'object' or p_fields = '{}'::jsonb then
    raise exception 'lavcca_public_job_update: 잘못된 인자' using errcode = '22023';
  end if;
  for k in select jsonb_object_keys(p_fields) loop
    if k not in ('status', 'finished_at', 'error', 'report_prefix', 'llm_cost_usd') then
      raise exception 'lavcca_public_job_update: 허용되지 않는 열 %', k using errcode = '22023';
    end if;
  end loop;
  st := p_fields->>'status';
  if (p_fields ? 'status' and (st is null or st not in ('running', 'ok', 'partial', 'failed', 'retry_later')))
     or (p_fields ? 'error' and jsonb_typeof(p_fields->'error') not in ('string', 'null'))
     or char_length(p_fields->>'error') > 2000
     or (p_fields ? 'finished_at' and jsonb_typeof(p_fields->'finished_at') not in ('string', 'null'))
     or (p_fields ? 'llm_cost_usd' and jsonb_typeof(p_fields->'llm_cost_usd') not in ('number', 'null'))
     or (p_fields->>'llm_cost_usd')::numeric not between 0 and 20
     or (p_fields ? 'report_prefix' and jsonb_typeof(p_fields->'report_prefix') not in ('string', 'null'))
     or (p_fields->>'report_prefix') !~ ('^s3://[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]/ai-output/'
                                         || p_job_id || '/attempts/' || p_attempt_id || '/$') then
    raise exception 'lavcca_public_job_update: 허용되지 않는 값' using errcode = '22023';
  end if;
  perform pg_advisory_xact_lock(hashtextextended('lavcca_budget', 0));   -- 정산과 엇갈리지 않게(정산 직후 토큰은 바로 무효)
  v := public.lavcca_public_live(p_job_id, p_attempt_id, false);
  if not (v->>'ok')::boolean then return 0; end if;
  update public.jobs set
    status        = case when p_fields ? 'status' then st else status end,
    finished_at   = case when p_fields ? 'finished_at' then (p_fields->>'finished_at')::timestamptz else finished_at end,
    error         = case when p_fields ? 'error' then p_fields->>'error' else error end,
    report_prefix = case when p_fields ? 'report_prefix' then p_fields->>'report_prefix' else report_prefix end,
    llm_cost_usd  = case when p_fields ? 'llm_cost_usd' then (p_fields->>'llm_cost_usd')::numeric else llm_cost_usd end
  where id = p_job_id and lane = 'public' and status = 'running' and attempt_id::text = p_attempt_id;
  get diagnostics n = row_count;
  return n;
end $$;

-- 6) 워커 단계 기록(Proxy 중계): 같은 소유 확인. 원소 키는 name·sec·maxrss_mb(+같은 job_id)만, 1~50개
create function public.lavcca_public_add_steps(p_job_id text, p_attempt_id text, p_steps jsonb) returns integer
language plpgsql security definer set search_path = '' as $$
declare v jsonb; el jsonb; n integer;
begin
  if p_job_id is null or p_job_id !~ '^[A-Za-z0-9_-]{1,64}$'
     or p_attempt_id is null or p_attempt_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
     or p_steps is null or jsonb_typeof(p_steps) <> 'array' or jsonb_array_length(p_steps) not between 1 and 50 then
    raise exception 'lavcca_public_add_steps: 잘못된 인자' using errcode = '22023';
  end if;
  for el in select * from jsonb_array_elements(p_steps) loop
    if jsonb_typeof(el) <> 'object' or exists (select 1 from jsonb_object_keys(el) k where k not in ('job_id', 'name', 'sec', 'maxrss_mb'))
       or (el ? 'job_id' and el->>'job_id' is distinct from p_job_id)
       or jsonb_typeof(el->'name') is distinct from 'string' or char_length(el->>'name') not between 1 and 64
       or coalesce(jsonb_typeof(el->'sec'), 'null') not in ('number', 'null')
       or coalesce(jsonb_typeof(el->'maxrss_mb'), 'null') not in ('number', 'null') then
      raise exception 'lavcca_public_add_steps: 허용되지 않는 원소' using errcode = '22023';
    end if;
  end loop;
  perform pg_advisory_xact_lock(hashtextextended('lavcca_budget', 0));
  v := public.lavcca_public_live(p_job_id, p_attempt_id, false);
  if not (v->>'ok')::boolean then return 0; end if;
  insert into public.job_steps (job_id, name, sec, maxrss_mb)
    select p_job_id, e->>'name', (e->>'sec')::numeric(10, 1), (e->>'maxrss_mb')::numeric(10, 1) from jsonb_array_elements(p_steps) e;
  get diagnostics n = row_count;
  return n;
end $$;

-- 7) 정산(공용 task-stopped, service_role): 같은 잠금 안에서 계량 합계 → 0011 정산(중복 정산은 0011 이 막는다)
create function public.lavcca_public_settle(p_job_id text, p_attempt_id text, p_fargate_sec integer, p_detail jsonb)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare s smallint; llm numeric; res jsonb;
begin
  if p_job_id is null or p_job_id !~ '^[A-Za-z0-9_-]{1,64}$'
     or p_attempt_id is null or p_attempt_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' then
    raise exception 'lavcca_public_settle: 잘못된 인자' using errcode = '22023';
  end if;
  perform pg_advisory_xact_lock(hashtextextended('lavcca_budget', 0));
  if not exists (select 1 from public.jobs where id = p_job_id and lane = 'public') then
    return jsonb_build_object('ok', false, 'code', 'NOT_PUBLIC_JOB');
  end if;
  select seq into s from public.cost_ledger where attempt_id = p_attempt_id and kind = 'bind' and job_id = p_job_id;
  if s is null then select o.seq into s from public.lavcca_budget_open(p_job_id) o where o.bound_attempt is null; end if;
  llm := case when s is null then null else public.lavcca_llm_spent(p_job_id, s) end;
  res := public.lavcca_budget_settle(p_job_id, p_attempt_id, p_fargate_sec, llm,
           coalesce(p_detail, '{}'::jsonb) || jsonb_build_object('llm_meter', true,
             'llm_calls', (select count(*) from public.llm_calls where job_id = p_job_id and seq = s),
             'llm_pending', (select count(*) from public.llm_calls where job_id = p_job_id and seq = s and status = 'pending')));
  return res || jsonb_build_object('llm_meter_usd', llm);
end $$;

-- ── 권한 ─────────────────────────────────────────────────────────
revoke execute on function public.lavcca_public_live(text, text, boolean),
  public.lavcca_public_authorize(text, text, boolean, numeric, text),
  public.lavcca_public_llm_gate(text, text, text, text, numeric, text),
  public.lavcca_public_llm_record(text, text, numeric, integer, integer, jsonb),
  public.lavcca_public_job_update(text, text, jsonb), public.lavcca_public_add_steps(text, text, jsonb),
  public.lavcca_public_settle(text, text, integer, jsonb)
  from public, anon, authenticated, service_role;
grant execute on function public.lavcca_public_settle(text, text, integer, jsonb) to service_role;

-- 공용 Proxy 전용 최소 권한 역할. 표 권한 없음 — 아래 5개 함수(SECURITY DEFINER)만. 로그인·암호는 PM 이 켤 때(0012 와 같은 절차)
create role lavcca_llm_proxy_public nologin noinherit nosuperuser nocreatedb nocreaterole nobypassrls noreplication connection limit 8;
alter role lavcca_llm_proxy_public set statement_timeout = '15s';
alter role lavcca_llm_proxy_public set idle_in_transaction_session_timeout = '15s';
alter role lavcca_llm_proxy_public set search_path = '';
grant usage on schema public to lavcca_llm_proxy_public;
grant execute on function public.lavcca_public_authorize(text, text, boolean, numeric, text),
  public.lavcca_public_llm_gate(text, text, text, text, numeric, text),
  public.lavcca_public_llm_record(text, text, numeric, integer, integer, jsonb),
  public.lavcca_public_job_update(text, text, jsonb), public.lavcca_public_add_steps(text, text, jsonb)
  to lavcca_llm_proxy_public;

do $$ begin
  if has_function_privilege('lavcca_llm_proxy', 'public.lavcca_public_llm_gate(text, text, text, text, numeric, text)', 'execute')
     or has_function_privilege('lavcca_llm_proxy_public', 'public.lavcca_llm_gate_v2(text, text, text, text, numeric, text, integer)', 'execute')
     or has_function_privilege('lavcca_llm_proxy_public', 'public.lavcca_llm_record(text, text, numeric, integer, integer, jsonb)', 'execute')
     or has_function_privilege('lavcca_llm_proxy_public', 'public.lavcca_public_live(text, text, boolean)', 'execute')
     or has_function_privilege('service_role', 'public.lavcca_public_llm_gate(text, text, text, text, numeric, text)', 'execute')
     or has_function_privilege('anon', 'public.lavcca_public_settle(text, text, integer, jsonb)', 'execute')
     or not has_function_privilege('lavcca_llm_proxy_public', 'public.lavcca_public_llm_gate(text, text, text, text, numeric, text)', 'execute')
     or not has_function_privilege('service_role', 'public.lavcca_public_settle(text, text, integer, jsonb)', 'execute') then
    raise exception '0018: 권한이 예상과 다르다';
  end if;
end $$;
commit;
