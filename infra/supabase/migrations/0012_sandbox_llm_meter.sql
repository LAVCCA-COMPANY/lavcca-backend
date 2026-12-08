-- 0012_sandbox_llm_meter.sql — Sandbox 작업 구분 + LLM Proxy 호출 계량 (Phase 3 P3-1, 초안 — PM 승인 전 적용 금지)
-- 왜: 이지후 Sandbox 는 Gemini 키 없이 LLM Proxy 로만 호출한다. Proxy 가 호출마다 이 RPC 로 "이 작업·이 시도·묶인 예약
--   안에서 아직 쓸 수 있는가"를 원자적으로 묻고(gate), 끝나면 실제 비용을 적는다(record). 정산은 Phase 5 원장(0011)을
--   그대로 쓰고 LLM 몫만 계량 합계로 넣는다(sandbox_settle → lavcca_budget_settle). 설계: PHASE3_EXECUTION_PLAN v2 §4·§11.
-- 핵심 불변식:
--   · gate·record·sandbox_settle 은 0011 과 같은 원장 advisory lock 하나로 직렬화 → 정산(예약 닫힘)과 새 호출이 엇갈리지 않는다.
--   · 호출 1건 = call_id 1행(PK). 같은 call_id 를 다시 gate 하면 DUPLICATE(두 번째 Gemini 호출 없음).
--   · 아직 기록 안 된(pending) 호출과 실패(failed) 호출은 호출당 상한(max_usd) 전액으로 센다 → 기록이 빠져도 상한을 넘지 않는다.
--   · 계량 행은 pending → done|failed 한 번만 바뀐다. 삭제·TRUNCATE·다른 열 변경 거부.
--   · halt·보류는 호출마다 본다(0011 은 예약 때만 봤다) → 켜는 즉시 다음 LLM 호출부터 거부.
--   · Sandbox 일일 한도 3건은 공용 3건과 따로(PM 결정 2026-12-08). 예산 버킷은 공용과 같이 쓴다(이지후 $25).
-- 변경: jobs.lane 열(기본 'public', 기존 행 그대로), 테이블 2개(sandbox_principals, llm_calls), 함수 11개(RPC 8 + 도우미 3),
--   DB 역할 1개(lavcca_llm_proxy, NOLOGIN — Proxy 전용 최소 권한),
--   lavcca_create_internal_job 본문 교체(오늘 건수를 lane='public' 만 센다 — 기존 행은 전부 public 이라 결과 동일).
--   0011 의 테이블·함수·권한·행은 바꾸지 않는다.
-- 배포 순서: 이 마이그레이션 → Lambda(Proxy·sandbox 경로). 공용 Lambda 는 lane 을 몰라도 지금과 똑같이 동작한다.
-- 되돌리기: rollback/0012_sandbox_llm_meter_down.sql (Sandbox 작업·계량 행이 있으면 거부 — 증적 보존).
-- 검증: tests/0012_verify.sql(읽기 전용) → tests/0012_test.sql(ROLLBACK) / 격리: tests/run_isolated_0012.sh

do $$
begin
  if to_regclass('public.cost_ledger') is null then
    raise exception '0012: 0011 먼저(cost_ledger 없음)';
  end if;
  if to_regclass('public.llm_calls') is not null then
    raise exception '0012 이미 적용됨(llm_calls 존재) — 재실행하지 않는다';
  end if;
  if exists (select 1 from pg_roles where rolname = 'lavcca_llm_proxy') then
    raise exception '0012: 역할 lavcca_llm_proxy 가 이미 있음 — 확인 후 진행';
  end if;
end $$;

-- ── 작업 구분 ────────────────────────────────────────────────────
-- 상수 기본값이라 테이블 재작성 없음. Sandbox 는 내부 팀원 작업만(고객 작업은 늘 public)
alter table public.jobs add column lane text not null default 'public'
  constraint jobs_lane_check check (lane in ('public', 'sandbox'));
alter table public.jobs add constraint jobs_sandbox_internal_only check (lane = 'public' or owner_principal is not null);

