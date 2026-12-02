#!/usr/bin/env bash
# dev_schema_audit.sh — Lavcca dev 스키마를 읽기 전용으로 감사한다(PM 이 직접 실행, 데이터·스키마 변경 없음).
#   wsl -d lavcca -- bash infra/supabase/tests/dev_schema_audit.sh
# 모든 질의를 begin read only 트랜잭션 안에서(쓰기 시도는 서버가 거부), 카탈로그 지문(schema_fingerprint.sql)과 집계 숫자만 받는다
# (사용자 행 내용·이메일은 읽지 않는다). 비밀번호는 숨김 입력 → 환경변수로만 컨테이너에 넘긴다(명령행·파일·출력에 없음).
# 결과: ~/lavcca-db-audit/<시각>/{fingerprint.txt,summary.txt}. 기대 지문은 FINGERPRINT_OUT=<파일> bash run_isolated.sh 로 만든다.
set -uo pipefail
REF=vbfurkpxfudyksfuzusw; IMG=supabase/postgres:17.12.0.005
HERE="$(cd "$(dirname "$0")" && pwd)"
umask 077; OUT="$HOME/lavcca-db-audit/$(date +%Y%m%d-%H%M%S)"; mkdir -p "$OUT"
[ -n "${PGPASSWORD:-}" ] || { read -rsp "Lavcca dev DB 비밀번호(입력이 화면에 안 보임): " PGPASSWORD; echo; }; export PGPASSWORD
H=""
for c in aws-0 aws-1; do   # Session pooler(IPv4)
  h="$c-ap-northeast-2.pooler.supabase.com"
  if err=$(docker run --rm -e PGPASSWORD "$IMG" psql "host=$h port=5432 dbname=postgres user=postgres.$REF sslmode=require connect_timeout=10" -Atqc 'select 1' 2>&1 >/dev/null); then H=$h; break; fi
  echo "  $c: $(echo "$err" | grep -m1 -oE '(FATAL|error|ERROR).*' | cut -c1-160)"
done
[ -n "$H" ] || { unset PGPASSWORD; echo "연결 실패"; exit 1; }
CONN="host=$H port=5432 dbname=postgres user=postgres.$REF sslmode=require"
q() { docker run --rm -i -e PGPASSWORD "$IMG" psql "$CONN" -X -q -At -v ON_ERROR_STOP=1; }
ok=1
q < "$HERE/schema_fingerprint.sql" > "$OUT/fingerprint.txt" 2> "$OUT/fingerprint.err" || ok=0
q > "$OUT/summary.txt" 2> "$OUT/summary.err" <<'SQL' || ok=0
begin read only;
select 'server|' || current_setting('server_version') || '|read_only=' || current_setting('transaction_read_only');
select 'migration|' || version || '|' || coalesce(name, '') from supabase_migrations.schema_migrations order by version;
select 'jobs_by_status|' || coalesce(string_agg(status || '=' || n, ' ' order by status), '(0행)')
  from (select status, count(*) n from public.jobs group by status) s;
-- 일일 한도(5) 경쟁이 실제로 일어났는지: 사용자·KST 날짜별 최대 생성 수(숫자만)
select 'max_jobs_per_user_kst_day|' || coalesce(max(n), 0)
  from (select count(*) n from public.jobs group by user_id, (created_at at time zone 'Asia/Seoul')::date) s;
-- 0005 백필 대상·영향: 제출된 행 수, created_at 기준으로는 이미 6시간이 지난 queued 행 수
select 'rows_not_uploading|' || count(*) from public.jobs where status <> 'uploading';
select 'queued_older_than_6h_by_created_at|' || count(*) from public.jobs where status = 'queued' and created_at < now() - interval '6 hours';
select 'has_0005|' || exists (select 1 from pg_attribute where attrelid = 'public.jobs'::regclass and attname = 'submitted_at');
commit;
SQL
unset PGPASSWORD
echo "폴더: $OUT"; grep -hv '^$' "$OUT"/*.err | head -5
cat "$OUT/summary.txt"; echo "지문 $(wc -l < "$OUT/fingerprint.txt")줄"
[ $ok = 1 ] && echo "감사 완료" || { echo "감사 실패(위 .err 참고)"; exit 1; }
