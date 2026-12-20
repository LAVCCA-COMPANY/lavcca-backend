-- 0017_customer_column_grants.sql — 고객(authenticated) 직접 조회 권한을 고객에게 보여도 되는 jobs 열로 줄인다(P0-02, PM A4 2026-12-20).
-- 초안: 파일만 승인됨. dev 적용은 별도 PM 승인(백업 후). 한 트랜잭션(psql -1)으로 실행한다.
--
-- 왜: 0001 은 "자기 작업만"을 행 단위(RLS)로만 막고 표 전체 SELECT 를 줬다. 그 뒤 내부 전용 열이 계속 늘어
--   authenticated 가 원본 예외 문장(error)·비용(llm_cost_usd)·S3 경로(input_key·report_prefix)·attempt_id·owner_principal·lane
--   등을 직접 읽는다. copyright_matches 는 내부 점수·원본(raw) 이고 계약 v1 은 공개하지 않는다.
-- 무엇: jobs 는 아래 열만 SELECT(+ 0013 이 적용돼 있으면 risk_genre). copyright_matches 의 authenticated SELECT 회수.
--   RLS 정책(jobs_select_own 등)·anon·service_role·데이터팀·Proxy 역할·feedback 권한은 그대로.
--   정책 식의 user_id 는 열 권한 검사를 받지 않는다 → 본인 행 제한은 그대로 동작한다.
-- 영향: PostgREST `select=*`·허용 밖 열 조회는 42501. 웹은 상태를 API(GET /jobs/{id})로 읽는다(P0-03).
-- 되돌리기: rollback/0017_customer_column_grants_down.sql. 복원 뒤: rollback/post_restore.sql 이 이 상태를 다시 맞춘다.
do $$
begin
  if exists (select 1 from pg_attribute a cross join aclexplode(a.attacl) x
             where a.attrelid = 'public.jobs'::regclass and x.grantee = 'authenticated'::regrole) then
    raise exception '0017 이미 적용됨(jobs 에 열 단위 권한 있음) — 재실행하지 않는다';
  end if;
  if not has_table_privilege('authenticated', 'public.jobs', 'select') then
    raise exception '0017 사전 확인 실패: authenticated 의 jobs SELECT 가 없음(0001 상태가 아님)';
  end if;
end $$;

revoke select on table public.jobs from authenticated;
grant select (id, status, input_name, include_copyright, created_at, submitted_at, started_at, finished_at)
  on table public.jobs to authenticated;
do $$
begin
  if exists (select 1 from pg_attribute where attrelid = 'public.jobs'::regclass and attname = 'risk_genre' and not attisdropped) then
    grant select (risk_genre) on table public.jobs to authenticated;   -- 0013 적용된 경우만(사용자가 고른 장르)
  end if;
end $$;
revoke select on table public.copyright_matches from authenticated;