create table public.sandbox_principals (
  principal_id  text primary key references public.internal_principals (principal_id),
  active        boolean not null default true,
  note          text check (char_length(note) <= 200)
);

-- ── LLM 호출 계량 ────────────────────────────────────────────────
create table public.llm_calls (
  call_id      text primary key check (call_id ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'),
  job_id       text not null check (job_id ~ '^[A-Za-z0-9_-]{1,64}$'),
  attempt_id   text not null check (attempt_id ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'),
  seq          smallint not null check (seq between 1 and 5),     -- 묶인 예약 번호(cost_ledger.seq)
  model        text not null check (model ~ '^[a-z0-9][a-z0-9.-]{0,63}$'),
  max_usd      numeric(10, 6) not null check (max_usd > 0 and max_usd <= 1),
  status       text not null default 'pending' check (status in ('pending', 'done', 'failed')),
  cost_usd     numeric(10, 6) check (cost_usd between 0 and 20),
  in_tokens    integer check (in_tokens >= 0),
  out_tokens   integer check (out_tokens >= 0),
  detail       jsonb not null default '{}'::jsonb check (pg_column_size(detail) <= 1000),
  created_at   timestamptz not null default now(),
  finished_at  timestamptz,
  check ((status = 'pending') = (cost_usd is null and finished_at is null))
);
create index llm_calls_job on public.llm_calls (job_id, seq);

create function public.lavcca_llm_calls_guard() returns trigger language plpgsql set search_path = '' as $$
begin
  if tg_op <> 'UPDATE' or old.status <> 'pending' or new.status = 'pending'
     or (new.call_id, new.job_id, new.attempt_id, new.seq, new.model, new.max_usd, new.created_at)
        is distinct from (old.call_id, old.job_id, old.attempt_id, old.seq, old.model, old.max_usd, old.created_at) then
    raise exception 'llm_calls: pending → done|failed 한 번만(% 불가)', tg_op using errcode = '55000';
  end if;
  return new;
end $$;
create trigger llm_calls_guard before update or delete on public.llm_calls
  for each row execute function public.lavcca_llm_calls_guard();
create trigger llm_calls_no_truncate before truncate on public.llm_calls
  for each statement execute function public.lavcca_append_only();

-- ── 공용 일일 한도: lane='public' 만 센다(0010 과 나머지 동일) ─────
create or replace function public.lavcca_create_internal_job(p_id text, p_principal text, p_input_key text, p_input_name text,
                                                  p_include_copyright boolean)
returns boolean
language plpgsql set search_path = '' as $$
declare
  c_daily_limit constant integer := 3;
begin
  -- 팀원별 잠금(트랜잭션 끝에 풀림). 키 접두사가 고객 함수와 달라 고객 잠금과 섞이지 않는다
  perform pg_advisory_xact_lock(hashtextextended('lavcca_create_internal_job:' || coalesce(p_principal, ''), 0));
  if not exists (select 1 from public.internal_principals where principal_id = p_principal and active) then
    raise exception '등록되지 않았거나 비활성인 팀원: %', p_principal using errcode = '42501';
  end if;
  if (select count(*) from public.jobs
      where owner_principal = p_principal and lane = 'public'
        and created_at >= date_trunc('day', now() at time zone 'Asia/Seoul') at time zone 'Asia/Seoul') >= c_daily_limit then
    return false;
  end if;
  insert into public.jobs (id, owner_principal, status, input_key, input_name, include_copyright)
    values (p_id, p_principal, 'uploading', p_input_key, p_input_name, coalesce(p_include_copyright, true));
  return true;
end $$;

-- ── Sandbox 작업 생성: 허용된 팀원만, 하루 3건(공용과 별도), 저작권 검사 끔(Vision 비용 없음) ──
create function public.lavcca_create_sandbox_job(p_id text, p_principal text, p_input_key text, p_input_name text)
returns boolean language plpgsql set search_path = '' as $$
declare c_daily_limit constant integer := 3;
begin
  perform pg_advisory_xact_lock(hashtextextended('lavcca_create_sandbox_job:' || coalesce(p_principal, ''), 0));
  if not exists (select 1 from public.internal_principals ip join public.sandbox_principals sp using (principal_id)
                 where ip.principal_id = p_principal and ip.active and sp.active) then
    raise exception 'Sandbox 허용 팀원이 아님: %', p_principal using errcode = '42501';
  end if;
  if (select count(*) from public.jobs where owner_principal = p_principal and lane = 'sandbox'
        and created_at >= date_trunc('day', now() at time zone 'Asia/Seoul') at time zone 'Asia/Seoul') >= c_daily_limit then
    return false;
  end if;
  insert into public.jobs (id, owner_principal, status, input_key, input_name, include_copyright, lane)
    values (p_id, p_principal, 'uploading', p_input_key, p_input_name, false, 'sandbox');
  return true;
end $$;

-- ── 계량 합계: done 실비 + failed·pending 상한 ──────────────────
create function public.lavcca_llm_spent(p_job_id text, p_seq smallint) returns numeric
language sql stable set search_path = '' as $$
  select coalesce(sum(case status when 'done' then cost_usd when 'failed' then greatest(cost_usd, max_usd) else max_usd end), 0)
  from public.llm_calls where job_id = p_job_id and seq = p_seq
$$;

-- ── 작업 소유 확인(모든 Proxy 경로가 요청마다 같은 함수로) ─────────
-- 작업 토큰은 4800초짜리지만, 토큰으로 하는 모든 일이 이 확인을 지나므로 작업 종료·정산(예약 닫힘)·attempt 변경 즉시 쓸모없어진다.
-- p_llm: LLM 호출이면 halt·보류도 본다(상태 기록은 중단 중에도 작업을 정상적으로 끝낼 수 있게 허용).
create function public.lavcca_sandbox_live(p_job_id text, p_attempt_id text, p_llm boolean) returns jsonb
language plpgsql stable set search_path = '' as $$
declare o record; r record;
begin
  if p_llm and exists (select 1 from public.control_flags where key = 'halt' and active) then
    return jsonb_build_object('ok', false, 'code', 'HALTED');
  end if;
  if not exists (select 1 from public.jobs where id = p_job_id and lane = 'sandbox' and status = 'running'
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

-- ── RPC ─────────────────────────────────────────────────────────
-- Proxy 전용 DB 역할 lavcca_llm_proxy 만: authorize·gate·record·job_update·add_steps (PM 결정 2026-12-08: service_role 대신)
-- service_role 만: create_sandbox_job·sandbox_settle·llm_job_summary (api·task-stopped·점검)

-- 0) 요청마다 먼저(Proxy): 토큰 검증 직후. 외부 호출(countTokens) 전에 끝난 작업·중단·예산 부족·포화를 거른다(잠금 없음, 행 없음).
--    p_min_usd = 이번 호출의 최소 비용(출력 상한분만). LLM 이 아니면(p_llm=false) 소유 확인만.
create function public.lavcca_sandbox_authorize(p_job_id text, p_attempt_id text, p_llm boolean, p_min_usd numeric)
returns jsonb language plpgsql stable security definer set search_path = '' as $$
declare v jsonb; spent numeric; inflight integer;
begin
  if p_job_id is null or p_job_id !~ '^[A-Za-z0-9_-]{1,64}$'
     or p_attempt_id is null or p_attempt_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
     or p_llm is null or (p_llm and (p_min_usd is null or p_min_usd < 0 or p_min_usd > 1)) then
    raise exception 'lavcca_sandbox_authorize: 잘못된 인자' using errcode = '22023';
  end if;
  v := public.lavcca_sandbox_live(p_job_id, p_attempt_id, p_llm);
  if not (v->>'ok')::boolean or not p_llm then return v; end if;
  select count(*) into inflight from public.llm_calls where job_id = p_job_id and seq = (v->>'seq')::smallint
    and status = 'pending' and created_at > now() - interval '15 minutes';
  if inflight >= 4 then return jsonb_build_object('ok', false, 'code', 'TOO_MANY_INFLIGHT'); end if;
  spent := public.lavcca_llm_spent(p_job_id, (v->>'seq')::smallint);
  if spent + p_min_usd > (v->>'cap_usd')::numeric then
    return jsonb_build_object('ok', false, 'code', 'LLM_BUDGET_EXCEEDED', 'cap_usd', v->'cap_usd', 'spent_usd', spent);
  end if;
  return v || jsonb_build_object('spent_usd', spent);
end $$;

-- 1) 호출 전(Proxy): 작업·시도·묶인 예약·중단·보류·동시 호출·LLM 상한을 한 번에 보고, 통과하면 pending 1행
--    code → Proxy HTTP: GRANTED 200 진행 / DUPLICATE 409 / TOO_MANY_INFLIGHT 429 / 나머지 403(엔진이 재시도하지 않게)
create function public.lavcca_llm_gate(p_job_id text, p_attempt_id text, p_call_id text, p_model text, p_max_usd numeric)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare v jsonb; s smallint; cap numeric; spent numeric; inflight integer;
        c_inflight constant integer := 4; c_stale constant interval := '15 minutes';
begin
  if p_job_id is null or p_job_id !~ '^[A-Za-z0-9_-]{1,64}$'
     or p_attempt_id is null or p_attempt_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
     or p_call_id is null or p_call_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
     or p_model is null or p_model !~ '^[a-z0-9][a-z0-9.-]{0,63}$'
     or p_max_usd is null or p_max_usd <= 0 or p_max_usd > 1 then
    raise exception 'lavcca_llm_gate: 잘못된 인자' using errcode = '22023';
  end if;
  perform pg_advisory_xact_lock(hashtextextended('lavcca_budget', 0));
  if exists (select 1 from public.llm_calls where call_id = p_call_id) then
    return jsonb_build_object('ok', false, 'code', 'DUPLICATE');
  end if;
  v := public.lavcca_sandbox_live(p_job_id, p_attempt_id, true);
  if not (v->>'ok')::boolean then return v; end if;
  s := (v->>'seq')::smallint;
  select count(*) into inflight from public.llm_calls
    where job_id = p_job_id and seq = s and status = 'pending' and created_at > now() - c_stale;
  if inflight >= c_inflight then
    return jsonb_build_object('ok', false, 'code', 'TOO_MANY_INFLIGHT');
  end if;
  cap := (v->>'cap_usd')::numeric;
  spent := public.lavcca_llm_spent(p_job_id, s);
  if cap is null or spent + p_max_usd > cap then
    return jsonb_build_object('ok', false, 'code', 'LLM_BUDGET_EXCEEDED', 'cap_usd', cap, 'spent_usd', spent);
  end if;
  insert into public.llm_calls (call_id, job_id, attempt_id, seq, model, max_usd)
    values (p_call_id, p_job_id, p_attempt_id, s, p_model, p_max_usd);
  return jsonb_build_object('ok', true, 'code', 'GRANTED', 'seq', s, 'cap_usd', cap, 'spent_usd', spent + p_max_usd);
end $$;

-- 2) 호출 뒤(Proxy): 실비 기록. 이미 기록됐으면 바꾸지 않는다(멱등). failed 는 상한 전액(청구 여부를 모르므로)
create function public.lavcca_llm_record(p_call_id text, p_status text, p_cost_usd numeric, p_in_tokens integer, p_out_tokens integer, p_detail jsonb)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare c record;
begin
  if p_call_id is null or p_status is null or p_status not in ('done', 'failed')
     or (p_status = 'done' and (p_cost_usd is null or p_cost_usd < 0 or p_cost_usd > 20))
     or (p_detail is not null and pg_column_size(p_detail) > 1000) then
    raise exception 'lavcca_llm_record: 잘못된 인자' using errcode = '22023';
  end if;
  perform pg_advisory_xact_lock(hashtextextended('lavcca_budget', 0));
  select * into c from public.llm_calls where call_id = p_call_id for update;
  if not found then return jsonb_build_object('ok', false, 'code', 'NOT_FOUND'); end if;
  if c.status <> 'pending' then return jsonb_build_object('ok', true, 'code', 'ALREADY_RECORDED', 'status', c.status); end if;
  update public.llm_calls set status = p_status,
         cost_usd = case when p_status = 'done' then p_cost_usd else c.max_usd end,
         in_tokens = p_in_tokens, out_tokens = p_out_tokens, detail = coalesce(p_detail, '{}'::jsonb), finished_at = now()
   where call_id = p_call_id;
  return jsonb_build_object('ok', true, 'code', 'RECORDED', 'over_max', p_status = 'done' and p_cost_usd > c.max_usd);
