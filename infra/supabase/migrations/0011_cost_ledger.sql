-- 0011_cost_ledger.sql — 분석 비용 예약·정산 원장 (Phase 5, 초안 — PM 승인 전 적용 금지)
-- 왜: 월 $75(AWS+Gemini) 중 분석 변동비 $60(= $75 − 인프라 $15)을 사람별 버킷으로 미리 막는다. 제출할 때 예약하고,
--   태스크가 끝나면 실측(Fargate 초)·엔진 추정(LLM)·고정 추정(Vision)으로 정산한다. 설계: PHASE5_COST_CONTROL_DESIGN v2.
-- 핵심 불변식:
--   · 열린 예약(reserve 뒤 release 없음)은 사용액에 전액 들어간다 → 정산이 늦거나 빠져도 한도를 넘지 못한다.
--   · 작업당 열린 예약은 최대 1개. 모든 RPC 는 원장 전체 advisory lock 하나로 직렬화된다(월 수백 건 규모).
--   · 묶인(bind = 태스크가 떴을 수 있는) 예약은 해제(release)하지 않는다 — 정산하거나, 끝내 정산이 없으면 전액 정산.
--   · 원장은 추가 전용(UPDATE·DELETE·TRUNCATE 거부). 정정은 PM 의 adjust 행.
--   · 사용액 = Σreserve − Σrelease + Σsettle + Σadjust (월·버킷별). settle 은 release 와 함께 예약을 닫는다.
--   · 한도·대응·플래그 변경 권한은 service_role 에 없다(PM 이 SQL Editor 에서). service_role 은 RPC 만 부른다.
-- 변경: 테이블 8개·함수 14개(RPC 7 + 내부 도우미 7)·트리거 4개. 기존 테이블·컬럼·정책·권한·행은 그대로(jobs 상태는 submit RPC 가 기존과 같은 조건부 갱신으로만 바꾼다).
-- 배포 순서: 이 마이그레이션 → Lambda. 새 Lambda 는 RPC 가 없으면 전부 503(BUDGET_UNAVAILABLE)이라 순서가 바뀌어도 분석은 돌지 않는다.
-- 되돌리기: rollback/0011_cost_ledger_down.sql (Lambda 를 먼저 되돌린 뒤, 원장 CSV 보관 후).
-- 검증: tests/0011_verify.sql(읽기 전용) → tests/0011_test.sql(ROLLBACK) / 격리: tests/run_isolated_0011.sh

do $$
begin
  if to_regprocedure('public.lavcca_create_internal_job(text, text, text, text, boolean)') is null then
    raise exception '0011: 0010 먼저(lavcca_create_internal_job 없음)';
  end if;
  if to_regclass('public.cost_ledger') is not null then
    raise exception '0011 이미 적용됨(cost_ledger 존재) — 재실행하지 않는다';
  end if;
end $$;

