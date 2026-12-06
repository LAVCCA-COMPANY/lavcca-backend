-- 0010_internal_create_job.sql — 내부 팀원 작업 생성 + 1인 일일 한도 (Phase 2, 초안 — PM 승인 전 적용 금지)
--
-- 왜: 내부 팀원 API(POST /internal/v1/jobs)가 0009 의 owner_principal 로 작업을 만든다. 일일 한도(PM 결정 2026-12-07:
--   PM 포함 1인 3건, KST 자정 기준)를 0005 고객 함수와 같은 방식으로 원자적으로 지킨다 — 따로 세고 넣으면 동시 요청이 함께 넘는다.
--   한도 값은 함수 안 상수다(Lambda 환경변수로 늘릴 수 없게). Phase 5 예산 원장이 대신할 때 다시 정한다.
-- 변경: 함수 1개만. 테이블·컬럼·RLS·기존 권한·기존 행은 그대로. 고객 함수(lavcca_create_job)와 고객 한도는 영향 없음
--   (고객 한도는 user_id 로 세고, 내부 작업은 user_id 가 null).
-- 업로드 키는 고객과 같은 uploads/{job}/ 를 쓴다(Phase 2 결정 P2-a — dispatcher·워커·수명주기 변경 없음). 소유권은 owner_principal.
-- 배포 순서: 이 마이그레이션 → api Lambda. 되돌리기: rollback/0010_internal_create_job_down.sql (api Lambda 먼저 되돌린 뒤).
-- 트랜잭션: SQL Editor 는 파일 전체를 한 트랜잭션으로(psql 은 -1). 재실행: 가드가 막는다.
-- 검증: tests/0010_verify.sql(읽기 전용) → tests/0010_test.sql(ROLLBACK)

do $$
begin
  if to_regclass('public.internal_principals') is null then
    raise exception '0010: 0009 먼저(public.internal_principals 없음)';
  end if;
  if to_regprocedure('public.lavcca_create_job(text, uuid, text, text, boolean, integer)') is null then
    raise exception '0010: 0005 먼저(lavcca_create_job 없음)';
  end if;
  if to_regprocedure('public.lavcca_create_internal_job(text, text, text, text, boolean)') is not null then
    raise exception '0010 이미 적용됨(lavcca_create_internal_job 존재) — 재실행하지 않는다';
  end if;
end $$;

-- 반환: true = 만들었음, false = 오늘(KST) 이미 3건. 비활성·없는 팀원은 오류(42501) — API 가 이미 막지만 DB 에서도 막는다.
-- SECURITY INVOKER: service_role 의 jobs INSERT·internal_principals SELECT 권한으로 쓴다. anon/authenticated 는 실행 권한이 없다.
create function public.lavcca_create_internal_job(p_id text, p_principal text, p_input_key text, p_input_name text,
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
      where owner_principal = p_principal
        and created_at >= date_trunc('day', now() at time zone 'Asia/Seoul') at time zone 'Asia/Seoul') >= c_daily_limit then
    return false;
  end if;
  insert into public.jobs (id, owner_principal, status, input_key, input_name, include_copyright)
    values (p_id, p_principal, 'uploading', p_input_key, p_input_name, coalesce(p_include_copyright, true));
  return true;
end $$;

-- Supabase 기본 권한이 새 함수에 PUBLIC/anon/authenticated EXECUTE 를 준다 → 걷어내고 서버에만
revoke execute on function public.lavcca_create_internal_job(text, text, text, text, boolean) from public, anon, authenticated;
grant execute on function public.lavcca_create_internal_job(text, text, text, text, boolean) to service_role;