end $$;

-- 2b) 워커 상태 기록(Proxy 중계, sandbox 에 service_role 없음): 그 작업·그 시도·running·묶인 예약일 때만, 허용 열·값만.
--     반환: 바뀐 행 수(0 = 소유권 잃음). 허용 밖 열·값은 22023.
create function public.lavcca_sandbox_job_update(p_job_id text, p_attempt_id text, p_fields jsonb) returns integer
language plpgsql security definer set search_path = '' as $$
declare v jsonb; k text; st text; n integer; pr text;
begin
  if p_job_id is null or p_job_id !~ '^[A-Za-z0-9_-]{1,64}$'
     or p_attempt_id is null or p_attempt_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
     or p_fields is null or jsonb_typeof(p_fields) <> 'object' or p_fields = '{}'::jsonb then
    raise exception 'lavcca_sandbox_job_update: 잘못된 인자' using errcode = '22023';
  end if;
  for k in select jsonb_object_keys(p_fields) loop
    if k not in ('status', 'finished_at', 'error', 'report_prefix', 'llm_cost_usd') then
      raise exception 'lavcca_sandbox_job_update: 허용되지 않는 열 %', k using errcode = '22023';
    end if;
  end loop;
  st := p_fields->>'status';
  select owner_principal into pr from public.jobs where id = p_job_id;
  if (p_fields ? 'status' and (st is null or st not in ('running', 'ok', 'partial', 'failed', 'retry_later')))
     or (p_fields ? 'error' and jsonb_typeof(p_fields->'error') not in ('string', 'null'))
     or char_length(p_fields->>'error') > 2000
     or (p_fields ? 'finished_at' and jsonb_typeof(p_fields->'finished_at') not in ('string', 'null'))
     or (p_fields ? 'llm_cost_usd' and jsonb_typeof(p_fields->'llm_cost_usd') not in ('number', 'null'))
     or (p_fields->>'llm_cost_usd')::numeric not between 0 and 20
     or (p_fields ? 'report_prefix' and jsonb_typeof(p_fields->'report_prefix') not in ('string', 'null'))
     or (p_fields->>'report_prefix') !~ ('^s3://[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]/sandbox-output/' || coalesce(pr, '-') || '/'
                                         || p_job_id || '/attempts/' || p_attempt_id || '/$') then
    raise exception 'lavcca_sandbox_job_update: 허용되지 않는 값' using errcode = '22023';
  end if;
  perform pg_advisory_xact_lock(hashtextextended('lavcca_budget', 0));   -- 정산과 엇갈리지 않게(정산 직후 토큰은 바로 무효)
  v := public.lavcca_sandbox_live(p_job_id, p_attempt_id, false);
  if not (v->>'ok')::boolean then return 0; end if;
  update public.jobs set
    status        = case when p_fields ? 'status' then st else status end,
    finished_at   = case when p_fields ? 'finished_at' then (p_fields->>'finished_at')::timestamptz else finished_at end,
    error         = case when p_fields ? 'error' then p_fields->>'error' else error end,
    report_prefix = case when p_fields ? 'report_prefix' then p_fields->>'report_prefix' else report_prefix end,
    llm_cost_usd  = case when p_fields ? 'llm_cost_usd' then (p_fields->>'llm_cost_usd')::numeric else llm_cost_usd end
  where id = p_job_id and lane = 'sandbox' and status = 'running' and attempt_id::text = p_attempt_id;
  get diagnostics n = row_count;
  return n;