-- ── 한도 ─────────────────────────────────────────────────────────
create table public.budget_pools (
  pool                   text primary key check (pool ~ '^[a-z][a-z0-9_]{1,31}$'),
  default_limit_usd      numeric(10, 4) not null check (default_limit_usd >= 0),
  counts_toward_program  boolean not null,          -- false 면 이 풀은 프로그램 상한($60)과 따로 운영(고객 예산 분리, D1)
  note                   text
);
create table public.budget_buckets (
  bucket             text primary key check (bucket ~ '^[a-z][a-z0-9_]{1,31}$'),
  pool               text not null references public.budget_pools (pool),
  default_limit_usd  numeric(10, 4) not null check (default_limit_usd >= 0),
  reservable         boolean not null,              -- reserve(예비비)는 직접 예약 불가, PM 이체(adjust)로만
  note               text
);
create table public.budget_program (
  singleton  boolean primary key default true check (singleton),
  cap_usd    numeric(10, 4) not null check (cap_usd >= 0)
);
create table public.principal_budget (
  principal_id  text primary key references public.internal_principals (principal_id),
  bucket        text not null references public.budget_buckets (bucket)
);
-- ── 운영 ─────────────────────────────────────────────────────────
create table public.control_flags (
  key      text primary key check (key in ('halt', 'hold:program') or key ~ '^hold:bucket:[a-z][a-z0-9_]{1,31}$'),
  active   boolean not null,
  reason   text check (char_length(reason) <= 500),
  set_by   text not null default current_user,
  set_at   timestamptz not null default now()
);
create table public.estimate_params (
  version     integer primary key check (version > 0),
  params      jsonb not null,
  active      boolean not null,
  created_at  timestamptz not null default now()
);
create unique index estimate_params_one_active on public.estimate_params (active) where active;
-- ── 원장 ─────────────────────────────────────────────────────────
create table public.cost_ledger (
  id           bigserial primary key,
  month        date not null check (month = date_trunc('month', month)::date),   -- 예약한 KST 달(정산·해제도 예약의 달)
  pool         text not null references public.budget_pools (pool),
  bucket       text not null references public.budget_buckets (bucket),
  principal_id text,
  user_id      uuid,
  job_id       text check (job_id ~ '^[A-Za-z0-9_-]{1,64}$'),
  seq          smallint check (seq between 1 and 5),       -- 작업 안의 예약 번호
  attempt_id   text check (attempt_id ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'),
  kind         text not null check (kind in ('reserve', 'bind', 'settle', 'release', 'adjust')),
  amount_usd   numeric(10, 6) not null check (amount_usd between -1000 and 1000),
  basis        text not null check (basis in ('estimate_reserve', 'bind', 'settle_measured', 'unsettled_fullcharge',
                                              'release', 'pm_adjust', 'reserve_transfer', 'variance')),
  detail       jsonb not null default '{}'::jsonb,
  created_at   timestamptz not null default now(),
  created_by   text not null default current_user,
  check ((kind = 'adjust') = (job_id is null and seq is null)),
  check (kind = 'adjust' or amount_usd >= 0),
  check ((kind = 'bind') = (attempt_id is not null))
);
create unique index cost_ledger_one_per_kind on public.cost_ledger (job_id, seq, kind) where kind <> 'adjust';
create unique index cost_ledger_bind_attempt on public.cost_ledger (attempt_id) where kind = 'bind';
create index cost_ledger_bucket_month on public.cost_ledger (bucket, month);
create index cost_ledger_job on public.cost_ledger (job_id) where job_id is not null;
-- 외부 실제 청구 스냅숏(주간·월 마감 대조). 원장 사용액에 더하지 않는다(이중 집계 방지)
create table public.cost_external_snapshots (
  id           bigserial primary key,
  month        date not null check (month = date_trunc('month', month)::date),
  source       text not null check (source in ('aws', 'google')),
  scope        text not null check (char_length(scope) between 1 and 64),   -- 예: total, ecs, gemini, vision
  amount_usd   numeric(12, 4) not null check (amount_usd >= 0),
  is_final     boolean not null default false,
  note         text check (char_length(note) <= 500),
  taken_at     timestamptz not null default now(),
  recorded_by  text not null default current_user
);

-- 추가 전용
create function public.lavcca_append_only() returns trigger language plpgsql set search_path = '' as $$
begin
  raise exception '%.%: 추가 전용(% 불가) — 정정은 adjust 행으로', tg_table_schema, tg_table_name, tg_op using errcode = '55000';
end $$;
create trigger cost_ledger_append_only before update or delete on public.cost_ledger
  for each row execute function public.lavcca_append_only();
create trigger cost_ledger_no_truncate before truncate on public.cost_ledger
  for each statement execute function public.lavcca_append_only();
create trigger cost_external_snapshots_append_only before update or delete on public.cost_external_snapshots
  for each row execute function public.lavcca_append_only();
create trigger cost_external_snapshots_no_truncate before truncate on public.cost_external_snapshots
  for each statement execute function public.lavcca_append_only();

-- ── 내부 도우미(실행 권한 없음, RPC 안에서만) ─────────────────────
create function public.lavcca_budget_month(p_at timestamptz) returns date
language sql stable set search_path = '' as $$
  select date_trunc('month', p_at at time zone 'Asia/Seoul')::date
$$;

-- 버킷·풀·프로그램 사용액(이번 달). Σreserve − Σrelease + Σsettle + Σadjust
create function public.lavcca_budget_used(p_month date, p_bucket text, p_pool text, p_program boolean) returns numeric
language sql stable set search_path = '' as $$
  select coalesce(sum(case l.kind when 'release' then -l.amount_usd when 'bind' then 0 else l.amount_usd end), 0)
  from public.cost_ledger l
  where l.month = p_month
    and (p_bucket is null or l.bucket = p_bucket)
    and (p_pool is null or l.pool = p_pool)
    and (not p_program or l.pool in (select pool from public.budget_pools where counts_toward_program))
$$;

-- 활성 파라미터에서 예약액 계산. 값이 없거나 이상하면 null(→ 호출자가 BUDGET_UNAVAILABLE)
create function public.lavcca_budget_estimate(p_include_copyright boolean) returns jsonb
language plpgsql stable set search_path = '' as $$
declare p jsonb; k numeric; a numeric; b numeric; maxsec numeric; tol numeric; rate numeric; cap numeric; vis numeric; rnd numeric;
        llm numeric; fg numeric; v numeric; total numeric;
begin
  select params into p from public.estimate_params where active;
  if p is null then return null; end if;
  begin
    k := (p->>'k')::numeric; a := (p->>'llm_a')::numeric; b := (p->>'llm_b')::numeric;
    maxsec := (p->>'max_video_sec')::numeric; tol := (p->>'video_tolerance_sec')::numeric; rate := (p->>'fargate_usd_per_hour')::numeric;
    cap := (p->>'fargate_cap_sec')::numeric; vis := (p->>'vision_usd')::numeric; rnd := (p->>'round_to')::numeric;
  exception when others then return null;
  end;
  if k is null or a is null or b is null or maxsec is null or tol is null or rate is null or cap is null or vis is null or rnd is null
     or k < 1 or a < 0 or b < 0 or maxsec <= 0 or tol < 0 or tol > 10 or rate <= 0 or cap <= 0 or vis < 0 or rnd <= 0 then
    return null;
  end if;
  -- 워커는 max_video_sec + video_tolerance_sec(인코더 패딩, 1초)까지 받는다 → LLM 상한도 같은 길이로 잡는다(worker.py VIDEO_TOLERANCE_SEC 와 같아야 함)
  llm := k * (a + b * (maxsec + tol));
  fg := rate * cap / 3600;
  v := case when coalesce(p_include_copyright, true) then vis else 0 end;
  total := ceil((llm + fg + v) / rnd) * rnd;
  return jsonb_build_object('reserve_usd', total, 'llm_cap_usd', round(llm, 6), 'fargate_cap_usd', round(fg, 6), 'video_sec_basis', maxsec + tol,
                            'vision_usd', v, 'fargate_usd_per_hour', rate, 'params', p);
end $$;

-- 예약 1건 만들기(잠금은 호출자가 이미 잡았다). 반환: {ok, code, ...}
create function public.lavcca_budget_reserve_locked(p_job_id text, p_attempt_id text) returns jsonb
language plpgsql set search_path = '' as $$
declare j record; b record; pl record; est jsonb; amt numeric; m date; s smallint; lim numeric; prog numeric;
begin
  select id, owner_principal, user_id, include_copyright into j from public.jobs where id = p_job_id;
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

-- 열린 예약(있으면 1개)
create function public.lavcca_budget_open(p_job_id text) returns table (seq smallint, amount_usd numeric, bound_attempt text)
language sql stable set search_path = '' as $$
  select r.seq, r.amount_usd,
         (select b.attempt_id from public.cost_ledger b where b.job_id = r.job_id and b.seq = r.seq and b.kind = 'bind')
  from public.cost_ledger r
  where r.job_id = p_job_id and r.kind = 'reserve'
    and not exists (select 1 from public.cost_ledger x where x.job_id = r.job_id and x.seq = r.seq and x.kind = 'release')
$$;

-- 정산 행 쓰기(잠금은 호출자). p_settle 은 이미 범위를 검사한 금액(null 이면 해제만)
create function public.lavcca_budget_close_locked(p_job_id text, p_seq smallint, p_settle numeric, p_basis text, p_detail jsonb)
returns void language plpgsql set search_path = '' as $$
declare r record;
begin
  select * into r from public.cost_ledger where job_id = p_job_id and seq = p_seq and kind = 'reserve';
  if p_settle is not null then
    insert into public.cost_ledger (month, pool, bucket, principal_id, user_id, job_id, seq, kind, amount_usd, basis, detail)
      values (r.month, r.pool, r.bucket, r.principal_id, r.user_id, p_job_id, p_seq, 'settle', p_settle, p_basis, coalesce(p_detail, '{}'));
  end if;
  if not exists (select 1 from public.cost_ledger where job_id = p_job_id and seq = p_seq and kind = 'release') then
    insert into public.cost_ledger (month, pool, bucket, principal_id, user_id, job_id, seq, kind, amount_usd, basis, detail)
      values (r.month, r.pool, r.bucket, r.principal_id, r.user_id, p_job_id, p_seq, 'release', r.amount_usd, 'release',
              jsonb_build_object('reason', coalesce(p_detail->>'reason', p_basis)));
  end if;
end $$;

-- ── RPC (service_role 만) ────────────────────────────────────────
-- 1) 제출: uploading→queued 와 예약을 한 트랜잭션에서. 동시 제출은 한 건만 통과하고, 진 쪽은 아무것도 만들거나 지우지 않는다
create function public.lavcca_budget_submit(p_job_id text, p_principal text, p_user_id uuid, p_input_bytes bigint)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare j record; res jsonb;
begin
  if p_job_id is null or p_job_id !~ '^[A-Za-z0-9_-]{1,64}$' or ((p_principal is null) = (p_user_id is null))
     or p_input_bytes is null or p_input_bytes <= 0 then
    raise exception 'lavcca_budget_submit: 잘못된 인자' using errcode = '22023';
  end if;
  perform pg_advisory_xact_lock(hashtextextended('lavcca_budget', 0));
  select id, status, owner_principal, user_id into j from public.jobs where id = p_job_id for update;
  if not found or (p_principal is not null and j.owner_principal is distinct from p_principal)
     or (p_user_id is not null and j.user_id is distinct from p_user_id) then
    return jsonb_build_object('ok', false, 'code', 'JOB_NOT_FOUND');
  end if;
  if j.status <> 'uploading' then
    return jsonb_build_object('ok', false, 'code', 'ALREADY_SUBMITTED', 'status', j.status);
  end if;
  if exists (select 1 from public.lavcca_budget_open(p_job_id)) then   -- 되돌려진 제출의 예약이 아직 열려 있으면 그것을 쓴다
    res := jsonb_build_object('ok', true, 'code', 'RESERVED', 'reused', true);
  else
    res := public.lavcca_budget_reserve_locked(p_job_id, null);
    if not (res->>'ok')::boolean then return res; end if;
  end if;
  update public.jobs set status = 'queued', input_bytes = p_input_bytes where id = p_job_id and status = 'uploading';
  return res;
