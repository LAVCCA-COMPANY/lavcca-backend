-- 0022_public_llm_length_cap.sql — 공용(lane=public) LLM: 영상 길이 비례 상한 + 위험 판정 보호 몫. 정책은 비활성으로 시드 (Draft, 번호는 후보, PM 승인 전 적용 금지)
-- 왜: 공용 작업의 LLM 상한은 길이와 상관없이 $0.89433(0011). 공용 Proxy(0018)를 켜면 이 값이 호출마다 강제돼 14분대 영상부터
--   마지막 위험 판정·Tier2 호출이 403 으로 막힌다(14건 재생: 843초·869초). 공용은 30분까지 받는다.
-- 무엇(0015 의 판단 함수를 그대로 쓴다 — 새 판단 로직 없음):
--   1) public_llm_policy: 공용 정책(활성 1개까지, 0015 와 같은 형식 검사). Sandbox 정책과 따로 켜고 끈다.
--   2) 공용 예약: 활성 정책이 있으면 LLM 몫 = max(floor, a + b × (max_video_sec + tol)), 예약 detail 에 정책 사본을 남긴다.
--      사본의 키 이름은 sandbox_policy_params 그대로 — lavcca_llm_budget_check(0015)가 lane 과 무관하게 이 키를 읽는다.
--   3) lavcca_public_set_video_sec: 워커가 잰 길이(시도당 1번) → 실효 상한 = least(예약 몫, max(floor, a + b × (길이 + tol))).
--      길이 미보고 → 예약 몫(예약을 넘지 않는다). 길이를 속여도 예약 몫이 끝.
-- 동작 변화: 이 마이그레이션만으로는 없음(정책 비활성). Sandbox 예약·상한은 켜도 그대로.
-- 켜는 순서(각각 PM 승인): 0018 → 이 파일 → 공용 Proxy(PublicLlmLengthBudget=true) → update public.public_llm_policy set active = true where version = 1.
-- 되돌리기: 1차 = 정책 비활성(이미 잡힌 예약은 사본대로 끝난다). 완전 제거 = rollback/0022_public_llm_length_cap_down.sql (0018 되돌리기보다 먼저).
begin;
do $$
declare h text;
begin
  if to_regprocedure('public.lavcca_public_live(text, text, boolean)') is null
     or to_regprocedure('public.lavcca_sandbox_policy_valid(jsonb)') is null then
    raise exception '0022: 0015·0018 이 먼저 적용돼 있어야 한다';
  end if;
  if to_regclass('public.public_llm_policy') is not null then
    raise exception '0022: 이미 적용됨';
  end if;
  -- 모든 lane 이 쓰는 예약 함수를 통째로 바꾸므로, 지금 정의가 0015 와 같을 때만 진행한다(공백·줄바꿈 차이는 무시). 다르면 덮어쓰지 말고 정의부터 비교한다
  select md5(regexp_replace(prosrc, '\s+', ' ', 'g')) into h from pg_proc
    where oid = 'public.lavcca_budget_reserve_locked(text, text)'::regprocedure and not prosecdef and proconfig = array['search_path=""'];
  if h is distinct from 'd13db4149dbe9e28db8bcad511dcfdf9' then
    raise exception '0022: lavcca_budget_reserve_locked 가 0015 정의가 아님(md5 %) — 중단', coalesce(h, '속성 다름');
  end if;
end $$;

create table public.public_llm_policy (
  version     integer primary key check (version > 0),
  params      jsonb not null check (public.lavcca_sandbox_policy_valid(params) and params ? 'llm_b'),   -- 공용은 길이 상한 필수
  active      boolean not null default false,
  note        text check (char_length(note) <= 300),
  created_at  timestamptz not null default now()
);
create unique index public_llm_policy_one_active on public.public_llm_policy (active) where active;

create function public.lavcca_public_estimate(p_est jsonb) returns jsonb language plpgsql stable set search_path = '' as $$
declare ver integer; p jsonb; llm numeric; rnd numeric; sec numeric;
begin
  select version, params into ver, p from public.public_llm_policy where active;
  if p_est is null or p is null then return p_est; end if;
  sec := (p->>'max_video_sec')::numeric + (p->>'video_tolerance_sec')::numeric;
  llm := round(greatest((p->>'llm_floor_usd')::numeric, (p->>'llm_a')::numeric + (p->>'llm_b')::numeric * sec), 6);
  rnd := (p_est->'params'->>'round_to')::numeric;
  return p_est || jsonb_build_object('public_policy', ver, 'sandbox_policy_params', p, 'llm_cap_usd', llm, 'video_sec_basis', sec,
    'reserve_usd', ceil((llm + (p_est->>'fargate_cap_usd')::numeric + (p_est->>'vision_usd')::numeric) / rnd) * rnd);
