-- 0017 되돌리기: authenticated 에 jobs·copyright_matches 표 전체 SELECT(0001 상태)를 돌려준다. 데이터 변경 없음. 한 트랜잭션(psql -1).
do $$
begin
  if not (coalesce(obj_description('public.jobs'::regclass, 'pg_class'), '') like 'lavcca:migration=0017%'
          or exists (select 1 from pg_attribute a cross join aclexplode(a.attacl) x
                     where a.attrelid = 'public.jobs'::regclass and x.grantee = 'authenticated'::regrole)) then
    raise exception '0017 롤백 거부: 0017 상태가 아님(jobs 표식·열 단위 권한 없음)';
  end if;
end $$;
do $$
declare c text;
begin
  for c in select attname from pg_attribute
           where attrelid = 'public.jobs'::regclass and attnum > 0 and not attisdropped
             and exists (select 1 from aclexplode(attacl) x where x.grantee = 'authenticated'::regrole) loop
    execute format('revoke select (%I) on table public.jobs from authenticated', c);
  end loop;
end $$;
grant select on table public.jobs, public.copyright_matches to authenticated;
comment on table public.jobs is null;   -- 0017 표식 제거(0017 전에는 주석 없음)
