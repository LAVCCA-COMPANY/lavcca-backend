#!/usr/bin/env bash
# run_isolated_0019.sh — 0019(시스템 귀책 실패 면제 일일 한도)를 dev 와 같은 상태(0001~0012 + 기존 데이터) 위에서 검증한다.
#   일회용 supabase/postgres 컨테이너 1개. 원격 DB 접속 없음. Docker 필요.   bash infra/supabase/tests/run_isolated_0019.sh
HERE0="$(cd "$(dirname "$0")" && pwd)"
eval "$(sed -n '/^set -uo pipefail/,/^check "기준 상태/p' "$HERE0/run_isolated_0013.sh" | sed '$d' | sed 's/lavcca-sb0013-/lavcca-sb0019-/')"
check "기준 상태(0001~0012 + 기존 데이터)" base
check "0016 적용(canceled 상태)" mig migrations/0016_jobs_canceled.sql
C0="$(checksum)"
schema > "$WORK/schema_before.sql"
FAULT="array['리포트 3종 중 누락','S3 업로드 실패','제한 시간','대기열 지연 한도 초과','BUDGET_','HALTED','LLM_RESULT_UNKNOWN: ']"   # 서버 귀책 앞머리(시험용 일부)
old() { svc "select public.lavcca_create_job('$1', '$C1', 'uploads/$1/a.mp4', 'a.mp4', true, $2)" | tail -1; }
v2() { svc "select public.lavcca_create_job_v2('$1', '$C1', 'uploads/$1/a.mp4', 'a.mp4', true, $2, $3, ${4:-$FAULT}, ${5:-array[]::text[]})" | tail -1; }
setjob() { sql postgres -c "update public.jobs set status = '$2', error = $3 where id = '$1'" >/dev/null; }
count() { sql postgres -c "select count(*) from public.jobs where user_id = '$C1'"; }
# 동시 요청: $1 = 한도, 나머지 = "함수:id" 들. 한꺼번에 띄우고 만든(t) 수를 센다
race() { local lim="$1" f; shift; rm -f "$WORK"/race.*
  for f in "$@"; do ( if [ "${f%%:*}" = old ]; then old "${f#*:}" "$lim"; else v2 "${f#*:}" "$lim" 3; fi > "$WORK/race.${f#*:}" 2>&1 ) & done; wait
  cat "$WORK"/race.* | grep -cx t; }