end $$;

-- 2) 실행 직전(dispatcher, claim 뒤·RunTask 전): 중단·보류 확인, 열린 예약 확인(없으면 새로)
create function public.lavcca_budget_prepare_run(p_job_id text, p_attempt_id text) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare o record; b text; est jsonb;
begin
  if p_job_id is null or p_job_id !~ '^[A-Za-z0-9_-]{1,64}$'
     or p_attempt_id is null or p_attempt_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' then
    raise exception 'lavcca_budget_prepare_run: 잘못된 인자' using errcode = '22023';
  end if;
  perform pg_advisory_xact_lock(hashtextextended('lavcca_budget', 0));
  if not exists (select 1 from public.jobs where id = p_job_id and status = 'running' and attempt_id::text = p_attempt_id) then
    return jsonb_build_object('ok', false, 'code', 'NOT_CURRENT_ATTEMPT');
  end if;
  if exists (select 1 from public.control_flags where key = 'halt' and active) then
    return jsonb_build_object('ok', false, 'code', 'HALTED');
  end if;
  select * into o from public.lavcca_budget_open(p_job_id);
  if found then
    select bucket into b from public.cost_ledger where job_id = p_job_id and seq = o.seq and kind = 'reserve';
    if exists (select 1 from public.control_flags where active and key in ('hold:program', 'hold:bucket:' || b)) then
      return jsonb_build_object('ok', false, 'code', 'BUDGET_HOLD', 'bucket', b);
    end if;
    if o.bound_attempt is null or o.bound_attempt = p_attempt_id then
      return jsonb_build_object('ok', true, 'code', 'RESERVED', 'seq', o.seq, 'reused', true);
    end if;
    -- 다른 시도에 묶인 채 열린 예약: 그 시도의 태스크가 떴는지 알 수 없다 → 해제하지 않고 전액 정산(보수적)
    perform public.lavcca_budget_close_locked(p_job_id, o.seq, o.amount_usd, 'unsettled_fullcharge',
                                              jsonb_build_object('reason', 'superseded', 'superseded_by', p_attempt_id));
  end if;
  return public.lavcca_budget_reserve_locked(p_job_id, null);
