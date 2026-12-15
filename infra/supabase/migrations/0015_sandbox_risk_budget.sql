-- 0015_sandbox_risk_budget.sql — Sandbox LLM: 위험 판정(risk) 보호 몫 + 길이 비례 상한. 정책은 비활성으로 시드 (Draft, PM 승인 전 적용 금지)
-- 왜(INCIDENT_20261214_SANDBOX_NATAM_BUDGET): 앞 단계(전사·교정·Tier2)가 작업 LLM 상한 $0.89433 을 거의 다 써서 마지막 risk_labels 호출
--   (최악값 약 $0.27)이 403 LLM_BUDGET_EXCEEDED → 축 NOT_CHECKED(913c8e5b partial, a2ca252b failed). 상한 공식(초당 $0.000165)은
--   현재 엔진 실측(회귀 $0.0318 + $0.000698/초)보다 낮다.
-- 무엇:
--   1) sandbox_llm_policy: Sandbox 전용 정책(활성 1개까지, 형식 검사). 시드 v1 은 active=false → 이 마이그레이션만으로는 동작 변화 없음.
--   2) llm_calls.stage: 호출 단계(허용 목록, 누락·목록 밖 = 'other'). 위험 판정 보호와 단계별 감사에 쓴다.
--   3) sandbox_job_video: 워커가 엔진 전에 잰 영상 길이(시도당 1번, 고칠 수 없음).
--   4) Sandbox 예약(활성 정책에 길이 상한이 있을 때만): LLM 몫 = max(floor, a + b × (max_video_sec + tol)). 공용(lane=public) 예약은 그대로.
--   5) 작업 실효 LLM 상한 = least(예약 LLM 몫, max(floor, a + b × (잰 길이 + tol))). 길이 미보고 → 예약 LLM 몫(예약을 넘지 않는다).
--   6) risk 가 아닌 호출은 위험 판정 "보호 몫"을 남겨야 통과(risk 호출은 보호 몫까지 쓴다). 두 방식(정책 하나에 하나만):
--      동적(기본 v1): 남은 필수 risk 호출 n = max(최소 3축, 엔진 신고 수(시도당 1번, 상한 있음)) − 이미 시작한 risk 호출 수,
--                     보호 몫 = (n − 1) × 호출당 실비 추정 + 호출당 최악 예약. 추정·최악은 이 작업 risk 관측값이 크면 그 값.
--      고정(비교용): 보호 몫 = risk_protect_usd − 이 작업 risk 사용액.
--      정책은 예약할 때의 사본(예약 detail)을 쓴다 → 실행 중 정책을 바꿔도 그 작업의 상한·보호 규칙은 그대로.
--      거부 코드: LLM_BUDGET_BUSY(진행 중 예약이 끝나면 들어감 → Proxy 429) / LLM_BUDGET_EXCEEDED(403) + scope(job_cap | risk_reserved).
--   7) 기존 gate(5인자)·authorize(4인자)는 v2(stage='other') 위임. 활성 정책이 없으면 0014 와 같은 결과(예외: 상한 null 이면 authorize 도 EXCEEDED).
-- stage 를 믿지 않는다: 어떤 stage 도 작업 상한·호출당 상한·동시 4·call_id 중복·사용자/풀/프로그램 예산·예약액을 바꾸지 못한다.
--   stage 는 "같은 작업 안에서 마지막 보호 몫을 누가 쓰느냐"만 정한다 → 위조(risk 로 속임)는 그 작업 자신의 판정 몫만 깎고 상한을 못 넘는다.
--   누락은 'other'(가장 제한적). 길이도 같은 원칙: 크게 속여도 예약 LLM 몫(15분 기준)이 끝, 작게 속이면 자기 상한만 준다.
-- 배포 순서(각각 PM 승인): 이 마이그레이션 → Proxy(LLM_STAGE_BUDGET=false: 동작 그대로) → 엔진 stage 헤더 → LLM_STAGE_BUDGET=true
--   → update public.sandbox_llm_policy set active = true where version = 1.  stage 헤더 없는 엔진에서 정책을 켜면 risk 도 'other' 라
--   보호 몫을 못 쓴다(비용은 안전, 판정은 불리) — 반드시 엔진 다음에.
-- 되돌리기: 1차 = 정책 비활성(update ... set active = false). 완전 제거 = rollback/0015_sandbox_risk_budget_down.sql.
begin;
do $$ begin
  if to_regprocedure('public.lavcca_llm_gate(text, text, text, text, numeric)') is null
     or pg_get_functiondef('public.lavcca_llm_gate(text, text, text, text, numeric)'::regprocedure) not like '%LLM_BUDGET_BUSY%' then
    raise exception '0015: 0014 가 먼저 적용돼 있어야 한다';
  end if;
