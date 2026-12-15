-- 0016 되돌리기. canceled 행이 있으면 거부한다(상태를 임의로 바꾸지 않는다 — 처리 방법은 PM 결정).
do $$
begin
  if exists (select 1 from public.jobs where status = 'canceled') then
    raise exception '0016 롤백 거부: canceled 작업이 있음';
  end if;
end $$;
alter table public.jobs drop constraint jobs_status_check;
alter table public.jobs add constraint jobs_status_check
  check (status in ('uploading', 'queued', 'running', 'ok', 'partial', 'failed', 'retry_later'));