end $$;

-- 3) RunTask 뒤(성공 또는 결과 불명): 열린 예약을 이 시도에 묶는다. 이후 이 예약은 정산으로만 닫힌다
create function public.lavcca_budget_bind(p_job_id text, p_attempt_id text) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare o record; r record;
begin
  if p_job_id is null or p_job_id !~ '^[A-Za-z0-9_-]{1,64}$'
     or p_attempt_id is null or p_attempt_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' then
    raise exception 'lavcca_budget_bind: 잘못된 인자' using errcode = '22023';
  end if;
  perform pg_advisory_xact_lock(hashtextextended('lavcca_budget', 0));
  if exists (select 1 from public.cost_ledger where attempt_id = p_attempt_id and kind = 'bind') then
    return jsonb_build_object('ok', true, 'code', 'ALREADY_BOUND');
  end if;
  select * into o from public.lavcca_budget_open(p_job_id);
  if not found then return jsonb_build_object('ok', false, 'code', 'NO_OPEN_RESERVATION'); end if;
  if o.bound_attempt is not null then return jsonb_build_object('ok', false, 'code', 'BOUND_TO_OTHER_ATTEMPT'); end if;
  select * into r from public.cost_ledger where job_id = p_job_id and seq = o.seq and kind = 'reserve';
  insert into public.cost_ledger (month, pool, bucket, principal_id, user_id, job_id, seq, attempt_id, kind, amount_usd, basis)
    values (r.month, r.pool, r.bucket, r.principal_id, r.user_id, p_job_id, o.seq, p_attempt_id, 'bind', 0, 'bind');
  return jsonb_build_object('ok', true, 'code', 'BOUND', 'seq', o.seq);
