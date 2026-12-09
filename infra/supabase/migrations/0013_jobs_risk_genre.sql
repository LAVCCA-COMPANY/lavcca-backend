-- 0013_jobs_risk_genre.sql — 사용자가 고른 리스크 라벨 장르 (PM 승인 전 적용 금지 · dev 먼저)
--
-- 왜: 업로드한 사용자가 장르(G01~G20, 또는 auto=엔진 자동 분류)를 고를 수 있다(선택 기능, 기본은 자동 분류).
--   값은 submit 본문 → SQS 메시지 → 워커 --genre 로 가고, 행에도 남겨 dispatcher claim·reconcile 재투입이 같은 값을 쓴다.
-- 쓰는 곳: api submit 이 lavcca_budget_submit(예약·queued) 성공 "뒤"·메시지 전송 "전"에 service_role 로 queued 행에만.
--   진 요청·거부된 요청은 쓰지 않는다. 읽는 곳: dispatcher claim(행 기준), reconcile 재투입, 웹(본인 행 SELECT, 0001 RLS 그대로).
-- 변경: jobs 에 null 허용 text 컬럼 1개 + 형식 제약. null = 고르지 않음(엔진 기본값). 기존 행은 null 로 보존.
--   권한·RLS·정책·비용 RPC(0011·0012) 변경 없음. 데이터팀 역할(0007)은 jobs 접근이 없고 그대로.
-- 배포 순서: 이 마이그레이션 → 엔진(ai) + 워커 이미지 → dispatcher·reconciler → api → 웹 UI. 되돌리기는 반대 순서 뒤에 rollback/0013.
-- 한 트랜잭션(psql -1 또는 SQL Editor 전체 실행). 재실행은 사전 확인에서 멈춘다.
begin;

do $$
begin
  if not exists (select 1 from pg_attribute where attrelid = 'public.jobs'::regclass and attname = 'lane' and not attisdropped) then
    raise exception '0013: 0012 먼저(jobs.lane 없음)';
  end if;
  if exists (select 1 from pg_attribute where attrelid = 'public.jobs'::regclass and attname = 'risk_genre' and not attisdropped) then
    raise exception '0013 이미 적용됨(jobs.risk_genre 존재) — 재실행하지 않는다';
  end if;
end $$;

alter table public.jobs add column risk_genre text;
alter table public.jobs add constraint jobs_risk_genre_format
  check (risk_genre is null or risk_genre ~ '^(auto|G(0[1-9]|1[0-9]|20))$');
comment on column public.jobs.risk_genre is
  '사용자가 고른 리스크 라벨 장르(auto 또는 G01~G20, null=엔진 기본값). api submit 이 예약 성공 뒤 쓰고 dispatcher claim·reconcile 재투입이 읽는다';

commit;