end $$;

-- 2c) 워커 단계 기록(Proxy 중계): 같은 소유 확인. 원소 키는 name·sec·maxrss_mb(+같은 job_id)만, 1~50개
create function public.lavcca_sandbox_add_steps(p_job_id text, p_attempt_id text, p_steps jsonb) returns integer
language plpgsql security definer set search_path = '' as $$
declare v jsonb; el jsonb; n integer;
begin
  if p_job_id is null or p_job_id !~ '^[A-Za-z0-9_-]{1,64}$'
     or p_attempt_id is null or p_attempt_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
     or p_steps is null or jsonb_typeof(p_steps) <> 'array' or jsonb_array_length(p_steps) not between 1 and 50 then
    raise exception 'lavcca_sandbox_add_steps: 잘못된 인자' using errcode = '22023';
  end if;
  for el in select * from jsonb_array_elements(p_steps) loop
    if jsonb_typeof(el) <> 'object' or exists (select 1 from jsonb_object_keys(el) k where k not in ('job_id', 'name', 'sec', 'maxrss_mb'))
       or (el ? 'job_id' and el->>'job_id' is distinct from p_job_id)
       or jsonb_typeof(el->'name') is distinct from 'string' or char_length(el->>'name') not between 1 and 64
       or coalesce(jsonb_typeof(el->'sec'), 'null') not in ('number', 'null')
       or coalesce(jsonb_typeof(el->'maxrss_mb'), 'null') not in ('number', 'null') then
      raise exception 'lavcca_sandbox_add_steps: 허용되지 않는 원소' using errcode = '22023';
    end if;
  end loop;
  perform pg_advisory_xact_lock(hashtextextended('lavcca_budget', 0));   -- 정산과 엇갈리지 않게(정산 직후 토큰은 바로 무효)
  v := public.lavcca_sandbox_live(p_job_id, p_attempt_id, false);
  if not (v->>'ok')::boolean then return 0; end if;
  insert into public.job_steps (job_id, name, sec, maxrss_mb)
    select p_job_id, e->>'name', (e->>'sec')::numeric(10, 1), (e->>'maxrss_mb')::numeric(10, 1) from jsonb_array_elements(p_steps) e;
  get diagnostics n = row_count;
  return n;
