#!/usr/bin/env bash
# run_isolated_0020.sh — 0020(POST /jobs 요청 키 멱등 처리)을 dev 와 같은 상태(0001~0012 + 기존 데이터) 위에서 검증한다.
#   일회용 supabase/postgres 컨테이너 1개. 원격 DB 접속 없음. Docker 필요.   bash infra/supabase/tests/run_isolated_0020.sh
HERE0="$(cd "$(dirname "$0")" && pwd)"
eval "$(sed -n '/^set -uo pipefail/,/^check "기준 상태/p' "$HERE0/run_isolated_0013.sh" | sed '$d' | sed 's/lavcca-sb0013-/lavcca-sb0020-/')"
check "기준 상태(0001~0012 + 기존 데이터)" base
check "0016 적용(canceled 상태)" mig migrations/0016_jobs_canceled.sql
check "0017 적용(고객 열 단위 권한)" mig migrations/0017_customer_column_grants.sql
C0="$(checksum)"
schema > "$WORK/schema_before.sql"
C2=00000000-0000-4000-8000-0000000000c2
FAULT="array['S3 업로드 실패']"
# k <id> <키> <해시> [한도] [사용자] [v2] — result 만 돌려준다
k() { local ex="null, null, null"; [ -n "${6:-}" ] && ex="3, $FAULT, null"
  svc "select public.lavcca_create_job_keyed('$1', '${5:-$C1}', 'uploads/$1/a.mp4', 'a.mp4', true, ${4:-99}, '$2', '$3', $ex)->>'result'" | tail -1; }
rows() { sql postgres -c "select count(*) from public.jobs where user_id = '${2:-$C1}' and idempotency_key = '$1'"; }
count() { sql postgres -c "select count(*) from public.jobs where user_id = '$C1'"; }
race() { rm -f "$WORK"/race.*; local i; for i in $(seq 1 8); do ( k "$1$i" "$2" h1 "$3" > "$WORK/race.$i" 2>&1 ) & done; wait; }