end $$;

-- 4) 정산(task-stopped): Fargate 초·엔진 LLM 추정(없으면 예약의 LLM 몫 전액)·Vision(예약 시 고정)
create function public.lavcca_budget_settle(p_job_id text, p_attempt_id text, p_fargate_sec integer, p_llm_usd numeric, p_detail jsonb)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare s smallint; r record; p jsonb; fg numeric; llm numeric; vis numeric; total numeric; maxsec integer; maxllm numeric;
        ratio numeric; overrun boolean;
begin
  if p_job_id is null or p_job_id !~ '^[A-Za-z0-9_-]{1,64}$'
     or p_attempt_id is null or p_attempt_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' then
    raise exception 'lavcca_budget_settle: 잘못된 인자' using errcode = '22023';
  end if;
  if p_detail is not null and pg_column_size(p_detail) > 2000 then
    raise exception 'lavcca_budget_settle: detail 이 너무 큼' using errcode = '22023';
  end if;
  perform pg_advisory_xact_lock(hashtextextended('lavcca_budget', 0));
  select seq into s from public.cost_ledger where attempt_id = p_attempt_id and kind = 'bind' and job_id = p_job_id;
  if s is null then   -- bind 가 유실됐으면 열린 미묶음 예약을 지금 묶는다
    select o.seq into s from public.lavcca_budget_open(p_job_id) o where o.bound_attempt is null;
    if s is null then return jsonb_build_object('ok', false, 'code', 'NO_RESERVATION'); end if;
    insert into public.cost_ledger (month, pool, bucket, principal_id, user_id, job_id, seq, attempt_id, kind, amount_usd, basis, detail)
      select month, pool, bucket, principal_id, user_id, job_id, seq, p_attempt_id, 'bind', 0, 'bind', '{"late": true}'::jsonb
      from public.cost_ledger where job_id = p_job_id and seq = s and kind = 'reserve';
  end if;
  if exists (select 1 from public.cost_ledger where job_id = p_job_id and seq = s and kind = 'settle') then
    return jsonb_build_object('ok', true, 'code', 'ALREADY_SETTLED', 'seq', s);
  end if;
  select * into r from public.cost_ledger where job_id = p_job_id and seq = s and kind = 'reserve';
  select params into p from public.estimate_params where active;
  maxsec := coalesce((p->>'max_fargate_sec')::integer, 86400);
  maxllm := coalesce((p->>'settle_llm_max_usd')::numeric, 20);
  if p_fargate_sec is null or p_fargate_sec < 0 or p_fargate_sec > maxsec
     or (p_llm_usd is not null and (p_llm_usd < 0 or p_llm_usd > maxllm)) then
    raise exception 'lavcca_budget_settle: 금액 범위 밖(fargate_sec %, llm %)', p_fargate_sec, p_llm_usd using errcode = '22003';
  end if;
  fg := round((r.detail->>'fargate_usd_per_hour')::numeric * p_fargate_sec / 3600, 6);
  llm := coalesce(p_llm_usd, (r.detail->>'llm_cap_usd')::numeric);
  vis := (r.detail->>'vision_usd')::numeric;
  total := fg + llm + vis;
  perform public.lavcca_budget_close_locked(p_job_id, s, total, 'settle_measured',
    jsonb_build_object('attempt_id', p_attempt_id, 'fargate_sec', p_fargate_sec, 'fargate_usd', fg, 'llm_usd', llm,
                       'llm_source', case when p_llm_usd is null then 'reserve_cap' else 'engine_estimate' end,
                       'vision_usd', vis, 'after_release', exists (select 1 from public.cost_ledger
                          where job_id = p_job_id and seq = s and kind = 'release'),
                       'event', coalesce(p_detail, '{}'::jsonb)));   -- 호출자 정보는 event 아래에만(계산 값을 덮지 못한다)
  ratio := coalesce((p->>'overrun_hold_ratio')::numeric, 1.2);
  overrun := total > r.amount_usd * ratio;
  if overrun then
    insert into public.control_flags (key, active, reason) values ('hold:bucket:' || r.bucket, true,
      format('정산 %s > 예약 %s × %s (job %s)', total, r.amount_usd, ratio, p_job_id))
    on conflict (key) do update set active = true, reason = excluded.reason, set_by = current_user, set_at = now();
  end if;
  return jsonb_build_object('ok', true, 'code', 'SETTLED', 'seq', s, 'settled_usd', total, 'reserved_usd', r.amount_usd,
                            'overrun_hold', overrun);
