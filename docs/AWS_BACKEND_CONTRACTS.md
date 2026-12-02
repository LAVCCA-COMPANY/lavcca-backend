# AWS 백엔드 계약 — 노란색 7개 (Backend Master Checklist 2026-11-22, AWS '에이전트 투입 전')

기계 검증: `apps/lambdas/tests/test_contracts.py`(항목별 절) + `test_lambdas.py`. 이 문서와 코드가 다르면 테스트가 기준이고 이 문서를 고친다.
기술 결정(PM, 2026-12-01): 진입점 **API Gateway HTTP API(payload 2.0)**, CORS 는 확정된 웹 도메인만(전체 허용 금지),
datalake 버전 관리 현상 유지, ECS 이미지는 digest 고정, Supabase 0003/0004 재실행 금지.

## 1. API 요청·응답·오류 코드

인증: 모든 요청 `Authorization: Bearer <Supabase access token>`. 응답 `Content-Type: application/json; charset=utf-8`.

| 요청 | 성공 | 본문 |
|---|---|---|
| `POST /jobs` `{"file_name": str, "size_bytes": int, "include_copyright"?: bool(기본 true)}` | 201 | `{"job_id", "upload": {"url", "fields"}, "expires_in": 900}` |
| `POST /jobs/{id}/submit` | 202 | `{"job_id", "status": "queued"}` |
| `GET /jobs/{id}/files` | 200 | `{"job_id", "status", "files": [{"name", "bytes", "url"}], "expires_in": 600}` |

오류 본문은 항상 `{"error": "<사람용 문장>", "code": "<코드>"}`. 웹은 `code` 로 분기한다(문장은 바뀔 수 있다).

| HTTP | code | 언제 | 재시도 |
|---|---|---|---|
| 400 | `INVALID_JSON` · `UNSUPPORTED_FILE` · `INVALID_SIZE` · `INVALID_OPTION` | 요청 형식(`INVALID_OPTION`: `include_copyright` 가 bool 아님 — `"false"`·`0`·`null` 도 거부) | 고쳐서 |
| 400 | `UPLOAD_MISSING` · `UPLOAD_MISMATCH` | 업로드 없음 / 크기·Content-Type 이 요청과 다름 | 다시 업로드 |
| 401 | `UNAUTHENTICATED` | 토큰 없음·만료·위조 | 재로그인 |
| 404 | `JOB_NOT_FOUND` · `ROUTE_NOT_FOUND` | 없는 작업 **또는 남의 작업**(존재를 알리지 않음) / 없는 경로 | 아니오 |
| 409 | `ALREADY_SUBMITTED` · `RESULT_NOT_READY` | 이미 제출 / 아직 결과 없음 | 상태 확인 후 |
| 429 | `DAILY_LIMIT` | 사용자당 하루 `DAILY_JOB_LIMIT`(기본 5, KST 자정 기준) | 내일 |
| 500 | `INTERNAL` | 예상 못 한 오류(본문에 내부 정보 없음, 로그에 예외 종류만) | 잠시 후 |
| 503 | `AUTH_UNAVAILABLE` · `UPSTREAM_UNAVAILABLE` | Supabase Auth 장애(401 과 구분) / Supabase 데이터 API 오류 | 잠시 후 |

## 2. SQS 작업 메시지 v1 (`apps/lambdas/jobmsg.py`)

`{"v": 1, "job_id", "input_key": "<UPLOAD_PREFIX><job_id>/<파일명>", "include_copyright": bool, "defers"?: int≥0}`
- 만드는 곳: api `submit`, dispatcher 지연 재전송. 읽는 곳: dispatcher. 비밀·토큰·사용자 ID 없음.
- `v` 는 **정수** 1 만(`true`·`1.0`·`"1"` 거부), `job_id` 는 `[A-Za-z0-9_-]{1,64}` 전체 일치(끝 줄바꿈 거부). `defers` 없는 v1 메시지도 읽는다.
- 다른 버전·모르는 필드·형식 오류 → 거부 → `batchItemFailures` → 재시도 후 **DLQ**(예전 코드는 JSON 아니면 조용히 버렸다).
- 버전 올리기: dispatcher 가 v1·v2 를 함께 읽게 먼저 배포 → api 를 v2 로 → v1 이 큐에서 사라진 뒤 v1 읽기 제거.