check "0020 적용(한 트랜잭션)" mig migrations/0020_jobs_create_idempotency.sql
check "기존 행 보존(checksum 같음)" same "$(checksum)" "$C0"
check "재적용 거부" expect_fail mig migrations/0020_jobs_create_idempotency.sql
check "첫 요청 → 생성" same "$(k a1 key-aaaa-1 h1)" created
check "같은 키·같은 내용 → replay(새 행 없음)" same "$(k a2 key-aaaa-1 h1)" replay
check "replay 는 원래 작업 id" same "$(svc "select public.lavcca_create_job_keyed('a3', '$C1', 'x', 'a.mp4', true, 99, 'key-aaaa-1', 'h1')->>'job_id'" | tail -1)" a1
check "같은 키·다른 내용 → mismatch" same "$(k a4 key-aaaa-1 h2)" mismatch
check "키 행은 1개" same "$(rows key-aaaa-1)" 1
check "다른 사용자의 같은 키 → 따로 생성" same "$(k b1 key-aaaa-1 h2 99 "$C2")" created
check "다른 사용자 행도 1개" same "$(rows key-aaaa-1 "$C2")" 1
# 응답 유실: 첫 요청은 서버에서 성공했고 한도에 닿음 → 같은 키 재요청은 429 가 아니라 replay, 한도 수는 그대로
N="$(count)"
check "한도 = 지금 수 → 새 키는 limit" same "$(k c1 key-cccc-1 h1 "$N")" limit
check "한도에 닿아도 같은 키 재요청은 replay(한도를 쓰지 않음)" same "$(k a5 key-aaaa-1 h1 "$N")" replay
check "limit 은 행·키를 남기지 않음" same "$(rows key-cccc-1)" 0
check "행 수 그대로" same "$(count)" "$N"
# 동시 요청: 같은 키 8개 → 정확히 1개 생성, 7개 replay
race d key-dddd-1 99
check "경합: 같은 키 8개 중 정확히 1개만 생성" same "$(cat "$WORK"/race.* | grep -cx created)" 1
check "경합: 나머지 7개는 replay" same "$(cat "$WORK"/race.* | grep -cx replay)" 7
check "경합 뒤 키 행 1개" same "$(rows key-dddd-1)" 1
# 동시 요청 + 한도: 남은 1건일 때 같은 키 8개 → 1개 생성, 나머지 replay(limit 아님)
M=$(( $(count) + 1 ))
race e key-eeee-1 "$M"
check "경합(남은 1건): 1개 생성·7개 replay" same "$(cat "$WORK"/race.* | sort | uniq -c | tr -s ' ' | sed 's/^ //' | tr '\n' ';')" "1 created;7 replay;"
# 0019 경로(v2)도 같은 규칙
check "0019 적용(v2 경로 시험용)" mig migrations/0019_customer_fault_exempt_daily_limit.sql
check "v2 경로: 새 키 → 생성" same "$(k f1 key-ffff-1 h1 99 "$C1" v2)" created
check "v2 경로: 같은 키 → replay" same "$(k f2 key-ffff-1 h1 99 "$C1" v2)" replay
check "v2 경로: 같은 키·다른 내용 → mismatch" same "$(k f3 key-ffff-1 h9 99 "$C1" v2)" mismatch
check "v2 경로: 한도 1 → 새 키 limit" same "$(k f4 key-ffff-2 h1 1 "$C1" v2)" limit
check "v2 경로: 한도 1 이어도 같은 키 replay" same "$(k f5 key-ffff-1 h1 1 "$C1" v2)" replay
check "제출된 작업도 replay(상태 queued 를 알린다)" same "$(svc "update public.jobs set status = 'queued' where id = 'a1'" >/dev/null; svc "select public.lavcca_create_job_keyed('a6', '$C1', 'x', 'a.mp4', true, 99, 'key-aaaa-1', 'h1')->>'status'" | tail -1)" queued
check "키 없는 기존 함수는 그대로(키 null 행)" same "$(svc "select public.lavcca_create_job('o1', '$C1', 'uploads/o1/a.mp4', 'a.mp4', true, 99)" | tail -1)" t
check "키 없는 행은 여러 개여도 고유 색인 충돌 없음" same "$(svc "select public.lavcca_create_job('o2', '$C1', 'uploads/o2/a.mp4', 'a.mp4', true, 99)" | tail -1)" t
check "거부: 짧은 키" expect_fail k x1 short h1
check "거부: 허용 밖 글자" expect_fail k x1 'key aaaa 1' h1
check "거부: 빈 해시" expect_fail k x1 key-xxxx-1 ''
check "거부: 잠금 밖에서 같은 키 직접 insert(고유 색인)" expect_fail svc "insert into public.jobs (id, user_id, status, input_key, input_name, include_copyright, idempotency_key, request_hash) values ('x2', '$C1', 'uploading', 'k', 'a.mp4', true, 'key-aaaa-1', 'h1')"
check "거부: 키만 있고 해시 없음" expect_fail svc "insert into public.jobs (id, user_id, status, input_key, input_name, include_copyright, idempotency_key) values ('x3', '$C1', 'uploading', 'k', 'a.mp4', true, 'key-zzzz-1')"
check "거부: 고객(authenticated) 실행" expect_fail as_user "$C1" "select public.lavcca_create_job_keyed('h1', '$C1', 'k', 'a.mp4', true, 99, 'key-hhhh-1', 'h1')"
check "거부: anon 실행" expect_fail sql postgres -c "set role anon" -c "select public.lavcca_create_job_keyed('h1', '$C1', 'k', 'a.mp4', true, 99, 'key-hhhh-1', 'h1')"
check "고객은 새 열을 못 읽음(0017 열 권한 그대로)" expect_fail as_user "$C1" "select idempotency_key from public.jobs"

sql postgres -c "delete from public.jobs where user_id in ('$C1', '$C2') and idempotency_key is not null or id in ('o1', 'o2')" >/dev/null
check "0019 되돌리기" mig rollback/0019_customer_fault_exempt_daily_limit_down.sql
check "되돌리기" mig rollback/0020_jobs_create_idempotency_down.sql
check "되돌리기 재실행은 멈춤" expect_fail mig rollback/0020_jobs_create_idempotency_down.sql
schema > "$WORK/schema_after.sql"
check "되돌린 뒤 public 스키마 = 적용 전" cmp -s "$WORK/schema_before.sql" "$WORK/schema_after.sql"
check "되돌린 뒤 데이터 그대로" same "$(checksum)" "$C0"
echo "결과: PASS $pass / FAIL $fail"
[ "$fail" -eq 0 ]
