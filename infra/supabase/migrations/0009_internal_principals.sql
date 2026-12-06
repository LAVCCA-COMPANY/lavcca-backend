-- 0009_internal_principals.sql — 내부 팀원(AWS SSO) 신원과 작업 소유권 (초안, PM 승인 전 적용 금지)
--
-- 왜: 팀원(최민규·이지후·고균탁)이 새 로그인 계정 없이 기존 AWS IAM Identity Center 세션(SigV4)으로 내부 분석 API 를 쓴다.
--   API Gateway(AWS_IAM)가 서명을 검증하고, api Lambda 는 requestContext.authorizer.iam.userArn 에서
--   (계정, Permission Set 이름, SSO 사용자명)만 꺼내 이 테이블과 정확히 맞춘다. 클라이언트가 보낸 이름·owner 는 쓰지 않는다.
--   Permission Set 역할 이름 끝의 해시(AWSReservedSSO_<이름>_<해시>)는 재생성 때 바뀔 수 있어 저장하지 않는다.
-- 변경:
--   1) public.internal_principals — service_role 만 읽고 쓴다(RLS 켜고 정책 없음, anon·authenticated 권한 없음).
--      관리자 여부는 role='admin' 이고 요청 세션의 Permission Set 이 Lavcca-Admin 일 때만(코드에서 둘 다 확인).
--   2) public.jobs.owner_principal 추가 + user_id NOT NULL 해제 + "둘 중 정확히 하나" 검사.
--      기존 행은 전부 user_id 가 있고 owner_principal 이 null 이라 그대로 통과(데이터 변경 없음).
--      고객 RLS(jobs_select_own: user_id = auth.uid())는 그대로 — owner_principal 행은 user_id 가 null 이라 고객에게 보이지 않는다.
--      lavcca_create_job(0005)은 항상 user_id 를 넣으므로 고객 경로 영향 없음.
-- 번호: 0007(데이터팀 역할, 미적용)과 무관. 0008 은 위험 엔진 v2(docs#20)에 예약 → 건너뛴다.
-- 배포 순서: 이 마이그레이션 → api Lambda(internal 라우터) → API GW 라우트(AWS_IAM) → Permission Set execute-api 권한.
-- 되돌리기: rollback/0009_internal_principals_down.sql (내부 작업 행이 있으면 거부).
-- 검증: tests/0009_verify.sql(읽기 전용) → tests/0009_test.sql(ROLLBACK)

do $$
begin
  if not exists (select 1 from pg_attribute where attrelid = 'public.jobs'::regclass and attname = 'attempt_id') then
    raise exception '0009: 0006 먼저(jobs.attempt_id 없음)';
  end if;
  if to_regclass('public.internal_principals') is not null then
    raise exception '0009 이미 적용됨(internal_principals 존재) — 재실행하지 않는다';
  end if;
end $$;

create table public.internal_principals (
  principal_id      text primary key check (principal_id ~ '^[a-z][a-z0-9_]{1,31}$'),
  sso_username      text not null unique check (sso_username ~ '^[A-Za-z0-9+=,.@_-]{1,64}$'),   -- IAM Identity Center UserName = 세션 이름
  -- 검사를 둘로 나눈다: 한 CHECK 에 between·and 를 섞으면 pg_dump 복원 뒤 괄호 표기가 달라져 스키마 비교가 깨진다(run_isolated 6단계)
  permission_sets   text[] not null
                    constraint internal_principals_permission_sets_count check (cardinality(permission_sets) between 1 and 5)
                    constraint internal_principals_permission_sets_no_null check (array_position(permission_sets, null) is null),
  role              text not null default 'member' check (role in ('admin', 'member')),
  active            boolean not null default true,
  display_name      text check (char_length(display_name) <= 64),
  created_at        timestamptz not null default now(),
  updated_at        timestamptz not null default now()
);
comment on table public.internal_principals is
  '내부 팀원 신원(AWS SSO). api Lambda 가 SigV4 서명자(userArn)의 Permission Set·SSO 사용자명으로만 찾는다. service_role 전용';

alter table public.internal_principals enable row level security;   -- 정책 없음 = service_role 만
revoke all on table public.internal_principals from public, anon, authenticated, service_role;   -- 기본 권한(ALL) 제거 후 필요한 것만
grant select, insert, update on table public.internal_principals to service_role;

-- 시드: IAM Identity Center 실제 값(2026-12-06 조회). Permission Set 이름은 그룹 이름(Lavcca-AI-Devs·Lavcca-Data)과 다르다.
insert into public.internal_principals (principal_id, sso_username, permission_sets, role, display_name) values
  ('minkyu',  'ChoiMingyu', array['Lavcca-Admin'], 'admin',  '최민규'),
  ('jihu',    'Leejihu',    array['AI-Dev'],       'member', '이지후'),
  ('gyuntak', 'KoGyuntak',  array['Data'],         'member', '고균탁');

alter table public.jobs add column owner_principal text
  references public.internal_principals (principal_id) on delete restrict;
alter table public.jobs alter column user_id drop not null;
alter table public.jobs add constraint jobs_exactly_one_owner
  check ((user_id is null) <> (owner_principal is null));
create index jobs_owner_principal_created_idx on public.jobs (owner_principal, created_at desc)
  where owner_principal is not null;
comment on column public.jobs.owner_principal is
  '내부 팀원 작업의 소유자(internal_principals). 고객 작업은 null 이고 user_id 를 쓴다 — 둘 중 정확히 하나';