end $$;

-- ── 1. 정책 ─────────────────────────────────────────────────────
create function public.lavcca_sandbox_policy_valid(p jsonb) returns boolean language plpgsql immutable set search_path = '' as $$
declare k text; n numeric;
        len text[] := array['llm_a', 'llm_b', 'llm_floor_usd', 'max_video_sec', 'video_tolerance_sec'];
        dyn text[] := array['risk_min_calls', 'risk_max_calls', 'risk_call_reserve_usd', 'risk_call_est_usd'];
begin   -- 순서대로 본다(형 검사 뒤에만 숫자 변환). 어느 경우든 true/false 만(null 이면 CHECK 가 통과시키므로)
  if p is null or jsonb_typeof(p) <> 'object' then return false; end if;
  for k in select jsonb_object_keys(p) loop
    if k <> 'risk_protect_usd' and k <> all (len) and k <> all (dyn) then return false; end if;
    if jsonb_typeof(p->k) <> 'number' then return false; end if;
  end loop;
  if p ? 'risk_protect_usd' then                                   -- 고정 보호(비교용)
    if p ?| dyn or (p->>'risk_protect_usd')::numeric not between 0 and 0.6 then return false; end if;
  elsif p ?& dyn then                                              -- 동적 보호
    if (p->>'risk_min_calls')::numeric not in (1, 2, 3, 4, 5, 6) or (p->>'risk_max_calls')::numeric <> trunc((p->>'risk_max_calls')::numeric)
       or (p->>'risk_max_calls')::numeric < (p->>'risk_min_calls')::numeric or (p->>'risk_max_calls')::numeric > 24
       or (p->>'risk_call_reserve_usd')::numeric not between 0.05 and 1 or (p->>'risk_call_est_usd')::numeric not between 0 and 1 then
      return false;
    end if;
  else
    return false;                                                  -- 보호 방식은 반드시 하나
  end if;
  if not (p ?| len) then return true; end if;                      -- 길이 상한 없는 정책
  if not (p ?& len) then return false; end if;                     -- 길이 상한은 다섯 항목 모두
  if (p->>'llm_a')::numeric < 0 or (p->>'llm_b')::numeric <= 0 or (p->>'llm_b')::numeric > 0.01
     or (p->>'llm_floor_usd')::numeric not between 0 and 2
     or (p->>'max_video_sec')::numeric <= 0 or (p->>'max_video_sec')::numeric > 1800
     or (p->>'video_tolerance_sec')::numeric not between 0 and 10 then
    return false;
  end if;
  -- 작업당 LLM 상한 절대 한도 $2(호출당 $1 의 2배) — 오타로 큰 상한이 켜지지 않게
  n := greatest((p->>'llm_floor_usd')::numeric,
                (p->>'llm_a')::numeric + (p->>'llm_b')::numeric * ((p->>'max_video_sec')::numeric + (p->>'video_tolerance_sec')::numeric));
  return n <= 2;