end $$;

-- 5) 해제: 묶이지 않은(태스크가 뜬 적 없는) 열린 예약만, 그리고 작업이 queued·running 이 아닐 때만.
--    묶인 예약은 거부. 작업이 다시 queued 면(다른 제출이 이 예약을 이어받음) 거부 → 실패한 요청이 성공한 요청의 예약을 못 푼다
create function public.lavcca_budget_release(p_job_id text, p_reason text) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare o record;
begin
  if p_job_id is null or p_job_id !~ '^[A-Za-z0-9_-]{1,64}$' then
    raise exception 'lavcca_budget_release: 잘못된 인자' using errcode = '22023';
  end if;
  perform pg_advisory_xact_lock(hashtextextended('lavcca_budget', 0));
  select * into o from public.lavcca_budget_open(p_job_id);
  if not found then return jsonb_build_object('ok', true, 'code', 'NO_OPEN_RESERVATION'); end if;
  if o.bound_attempt is not null then return jsonb_build_object('ok', false, 'code', 'BOUND'); end if;
  if exists (select 1 from public.jobs where id = p_job_id and status in ('queued', 'running')) then
    return jsonb_build_object('ok', false, 'code', 'JOB_ACTIVE');
  end if;
  perform public.lavcca_budget_close_locked(p_job_id, o.seq, null, 'release',
                                            jsonb_build_object('reason', left(coalesce(p_reason, 'release'), 200)));
  return jsonb_build_object('ok', true, 'code', 'RELEASED', 'seq', o.seq);
end $$;