check "0019 적용(한 트랜잭션)" mig migrations/0019_customer_fault_exempt_daily_limit.sql
check "기존 행 보존(checksum 같음)" same "$(checksum)" "$C0"
check "재적용 거부" expect_fail mig migrations/0019_customer_fault_exempt_daily_limit.sql
# c1 의 오늘 작업: seed_ok(ok), seed_fail(failed, error 없음 = 원인 불명)
check "옛 함수: 한도 2 → 거부(실패 작업도 셈)" same "$(old o1 2)" f
check "원인 불명 실패(error 없음)는 면제 안 함 → 거부" same "$(v2 n1 2 3)" f
# 동시 요청 경합(같은 사용자, 한 번에 8개). 지금 셈 2
check "경합: 한도 4, 남은 2 → 8개 중 정확히 2개만 생성" same "$(race 4 v2:p1 v2:p2 v2:p3 v2:p4 v2:p5 v2:p6 v2:p7 v2:p8)" 2
check "경합 뒤 행 수 4" same "$(count)" 4
setjob seed_fail failed "'S3 업로드 실패: ClientError'"
check "경합: 면제 1건은 한 번만 쓰인다 → 8개 중 정확히 1개만 생성" same "$(race 4 v2:q1 v2:q2 v2:q3 v2:q4 v2:q5 v2:q6 v2:q7 v2:q8)" 1
check "경합 뒤 행 수 5(셈 4 = 한도)" same "$(count)" 5
check "경합 뒤 한 번 더 → 거부(면제를 두 번 쓰지 않음)" same "$(v2 q9 4 3)" f
sql postgres -c "delete from public.jobs where user_id = '$C1' and (id like 'p_' or id like 'q_')" >/dev/null
setjob seed_fail failed null
check "경합: 옛 함수와 새 함수가 섞여도 한도 3, 남은 1 → 정확히 1개" same "$(race 3 old:r1 v2:r2 old:r3 v2:r4 old:r5 v2:r6 old:r7 v2:r8)" 1
sql postgres -c "delete from public.jobs where user_id = '$C1' and id like 'r_'" >/dev/null
check "경합 시험 정리 뒤 행 수 2" same "$(count)" 2
# 직렬화의 직접 증명: 다른 세션이 이 사용자의 잠금을 쥔 동안 요청 4개가 모두 기다리고, 풀리면 남은 1건만 만들어진다
( sql postgres -c "select pg_advisory_lock(hashtextextended('lavcca_create_job:$C1', 0))" -c "select pg_sleep(5)" >/dev/null 2>&1 ) &
sleep 1.5; rm -f "$WORK"/race.*
for i in 1 2 3 4; do ( v2 "w$i" 3 3 > "$WORK/race.w$i" 2>&1 ) & done
sleep 2
WAITING="$(sql postgres -c "select count(*) from pg_stat_activity where wait_event_type = 'Lock' and wait_event = 'advisory'")"
wait
check "잠금: 사용자 잠금이 잡힌 동안 요청 4개가 모두 대기" same "$WAITING" 4
check "잠금이 풀린 뒤 남은 1건만 생성" same "$(cat "$WORK"/race.* | grep -cx t)" 1
sql postgres -c "delete from public.jobs where user_id = '$C1' and id like 'w_'" >/dev/null
setjob seed_fail failed "'S3 업로드 실패: ClientError'"
check "새 함수: 서버 귀책 실패 1건 면제 → 생성" same "$(v2 n1 2 3)" t
check "한도 도달 → 거부" same "$(v2 n2 2 3)" f
check "거부는 행을 만들지 않음" same "$(count)" 3
setjob n1 failed "'VIDEO_TOO_LONG: 1000초'"
check "고객 귀책 실패(길이 초과)는 면제 안 함" same "$(v2 n2 2 3)" f
setjob n1 failed "'NoSpeechError: 말소리를 찾지 못함'"
check "고객 귀책 실패(음성 없음)는 면제 안 함" same "$(v2 n2 2 3)" f
setjob n1 failed "'RuntimeError: x'"
check "원인 불명 실패(목록에 없는 예외)는 면제 안 함" same "$(v2 n2 2 3)" f
setjob n1 failed "'RuntimeError: S3 업로드 실패'"
check "앞머리가 아닌 위치의 문구는 면제 안 함" same "$(v2 n2 2 3)" f
setjob n1 failed "'LLM_BUDGET_EXCEEDED: 분석 예산 한도로 중단'"
check "실행 중 한도 도달은 면제 안 함" same "$(v2 n2 2 3)" f
setjob n1 failed "'LLM_RESULT_UNKNOWN: x'"
check "응답 유실로 전체 실패는 면제 → 생성(PM 72차)" same "$(v2 n2u 2 3)" t
setjob n2u failed "'LLM_RESULT_UNKNOWN: LLM 결과 불명확(과금 여부 모름) — x'"
check "  반복 실패로 상한을 넘기지 못함: 면제 3건에 상한 2 → 거부" same "$(v2 n2v 1 2)" f
sql postgres -c "delete from public.jobs where id = 'n2u'" >/dev/null
setjob n1 failed "'제한 시간 900초 초과'"
check "서버 귀책 실패(시간 초과)는 면제 → 생성" same "$(v2 n2 2 3)" t
check "면제 상한 1: 면제 2건 중 1건만 → 거부" same "$(v2 n3 3 1)" f
check "면제 상한 0: 옛 함수와 같음 → 거부" same "$(v2 n3 4 0)" f
check "면제 상한 3 → 생성" same "$(v2 n3 3 3)" t
setjob n2 partial "'LLM_BUDGET_EXCEEDED: x'"
check "부분 분석은 면제 안 함" same "$(v2 n4 3 3)" f
L19="$(sql postgres -c "select count(*) || '/' || coalesce(sum(amount_usd), 0) from public.cost_ledger")"
check "API 가 고른 부분 분석(저작권 검사만 시스템 원인으로 미완료)은 면제 → 생성(PM 70차 3절)" same "$(v2 n4p 3 3 "$FAULT" "array['n2']")" t
check "  그래도 상한은 지킴: 면제 3건에 상한 2 → 거부" same "$(v2 n4q 3 2 "$FAULT" "array['n2']")" f
check "  한도 면제는 비용 원장을 바꾸지 않음" same "$(sql postgres -c "select count(*) || '/' || coalesce(sum(amount_usd), 0) from public.cost_ledger")" "$L19"
sql postgres -c "delete from public.jobs where id = 'n4p'" >/dev/null
setjob n3 retry_later "'대기열 지연 한도 초과'"
check "retry_later(서버 귀책)는 면제 → 생성" same "$(v2 n4 3 3)" t
setjob n4 failed "'BUDGET_HOLD: 예산 확인에서 실행 거부'"
check "면제 4건이어도 상한 3까지만 → 거부" same "$(v2 n5 3 3)" f
# 지금: seed_ok(ok) seed_fail(면제) n1(면제) n2(partial) n3(면제) n4(면제) = 6건, 면제 4 → 상한 3 → 3건으로 셈
setjob n4 canceled null
check "취소는 면제 안 함(면제 3, 셈 3) → 한도 3 거부" same "$(v2 n5 3 3)" f
check "취소는 면제 안 함 → 한도 4 는 생성 가능" same "$(v2 n5 4 3)" t
sql postgres -c "update public.jobs set created_at = (date_trunc('day', now() at time zone 'Asia/Seoul') at time zone 'Asia/Seoul') - interval '1 second' where id in ('n5', 'n2')" >/dev/null
check "KST 자정 직전 작업은 오늘 수에 없음 → 한도 3 생성" same "$(v2 n6 3 3)" t
sql postgres -c "update public.jobs set created_at = (date_trunc('day', now() at time zone 'Asia/Seoul') at time zone 'Asia/Seoul') where id = 'n5'" >/dev/null
check "KST 자정 정각 작업은 오늘 수에 있음 → 한도 3 거부" same "$(v2 n7 3 3)" f
check "거부: 목록에 NULL 원소" expect_fail v2 x1 5 3 "array['S3 업로드 실패', null]"
setjob n3 running null
setjob n3 retry_later "'TransientAPIError: 503'"
check "같은 작업이 다시 돌고 다시 멈춰도(자동 재시도) 행 수는 그대로" same "$(count)" 8
# 지금 오늘 작업 7건: seed_ok(ok) seed_fail(면제) n1(면제) n3(retry_later 면제) n4(canceled) n5(uploading) n6(uploading) → 셈 4
check "retry_later 는 문구가 예외 이름이어도 면제(상태가 서버 기록) → 한도 5 생성 가능 여부 = 셈 4" same "$(v2 y0 4 3)" f
check "변환 불가로 알린 끝난 작업(ok)은 면제 → 상한 3 이라 그대로 거부" same "$(v2 y0 4 3 "$FAULT" "array['seed_ok']")" f
setjob n1 failed "'RuntimeError: x'"
check "변환 불가 작업 면제(면제 3: seed_fail·n3·seed_ok) → 한도 5 에서 생성" same "$(v2 y1 5 3 "$FAULT" "array['seed_ok']")" t
check "변환 불가 목록이 없으면 같은 조건에서 거부(셈 6)" same "$(v2 y2 6 3)" f
check "남의 작업·없는 작업 id 는 면제되지 않음" same "$(v2 y2 6 3 "$FAULT" "array['seed_q','nope']")" f
check "진행 중·취소·실패 작업 id 는 변환 불가 면제 대상이 아님" same "$(v2 y2 6 3 "$FAULT" "array['n5','n4','n1']")" f
check "변환 불가 목록 NULL 은 빈 목록과 같음" same "$(v2 y2 6 3 "$FAULT" null)" f
sql postgres -c "delete from public.jobs where id = 'y1'" >/dev/null
check "거부: 빈 서버 귀책 목록" expect_fail v2 x1 5 3 "array[]::text[]"
check "거부: 빈 문자열 앞머리" expect_fail v2 x1 5 3 "array['']"
check "거부: 면제 상한 음수" expect_fail v2 x1 5 -1
check "거부: 면제 상한 11" expect_fail v2 x1 5 11
check "거부: 한도 0" expect_fail v2 x1 0 3
check "거부: 고객(authenticated) 실행" expect_fail as_user "$C1" "select public.lavcca_create_job_v2('h1', '$C1', 'k', 'a.mp4', true, 99, 10, $FAULT, null)"
check "거부: anon 실행" expect_fail sql postgres -c "set role anon" -c "select public.lavcca_create_job_v2('h1', '$C1', 'k', 'a.mp4', true, 99, 10, $FAULT, null)"
check "옛 함수는 그대로 동작(한도 99)" same "$(old o2 99)" t

sql postgres -c "delete from public.jobs where id in ('n1','n2','n3','n4','n5','n6','o2')" >/dev/null
setjob seed_fail failed null
check "되돌리기" mig rollback/0019_customer_fault_exempt_daily_limit_down.sql
check "되돌리기 재실행은 멈춤" expect_fail mig rollback/0019_customer_fault_exempt_daily_limit_down.sql
schema > "$WORK/schema_after.sql"
check "되돌린 뒤 public 스키마 = 적용 전" cmp -s "$WORK/schema_before.sql" "$WORK/schema_after.sql"
check "되돌린 뒤 데이터 그대로" same "$(checksum)" "$C0"
echo "결과: PASS $pass / FAIL $fail"
[ "$fail" -eq 0 ]
