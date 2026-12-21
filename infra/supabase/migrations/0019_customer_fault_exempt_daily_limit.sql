-- 0019_customer_fault_exempt_daily_limit.sql — 시스템 귀책으로 끝난 작업을 일일 한도에서 빼고 만들기 (초안, PM 승인 전 적용 금지)
--
-- 왜(S-6, PM 2026-12-21): lavcca_create_job(0005)은 오늘(KST) 만든 작업을 상태와 무관하게 센다. 시스템 귀책으로 실패한 작업도
--   1건으로 남아, 고객이 다시 요청하면 한도가 두 번 깎인다.
-- 무엇: 함수 1개 추가(lavcca_create_job_v2). 테이블·컬럼·기존 함수·권한·기존 행은 그대로.
--   세는 수 = 오늘 만든 작업 수 − min(면제 작업 수, p_exempt_max).
--   면제(PM 2026-12-21 4차·5차) = ① status 가 retry_later(일시 장애·중지·대기 한도에만 쓰는 상태 — 문구와 무관)
--     ② status 가 failed 이고 error 가 서버 귀책 앞머리(p_system_fault)로 시작 ③ status 가 ok·partial 인데 API 가 고객 결과로
--     변환할 수 없다고 알린 작업(p_unconvertible, 고객에겐 실패로 보인다 — 본인·오늘 작업일 때만 인정).
--   원인 불명 실패(목록에 없는 error, error 없음)·고객 귀책·취소(canceled)·부분 분석(partial)·완료·진행 중·업로드만 한 작업은 지금처럼 센다.
--   자동 재시도는 같은 작업 행을 다시 쓰므로 수가 늘지 않는다.
-- 배포 순서: 이 마이그레이션 → API Lambda 에 DAILY_FAULT_EXEMPT_MAX 설정. 되돌리기는 그 반대(rollback/0019_…_down.sql).
-- 트랜잭션: 파일 전체를 한 트랜잭션으로(psql -1). 재실행: 가드가 막는다. 검증: tests/run_isolated_0019.sh
do $$
begin
  if to_regprocedure('public.lavcca_create_job(text, uuid, text, text, boolean, integer)') is null then
    raise exception '0019: 0005 먼저(lavcca_create_job 없음)';
  end if;
  if to_regprocedure('public.lavcca_create_job_v2(text, uuid, text, text, boolean, integer, integer, text[], text[])') is not null then
    raise exception '0019 이미 적용됨(lavcca_create_job_v2 존재) — 재실행하지 않는다';
  end if;
end $$;

-- 반환: true = 만들었음, false = 한도. SECURITY INVOKER(service_role 의 jobs 권한으로 쓴다).
create function public.lavcca_create_job_v2(p_id text, p_user_id uuid, p_input_key text, p_input_name text,
                                            p_include_copyright boolean, p_daily_limit integer,
                                            p_exempt_max integer, p_system_fault text[],
                                            p_unconvertible text[])
returns boolean
language plpgsql set search_path = '' as $$
declare
  v_total integer;
  v_exempt integer;
begin
  if p_daily_limit is null or p_daily_limit < 1 then
    raise exception 'p_daily_limit 는 1 이상: %', p_daily_limit using errcode = '22023';
  end if;
  if p_exempt_max is null or p_exempt_max < 0 or p_exempt_max > 10 then
    raise exception 'p_exempt_max 는 0~10: %', p_exempt_max using errcode = '22023';
  end if;
  -- 빈 문자열 앞머리는 모든 실패를 면제로 만든다. 빈 목록은 면제 없음과 같아 스위치를 켠 뜻과 어긋난다 — 둘 다 설정 오류로 거부
  if coalesce(cardinality(p_system_fault), 0) = 0
     or exists (select 1 from unnest(p_system_fault) f where f is null or f = '') then
    raise exception 'p_system_fault 는 비어 있지 않은 앞머리 목록' using errcode = '22023';
  end if;
  -- 0005 와 같은 잠금 키 — 옛 함수와 새 함수가 섞여 불려도 같은 사용자의 호출은 한 줄로 선다
  perform pg_advisory_xact_lock(hashtextextended('lavcca_create_job:' || p_user_id::text, 0));
  select count(*),
         count(*) filter (where status = 'retry_later'
                            or (status = 'failed' and exists (select 1 from unnest(p_system_fault) f
                                                              where starts_with(coalesce(error, ''), f)))
                            or (status in ('ok', 'partial') and id = any(coalesce(p_unconvertible, '{}'))))
    into v_total, v_exempt
    from public.jobs
   where user_id = p_user_id
     and created_at >= date_trunc('day', now() at time zone 'Asia/Seoul') at time zone 'Asia/Seoul';
  if v_total - least(v_exempt, p_exempt_max) >= p_daily_limit then
    return false;
  end if;
  insert into public.jobs (id, user_id, status, input_key, input_name, include_copyright)
    values (p_id, p_user_id, 'uploading', p_input_key, p_input_name, coalesce(p_include_copyright, true));
  return true;
end $$;

revoke execute on function public.lavcca_create_job_v2(text, uuid, text, text, boolean, integer, integer, text[], text[])
  from public, anon, authenticated;
grant execute on function public.lavcca_create_job_v2(text, uuid, text, text, boolean, integer, integer, text[], text[]) to service_role;