-- 6) 정리(reconciler 10분): 정산 누락·고아 예약, 누락 반복 시 프로그램 보류
create function public.lavcca_budget_sweep() returns jsonb
language plpgsql security definer set search_path = '' as $$
declare o record; p jsonb; grace integer; holdn integer; nrel integer := 0; nfull integer := 0; held boolean := false; m date;
begin
  perform pg_advisory_xact_lock(hashtextextended('lavcca_budget', 0));
  select params into p from public.estimate_params where active;
  grace := coalesce((p->>'settle_grace_sec')::integer, 5700);
  holdn := coalesce((p->>'fullcharge_hold_count')::integer, 3);
  for o in
    select r.job_id, r.seq, r.amount_usd, r.created_at, j.status, j.attempt_id::text as job_attempt, j.started_at,
           (select b.attempt_id from public.cost_ledger b where b.job_id = r.job_id and b.seq = r.seq and b.kind = 'bind') as bound,
           (select b.created_at from public.cost_ledger b where b.job_id = r.job_id and b.seq = r.seq and b.kind = 'bind') as bound_at
    from public.cost_ledger r left join public.jobs j on j.id = r.job_id
    where r.kind = 'reserve'
      and not exists (select 1 from public.cost_ledger x where x.job_id = r.job_id and x.seq = r.seq and x.kind = 'release')
    order by r.id
  loop
    if o.bound is null then
      if o.status is null or (o.status not in ('queued', 'running') and o.started_at is null) or o.status = 'uploading' then
        perform public.lavcca_budget_close_locked(o.job_id, o.seq, null, 'release', '{"reason": "sweep_never_ran"}');
        nrel := nrel + 1;
      elsif o.status not in ('queued', 'running') and o.created_at < now() - make_interval(secs => grace) then
        -- claim 은 있었는데 묶임이 없다(bind·정산 모두 유실 가능) → 보수적 전액
        perform public.lavcca_budget_close_locked(o.job_id, o.seq, o.amount_usd, 'unsettled_fullcharge', '{"reason": "sweep_claimed_unbound"}');
        nfull := nfull + 1;
      end if;
    elsif (o.status is distinct from 'running' or o.job_attempt is distinct from o.bound)
          and o.bound_at < now() - make_interval(secs => grace) then
      perform public.lavcca_budget_close_locked(o.job_id, o.seq, o.amount_usd, 'unsettled_fullcharge', '{"reason": "sweep_settle_missing"}');
      nfull := nfull + 1;
    end if;
  end loop;
  m := public.lavcca_budget_month(now());
  if (select count(*) from public.cost_ledger where month = m and kind = 'settle' and basis = 'unsettled_fullcharge') >= holdn
     and not exists (select 1 from public.control_flags where key = 'hold:program' and active) then
    insert into public.control_flags (key, active, reason) values ('hold:program', true, format('이번 달 전액 정산 %s건 이상 — 정산 경로 점검', holdn))
    on conflict (key) do update set active = true, reason = excluded.reason, set_by = current_user, set_at = now();
    held := true;
  end if;
  return jsonb_build_object('released', nrel, 'fullcharged', nfull, 'program_hold_set', held);
end $$;

-- 7) 조회: 팀원 본인 버킷(p_principal) 또는 전체(null, 관리자 경로에서만 부른다)
create function public.lavcca_budget_status(p_principal text) returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare m date := public.lavcca_budget_month(now()); out jsonb;
begin
  select jsonb_build_object(
    'month', m,
    'halt', coalesce((select active from public.control_flags where key = 'halt'), false),
    'program', (select jsonb_build_object('cap_usd', cap_usd, 'used_usd', public.lavcca_budget_used(m, null, null, true)) from public.budget_program),
    'buckets', coalesce((select jsonb_agg(jsonb_build_object(
        'bucket', bb.bucket, 'pool', bb.pool, 'limit_usd', bb.default_limit_usd,
        'used_usd', public.lavcca_budget_used(m, bb.bucket, null, false),
        'open_reserved_usd', (select coalesce(sum(r.amount_usd), 0) from public.cost_ledger r where r.month = m and r.bucket = bb.bucket
                               and r.kind = 'reserve' and not exists (select 1 from public.cost_ledger x where x.job_id = r.job_id
                               and x.seq = r.seq and x.kind = 'release')),
        'hold', exists (select 1 from public.control_flags f where f.active and f.key = 'hold:bucket:' || bb.bucket))
        order by bb.bucket)
      from public.budget_buckets bb
      where p_principal is null or bb.bucket = (select bucket from public.principal_budget where principal_id = p_principal)), '[]'::jsonb),
    'program_hold', exists (select 1 from public.control_flags where key = 'hold:program' and active))
  into out;
  return out;
end $$;