## 3. 중복 실행 방지·멱등성

| 상황 | 처리 |
|---|---|
| 제출 버튼 두 번 | `uploading→queued` 조건부 갱신 — 큐에는 한 번(두 번째 409) |
| 큐 전송 실패 | `queued→uploading` 으로 되돌림(500) — 아무도 안 가져가는 queued 작업이 남지 않음, 다시 제출 가능 |
| SQS 중복 전달·지연 재전송과 원본이 함께 | dispatcher 가 RunTask **전에** `queued→running`(started_at) 조건부 갱신으로 잡는다. 못 잡으면 태스크 없이 메시지만 지움 |
| 이미 실행·끝난 작업의 메시지 | 같은 규칙으로 무시(상태 그대로) |
| RunTask 실패 | `running→queued` 되돌림 후 재시도 |
| RunTask 가 예외(응답 시간 초과 등)를 냈지만 태스크는 떴음 | 재시도가 RunTask **전에** 이 작업의 태스크(`startedBy=job-<id>`)를 확인 — 있으면 띄우지 않음(워커 1개) |

고착 재조정(`dispatcher.reconcile`, 10분 일정, 장애 주입 테스트 `tests/test_fault_injection.py`):
- 잡은 뒤 RunTask 전에 Lambda 가 죽어 `running` 인데 **이 작업의 태스크(`startedBy=job-<id>`)가 없고** 10분이 지났으면 → 한 번 `queued` 로 되돌려 메시지를 다시 넣는다(`jobs.error` 에 표시). 또 그러면 `failed`(무한 반복 없음).
- 태스크가 살아 있는데 `running` 이 2시간을 넘으면(워커 제한 3600초 + 유예 300초보다 길게) → `StopTask` → task_stopped 가 `failed`. 워커가 SIGTERM 을 처리하면 `retry_later` 로 끝난다.
- `queued` 가 6시간을 넘으면(메시지 유실) → `failed`. 모든 갱신은 상태 + `started_at` 조건부라 dispatcher·워커와 겹쳐도 한쪽만 바뀐다.

## 4. ECS 동시 실행·자원 상한

- dispatcher 예약 동시성 **1** + SQS 배치 1 → 판단이 경쟁하지 않는다. 떠 있는(PENDING 포함) 태스크가 `MAX_RUNNING` 이상이면 `DEFER_SECONDS` 뒤로 미룸.
- `MAX_RUNNING` 은 **1~4** 만 허용(코드 상한 `MAX_RUNNING_CAP`), 벗어나면 배치 전체를 거부(fail closed, 아무것도 안 띄움).
- 태스크 자원(배포 템플릿): 4 vCPU / 16 GB / 임시 40 GiB, 워커 제한 시간 3600초(+ 300초 유예 후 강제 종료).
- 비용 상한(서울 온디맨드 약 $0.276/태스크·시간): 동시 4개 ≈ **$1.10/시간**, 작업 1건 최대 ≈ $0.30. Fargate vCPU 할당량 30(10/22) 안.
- 실환경 검증(승인 후): 메시지 3개를 `MAX_RUNNING=2` 로 넣어 동시에 2개만 RUNNING, 3번째는 지연 재전송되는지 CloudWatch 로 확인.

## 5. 상태 전이·재시도·DLQ

`jobs.status`: uploading → queued → running → ok | partial | failed | retry_later. 람다의 조건부 갱신(테스트 `ALLOWED` 와 같음):