end $$;
create table public.sandbox_llm_policy (
  version     integer primary key check (version > 0),
  params      jsonb not null check (public.lavcca_sandbox_policy_valid(params)),
  active      boolean not null default false,
  note        text check (char_length(note) <= 300),
  created_at  timestamptz not null default now()
);
create unique index sandbox_llm_policy_one_active on public.sandbox_llm_policy (active) where active;

create function public.lavcca_sandbox_llm_policy() returns jsonb language sql stable set search_path = '' as $$
  select params from public.sandbox_llm_policy where active
$$;

-- ── 2. 호출 단계 ────────────────────────────────────────────────
alter table public.llm_calls add column stage text not null default 'other'
  constraint llm_calls_stage_check check (stage in ('transcribe', 'refine', 'ocr', 'stage1', 'tier2', 'genre', 'risk', 'other'));
create function public.lavcca_llm_stage(p text) returns text language sql immutable set search_path = '' as $$
  select case when p in ('transcribe', 'refine', 'ocr', 'stage1', 'tier2', 'genre', 'risk', 'other') then p else 'other' end
$$;
-- 기록 뒤 바꿀 수 없는 열에 stage 추가(0012 본문 + stage)
create or replace function public.lavcca_llm_calls_guard() returns trigger language plpgsql set search_path = '' as $$
begin
  if tg_op <> 'UPDATE' or old.status <> 'pending' or new.status = 'pending'
     or (new.call_id, new.job_id, new.attempt_id, new.seq, new.model, new.max_usd, new.created_at, new.stage)
        is distinct from (old.call_id, old.job_id, old.attempt_id, old.seq, old.model, old.max_usd, old.created_at, old.stage) then
    raise exception 'llm_calls: pending → done|failed 한 번만(% 불가)', tg_op using errcode = '55000';
  end if;
  return new;
end $$;