-- ── 권한 ─────────────────────────────────────────────────────────
alter table public.budget_pools enable row level security;
alter table public.budget_buckets enable row level security;
alter table public.budget_program enable row level security;
alter table public.principal_budget enable row level security;
alter table public.control_flags enable row level security;
alter table public.estimate_params enable row level security;
alter table public.cost_ledger enable row level security;
alter table public.cost_external_snapshots enable row level security;
revoke all on table public.budget_pools, public.budget_buckets, public.budget_program, public.principal_budget,
  public.control_flags, public.estimate_params, public.cost_ledger, public.cost_external_snapshots
  from public, anon, authenticated, service_role;
revoke all on sequence public.cost_ledger_id_seq, public.cost_external_snapshots_id_seq from public, anon, authenticated, service_role;
grant select on table public.budget_pools, public.budget_buckets, public.budget_program, public.principal_budget,
  public.control_flags, public.estimate_params, public.cost_ledger to service_role;   -- 읽기만. 쓰기는 RPC(SECURITY DEFINER)로만
revoke execute on function public.lavcca_append_only(), public.lavcca_budget_month(timestamptz),
  public.lavcca_budget_used(date, text, text, boolean), public.lavcca_budget_estimate(boolean),
  public.lavcca_budget_reserve_locked(text, text), public.lavcca_budget_open(text),
  public.lavcca_budget_close_locked(text, smallint, numeric, text, jsonb),
  public.lavcca_budget_submit(text, text, uuid, bigint), public.lavcca_budget_prepare_run(text, text),
  public.lavcca_budget_bind(text, text), public.lavcca_budget_settle(text, text, integer, numeric, jsonb),
  public.lavcca_budget_release(text, text), public.lavcca_budget_sweep(), public.lavcca_budget_status(text)
  from public, anon, authenticated, service_role;
grant execute on function public.lavcca_budget_submit(text, text, uuid, bigint), public.lavcca_budget_prepare_run(text, text),
  public.lavcca_budget_bind(text, text), public.lavcca_budget_settle(text, text, integer, numeric, jsonb),
  public.lavcca_budget_release(text, text), public.lavcca_budget_sweep(), public.lavcca_budget_status(text)
  to service_role;

-- ── 기본값(PM 결정 2026-12-07: $75 = PM 10 + AI 개발 25 + 데이터 20 + 인프라 15(원장 밖) + 예비 5, 고객 베타 전 $0) ──
insert into public.budget_pools (pool, default_limit_usd, counts_toward_program, note) values
  ('internal', 60, true, '내부 팀원 분석 + 예비비'),
  ('customer', 0, true, '베타 전 고객 분석 $0(D1). 분리 운영 시 counts_toward_program=false + 한도 설정');
insert into public.budget_buckets (bucket, pool, default_limit_usd, reservable, note) values
  ('pm', 'internal', 10, true, 'PM'),
  ('ai_dev', 'internal', 25, true, 'AI 개발자'),
  ('data', 'internal', 20, true, '데이터팀'),
  ('reserve', 'internal', 5, false, '예비비: PM 이 adjust(reserve_transfer)로만 이체'),
  ('customer_beta', 'customer', 0, true, '고객 전체(베타 전 $0)');
insert into public.budget_program (cap_usd) values (60);   -- $75 − 인프라 $15
insert into public.principal_budget (principal_id, bucket)
  select principal_id, case principal_id when 'minkyu' then 'pm' when 'jihu' then 'ai_dev' when 'gyuntak' then 'data' end
  from public.internal_principals where principal_id in ('minkyu', 'jihu', 'gyuntak');
insert into public.control_flags (key, active, reason) values ('halt', false, '초기값');
-- Fargate 요율: AWS Price List(2026-11-01 유효) 서울 x86 — vCPU 0.04656/h × 4 + GB 0.00511/h × 16 + 임시 저장소 0.000127/GB-h × 20(40 GiB 중 무료 20 초과분)
insert into public.estimate_params (version, active, params) values (1, true, jsonb_build_object(
  'k', 2.0, 'llm_a', 0.15, 'llm_b', 0.000165, 'max_video_sec', 1800, 'video_tolerance_sec', 1,
  'fargate_usd_per_hour', 0.27054, 'fargate_cap_sec', 4800, 'vision_usd', 0.10, 'round_to', 0.05,
  'settle_llm_max_usd', 20, 'max_fargate_sec', 86400, 'overrun_hold_ratio', 1.2,
  'fullcharge_hold_count', 3, 'settle_grace_sec', 5700,
  'source', 'PHASE5 v2 / AWS Price List 2026-11-01 / 실측 3건(2026-12-06)'));
