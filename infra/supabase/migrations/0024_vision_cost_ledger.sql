-- 0024_vision_cost_ledger.sql — Vision(로고·이미지 역검색) 비용을 고정 $0.10 대신 단가표와 호출 기록으로 예약·정산한다 (PM 67차 5절, 초안 — PM 승인 전 적용 금지)
-- 왜: 원장은 저작권 검사 1건을 늘 $0.10 으로 적는다. 실제 최대는 로고 350회 $0.525 + 역검색 40회 $0.20 = $0.725 다
--   (역검색 1회 = 웹 검색 + 글자 인식 두 기능이고 Vision 은 기능마다 과금한다. https://cloud.google.com/vision/pricing 2026-12-24 확인).
-- 규칙:
--   · 예약: 활성 정책의 상한(횟수 × 단가)을 작업 예약에 넣고, 정책 사본을 예약 detail 에 남긴다. 실행 중 정책이 바뀌어도 그 작업은 사본대로 끝난다.
--   · 보내기 전: lavcca_public_vision_gate 가 원장 잠금 안에서 종류별 횟수를 보고 1행을 만든다 → 병렬이어도 상한을 넘지 않는다.
--   · 보낸 뒤: 허용된 호출은 결과와 무관하게 전액으로 센다. record 는 확정(done)/과금 모름(failed)만 표시하고 금액을 줄이지 않는다
--     (응답 유실·공급자 오류·기록 실패 때 예약을 풀지 않는다. Vision 가격표에 "오류는 과금 안 함"이 없다).
--   · 정산: via_proxy = true 면 호출 기록 합계(0회면 0), false 면 예약한 상한 전액(직접 호출은 몇 번 보냈는지 DB 가 모른다). 남은 예약은 정산이 돌려준다.
-- 바뀌지 않는 것: 정책을 켜기 전에는 예약·정산 결과가 지금과 같다(버전 1·2 모두 비활성으로 넣는다). 이미 있는 원장 행·예약은 건드리지 않는다.
-- 켜기: PM(SQL Editor). 버전 1 은 DB 만으로 된다. 버전 2 는 Vision 이 공용 Proxy 로만 나갈 때만 — 아니면 비용이 빠진다.
-- 되돌리기: 1차는 정책 비활성. 구조까지는 rollback/0024_vision_cost_ledger_down.sql (호출 기록이 있으면 거부).
begin;
do $$
declare h text;
begin
  if to_regclass('public.public_llm_policy') is null then
    raise exception '0024: 0022 가 먼저 적용돼 있어야 한다';
  end if;
  if to_regclass('public.vision_policy') is not null then
    raise exception '0024: 이미 적용됨';
  end if;
  -- 모든 lane 이 쓰는 두 함수를 통째로 바꾸므로 지금 정의가 0011 과 같을 때만 진행한다(0022 와 같은 방식)
  select string_agg(md5(regexp_replace(prosrc, '\s+', ' ', 'g')), ',' order by proname) into h from pg_proc
    where oid in ('public.lavcca_budget_estimate(boolean)'::regprocedure, 'public.lavcca_budget_settle(text, text, integer, numeric, jsonb)'::regprocedure);
  if h is distinct from 'f398cfde351d6f2cba7fb8274d70ddec,61aa446d55d26d705dd6443d77a8da52' then
    raise exception '0024: 예약 계산·정산 함수가 0011 정의가 아님(md5 %) — 중단', h;
  end if;
end $$;

-- 단가·횟수·전송 방식. 한 요청의 과금: logo = logo_usd, web = web_usd + text_usd
create function public.lavcca_vision_cap(p jsonb) returns numeric language sql immutable set search_path = '' as $$
  select (p->>'logo_max')::numeric * (p->>'logo_usd')::numeric
       + (p->>'web_max')::numeric * ((p->>'web_usd')::numeric + (p->>'text_usd')::numeric)
$$;
create function public.lavcca_vision_policy_valid(p jsonb) returns boolean language plpgsql immutable set search_path = '' as $$
declare k text;
begin   -- 어느 경우든 true/false 만(null 이면 CHECK 가 통과시킨다)
  if p is null or jsonb_typeof(p) <> 'object' or jsonb_typeof(p->'via_proxy') is distinct from 'boolean'
     or jsonb_typeof(p->'source') is distinct from 'string' then return false; end if;
  foreach k in array array['logo_usd', 'web_usd', 'text_usd'] loop
    if jsonb_typeof(p->k) is distinct from 'number' or (p->>k)::numeric <= 0 or (p->>k)::numeric > 0.05 then return false; end if;
  end loop;
  foreach k in array array['logo_max', 'web_max'] loop
    if jsonb_typeof(p->k) is distinct from 'number' or (p->>k)::numeric not between 0 and 1000
       or (p->>k)::numeric <> trunc((p->>k)::numeric) then return false; end if;
  end loop;
  return public.lavcca_vision_cap(p) <= 2;   -- 오타로 큰 상한이 켜지지 않게
end $$;
create table public.vision_policy (
  version     integer primary key check (version > 0),
  params      jsonb not null check (public.lavcca_vision_policy_valid(params)),
  active      boolean not null default false,
  created_at  timestamptz not null default now()
);
create unique index vision_policy_one_active on public.vision_policy (active) where active;

create table public.vision_calls (
  call_id      text primary key check (call_id ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'),
  job_id       text not null check (job_id ~ '^[A-Za-z0-9_-]{1,64}$'),
  attempt_id   text not null check (attempt_id ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'),
  seq          smallint not null check (seq between 1 and 5),     -- 묶인 예약 번호(cost_ledger.seq)
  kind         text not null check (kind in ('logo', 'web')),
  usd          numeric(10, 6) not null check (usd > 0),           -- 보낼 때의 단가로 고정
  status       text not null default 'pending' check (status in ('pending', 'done', 'failed')),   -- done 확정, 나머지는 과금 모름
  http         smallint,
  created_at   timestamptz not null default now(),
  finished_at  timestamptz,
  check ((status = 'pending') = (finished_at is null))
);
create index vision_calls_job on public.vision_calls (job_id, seq, kind);
create function public.lavcca_vision_calls_guard() returns trigger language plpgsql set search_path = '' as $$
begin
  if tg_op <> 'UPDATE' or old.status <> 'pending' or new.status = 'pending'
     or (new.call_id, new.job_id, new.attempt_id, new.seq, new.kind, new.usd, new.created_at)
        is distinct from (old.call_id, old.job_id, old.attempt_id, old.seq, old.kind, old.usd, old.created_at) then
    raise exception 'vision_calls: pending → done|failed 한 번만(% 불가)', tg_op using errcode = '55000';
  end if;
  return new;
end $$;
create trigger vision_calls_guard before update or delete on public.vision_calls
  for each row execute function public.lavcca_vision_calls_guard();
create trigger vision_calls_no_truncate before truncate on public.vision_calls
  for each statement execute function public.lavcca_append_only();

-- 정산에 남길 요약. p = 예약 detail(정책 사본 포함)
create function public.lavcca_vision_summary(p_job_id text, p_seq smallint, p jsonb) returns jsonb
language sql stable set search_path = '' as $$
  select case when (p->'vision_params'->>'via_proxy')::boolean then
    jsonb_build_object('source', 'meter', 'policy', p->'vision_policy', 'usd', coalesce(sum(usd), 0),
      'logo_sent', count(*) filter (where kind = 'logo'), 'logo_usd', coalesce(sum(usd) filter (where kind = 'logo'), 0),
      'web_sent', count(*) filter (where kind = 'web'),
      'web_usd', count(*) filter (where kind = 'web') * (p->'vision_params'->>'web_usd')::numeric,
      'text_usd', count(*) filter (where kind = 'web') * (p->'vision_params'->>'text_usd')::numeric,
      'unknown', count(*) filter (where status <> 'done'), 'unknown_usd', coalesce(sum(usd) filter (where status <> 'done'), 0),
      'unused_usd', (p->>'vision_usd')::numeric - coalesce(sum(usd), 0))
  else jsonb_build_object('source', 'reserve_cap', 'policy', p->'vision_policy', 'usd', (p->>'vision_usd')::numeric) end
  from public.vision_calls where job_id = p_job_id and seq = p_seq
$$;

create or replace function public.lavcca_budget_estimate(p_include_copyright boolean) returns jsonb
language plpgsql stable set search_path = '' as $$
declare p jsonb; k numeric; a numeric; b numeric; maxsec numeric; tol numeric; rate numeric; cap numeric; vis numeric; rnd numeric;
        llm numeric; fg numeric; v numeric; total numeric; vver integer; vp jsonb;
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
  if coalesce(p_include_copyright, true) then
    select version, params into vver, vp from public.vision_policy where active;   -- 0024: 없으면 고정액 그대로
    v := case when vp is null then vis else public.lavcca_vision_cap(vp) end;
  else
    v := 0;
  end if;
  total := ceil((llm + fg + v) / rnd) * rnd;
  return jsonb_build_object('reserve_usd', total, 'llm_cap_usd', round(llm, 6), 'fargate_cap_usd', round(fg, 6), 'video_sec_basis', maxsec + tol,
                            'vision_usd', v, 'fargate_usd_per_hour', rate, 'params', p)
         || case when vp is null then '{}'::jsonb else jsonb_build_object('vision_policy', vver, 'vision_params', vp) end;
end $$;

create or replace function public.lavcca_budget_settle(p_job_id text, p_attempt_id text, p_fargate_sec integer, p_llm_usd numeric, p_detail jsonb)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare s smallint; r record; p jsonb; fg numeric; llm numeric; vis numeric; total numeric; maxsec integer; maxllm numeric;
        ratio numeric; overrun boolean; vd jsonb;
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
  if r.detail ? 'vision_params' then   -- 0024: 정책이 켜진 뒤 잡은 예약만. 그 전 예약은 고정액 그대로
    vd := public.lavcca_vision_summary(p_job_id, s, r.detail);
    vis := (vd->>'usd')::numeric;
  end if;
  total := fg + llm + vis;
  perform public.lavcca_budget_close_locked(p_job_id, s, total, 'settle_measured',
    jsonb_build_object('attempt_id', p_attempt_id, 'fargate_sec', p_fargate_sec, 'fargate_usd', fg, 'llm_usd', llm,
                       'llm_source', case when p_llm_usd is null then 'reserve_cap' else 'engine_estimate' end,
                       'vision_usd', vis, 'after_release', exists (select 1 from public.cost_ledger
                          where job_id = p_job_id and seq = s and kind = 'release'),
                       'event', coalesce(p_detail, '{}'::jsonb))
    || case when vd is null then '{}'::jsonb else jsonb_build_object('vision', vd) end);   -- 호출자 정보는 event 아래에만(계산 값을 덮지 못한다)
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

-- 보내기 전(공용 Proxy). code: GRANTED 진행 / DUPLICATE 409 / 나머지 403. 거부는 행을 남기지 않는다
create function public.lavcca_public_vision_gate(p_job_id text, p_attempt_id text, p_call_id text, p_kind text) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare v jsonb; s smallint; p jsonb; n integer; lim integer;
begin
  if p_job_id is null or p_job_id !~ '^[A-Za-z0-9_-]{1,64}$'
     or p_attempt_id is null or p_attempt_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
     or p_call_id is null or p_call_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
     or p_kind is null or p_kind not in ('logo', 'web') then
    raise exception 'lavcca_public_vision_gate: 잘못된 인자' using errcode = '22023';
  end if;
  perform pg_advisory_xact_lock(hashtextextended('lavcca_budget', 0));
  if exists (select 1 from public.vision_calls where call_id = p_call_id) then
    return jsonb_build_object('ok', false, 'code', 'DUPLICATE');
  end if;
  v := public.lavcca_public_live(p_job_id, p_attempt_id, true);   -- 중단·보류·현재 시도·묶인 예약
  if not (v->>'ok')::boolean then return v; end if;
  s := (v->>'seq')::smallint;
  select detail->'vision_params' into p from public.cost_ledger where job_id = p_job_id and seq = s and kind = 'reserve';
  if p is null or not (p->>'via_proxy')::boolean then
    return jsonb_build_object('ok', false, 'code', 'VISION_NOT_RESERVED');   -- 저작권 끈 작업, 정책 켜기 전 예약
  end if;
  lim := (p->>(p_kind || '_max'))::integer;
  select count(*) into n from public.vision_calls where job_id = p_job_id and seq = s and kind = p_kind;
  if n >= lim then
    return jsonb_build_object('ok', false, 'code', 'VISION_BUDGET_EXCEEDED', 'kind', p_kind, 'limit', lim);
  end if;
  insert into public.vision_calls (call_id, job_id, attempt_id, seq, kind, usd)
    values (p_call_id, p_job_id, p_attempt_id, s, p_kind,
            case p_kind when 'logo' then (p->>'logo_usd')::numeric else (p->>'web_usd')::numeric + (p->>'text_usd')::numeric end);
  return jsonb_build_object('ok', true, 'code', 'GRANTED', 'kind', p_kind, 'sent', n + 1, 'limit', lim);
end $$;

-- 보낸 뒤: 확정 여부만 적는다(금액은 그대로). 이미 적었으면 바꾸지 않는다
create function public.lavcca_public_vision_record(p_call_id text, p_status text, p_http integer) returns jsonb
language plpgsql security definer set search_path = '' as $$
begin
  if p_call_id is null or p_status is null or p_status not in ('done', 'failed') then
    raise exception 'lavcca_public_vision_record: 잘못된 인자' using errcode = '22023';
  end if;
  update public.vision_calls set status = p_status, http = p_http, finished_at = now() where call_id = p_call_id and status = 'pending';
  if found then return jsonb_build_object('ok', true, 'code', 'RECORDED'); end if;
  if exists (select 1 from public.vision_calls where call_id = p_call_id) then
    return jsonb_build_object('ok', true, 'code', 'ALREADY_RECORDED');
  end if;
  return jsonb_build_object('ok', false, 'code', 'NOT_FOUND');
end $$;

alter table public.vision_policy enable row level security;
alter table public.vision_calls enable row level security;
revoke all on table public.vision_policy, public.vision_calls from public, anon, authenticated, service_role;
grant select on table public.vision_policy, public.vision_calls to service_role;   -- 점검용 읽기
revoke execute on function public.lavcca_vision_cap(jsonb), public.lavcca_vision_policy_valid(jsonb), public.lavcca_vision_calls_guard(),
  public.lavcca_vision_summary(text, smallint, jsonb), public.lavcca_public_vision_gate(text, text, text, text),
  public.lavcca_public_vision_record(text, text, integer) from public, anon, authenticated, service_role;
grant execute on function public.lavcca_public_vision_gate(text, text, text, text),
  public.lavcca_public_vision_record(text, text, integer) to lavcca_llm_proxy_public;

insert into public.vision_policy (version, active, params)
  select v, false, jsonb_build_object('logo_usd', 0.0015, 'web_usd', 0.0035, 'text_usd', 0.0015, 'logo_max', 350, 'web_max', 40,
                                      'via_proxy', v = 2, 'source', 'cloud.google.com/vision/pricing 2026-12-24')
  from unnest(array[1, 2]) v;   -- 1 = 직접 호출(상한 전액 정산), 2 = 공용 Proxy 경유(호출 기록 정산)
commit;
