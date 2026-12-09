-- 0013_jobs_risk_genre_down.sql — 0013 되돌리기 (PM 승인 후, dev 전용)
-- 먼저 웹 장르 UI → api → dispatcher·reconciler → 워커 이미지를 0013 이전 것으로 되돌린다.
--   새 api 는 submit 때 risk_genre 를 쓰고(없으면 제출이 전부 500·예약 해제), 새 reconciler 는 risk_genre 를 읽는다(없으면 재투입 중단).
-- 잃는 것: 작업별로 고른 장르 기록(리포트 JSON risk_scoring.genre 에는 남는다). 다른 행·권한·RPC 는 그대로. 한 트랜잭션.
begin;

do $$
begin
  if not exists (select 1 from pg_attribute where attrelid = 'public.jobs'::regclass and attname = 'risk_genre' and not attisdropped) then
    raise exception '0013 이 적용돼 있지 않다(jobs.risk_genre 없음)';
  end if;
end $$;

alter table public.jobs drop constraint jobs_risk_genre_format;
alter table public.jobs drop column risk_genre;

commit;
