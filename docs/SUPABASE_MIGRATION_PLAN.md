# Supabase 마이그레이션·백업·롤백 계획 (0003, 0004)

**dev 적용은 PM 승인 후에만.** 0003(보안)과 0004(스키마)는 따로 승인·적용할 수 있다(0004 는 0003 에 의존하지 않음).

## 1. 이력 정합화

| 방안 | 내용 | 판단 |
|---|---|---|
| **A. 저장소 원장 + 가드 (채택)** | 기준선 = 0001·0002(2026-10-21 적용, `infra/README.md` T4 표). 새 파일도 SQL Editor 로 한 번 실행하고 같은 표에 행을 더한다. 각 파일은 재실행을 스스로 막거나(0001·0004 가드) 멱등(0002·0003 GRANT/REVOKE). | 기존 SQL 을 재실행하지 않는다. DB 에 아무것도 더하지 않는다. 지금 운영 방식 그대로. |
| B. Supabase CLI 로 전환 | `supabase/migrations/<타임스탬프>_*.sql` 로 이름을 바꾸고 `supabase migration repair --status applied <버전>` 으로 0001~(적용분)을 "적용됨"으로만 기록(SQL 실행 없음). | 파일 이동·CI 변경이 필요해 이번 범위 밖. 전환할 때 위 repair 로 재실행 없이 정합화 가능. |

`schema_migrations` 를 손으로 만들지 않는다(나중 CLI 전환 때 형식 충돌).

**2026-11-30 적용 후 상태:** 0003·0004 는 Supabase 연결(MCP 마이그레이션 적용)로 실행돼 `supabase_migrations.schema_migrations` 에 **2행**이 생겼다.
0001·0002 는 여전히 `infra/README.md` T4 표에만 있다 → 이력의 원본은 계속 README 표(A)이고, DB 이력은 부분 사본이다.
B(CLI)로 전환할 때는 0001·0002 를 `supabase migration repair --status applied` 로 기록해 맞춘다(재실행 금지). 앞으로의 마이그레이션도 같은 방식으로 적용해 두 기록을 함께 남긴다.

## 2. 적용 전 확인 (읽기 전용)

1. `tests/0001_jobs_verify.sql` → 8/8.
2. `tests/phase2_readonly_audit.sql` → 결과를 `SUPABASE_BASELINE_AUDIT.md` §6 에. 5번(이름 충돌) 0행. **2026-11-30 완료(외부 감사 증거)**.
   실제 `rls_auto_enable` 정의 md5 가 픽스처와 다름 → §4-3 에서 픽스처를 실제 정의로 바꾸고 재실행.
3. 격리 검증 최신 PASS: `bash infra/supabase/tests/run_isolated.sh` → `FAIL 0`.
4. **백업**(§4-1) 확보 + 복원 판정(§4-2) PASS.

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

## 4. 백업과 복원 검증 (0003·0004 적용 전 필수)

dev 는 5개 테이블이 0행이지만 `auth.users` 와 함수·정책·권한이 복구 대상이다. **파일이 생겼다는 것만으로 완료가 아니다 — 4-2 의 복원 판정이 PASS 여야 한다.**

### 4-1. 받기 (PM 터미널, WSL `lavcca`)

DB 비밀번호는 PM 만 입력한다(채팅·`!` 명령·저장소·셸 기록에 남기지 않는다). 호스트는 대시보드 **Connect → Session pooler** 값
(`aws-…-ap-northeast-2.pooler.supabase.com`, 사용자 `postgres.vbfurkpxfudyksfuzusw`). 직접 연결(`db.<ref>.supabase.co`)은 IPv6 전용일 수 있다.

```bash
mkdir -p ~/lavcca-db-backup/20261130 && chmod 700 ~/lavcca-db-backup && cd ~/lavcca-db-backup/20261130
read -rsp 'DB password: ' PGPASSWORD; export PGPASSWORD; echo
H='<Session pooler host>'
CONN="host=$H port=5432 dbname=postgres user=postgres.vbfurkpxfudyksfuzusw sslmode=require"
IMG=supabase/postgres:17.12.0.005          # pg_dump 17.12 (서버 17 과 같은 메이저)
docker run --rm -e PGPASSWORD "$IMG" pg_dump "$CONN" -n public           > public-20261130.sql
docker run --rm -e PGPASSWORD "$IMG" pg_dump "$CONN" -a -t auth.users    > users-20261130.sql
docker run --rm -e PGPASSWORD "$IMG" pg_dump "$CONN" -s -t auth.users    > schema-auth-users-20261130.sql   # 정의만: 복원 판정 대상의 auth.users 를 dev 와 같게(2026-12-07 추가)
docker run --rm -e PGPASSWORD "$IMG" pg_dumpall -d "$CONN" -r --no-role-passwords > roles-20261130.sql   # 역할(클러스터 객체, public 덤프에 없음). Supabase postgres 는 superuser 가 아니라 --no-role-passwords 필수(2026-12-07 추가)
unset PGPASSWORD
chmod 600 *.sql && sha256sum *.sql && grep -c 'rls_auto_enable' public-20261130.sql
```