end $$;

-- 3) 정산(Sandbox task-stopped): 같은 잠금 안에서 계량 합계를 구해 0011 정산에 넘긴다 → 이후 gate 는 예약이 닫혀 거부
create function public.lavcca_sandbox_settle(p_job_id text, p_attempt_id text, p_fargate_sec integer, p_detail jsonb)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare s smallint; llm numeric; res jsonb;
begin
  if p_job_id is null or p_job_id !~ '^[A-Za-z0-9_-]{1,64}$'
     or p_attempt_id is null or p_attempt_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' then
    raise exception 'lavcca_sandbox_settle: 잘못된 인자' using errcode = '22023';
  end if;
  perform pg_advisory_xact_lock(hashtextextended('lavcca_budget', 0));
  if not exists (select 1 from public.jobs where id = p_job_id and lane = 'sandbox') then
    return jsonb_build_object('ok', false, 'code', 'NOT_SANDBOX_JOB');
  end if;
  -- 이 시도에 묶인 예약 번호(bind 유실이면 0011 settle 이 열린 예약을 늦게 묶는다 → 그때는 열린 예약 번호)
  select seq into s from public.cost_ledger where attempt_id = p_attempt_id and kind = 'bind' and job_id = p_job_id;
  if s is null then select o.seq into s from public.lavcca_budget_open(p_job_id) o where o.bound_attempt is null; end if;
  llm := case when s is null then null else public.lavcca_llm_spent(p_job_id, s) end;
  res := public.lavcca_budget_settle(p_job_id, p_attempt_id, p_fargate_sec, llm,
           coalesce(p_detail, '{}'::jsonb) || jsonb_build_object('llm_meter', true,
             'llm_calls', (select count(*) from public.llm_calls where job_id = p_job_id and seq = s),
             'llm_pending', (select count(*) from public.llm_calls where job_id = p_job_id and seq = s and status = 'pending')));
  return res || jsonb_build_object('llm_meter_usd', llm);