| 주체 | 이전 → 다음 |
|---|---|
| api | uploading→queued, queued→uploading(큐 실패) |
| dispatcher | queued→running(잡기), running→queued(RunTask 실패), running→failed(마지막 수신 실패), queued→retry_later(지연 한도) |
| task_stopped | queued,running→failed(워커가 상태를 못 남기고 죽음) |
| reconcile | running→queued(태스크 없음, 1회), running→failed(두 번째), queued→failed(6시간) — 태스크 시간 초과는 StopTask 로 task_stopped 에 맡김 |
| 워커 | running→ok·partial·failed·retry_later(무조건 갱신, 끝난 뒤 task_stopped 는 바꾸지 않음) |

큐 설정(템플릿에 넣을 값): 본 큐 `VisibilityTimeout` = dispatcher 제한 시간(30초)의 6배 = **180초**, `RedrivePolicy maxReceiveCount` = **3**
(= `MAX_RECEIVES`), DLQ 보관 14일. 마지막 수신에서 실패하면 jobs=failed 로 남기고 DLQ 로 — 사용자는 "실패"를 본다.
`retry_later` 재투입은 아직 없다(후속).

## 6. S3 업로드 경로·소유권·접근

- 키: `uploads/{job_id}/{파일명}` — job_id 는 서버가 만드는 무작위 32자, 파일명은 경로 구분자·제어문자를 지워 한 단계를 못 벗어난다.
- presigned POST(15분): **키 고정**, `content-length-range 1..MAX_UPLOAD_MB`, **Content-Type 고정**(확장자별, 예 `.mov`→`video/quicktime`).
- 제출 때 `head_object` 로 크기·Content-Type 을 다시 확인(조건 없이 올라온 객체 거부). 내용 검사는 워커(ffprobe).
- 소유권: `jobs.user_id` 로만 판단. 남의 작업은 404. 결과 다운로드는 `ai-output/{job_id}/report.pdf|md` 만(`_internal/` 제외), 10분 링크.
- 버킷: 퍼블릭 차단 4종, 업로드 30일 삭제. CORS 는 웹 도메인 확정 뒤 그 도메인의 `POST` 만(지금은 없음).

## 7. Lambda·ECS·Supabase 인증 경계

| 주체 | AWS 권한(정책 파일) | Supabase |
|---|---|---|
| API Lambda | `uploads/*` 서명·확인, `ai-output/*` 읽기·목록, 큐 SendMessage — ECS·IAM 없음 | 사용자 토큰 검증(`/auth/v1/user`, publishable 키), 서버 쓰기는 secret 키 |
| dispatcher Lambda | `lavcca-worker:*` RunTask(클러스터 조건), ListTasks(조건), 워커 역할 2개 PassRole(ecs-tasks 만), 큐 — S3 없음 | secret 키로 jobs 조건부 갱신 |
| ECS 워커 | 태스크 역할(업로드 읽기·결과 쓰기·Transcribe), 실행 역할(시크릿 1개) | 시크릿 `lavcca/dev/worker` 의 secret 키(Secrets 로만, Environment 평문 금지) |
| 웹 | 없음 | publishable 키 + RLS(자기 jobs 만) |

secret 키는 서버(Lambda 환경·Secrets Manager)에만 둔다. 응답·SQS 메시지·로그에 넣지 않는다(테스트).

## 검증 기록 — API·SQS 실행 계약 안정화 (2026-12-02)

감사 범위: `api.py`·`dispatcher.py`·`jobmsg.py`(main `15d86fc`)와 기존 테스트. 기존 구현이 맞는 부분은 바꾸지 않았다.
테스트: `apps/lambdas/tests/test_api_sqs_stability.py`(신규) — 수정 전 12건 실패로 결함 재현, 수정 후 전부 통과.

