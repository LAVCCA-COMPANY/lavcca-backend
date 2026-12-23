-- 0021_internal_daily_limits.sql — 팀원 일일 제출 한도(PM 최종 결정 2026-12-22, 상시 운영 정책)
-- 왜: 이지후 Sandbox 개발·AI-05 시험, 고균탁 공용 데이터 작업에 1인 하루 3건이 모자람.
--   · lavcca_create_sandbox_job : 이지후(jihu)만 3 → 10건.
--   · lavcca_create_internal_job: 고균탁(gyuntak)만 공용 lane 일일 건수 제한 없음.
--   다른 팀원(minkyu 등)은 3건 그대로. 고객 함수(lavcca_create_job·_v2·_keyed, 0005·0019·0020)·예산·작업별 비용 상한·길이 상한 무관.
-- 변경: 두 함수의 한도 줄만(공용은 상수 3 그대로 두고 조건에 고균탁 제외 — 0010_verify 의 상수 3 확인 유지)(create or replace → 소유자·service_role 전용 권한·INVOKER·search_path 그대로). 팀원 잠금·등록/허용 검사·
--   세는 방식·기존 행 그대로, 카운터 초기화 없음. principal_id 는 0009 시드·Dev 실제 작업의 owner_principal 과 같음.
-- 적용: psql -1 -v ON_ERROR_STOP=1 (한 트랜잭션). 되돌리기 = rollback/0021_internal_daily_limits_down.sql(0012 원문).
do $$ begin   -- 기대한 기존 정의(0012, 상수 3) 위에서만 — 다른 변경과 겹치면 멈춤
  if position('c_daily_limit constant integer := 3;' in pg_get_functiondef('public.lavcca_create_sandbox_job(text,text,text,text)'::regprocedure)) = 0
     or position('c_daily_limit constant integer := 3;' in pg_get_functiondef('public.lavcca_create_internal_job(text,text,text,text,boolean)'::regprocedure)) = 0
     or position('p_principal <> ''gyuntak''' in pg_get_functiondef('public.lavcca_create_internal_job(text,text,text,text,boolean)'::regprocedure)) > 0 then
    raise exception '0021: 한도 함수가 0012 정의가 아님(이미 적용됐거나 다른 변경) — 중단';
  end if;
end $$;

-- ── 공용 lane: 고균탁만 일일 건수 제한 없음(0012 정의와 나머지 동일) ──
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
  if p_principal <> 'gyuntak' and (select count(*) from public.jobs   -- 0021: 고균탁만 공용 일일 건수 제한 없음
      where owner_principal = p_principal and lane = 'public'
        and created_at >= date_trunc('day', now() at time zone 'Asia/Seoul') at time zone 'Asia/Seoul') >= c_daily_limit then
    return false;
  end if;
  insert into public.jobs (id, owner_principal, status, input_key, input_name, include_copyright)
    values (p_id, p_principal, 'uploading', p_input_key, p_input_name, coalesce(p_include_copyright, true));
  return true;
end $$;

-- ── Sandbox: 이지후만 하루 10건(0012 정의와 나머지 동일) ──
create or replace function public.lavcca_create_sandbox_job(p_id text, p_principal text, p_input_key text, p_input_name text)
returns boolean language plpgsql set search_path = '' as $$
declare c_daily_limit constant integer := case when p_principal = 'jihu' then 10 else 3 end;   -- 0021: 이지후만 10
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
