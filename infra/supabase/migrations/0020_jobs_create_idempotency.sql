-- 0020_jobs_create_idempotency.sql — POST /jobs 요청 키(Idempotency-Key) 멱등 처리 (초안, PM 승인 전 적용 금지)
--
-- 왜(PM 2026-12-22): 고객이 응답을 못 받고(네트워크 끊김·시간 초과) 다시 누르면 작업이 하나 더 생기고 일일 한도가 두 번 깎인다.
-- 무엇: jobs 에 null 허용 컬럼 2개(idempotency_key·request_hash) + 사용자별 부분 고유 색인 + 함수 1개(lavcca_create_job_keyed).
--   새 함수는 0005 와 같은 사용자 잠금 아래에서 (user_id, 요청 키) 행을 먼저 찾고 — 있으면 한도를 세지 않고 그 작업을 알린다 —
--   없을 때만 기존 함수(0005 lavcca_create_job, 또는 p_exempt_max 가 있으면 0019 lavcca_create_job_v2)로 세고 넣은 뒤 키를 적는다.
--   한도 계산은 기존 함수 그대로(복사하지 않는다). 0019 미적용이어도 p_exempt_max 없이 부르면 동작한다(plpgsql 은 실행할 때 이름을 찾는다).
--   기존 행·기존 함수·권한·0017 고객 열 권한은 그대로(새 열은 고객에게 열지 않는다).
-- 키 보존: 기한 없음(행이 있는 한). 같은 사용자가 같은 키를 다시 쓰면 언제든 같은 작업 또는 거부(mismatch). 새 작업은 새 키로.
-- 배포 순서: 이 마이그레이션 → API Lambda 에 CREATE_IDEMPOTENCY_ENABLED=true. 되돌리기는 그 반대(rollback/0020_…_down.sql).
-- 트랜잭션: 파일 전체를 한 트랜잭션으로(psql -1). 재실행: 가드가 막는다. 검증: tests/run_isolated_0020.sh
do $$
begin
  if to_regprocedure('public.lavcca_create_job(text, uuid, text, text, boolean, integer)') is null then
    raise exception '0020: 0005 먼저(lavcca_create_job 없음)';
  end if;
  if exists (select 1 from pg_attribute where attrelid = 'public.jobs'::regclass and attname = 'idempotency_key' and not attisdropped) then
    raise exception '0020 이미 적용됨(jobs.idempotency_key 존재) — 재실행하지 않는다';
  end if;
end $$;

alter table public.jobs add column idempotency_key text, add column request_hash text,
  add constraint jobs_idempotency_key_format check (idempotency_key ~ '^[A-Za-z0-9_-]{8,64}$'),
  add constraint jobs_request_hash_with_key check ((idempotency_key is null) = (request_hash is null));
-- 다른 사용자의 같은 키는 서로 무관. 잠금이 먼저 막지만, 잠금을 거치지 않는 쓰기도 두 행을 만들지 못하게
create unique index jobs_user_idempotency_key_uidx on public.jobs (user_id, idempotency_key) where idempotency_key is not null;

-- 반환 jsonb {"result": "created"|"limit"|"replay"|"mismatch"}. replay 면 job_id·status·input_key·input_name 도.
-- SECURITY INVOKER(service_role 의 jobs 권한으로 쓴다).
create function public.lavcca_create_job_keyed(p_id text, p_user_id uuid, p_input_key text, p_input_name text,
                                               p_include_copyright boolean, p_daily_limit integer,
                                               p_idempotency_key text, p_request_hash text,
                                               p_exempt_max integer default null, p_system_fault text[] default null,
                                               p_unconvertible text[] default null)
returns jsonb
language plpgsql set search_path = '' as $$
declare
  v_job public.jobs;
  v_created boolean;
begin
  if p_idempotency_key is null or p_idempotency_key !~ '^[A-Za-z0-9_-]{8,64}$' or coalesce(p_request_hash, '') = '' then
    raise exception 'p_idempotency_key·p_request_hash 형식 오류' using errcode = '22023';
  end if;
  -- 0005·0019 와 같은 잠금 키 — 같은 키 동시 요청은 한 줄로 서고, 뒤의 요청은 앞 요청이 커밋한 행을 본다
  perform pg_advisory_xact_lock(hashtextextended('lavcca_create_job:' || p_user_id::text, 0));
  select * into v_job from public.jobs where user_id = p_user_id and idempotency_key = p_idempotency_key;
  if found then   -- 한도를 세기 전에 — 재요청은 한도를 쓰지 않는다
    if v_job.request_hash is distinct from p_request_hash then
      return jsonb_build_object('result', 'mismatch');
    end if;
    return jsonb_build_object('result', 'replay', 'job_id', v_job.id, 'status', v_job.status,
                              'input_key', v_job.input_key, 'input_name', v_job.input_name);
  end if;
  if p_exempt_max is null then
    v_created := public.lavcca_create_job(p_id, p_user_id, p_input_key, p_input_name, p_include_copyright, p_daily_limit);
  else
    v_created := public.lavcca_create_job_v2(p_id, p_user_id, p_input_key, p_input_name, p_include_copyright, p_daily_limit,
                                             p_exempt_max, p_system_fault, p_unconvertible);
  end if;
  if not v_created then
    return jsonb_build_object('result', 'limit');
  end if;
  update public.jobs set idempotency_key = p_idempotency_key, request_hash = p_request_hash where id = p_id;
  return jsonb_build_object('result', 'created');
end $$;

revoke execute on function public.lavcca_create_job_keyed(text, uuid, text, text, boolean, integer, text, text, integer, text[], text[])
  from public, anon, authenticated;
grant execute on function public.lavcca_create_job_keyed(text, uuid, text, text, boolean, integer, text, text, integer, text[], text[])
  to service_role;
