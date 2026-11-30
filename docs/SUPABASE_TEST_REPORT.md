# Supabase Phase 2 테스트 보고 (2026-11-30)

브랜치 `ai/supabase-phase2-20261130` (기준 `main` @ `3b8f64c`). PASS/FAIL/SKIP 를 구분하며 SKIP·미실행을 PASS 로 세지 않는다.

## 1. 요약

| 영역 | 명령 / 환경 | PASS | FAIL | SKIP | 미실행 |
|---|---|---|---|---|---|
| 격리 마이그레이션·계약·RLS·롤백·백업/복원 | `bash infra/supabase/tests/run_isolated.sh` · WSL2 Docker · `supabase/postgres:17.12.0.005` | 43 | 0 | 0 | — |
| 백엔드 회귀(워커) | `cd apps/worker && python -m pytest tests -q` · Linux `python:3.11-slim-bookworm` + `requirements-dev.txt`(해시 고정) | 39 | 0 | 0 | — |
| 백엔드 회귀(Lambda) | `python -m pytest apps/lambdas/tests -q` · 같은 환경 | 29 | 0 | 0 | — |
| 에이전트 가드 | `python -m pytest .claude/hooks -q` · 같은 환경 | 19 | 0 | 0 | — |
| 같은 3개(Windows 로컬 Python 3.12) | `python -m pytest apps/worker/tests apps/lambdas/tests .claude/hooks -q` | 85 | 0 | 2 | — (SKIP: `google.genai` 미설치, SIGALRM 없음 → Linux 실행으로 대체, 위 0 SKIP) |
| dev 읽기 전용 재확인 | `phase2_readonly_audit.sql`, `0001_jobs_verify.sql` | 8/8 | 0 | 0 | — (외부 감사 증거: ChatGPT Supabase 연결, 2026-11-30) |
| PostgREST API 계약(dev) | `api_smoke.py`(10개 테이블, 2026-11-30 적용 후) | 32 | 0 | 0 | — |
| 실제 dev 백업 복원 | `verify_backup.sh` (백업 `20261130-222840`) | 7 | 0 | 0 | — (auth.users 열 호환은 0행이라 미검증 표시) |
| dev 적용 후 검증(0003·0004) | `0003_0004_verify` / `0001_jobs_verify` / RLS 테스트 2종 | 14/14 · 8/8 · 2/2 | 0 | 0 | — (외부 증거: ChatGPT 가 적용·검증) |
| 실제 정의 기반 격리 | `run_isolated.sh` (#38) | 44 | 0 | 0 | — |
| Security Advisor(dev) | 대시보드 | 해소 | — | — | — (외부 증거: 0003 적용 후 SECURITY DEFINER 경고 없음) |
| CI | GitHub Actions `tests` | #36·#37·#38 pytest SUCCESS | 0 | 0 | — |

## 2. 격리 실행 43단계 (run 7, 전체 출력 그대로)

```
PASS  fixture: dev 기본 권한 + rls_auto_enable 이벤트 트리거
PASS  baseline: 0001 적용
PASS  baseline: 0002 적용
PASS  baseline: 0001_jobs_verify 8/8
PASS  baseline: 0001_jobs_rls_test PASS
PASS  baseline: 0001 재실행 거부
PASS  seed: 기존 데이터 적재
PASS  phase2_readonly_audit.sql 실행(읽기 전용, 구문)
PASS  0003 전: 검증이 취약점을 잡는다(Advisor 조건 실패해야 함)
PASS  0003 적용
PASS  0003 재실행(멱등)
PASS  0004 중간 실패 → 전체 취소(model_versions·jobs 컬럼 없음)
PASS  0004 중간 실패 뒤 스키마 원상태
PASS  0004 적용(기존 데이터 있는 상태)
PASS  0004 재실행 거부
PASS  0004 재실행 실패 뒤 스키마 변화 없음
PASS  데이터 보존: 기존 5개 테이블·사용자 checksum 동일
PASS  0003_0004_verify 전부 ok
PASS  회귀: 0001_jobs_verify 8/8
PASS  회귀: 0001_jobs_rls_test PASS
PASS  0003_0004_rls_test PASS
PASS  데이터 보존: 테스트 뒤 checksum 동일
PASS  0004 되돌리기: 데이터 있으면 거부
PASS  0004 되돌리기 적용
PASS  0004 되돌리기 뒤 스키마 = 0004 전
PASS  0004 되돌리기 뒤 checksum 동일
PASS  0004 재적용(되돌리기 후 앞으로)
PASS  0004 재적용 스키마 = 첫 적용
PASS  0003 되돌리기 → 경고 상태 복귀
PASS  0003 재적용
PASS  재적용 뒤 0003_0004_verify 전부 ok
PASS  백업: pg_dump(auth.users 데이터 + public 전체)
PASS  복원: 새 컨테이너에 적용
PASS  복원 직후: 대상 기본 권한이 붙어 검증 실패(재현)
PASS  복원: post_restore.sql 적용
PASS  복원: post_restore.sql 재실행(멱등)
PASS  복원: 기존 데이터 checksum 동일
PASS  복원: 새 테이블 행 수 동일
PASS  복원: 스키마 동일(기본 권한 설정 제외)
PASS  복원: 0003_0004_verify 전부 ok(이벤트 트리거 포함)
PASS  복원: 0001_jobs_verify 8/8
PASS  복원: 0001_jobs_rls_test PASS
PASS  복원: 0003_0004_rls_test PASS
결과: PASS 43 / FAIL 0 / SKIP 0
```

품질 기준 대응: SQL Syntax·Migration 적용(PostgreSQL 17.12 가 실제 실행, 지원 안 되는 구문은 ON_ERROR_STOP 으로 FAIL) · Schema Contract(verify 2종) ·
PK/FK/UNIQUE/CHECK(RLS 테스트 §3·4 의 SQLSTATE 단언) · RLS(역할 전환) · 기존 회귀(0001 테스트 재실행 + pytest) · 데이터 보존(checksum) ·
백업·복원 · 재실행 안전성(0001·0004 거부, 0002·0003·post_restore 멱등) · Security Advisor(동일 조건 SQL; 실제 Advisor 는 미실행).

## 3. 실패했다가 고친 것 (이력)

| run | FAIL | 원인 | 수정 |
|---|---|---|---|
| 1 | 16 | 픽스처를 슈퍼유저로 만들어 supautils 가 이벤트 트리거 거부 / 이미지의 `auth.uid()` 가 옛 자리표시자 / `"char"` 연결 연산 / pg_dump 17 의 무작위 `\restrict` 토큰 / 덤프의 `CREATE SCHEMA public` | 픽스처를 postgres 로·GoTrue `auth.uid()`, `::text`, 비교 전 토큰 제거, 복원 시 그 줄 제외 |
| 2~3 | 9→3 | `0001_jobs_rls_test` 가 전체 행 수 단언(기존 데이터에서 거짓 FAIL) / 복원 대상 기본 권한 | 테스트 행만 세기 / **보안 발견 S2** → `post_restore.sql` |
| 4~6 | 2→0 | 테스트 픽스처 이름이 실제 데이터와 충돌 가능 / 이벤트 트리거가 덤프에 없음 | `rlstest_*` 계열, `post_restore.sql` 이 트리거 재생성 |
| 변이 | 의도된 FAIL | 0003 없이 RLS 테스트 → `anon` 이 `rls_auto_enable()` 실행 성공 | 0003 주석의 "직접 호출 불가" 주장 정정 |

## 4. 재현

```
bash infra/supabase/tests/run_isolated.sh               # Linux / WSL2 (Docker)
# Windows 체크아웃(autocrlf=true)에서는 CRLF 때문에 WSL 로 복사 후 sed -i 's/\r$//' 를 먼저
```