| # | 결함(재현) | 영향 | 수정 |
|---|---|---|---|
| D1 | `JOB_ID_RE`·`JOB_PATH_RE` 가 `$` 라 끝 줄바꿈 통과(`"j1\n"`) | 형식이 틀린 job_id 가 메시지·`task_stopped`·경로 검증을 통과 | `\Z` 로 전체 일치 |
| D2 | 메시지 `v` 가 `true`·`1.0` 이어도 통과(`True == 1`) | 스키마 버전 판정이 형을 안 봄 | 정수 1 만 |
| D3 | `include_copyright: "false"` → `bool("false")` = **true** | 사용자가 끈 저작권 검사가 켜진 채 실행(비용·시간) | bool 아니면 400 `INVALID_OPTION`(새 코드) |
| D4 | RunTask 가 예외를 냈지만 ECS 는 태스크를 띄운 경우, 재시도가 **두 번째 워커**를 띄움(장애 주입으로 재현: started=2) | 같은 작업 이중 실행·이중 비용 | RunTask 전에 `startedBy=job-<id>` 태스크 확인(권한은 기존 ListTasks, IAM 변경 없음) |

추가로 기계 검증한 것(수정 없음 — 원래 맞음):
- 오류 코드 표 = `api.py` 의 `_err(...)` = 이 문서 §1 (서로 어긋나면 테스트 실패).
- 비정상 상태 거부: `uploading` 아닌 6개 상태에서 submit → 409(큐·상태 변경 없음), `ok·partial` 아닌 5개 상태에서 files → 409,
  `task_stopped` 는 `uploading`·끝난 상태 4개를 바꾸지 않음, 형식이 틀린 job_id 는 무시.
- v1 호환: `defers` 없는 메시지 읽기, 다른 버전·모르는 필드 거부(기존).

남은 위험(코드 밖·이번 범위 아님):
- 일일 한도는 count 후 insert 라 동시 요청이 함께 한도를 넘는다(격리 DB 동시 20건 → 20건 생성). → 0005 초안 `lavcca_create_job`(`docs/SUPABASE_DB_CONTRACT_0005.md`, dev 미적용).
- `queued` 6시간 초과 판정이 `created_at` 기준 — 만든 뒤 6시간 넘어 제출하면 곧바로 failed 될 수 있음. → 0005 초안 `jobs.submitted_at`(같은 문서).
- D4 의 확인은 ListTasks 의 최종 일관성에 기대므로, RunTask 직후 같은 메시지가 즉시 재전달되면(가시성 제한 180초 안) 이론상 남는다.

## 완료 판정

| # | 항목 | 코드·계약 테스트 | 실환경 검증(승인 후) | 상태 |
|---|---|---|---|---|
| 1 | API 계약 | PASS | API Gateway 배포 후 스모크 | 대기 |
| 2 | SQS v1 | PASS | 큐 배포 후 메시지 1건 | 대기 |
| 3 | 멱등성 | PASS | 같은 메시지 2회 전송 → 태스크 1개 | 대기 |
| 4 | 동시 실행·자원 상한 | PASS | MAX_RUNNING=2 에 3건 | 대기 |
| 5 | 상태 전이·DLQ | PASS(전이 표 전부 발생) | 큐·DLQ 템플릿 + 실패 1건이 DLQ·failed | 대기 |
| 6 | S3 업로드 규칙 | PASS | 실제 presigned POST(형식·크기 위반 거부) | 대기 |
| 7 | 인증 경계 | PASS(정책·템플릿·응답 검사) | IAM Access Analyzer·정책 시뮬레이션 | 대기 |

실환경 검증에 필요한 것: API·큐·Lambda 스택 템플릿(다음 PR) → change set 승인 → 이미지 승격·CS-1(`docs/AWS_P0_AUDIT.md` §4).

## 배포 계획

`docs/AWS_DEPLOY_PLAN.md`(스택 3개 순서, 예상 Change Set, 비용, rollback, 승인 범위).
