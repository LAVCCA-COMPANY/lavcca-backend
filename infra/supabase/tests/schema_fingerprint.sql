-- schema_fingerprint.sql — public 스키마 계약의 카탈로그 지문(읽기 전용). 데이터 내용은 읽지 않는다(행 수도 없음).
-- 같은 파일을 dev(읽기 전용 연결)와 격리 컨테이너(마이그레이션 적용본)에 돌려 출력을 diff 한다 — 같으면 저장소 = dev.
--   psql -X -q -At -v ON_ERROR_STOP=1 -f schema_fingerprint.sql
-- 한 줄 = 한 객체: 종류|이름|정의. 정렬 고정.
begin read only;

with obj(kind, name, def) as (
  -- 컬럼: 형식·null·기본값
  select 'column', c.relname || '.' || a.attname,
         format_type(a.atttypid, a.atttypmod) || case when a.attnotnull then ' not null' else '' end
         || coalesce(' default ' || pg_get_expr(d.adbin, d.adrelid), '')
         || case when a.attidentity <> '' then ' identity ' || a.attidentity::text else '' end
  from pg_class c join pg_attribute a on a.attrelid = c.oid and a.attnum > 0 and not a.attisdropped
  left join pg_attrdef d on d.adrelid = c.oid and d.adnum = a.attnum
  where c.relnamespace = 'public'::regnamespace and c.relkind = 'r'
  union all   -- PK·FK·UNIQUE·CHECK
  select 'constraint', c.relname || '.' || k.conname, pg_get_constraintdef(k.oid)
  from pg_constraint k join pg_class c on c.oid = k.conrelid where c.relnamespace = 'public'::regnamespace
  union all
  select 'index', i.relname, pg_get_indexdef(i.oid)
  from pg_class i join pg_index x on x.indexrelid = i.oid where i.relnamespace = 'public'::regnamespace
  union all
  select 'trigger', c.relname || '.' || t.tgname, pg_get_triggerdef(t.oid) || case when t.tgenabled = 'D' then ' DISABLED' else '' end
  from pg_trigger t join pg_class c on c.oid = t.tgrelid where c.relnamespace = 'public'::regnamespace and not t.tgisinternal
  union all   -- 함수: 정의 md5·보안·search_path
  select 'function', p.oid::regprocedure::text,
         md5(pg_get_functiondef(p.oid)) || case when p.prosecdef then ' definer' else ' invoker' end
         || coalesce(' ' || array_to_string(p.proconfig, ','), '') || ' owner=' || pg_get_userbyid(p.proowner)
  from pg_proc p where p.pronamespace = 'public'::regnamespace
  union all   -- 함수 실행 권한(PUBLIC·anon·authenticated·service_role)
  select 'function_exec', p.oid::regprocedure::text,
         concat_ws(',', case when has_function_privilege('public', p.oid, 'EXECUTE') then 'public' end,
                   case when has_function_privilege('anon', p.oid, 'EXECUTE') then 'anon' end,
                   case when has_function_privilege('authenticated', p.oid, 'EXECUTE') then 'authenticated' end,
                   case when has_function_privilege('service_role', p.oid, 'EXECUTE') then 'service_role' end)
  from pg_proc p where p.pronamespace = 'public'::regnamespace
  union all
  select 'rls', c.relname, case when c.relrowsecurity then 'on' else 'OFF' end || case when c.relforcerowsecurity then ' force' else '' end
  from pg_class c where c.relnamespace = 'public'::regnamespace and c.relkind = 'r'
  union all
  select 'policy', tablename || '.' || policyname,
         cmd || ' to ' || array_to_string(roles, '+') || ' using ' || coalesce(qual, '-') || ' check ' || coalesce(with_check, '-')
  from pg_policies where schemaname = 'public'
  union all   -- 테이블 권한(기본 역할 4개)
  select 'grant', c.relname || ':' || a.grantee::regrole::text, string_agg(a.privilege_type, ',' order by a.privilege_type)
  from pg_class c cross join aclexplode(c.relacl) a
  where c.relnamespace = 'public'::regnamespace and c.relkind in ('r', 'S')
    and a.grantee in ('anon'::regrole, 'authenticated'::regrole, 'service_role'::regrole)
  group by c.relname, a.grantee
  union all
  select 'grant', c.relname || ':public', string_agg(a.privilege_type, ',' order by a.privilege_type)
  from pg_class c cross join aclexplode(c.relacl) a
  where c.relnamespace = 'public'::regnamespace and c.relkind in ('r', 'S') and a.grantee = 0
  group by c.relname
  union all   -- 컬럼 단위 권한
  select 'column_grant', c.relname || '.' || att.attname || ':' || a.grantee::regrole::text,
         string_agg(a.privilege_type, ',' order by a.privilege_type)
  from pg_class c join pg_attribute att on att.attrelid = c.oid and att.attacl is not null
  cross join aclexplode(att.attacl) a
  where c.relnamespace = 'public'::regnamespace and a.grantee in ('anon'::regrole, 'authenticated'::regrole, 'service_role'::regrole)
  group by c.relname, att.attname, a.grantee
  union all
  select 'event_trigger', evtname, evtevent || ' ' || coalesce(array_to_string(evttags, ','), '') || ' ' || evtfoid::regproc::text
         || ' enabled=' || evtenabled::text
  from pg_event_trigger where evtfoid::regproc::text like 'rls_auto_enable%' or evtfoid::regproc::text like 'public.%'
)
select regexp_replace(kind || '|' || name || '|' || def, '\s+', ' ', 'g') from obj order by kind, name, def;   -- 정의 속 줄바꿈 → 한 줄

commit;