end $$;

-- 0015 본문 + 공용 한 줄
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
  if j.lane = 'public' then est := public.lavcca_public_estimate(est); end if;     -- 0022: 활성 공용 정책이 없으면 est 그대로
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

-- 영상 길이 보고(공용 Proxy 경유). 0015 lavcca_sandbox_set_video_sec 와 같은 판단, lane 만 public
create function public.lavcca_public_set_video_sec(p_job_id text, p_attempt_id text, p_video_sec numeric) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare v jsonb; cur numeric;
begin
  if p_job_id is null or p_job_id !~ '^[A-Za-z0-9_-]{1,64}$'
     or p_attempt_id is null or p_attempt_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
     or p_video_sec is null or p_video_sec <= 0 or p_video_sec > 3600 then
    raise exception 'lavcca_public_set_video_sec: 잘못된 인자' using errcode = '22023';
  end if;
  perform pg_advisory_xact_lock(hashtextextended('lavcca_budget', 0));
  v := public.lavcca_public_live(p_job_id, p_attempt_id, false);
  if not (v->>'ok')::boolean then return v; end if;
  insert into public.sandbox_job_video (job_id, attempt_id, video_sec) values (p_job_id, p_attempt_id, round(p_video_sec, 3))
    on conflict do nothing;
  select video_sec into cur from public.sandbox_job_video where job_id = p_job_id and attempt_id = p_attempt_id;
  return jsonb_build_object('ok', cur = round(p_video_sec, 3),
                            'code', case when cur = round(p_video_sec, 3) then 'SET' else 'ALREADY_SET' end, 'video_sec', cur);
end $$;

alter table public.public_llm_policy enable row level security;
revoke all on table public.public_llm_policy from public, anon, authenticated, service_role;
grant select on table public.public_llm_policy to service_role;   -- 점검용 읽기. 정책 변경은 PM(SQL Editor)
revoke execute on function public.lavcca_public_estimate(jsonb), public.lavcca_public_set_video_sec(text, text, numeric)
  from public, anon, authenticated, service_role;
grant execute on function public.lavcca_public_set_video_sec(text, text, numeric) to lavcca_llm_proxy_public;
do $$ begin
  if has_function_privilege('lavcca_llm_proxy', 'public.lavcca_public_set_video_sec(text, text, numeric)', 'execute')
     or has_function_privilege('service_role', 'public.lavcca_public_set_video_sec(text, text, numeric)', 'execute')
     or has_function_privilege('lavcca_llm_proxy_public', 'public.lavcca_public_estimate(jsonb)', 'execute')
     or has_function_privilege('anon', 'public.lavcca_budget_reserve_locked(text, text)', 'execute')
     or not has_function_privilege('lavcca_llm_proxy_public', 'public.lavcca_public_set_video_sec(text, text, numeric)', 'execute') then
    raise exception '0022: 권한이 예상과 다르다';
  end if;
end $$;

-- 시드(비활성). 근거: 14건 재생(risk 실비 1배·2배 모두 거부 0), 호출을 2배로 늘린 합성 24~30분 재생(1배 거부 0). 30분 실측은 없다 — 켜기 전 실측 1건으로 확인
insert into public.public_llm_policy (version, active, params, note) values (1, false, jsonb_build_object(
  'risk_min_calls', 3, 'risk_max_calls', 12, 'risk_call_reserve_usd', 0.28, 'risk_call_est_usd', 0.03,
  'llm_a', 0.48, 'llm_b', 0.00084, 'llm_floor_usd', 0.89433, 'max_video_sec', 1800, 'video_tolerance_sec', 1),
  '길이 비례 상한(하한 0.89433 = 현행, 15분 1.236840, 30분 1.992840) + 위험 판정 보호 몫. 예약 1.40 → 2.50(저작권 포함). PM 활성 승인 전 false');
commit;