-- ── 3. 영상 길이(워커 보고, 시도당 1번) ──────────────────────────
create table public.sandbox_job_video (
  job_id      text not null check (job_id ~ '^[A-Za-z0-9_-]{1,64}$'),
  attempt_id  text not null check (attempt_id ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'),
  video_sec   numeric(8, 3) not null check (video_sec > 0 and video_sec <= 3600),
  set_at      timestamptz not null default now(),
  primary key (job_id, attempt_id)
);
create trigger sandbox_job_video_append_only before update or delete on public.sandbox_job_video
  for each row execute function public.lavcca_append_only();

-- 엔진이 신고한 이 시도의 risk 호출 수(축 × 자막 묶음). 첫 신고만(시도당 1번, 고칠 수 없음). 믿지 않는다: 최소 3·상한 정책값으로 자르고,
-- 크게 신고하면 자기 다른 단계만 막히고 작게 신고하면 자기 판정 몫만 준다(어느 쪽도 상한·예약을 못 넘는다)
create table public.sandbox_job_plan (
  job_id      text not null check (job_id ~ '^[A-Za-z0-9_-]{1,64}$'),
  attempt_id  text not null check (attempt_id ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'),
  risk_calls  smallint not null check (risk_calls between 1 and 24),
  set_at      timestamptz not null default now(),
  primary key (job_id, attempt_id)
);
create trigger sandbox_job_plan_append_only before update or delete on public.sandbox_job_plan
  for each row execute function public.lavcca_append_only();

-- ── 4·5. 예약·실효 상한 ─────────────────────────────────────────
create function public.lavcca_sandbox_estimate(p_est jsonb) returns jsonb language plpgsql stable set search_path = '' as $$
declare p jsonb; llm numeric; rnd numeric; snap jsonb;
begin
  p := public.lavcca_sandbox_llm_policy();
  if p_est is null or p is null then return p_est; end if;
  -- 예약 detail 에 정책 사본을 남긴다: 이 작업의 상한·보호 규칙은 실행 중 정책이 바뀌어도 이 사본을 따른다
  snap := jsonb_build_object('sandbox_policy', (select version from public.sandbox_llm_policy where active), 'sandbox_policy_params', p);
  if not (p ? 'llm_b') then return p_est || snap; end if;
  llm := round(greatest((p->>'llm_floor_usd')::numeric, (p->>'llm_a')::numeric
                 + (p->>'llm_b')::numeric * ((p->>'max_video_sec')::numeric + (p->>'video_tolerance_sec')::numeric)), 6);
  rnd := (p_est->'params'->>'round_to')::numeric;
  return p_est || snap || jsonb_build_object(
    'llm_cap_usd', llm,
    'reserve_usd', ceil((llm + (p_est->>'fargate_cap_usd')::numeric + (p_est->>'vision_usd')::numeric) / rnd) * rnd,
    'video_sec_basis', (p->>'max_video_sec')::numeric + (p->>'video_tolerance_sec')::numeric);
end $$;

create function public.lavcca_sandbox_llm_cap(p_job_id text, p_attempt_id text, p_reserved numeric, p jsonb) returns numeric
language sql stable set search_path = '' as $$
  select case when p_reserved is null or p is null or not (p ? 'llm_b') or vs is null then p_reserved
              else least(p_reserved, round(greatest((p->>'llm_floor_usd')::numeric,
                     (p->>'llm_a')::numeric + (p->>'llm_b')::numeric * (vs + (p->>'video_tolerance_sec')::numeric)), 6)) end
  from (select (select video_sec from public.sandbox_job_video where job_id = p_job_id and attempt_id = p_attempt_id) as vs) x
$$;

create or replace function public.lavcca_budget_reserve_locked(p_job_id text, p_attempt_id text) returns jsonb
language plpgsql set search_path = '' as $$
declare j record; b record; pl record; est jsonb; amt numeric; m date; s smallint; lim numeric; prog numeric;
begin
  select id, owner_principal, user_id, include_copyright, lane into j from public.jobs where id = p_job_id;
  if not found then return jsonb_build_object('ok', false, 'code', 'JOB_NOT_FOUND'); end if;
  if exists (select 1 from public.control_flags where key = 'halt' and active) then
    return jsonb_build_object('ok', false, 'code', 'HALTED');
  end if;
  if j.owner_principal is not null then
    select bb.* into b from public.principal_budget pb
      join public.internal_principals ip on ip.principal_id = pb.principal_id and ip.active
      join public.budget_buckets bb on bb.bucket = pb.bucket
      where pb.principal_id = j.owner_principal;
  else
    select * into b from public.budget_buckets where bucket = 'customer_beta';   -- shortcut: 고객 전체 1버킷, 고객별 한도가 필요해지면 대응 테이블 추가
  end if;
  if b.bucket is null or not b.reservable then
    return jsonb_build_object('ok', false, 'code', 'BUDGET_UNAVAILABLE', 'reason', 'no reservable bucket');
  end if;
  select * into pl from public.budget_pools where pool = b.pool;
  select cap_usd into prog from public.budget_program;
  if pl.pool is null or prog is null then
    return jsonb_build_object('ok', false, 'code', 'BUDGET_UNAVAILABLE', 'reason', 'pool/program missing');
  end if;
  if exists (select 1 from public.control_flags where active and key in ('hold:program', 'hold:bucket:' || b.bucket)) then
    return jsonb_build_object('ok', false, 'code', 'BUDGET_HOLD', 'bucket', b.bucket);
  end if;
  est := public.lavcca_budget_estimate(j.include_copyright);
  if j.lane = 'sandbox' then est := public.lavcca_sandbox_estimate(est); end if;   -- 0015: 활성 Sandbox 정책이 없으면 est 그대로
  if est is null then return jsonb_build_object('ok', false, 'code', 'BUDGET_UNAVAILABLE', 'reason', 'no estimate params'); end if;
  amt := (est->>'reserve_usd')::numeric;
  m := public.lavcca_budget_month(now());
  if public.lavcca_budget_used(m, b.bucket, null, false) + amt > b.default_limit_usd then
    return jsonb_build_object('ok', false, 'code', 'BUDGET_EXCEEDED', 'scope', 'bucket', 'bucket', b.bucket);
  end if;
  if public.lavcca_budget_used(m, null, pl.pool, false) + amt > pl.default_limit_usd then
    return jsonb_build_object('ok', false, 'code', 'BUDGET_EXCEEDED', 'scope', 'pool', 'bucket', b.bucket);
  end if;
  if pl.counts_toward_program and public.lavcca_budget_used(m, null, null, true) + amt > prog then
    return jsonb_build_object('ok', false, 'code', 'BUDGET_EXCEEDED', 'scope', 'program', 'bucket', b.bucket);
  end if;
  select coalesce(max(seq), 0) + 1 into s from public.cost_ledger where job_id = p_job_id and kind = 'reserve';
  if s > 5 then return jsonb_build_object('ok', false, 'code', 'BUDGET_UNAVAILABLE', 'reason', 'too many reservations'); end if;
  insert into public.cost_ledger (month, pool, bucket, principal_id, user_id, job_id, seq, kind, amount_usd, basis, detail)
    values (m, b.pool, b.bucket, j.owner_principal, j.user_id, p_job_id, s, 'reserve', amt, 'estimate_reserve',
            est - 'params' || jsonb_build_object('include_copyright', coalesce(j.include_copyright, true)));
  if p_attempt_id is not null then
    insert into public.cost_ledger (month, pool, bucket, principal_id, user_id, job_id, seq, attempt_id, kind, amount_usd, basis)
      values (m, b.pool, b.bucket, j.owner_principal, j.user_id, p_job_id, s, p_attempt_id, 'bind', 0, 'bind');
  end if;
  return jsonb_build_object('ok', true, 'code', 'RESERVED', 'seq', s, 'reserved_usd', amt, 'bucket', b.bucket, 'month', m);
end $$;


-- ── 6. 예산 판단(gate·authorize 공용, 잠금은 호출자) ──────────────
-- spent 는 lavcca_llm_spent 와 같은 식(done 실비 + failed·pending 최악값). BUSY 판단은 0014 와 같은 낙관: 15분 안의 pending 이 0 으로 끝난다면.
create function public.lavcca_llm_budget_check(p_job_id text, p_attempt_id text, p_seq smallint, p_reserved numeric,
                                               p_usd numeric, p_stage text) returns jsonb
language plpgsql stable set search_path = '' as $$
declare pol jsonb; cap numeric; spent numeric; fresh numeric; risk_used numeric; risk_fresh numeric; risk_n integer;
        risk_maxres numeric; risk_maxcost numeric; declared integer; n_need integer; n_left integer; hold numeric; hold_opt numeric;
begin
  -- 정책 = 이 예약의 사본(없으면 정책 없이 예약된 작업 → 0014 와 같은 판단)
  select detail->'sandbox_policy_params' into pol from public.cost_ledger
    where job_id = p_job_id and seq = p_seq and kind = 'reserve';
  cap := public.lavcca_sandbox_llm_cap(p_job_id, p_attempt_id, p_reserved, pol);
  select coalesce(sum(case status when 'done' then cost_usd when 'failed' then greatest(cost_usd, max_usd) else max_usd end), 0),
         coalesce(sum(max_usd) filter (where status = 'pending' and created_at > now() - interval '15 minutes'), 0),
         coalesce(sum(case status when 'done' then cost_usd when 'failed' then greatest(cost_usd, max_usd) else max_usd end)
                    filter (where stage = 'risk'), 0),
         coalesce(sum(max_usd) filter (where stage = 'risk' and status = 'pending' and created_at > now() - interval '15 minutes'), 0),
         count(*) filter (where stage = 'risk'),
         coalesce(max(max_usd) filter (where stage = 'risk'), 0),
         coalesce(max(cost_usd) filter (where stage = 'risk' and status = 'done'), 0)
    into spent, fresh, risk_used, risk_fresh, risk_n, risk_maxres, risk_maxcost
    from public.llm_calls where job_id = p_job_id and seq = p_seq;
  if p_stage = 'risk' or p_stage is null or pol is null then   -- null = 옛 Proxy 경로(스위치 꺼짐): 보호 몫 없이 0014 판단(상한만 사본)
    hold := 0; hold_opt := 0;
  elsif pol ? 'risk_protect_usd' then
    hold := greatest(0, (pol->>'risk_protect_usd')::numeric - risk_used);
    hold_opt := greatest(0, (pol->>'risk_protect_usd')::numeric - (risk_used - risk_fresh));
  else
    select risk_calls into declared from public.sandbox_job_plan where job_id = p_job_id and attempt_id = p_attempt_id;
    n_need := least((pol->>'risk_max_calls')::integer, greatest((pol->>'risk_min_calls')::integer, coalesce(declared, 0)));
    n_left := greatest(0, n_need - risk_n);
    hold := case when n_left = 0 then 0
                 else (n_left - 1) * greatest((pol->>'risk_call_est_usd')::numeric, risk_maxcost)
                      + greatest((pol->>'risk_call_reserve_usd')::numeric, risk_maxres) end;
    hold_opt := hold;   -- 진행 중 호출이 끝나도 남은 호출 수는 그대로(관측 실비는 커질 수만 있다)
  end if;
  if cap is not null and spent + p_usd + hold <= cap then
    return jsonb_build_object('ok', true, 'cap_usd', cap, 'spent_usd', spent, 'risk_hold_usd', round(hold, 6));
  end if;
  return jsonb_build_object('ok', false,
    'code', case when cap is not null and spent - fresh + p_usd + hold_opt <= cap then 'LLM_BUDGET_BUSY' else 'LLM_BUDGET_EXCEEDED' end,
    'scope', case when cap is not null and spent + p_usd <= cap then 'risk_reserved' else 'job_cap' end,
    'cap_usd', cap, 'spent_usd', spent, 'pending_usd', fresh, 'risk_hold_usd', round(hold, 6), 'stage', coalesce(p_stage, 'other'));
end $$;

create function public.lavcca_sandbox_authorize_v2(p_job_id text, p_attempt_id text, p_llm boolean, p_min_usd numeric, p_stage text)
returns jsonb language plpgsql stable security definer set search_path = '' as $$
declare v jsonb; inflight integer; b jsonb; st text := public.lavcca_llm_stage(p_stage);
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
  b := public.lavcca_llm_budget_check(p_job_id, p_attempt_id, (v->>'seq')::smallint, (v->>'cap_usd')::numeric, p_min_usd, case when p_stage is null then null else st end);
  if not (b->>'ok')::boolean then return b; end if;
  return v || jsonb_build_object('cap_usd', b->'cap_usd', 'spent_usd', b->'spent_usd', 'stage', st);
end $$;

create function public.lavcca_llm_gate_v2(p_job_id text, p_attempt_id text, p_call_id text, p_model text, p_max_usd numeric, p_stage text,
                                          p_risk_calls integer)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare v jsonb; s smallint; inflight integer; b jsonb; st text := public.lavcca_llm_stage(p_stage);
        c_inflight constant integer := 4; c_stale constant interval := '15 minutes';
begin
  if p_job_id is null or p_job_id !~ '^[A-Za-z0-9_-]{1,64}$'
     or p_attempt_id is null or p_attempt_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
     or p_call_id is null or p_call_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
     or p_model is null or p_model !~ '^[a-z0-9][a-z0-9.-]{0,63}$'
     or p_max_usd is null or p_max_usd <= 0 or p_max_usd > 1
     or (p_risk_calls is not null and p_risk_calls not between 1 and 24) then
    raise exception 'lavcca_llm_gate: 잘못된 인자' using errcode = '22023';
  end if;
  perform pg_advisory_xact_lock(hashtextextended('lavcca_budget', 0));
  if exists (select 1 from public.llm_calls where call_id = p_call_id) then
    return jsonb_build_object('ok', false, 'code', 'DUPLICATE');
  end if;
  v := public.lavcca_sandbox_live(p_job_id, p_attempt_id, true);
  if not (v->>'ok')::boolean then return v; end if;
  s := (v->>'seq')::smallint;
  if p_risk_calls is not null then   -- 첫 신고만 남는다(같은 잠금 안)
    insert into public.sandbox_job_plan (job_id, attempt_id, risk_calls) values (p_job_id, p_attempt_id, p_risk_calls)
      on conflict do nothing;
  end if;
  select count(*) into inflight from public.llm_calls
    where job_id = p_job_id and seq = s and status = 'pending' and created_at > now() - c_stale;
  if inflight >= c_inflight then
    return jsonb_build_object('ok', false, 'code', 'TOO_MANY_INFLIGHT');
  end if;
  b := public.lavcca_llm_budget_check(p_job_id, p_attempt_id, s, (v->>'cap_usd')::numeric, p_max_usd, case when p_stage is null then null else st end);
  if not (b->>'ok')::boolean then return b; end if;
  insert into public.llm_calls (call_id, job_id, attempt_id, seq, model, max_usd, stage)
    values (p_call_id, p_job_id, p_attempt_id, s, p_model, p_max_usd, st);
  return jsonb_build_object('ok', true, 'code', 'GRANTED', 'seq', s, 'cap_usd', b->'cap_usd',
                            'spent_usd', (b->>'spent_usd')::numeric + p_max_usd, 'stage', st);
end $$;

-- 7. 기존 시그니처(옛 Proxy·스위치 꺼짐): stage=null 로 위임 → 'other' 로 기록하되 보호 몫 없음(롤백·활성 순서 안전). 새 Proxy 는 누락 헤더도 'other'(문자열)로 보내 보호 몫을 진다
create or replace function public.lavcca_sandbox_authorize(p_job_id text, p_attempt_id text, p_llm boolean, p_min_usd numeric)
returns jsonb language sql stable security definer set search_path = '' as $$
  select public.lavcca_sandbox_authorize_v2(p_job_id, p_attempt_id, p_llm, p_min_usd, null)
$$;
create or replace function public.lavcca_llm_gate(p_job_id text, p_attempt_id text, p_call_id text, p_model text, p_max_usd numeric)
returns jsonb language sql security definer set search_path = '' as $$
  select public.lavcca_llm_gate_v2(p_job_id, p_attempt_id, p_call_id, p_model, p_max_usd, null, null)
$$;

-- 영상 길이 보고(Proxy 경유, 그 작업·그 시도·running·묶인 예약일 때만). 같은 값 재보고 = SET(멱등), 다른 값 = ALREADY_SET(무시)
create function public.lavcca_sandbox_set_video_sec(p_job_id text, p_attempt_id text, p_video_sec numeric) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare v jsonb; cur numeric;
begin
  if p_job_id is null or p_job_id !~ '^[A-Za-z0-9_-]{1,64}$'
     or p_attempt_id is null or p_attempt_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
     or p_video_sec is null or p_video_sec <= 0 or p_video_sec > 3600 then
    raise exception 'lavcca_sandbox_set_video_sec: 잘못된 인자' using errcode = '22023';
  end if;
  perform pg_advisory_xact_lock(hashtextextended('lavcca_budget', 0));   -- gate 와 같은 잠금: 상한 판단 도중 길이가 바뀌지 않게
  v := public.lavcca_sandbox_live(p_job_id, p_attempt_id, false);
  if not (v->>'ok')::boolean then return v; end if;
  insert into public.sandbox_job_video (job_id, attempt_id, video_sec) values (p_job_id, p_attempt_id, round(p_video_sec, 3))
    on conflict do nothing;
  select video_sec into cur from public.sandbox_job_video where job_id = p_job_id and attempt_id = p_attempt_id;
  return jsonb_build_object('ok', cur = round(p_video_sec, 3),
                            'code', case when cur = round(p_video_sec, 3) then 'SET' else 'ALREADY_SET' end, 'video_sec', cur);
end $$;

-- ── 권한 ─────────────────────────────────────────────────────────
alter table public.sandbox_llm_policy enable row level security;
alter table public.sandbox_job_video enable row level security;
alter table public.sandbox_job_plan enable row level security;
revoke all on table public.sandbox_llm_policy, public.sandbox_job_video, public.sandbox_job_plan from public, anon, authenticated, service_role;
grant select on table public.sandbox_llm_policy, public.sandbox_job_video, public.sandbox_job_plan to service_role;   -- 점검용 읽기. 정책 변경은 PM(SQL Editor)
revoke execute on function public.lavcca_sandbox_policy_valid(jsonb), public.lavcca_sandbox_llm_policy(), public.lavcca_llm_stage(text),
  public.lavcca_sandbox_estimate(jsonb), public.lavcca_sandbox_llm_cap(text, text, numeric, jsonb),
  public.lavcca_llm_budget_check(text, text, smallint, numeric, numeric, text),
  public.lavcca_sandbox_authorize_v2(text, text, boolean, numeric, text),
  public.lavcca_llm_gate_v2(text, text, text, text, numeric, text, integer), public.lavcca_sandbox_set_video_sec(text, text, numeric)
  from public, anon, authenticated, service_role;
grant execute on function public.lavcca_sandbox_authorize_v2(text, text, boolean, numeric, text),
  public.lavcca_llm_gate_v2(text, text, text, text, numeric, text, integer), public.lavcca_sandbox_set_video_sec(text, text, numeric)
  to lavcca_llm_proxy;
do $$ begin   -- create or replace 는 기존 권한을 유지한다: 옛 gate·authorize 는 여전히 Proxy 역할만
  if not has_function_privilege('lavcca_llm_proxy', 'public.lavcca_llm_gate(text, text, text, text, numeric)', 'execute')
     or has_function_privilege('anon', 'public.lavcca_llm_gate(text, text, text, text, numeric)', 'execute')
     or has_function_privilege('authenticated', 'public.lavcca_llm_gate_v2(text, text, text, text, numeric, text, integer)', 'execute')
     or has_function_privilege('service_role', 'public.lavcca_sandbox_set_video_sec(text, text, numeric)', 'execute') then
    raise exception '0015: 권한이 예상과 다르다';
  end if;
end $$;

-- ── 시드(비활성). 근거: 14건 재생(2026-12-15) — 실측 비용에서 14/14 통과, risk 호출당 실비 2배 가정에서 risk 거부 0(고정 0.30 은 2건)
--   risk_call_reserve_usd 0.28 = 관측 최대 예약 0.267(입력 14천 + 출력 16,384 × 2) 위, risk_call_est_usd 0.03 = 관측 중앙 0.02·최대 0.07(관측값이 크면 그 값)
insert into public.sandbox_llm_policy (version, active, params, note) values (1, false, jsonb_build_object(
  'risk_min_calls', 3, 'risk_max_calls', 12, 'risk_call_reserve_usd', 0.28, 'risk_call_est_usd', 0.03,
  'llm_a', 0.489, 'llm_b', 0.000698, 'llm_floor_usd', 0.89433, 'max_video_sec', 900, 'video_tolerance_sec', 1),
  '동적 위험 판정 보호(남은 risk 호출 수 기준) + 길이 비례 LLM 상한(하한 0.89433 = 현행, 15분 1.117898). 예약 1.30 → 1.50. PM 활성 승인 전 false');
commit;
