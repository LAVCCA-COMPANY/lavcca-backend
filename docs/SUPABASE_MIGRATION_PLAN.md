# Supabase 마이그레이션·백업·롤백 계획 (0003, 0004)

**dev 적용은 PM 승인 후에만.** 0003(보안)과 0004(스키마)는 따로 승인·적용할 수 있다(0004 는 0003 에 의존하지 않음).

## 1. 이력 정합화

| 방안 | 내용 | 판단 |
|---|---|---|
| **A. 저장소 원장 + 가드 (채택)** | 기준선 = 0001·0002(2026-10-21 적용, `infra/README.md` T4 표). 새 파일도 SQL Editor 로 한 번 실행하고 같은 표에 행을 더한다. 각 파일은 재실행을 스스로 막거나(0001·0004 가드) 멱등(0002·0003 GRANT/REVOKE). | 기존 SQL 을 재실행하지 않는다. DB 에 아무것도 더하지 않는다. 지금 운영 방식 그대로. |
| B. Supabase CLI 로 전환 | `supabase/migrations/<타임스탬프>_*.sql` 로 이름을 바꾸고 `supabase migration repair --status applied <버전>` 으로 0001~(적용분)을 "적용됨"으로만 기록(SQL 실행 없음). | 파일 이동·CI 변경이 필요해 이번 범위 밖. 전환할 때 위 repair 로 재실행 없이 정합화 가능. |

`schema_migrations` 를 손으로 만들지 않는다(나중 CLI 전환 때 형식 충돌).

## 2. 적용 전 확인 (읽기 전용)

1. `tests/0001_jobs_verify.sql` → 8/8.
2. `tests/phase2_readonly_audit.sql` → 결과를 `SUPABASE_BASELINE_AUDIT.md` §6 에. 5번(이름 충돌) 0행.
   실제 `rls_auto_enable` 정의가 `tests/dev_state_fixture.sql` 과 다르면 픽스처를 고치고 `run_isolated.sh` 재실행 후 진행.
3. 격리 검증 최신 PASS: `bash infra/supabase/tests/run_isolated.sh` → `FAIL 0`.
4. **백업**(§4) 확보.

## 3. 적용 (PM, SQL Editor = postgres, 파일 전체 한 번)

| 순서 | 파일 | 예상 영향 | 소요 |
|---|---|---|---|
| 1 | `migrations/0003_rls_auto_enable_revoke.sql` | `rls_auto_enable()` EXECUTE 3건 철회. 데이터·테이블 변화 없음. | 즉시 |
| 2 | `tests/0003_0004_verify.sql` 의 앞 3행 ok | — | — |
| 3 | `migrations/0004_versions_agent_runs.sql` | 새 테이블 5·트리거 함수 3·트리거 6, jobs 컬럼 2(null)·인덱스 2·트리거 1. **jobs 에 짧은 ACCESS EXCLUSIVE 잠금**(ADD COLUMN·FK·트리거) — 행 재작성 없음. 적용 중 워커·API 의 jobs 쓰기는 잠깐 대기. | 1초 미만(행 수 소량) |
| 4 | `tests/0003_0004_verify.sql` 전부 ok, `0001_jobs_verify.sql` 8/8 | — | — |
| 5 | `tests/0003_0004_rls_test.sql` → `PASS, 0, 0`, `0001_jobs_rls_test.sql` → `PASS, 0, 0` | ROLLBACK — 남는 것 없음 | — |
| 6 | `python infra/supabase/tests/api_smoke.py` (PM 터미널) | 10개 테이블: publishable 401·403, secret 200 | — |
| 7 | Security Advisor 재실행 → `rls_auto_enable` 경고 사라짐 확인 | — | — |
| 8 | `infra/README.md` T4 적용 기록에 날짜·결과 행 추가 | — | — |

권장 시점: 워커·API 트래픽이 없는 때(현재 dev 는 수동 실행뿐).

