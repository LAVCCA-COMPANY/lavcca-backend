-- 0017_test.sql — 0017 적용 후 authenticated 동작 시험. 끝에 ROLLBACK — 아무것도 남기지 않는다(dev 에서 PM 이 실행 가능).
-- 실패하면 예외로 멈춘다. 성공하면 마지막 줄 '0017_test ok'.
begin;
select set_config('request.jwt.claims', '{"sub":"00000000-0000-4000-8000-0000000000c1","role":"authenticated"}', true);
set local role authenticated;
do $$
declare c text;
begin
  perform id, status, input_name, include_copyright, created_at, submitted_at, started_at, finished_at from public.jobs;   -- 허용 열
  for c in select attname from pg_attribute
           where attrelid = 'public.jobs'::regclass and attnum > 0 and not attisdropped
             and attname in ('error', 'llm_cost_usd', 'input_key', 'report_prefix', 'attempt_id', 'user_id', 'video_sha256',
                             'owner_principal', 'lane', 'pipeline_version', 'model_version', 'input_bytes') loop
    begin
      execute format('select %I from public.jobs limit 1', c);
      raise exception '0017_test 실패: authenticated 가 jobs.% 를 읽음', c;
    exception when insufficient_privilege then null;
    end;
  end loop;
  begin
    perform * from public.jobs limit 1;
    raise exception '0017_test 실패: select * 가 통과';
  exception when insufficient_privilege then null;
  end;
  begin
    perform 1 from public.copyright_matches limit 1;
    raise exception '0017_test 실패: copyright_matches 를 읽음';
  exception when insufficient_privilege then null;
  end;
end $$;
select '0017_test ok';
rollback;