`auth.users` 덤프에는 개인정보(이메일 등)가 있다 — 이 폴더 밖으로 복사하지 않는다. 대시보드 백업/PITR 이 있는 플랜이면 복원 지점 시각도 기록한다.

### 4-2. 복원 판정 (격리 컨테이너, 원격 접속 없음)

```bash
EXPECT_FN_MD5=846ec2fbff751d24b890656d63c3a9bf EXTRACT_FN=$HOME/lavcca-db-backup/20261130/rls_auto_enable.sql   bash infra/supabase/tests/verify_backup.sh ~/lavcca-db-backup/20261130
```

역할(2026-12-07): public 덤프의 정책·GRANT 가 참조하는데 대상에 없는 역할만 만든다 — `roles-*.sql` 이 있으면 그 정의로(postgres 가 만들어 dev 와 같은 생성자 멤버십,
PG16+ 에서 비 superuser 가 적을 수 없는 NOSUPERUSER·NOREPLICATION·NOBYPASSRLS 기본값 표기만 뺀다. 특권 속성 역할이 있으면 FAIL), 없으면 0007 데이터팀 역할만 0007 정의로,
그 밖의 모르는 역할은 FAIL. 이어 public 정책 전체가 기대 집합(0001 4개 + 0007 이 있으면 데이터팀 4개)과 정확히 같은지, 0007 이 있으면 `0007_test` 를 본다.
WSL 에 Docker 통합이 없어 Docker Desktop 의 `docker.exe` 를 쓰면 `-e PGPASSWORD` 가 값을 받도록 `WSLENV=PGPASSWORD` 가 필요하고, docker 호출은 `</dev/null` 로(표준입력을 먹지 않게) 실행한다.

기대: **FAIL 0**(통과 수는 백업에 든 마이그레이션에 따라 다르다 — 2026-11-30 백업 7, 0017·0019 뒤 2026-12-22 dev 백업 21) — auth.users·public 복원, 복원된 `rls_auto_enable` md5 = dev 값, `post_restore.sql`, `0001_jobs_verify` 8/8,
`0001_jobs_rls_test` PASS, 이벤트 트리거 있음·anon/authenticated 실행 불가, 행 수 출력.
실행 기록(2026-11-30): 실제 dev 백업 **7/7 PASS**. 이미지의 `auth.users` 는 GoTrue 스키마가 아닌 자리표시자라, 덤프에 데이터 행이 없으면
행 수(0)만 판정하고 열 호환은 미검증으로 표시한다. 행이 있으면 복원을 시도해 실패 시 FAIL(합성 백업 2행: 복원 PASS).

### 4-3. 실제 정의로 격리 테스트 재실행

꺼낸 `rls_auto_enable.sql` 본문으로 `tests/dev_state_fixture.sql` 의 함수 정의를 바꾸고(md5 일치 확인) `run_isolated.sh` 를 다시 돌린다 → 43/43 PASS 여야 0004 진행.
0003 은 본문과 무관하게 EXECUTE 철회만이라 4-1·4-2 PASS 뒤 바로 적용할 수 있다.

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
   `tests/fn_acl_verify.sql` 도 전부 `t` 여야 한다 — public 함수의 실행 권한이 함수(인자 타입)·역할별 허용 목록과 정확히 같은지 본다
   (PUBLIC·anon·authenticated 는 0개, service_role·`lavcca_llm_proxy` 는 목록만). **새 마이그레이션이 함수를 만들면 `post_restore.sql` 맨 아래 목록과 이 파일을 함께 고친다.**
   0017(고객 jobs 열 단위 SELECT) 판단 근거는 jobs 표 주석 표식 `lavcca:migration=0017` 하나다(열 권한은 `pg_dump -x` 에서 사라짐).
   표식이 있으면 `0017_verify` 도 전부 ok 여야 한다. **표식이 없으면 post_restore 가 고객 jobs·copyright_matches 조회를 막고 경고만 남기며, 검증이 실패한다 = 서비스 재개 금지.**
   PM 이 마이그레이션 기록으로 0017 전 백업임을 확인한 경우에만 확인 줄(`post_restore.sql` 머리말)을 붙여 다시 실행하거나, 0017 을 다시 적용한다.
   표식은 Supabase Table Editor 에서 jobs 표 "description" 으로 보인다 — **편집·삭제 금지**(지우면 다음 복원이 고객 조회를 막는다. 0017 재적용으로 회복).
   덤프는 권한 포함(`-x` 없이)·주석 포함(`--no-comments` 없이)으로 받는다 — `-x` 덤프는 데이터팀 등 다른 GRANT 도 잃는다(복원 판정 FAIL).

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