## 4. 백업

- 적용 직전 논리 백업(PM 터미널, DB 비밀번호 필요 — 저장소·채팅에 남기지 않는다):
  `pg_dump "<dev 연결 문자열>" -n public > backup-public-<날짜>.sql` 과 `pg_dump ... -a -t auth.users > backup-users-<날짜>.sql`
  (또는 `supabase db dump --linked`). OneDrive 밖, 접근 제한 폴더에 보관. 고객 데이터가 들어 있으면 PM 정책대로 암호화.
- 플랜에 대시보드 백업/PITR 이 있으면 그 복원 지점 시각을 적어 둔다(물리 복원은 권한·이벤트 트리거까지 그대로라 1순위).

## 5. Runbook — 실패·복구

| 상황 | 조치 |
|---|---|
| 0003/0004 실행 중 오류 | 파일 전체가 한 트랜잭션 → 자동 취소. `0003_0004_verify` 로 아무것도 안 바뀐 것 확인(격리 테스트 "중간 실패 → 전체 취소" PASS). 원인 고친 뒤 격리 테스트 → 재승인 → 재실행. |
| 0003 오류 "철회 후에도 anon/authenticated 가 실행 가능(소유자 X)" | 함수 소유자가 postgres 가 아님. 변경 없음. 소유자/권한 확인 후 PM 결정. |
| 0003 뒤 새 테이블 RLS 가 자동으로 안 켜짐 | `rollback/0003_rls_auto_enable_revoke_down.sql`(경고 상태로 복귀) → 원인 분석. 격리 테스트에서는 발생하지 않음. |
| 0004 뒤 API/워커 오류 | 오류 SQLSTATE 확인(계약 §3). 새 컬럼은 null 허용이라 기존 경로는 영향이 없어야 한다. 되돌리기: 새 테이블이 비어 있고 jobs 가 버전을 참조하지 않으면 `rollback/0004_versions_agent_runs_down.sql`(그 밖에는 멈춤 — 데이터가 생긴 뒤에는 앞으로 고치는 마이그레이션). |
| 데이터 손상·유실 | 서비스 중지 → 플랫폼 백업/PITR 복원(1순위). 논리 백업 복원이면 **반드시** 아래 순서. |

**논리 백업 복원 순서(격리 테스트로 검증):**
1. 빈 대상에 `backup-users` → `backup-public` 를 supabase_admin/postgres 로 한 트랜잭션씩 적용(덤프의 `CREATE SCHEMA public;` 줄은 빼야 함).
2. **`rollback/post_restore.sql` 실행.** 안 하면 대상의 기본 권한이 붙어 anon/authenticated 가 모든 테이블 권한과 특권 함수 EXECUTE 를 다시 얻고,
   `ensure_rls` 이벤트 트리거(덤프에 없음)가 빠진다 — 격리 테스트에서 재현됨.
3. `0001_jobs_verify` 8/8, `0003_0004_verify` 전부 ok, 두 RLS 테스트 PASS 를 본 뒤에만 서비스를 연다.

금지: `DROP TABLE` 을 쓰는 down 은 해당 테이블이 비어 있을 때만 스스로 진행한다. `TRUNCATE`·`CASCADE`·기존 행 덮어쓰기는 어떤 단계에도 없다.

## 6. CI (PM 승인 필요 — `.github/` 변경)

격리 테스트는 Docker 만 있으면 된다. CI 에 넣으려면 `tests.yml` 에 잡 하나(비밀값 불필요):

```yaml
  supabase-sql:
    runs-on: ubuntu-latest
    timeout-minutes: 20
    steps:
      - uses: actions/checkout@v4
        with: { persist-credentials: false }
      - run: bash infra/supabase/tests/run_isolated.sh
```

이미지 1.6 GB 를 매번 받는다(약 1~2분). AGENTS.md 상 `.github/` 수정은 승인 대상이라 이 PR 에 넣지 않았다.
