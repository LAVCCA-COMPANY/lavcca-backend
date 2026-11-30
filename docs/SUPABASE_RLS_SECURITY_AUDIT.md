# Supabase Auth·RLS·서비스 역할 보안 감사 (Phase 2)

검증 방식: 정책 존재 확인만이 아니라 **역할을 실제로 바꿔(`set local role anon|authenticated|service_role` + `request.jwt.claims`) 접근을 시도**한다.
PostgREST 도 요청마다 같은 방식으로 역할을 바꾼다. 환경: `supabase/postgres:17.12.0.005`(호스팅과 같은 역할·BYPASSRLS·supautils), 감사 시점 dev 재현 픽스처.

## 1. 요구사항 ↔ 테스트

| 요구(작업 지시서 §7) | 테스트 위치 | 결과 |
|---|---|---|
| User A 가 User B 의 분석 작업을 못 읽음 | `0001_jobs_rls_test` §2·3, `0003_0004_rls_test` §2(버전 컬럼 포함) | PASS |
| 남의 피드백 읽기·쓰기 불가(user_id 위조 포함) | `0001_jobs_rls_test` §2·3 | PASS |
| 익명 사용자 보호 테이블 접근 불가(10개 테이블, TRUNCATE 포함) | `0001_jobs_rls_test` §1, `0003_0004_rls_test` §1 | PASS |
| service_role 정상 내부 작업(API·dispatcher·워커 경로, 버전 기록, 모델 상태 전환, 실행 이력 수집) | 두 RLS 테스트 §service_role | PASS |
| 일반 사용자의 job_steps·labels 접근 불가 | `0001_jobs_rls_test` §2 | PASS |
| INSERT·UPDATE·DELETE 경계(컬럼 GRANT·추가 전용·불변 트리거·FK RESTRICT) | `0003_0004_rls_test` §3(21건)·§4(소유자 7건) | PASS |
| 특권 함수가 허가되지 않은 사용자에게 노출되지 않음 | `0003_0004_rls_test` §1·2(`rls_auto_enable` 호출 → 42501), `0003_0004_verify` "Advisor 0028/0029" | PASS |
| 신규 테이블 RLS + 최소 정책 | `0003_0004_verify`(RLS 5/5, 정책 0, PUBLIC/anon/authenticated 권한 0, service_role 권한 정확히) | PASS |

테스트가 헛돌지 않는다는 확인: 0003 을 빼고 0004 만 적용한 DB 에서 `0003_0004_rls_test` 는
`anon 성공하면 안 됨: select public.rls_auto_enable()` 로 FAIL, `0003_0004_verify` 는 Advisor 행이 false(`run_isolated.sh` "0003 전" 단계).

## 2. 특권 함수 `public.rls_auto_enable()`

| 항목 | 전 | 0003 후 |
|---|---|---|
| SECURITY DEFINER | 예 | 예(변경 없음) |
| anon / authenticated EXECUTE | 있음 → 직접 호출 시 **소유자 권한으로 본문 실행**(격리 재현) | 없음(42501) |
| PUBLIC EXECUTE | 있음(기본) | 없음 |
| 이벤트 트리거 `ensure_rls` | 켜짐 | 켜짐, 새 public 테이블 RLS 자동 활성화 PASS |
| Advisor 조건(public 의 SECURITY DEFINER 함수를 anon/authenticated 가 실행) | 1건 | 0건(격리). **dev 의 Security Advisor 재실행은 적용 후** |

## 3. 발견 사항

| # | 심각도 | 내용 | 조치 |
|---|---|---|---|
| S1 | 중 | `rls_auto_enable()` 이 anon/authenticated 로 직접 실행됨(소유자 권한) | 0003 |
| S2 | **높음(복구 시)** | 논리 백업을 Supabase DB 에 복원하면 대상 기본 권한이 붙어 anon/authenticated 가 **10개 테이블 전체 권한**과 특권 함수 EXECUTE 를 다시 얻고, `ensure_rls` 이벤트 트리거가 빠진다(덤프의 GRANT/REVOKE 가 걷지 않음). 격리 테스트에서 재현: 복원 직후 `anon` 이 jobs 를 읽음. | `rollback/post_restore.sql` + Runbook 필수 단계 |
| S3 | 낮음 | 기존 5개 테이블의 service_role 에 기본 권한 TRUNCATE·REFERENCES·TRIGGER·MAINTAIN 이 남아 있다(0001 이 anon/authenticated 만 걷음). service_role 은 서버 전용이라 즉시 위험은 아님. | 변경 안 함(기존 동작 보존). 새 테이블은 처음부터 최소 권한. 필요 시 별도 승인 |
| S4 | 정보 | `supa.py` 는 `SUPABASE_ANON_KEY` 가 비면 `/auth/v1/user` 호출에 서버 키를 쓴다. Lambda 안에서만 쓰여 클라이언트 노출은 없음. | 배포 시 `SUPABASE_ANON_KEY`(publishable) 설정 확인 |
| S5 | 정보 | `0001_jobs_rls_test` 의 service_role 단언이 테이블 전체 행 수를 셌다 → 데이터가 생긴 DB 에서 거짓 FAIL. | 테스트 행(`rls%`)만 세도록 수정 |

## 4. service_role 키 노출 점검

- 저장소 코드에서 `SUPABASE_SERVICE_ROLE_KEY` 는 `apps/lambdas/api.py`·`dispatcher.py`·`apps/worker/worker.py`(서버)에서만 읽는다. 웹 코드는 이 저장소에 없다.
- 두 클라이언트 모두 publishable 키가 서버 키 자리에 들어오면 거부한다. 키·헤더를 로그에 쓰지 않는다.
- 테스트는 키를 쓰지 않는다(격리 DB 는 역할 전환). `api_smoke.py` 만 PM 터미널에서 숨김 입력으로 받는다.
- 에이전트(`agent_runs`)에는 DB 자격 증명을 주지 않는다 — 원장 수집기만 service_role.