end $$;

-- 4) 조회(관리·점검): 작업의 계량 요약
create function public.lavcca_llm_job_summary(p_job_id text) returns jsonb
language sql stable security definer set search_path = '' as $$
  select jsonb_build_object('job_id', p_job_id,
    'calls', count(*), 'pending', count(*) filter (where status = 'pending'), 'failed', count(*) filter (where status = 'failed'),
    'spent_usd', coalesce(sum(case status when 'done' then cost_usd when 'failed' then greatest(cost_usd, max_usd) else max_usd end), 0))
  from public.llm_calls where job_id = p_job_id
$$;

-- ── 권한 ─────────────────────────────────────────────────────────
alter table public.sandbox_principals enable row level security;
alter table public.llm_calls enable row level security;
revoke all on table public.sandbox_principals, public.llm_calls from public, anon, authenticated, service_role;
grant select on table public.sandbox_principals, public.llm_calls to service_role;   -- 쓰기는 RPC 로만
revoke execute on function public.lavcca_llm_calls_guard(), public.lavcca_llm_spent(text, smallint),
  public.lavcca_sandbox_live(text, text, boolean), public.lavcca_create_sandbox_job(text, text, text, text),
  public.lavcca_sandbox_authorize(text, text, boolean, numeric),
  public.lavcca_llm_gate(text, text, text, text, numeric), public.lavcca_llm_record(text, text, numeric, integer, integer, jsonb),
  public.lavcca_sandbox_job_update(text, text, jsonb), public.lavcca_sandbox_add_steps(text, text, jsonb),
  public.lavcca_sandbox_settle(text, text, integer, jsonb), public.lavcca_llm_job_summary(text)
  from public, anon, authenticated, service_role;
grant execute on function public.lavcca_create_sandbox_job(text, text, text, text),
  public.lavcca_sandbox_settle(text, text, integer, jsonb), public.lavcca_llm_job_summary(text)
  to service_role;

-- Proxy 전용 최소 권한 역할(PM 결정 2026-12-08). 표 권한 없음 — 위 5개 함수(SECURITY DEFINER)만 실행.
-- 고객 작업·공용 작업·다른 팀원 작업·원장은 함수 안의 조건(lane=sandbox·현재 attempt·묶인 예약)으로만 닿고 직접 읽기·쓰기 불가.
-- NOLOGIN 으로 만든다. 로그인·암호는 P3-5 에서 PM 이 SQL Editor 로(암호는 Proxy 시크릿에만): alter role lavcca_llm_proxy login password '...';
create role lavcca_llm_proxy nologin noinherit nosuperuser nocreatedb nocreaterole nobypassrls noreplication connection limit 8;
alter role lavcca_llm_proxy set statement_timeout = '15s';
alter role lavcca_llm_proxy set idle_in_transaction_session_timeout = '15s';
alter role lavcca_llm_proxy set search_path = '';
grant usage on schema public to lavcca_llm_proxy;
grant execute on function public.lavcca_sandbox_authorize(text, text, boolean, numeric),
  public.lavcca_llm_gate(text, text, text, text, numeric), public.lavcca_llm_record(text, text, numeric, integer, integer, jsonb),
  public.lavcca_sandbox_job_update(text, text, jsonb), public.lavcca_sandbox_add_steps(text, text, jsonb)
  to lavcca_llm_proxy;
-- create or replace 는 기존 권한을 유지한다(0010: service_role 만). 확인은 0012_verify.

-- ── 기본값(PM 결정 2026-12-08: Sandbox 는 이지후만) ────────────────
insert into public.sandbox_principals (principal_id, note)
  select principal_id, 'AI 개발자 Sandbox' from public.internal_principals where principal_id = 'jihu';
