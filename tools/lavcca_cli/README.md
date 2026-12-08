# lavcca — 내부 팀원 분석 CLI (Phase 2)

본인 AWS SSO 로그인으로 LAVCCA 내부 분석 API(`/internal/v1/*`)를 쓴다. 새 계정·비밀번호·키는 없다.

## 준비 (한 번)
```
pip install botocore            # Python 3.10+
aws configure sso               # 프로필이 없을 때(세션 이름 lavcca, 리전 ap-northeast-2)
```

## 사용
```
aws sso login --profile <프로필>
python lavcca.py --profile <프로필> me
python lavcca.py --profile <프로필> upload 영상.mp4 [--no-copyright]   # 작업 생성 + 업로드(제출 안 함)
python lavcca.py --profile <프로필> submit <작업ID>                    # PM 이 제출을 켠 동안만
python lavcca.py --profile <프로필> status <작업ID>
python lavcca.py --profile <프로필> list [--all]                       # --all 은 관리자
python lavcca.py --profile <프로필> files <작업ID> [--download 폴더]
python lavcca.py --profile <프로필> budget [--all] [--json]           # 이번 달 내 예산(--all 은 관리자)
```
`--profile` 대신 `AWS_PROFILE` 환경변수도 된다.

### AI Sandbox (`--sandbox`, Phase 3 — 허용 팀원만)
```
python lavcca.py --profile <프로필> --sandbox upload 영상.mp4     # 저작권 검사는 늘 끔(옵션 불필요)
python lavcca.py --profile <프로필> --sandbox submit <작업ID>
python lavcca.py --profile <프로필> --sandbox status|files <작업ID>
python lavcca.py --profile <프로필> --sandbox list
```
- `upload·submit·status·list·files` 만 Sandbox 경로(`/internal/v1/sandbox/*`)로 간다. `me`·`budget` 은 같다(예산은 공용과 같은 개인 버킷).
- Sandbox 작업과 공용 작업은 서로 보이지 않는다(`--sandbox` 없이 Sandbox 작업 ID 를 넣으면 `JOB_NOT_FOUND`).
- 하루 3건(공용과 별도). 결과는 `sandbox-output/<팀원>/` 아래.
- 입력은 내부·테스트 데이터만 — 고객 영상·민감정보 금지.

## 규칙
- 하루 3건(PM 포함, KST 자정 기준). 넘으면 `DAILY_LIMIT`.
- `submit` 은 PM 이 서버에서 켠 시간에만 된다. 꺼져 있으면 `SUBMIT_DISABLED` — 아무것도 큐에 들어가지 않는다.
- 월 예산(KST 달력 월, 매월 1일 자동 초기화): PM $10 · AI 개발 $25 · 데이터 $20. 제출할 때 1건당 $1.40(저작권 검사 포함, 없으면 $1.30)을
  예약하고, 끝나면 실제 실행 시간·엔진 추정으로 정산한다. 남은 예산보다 예약액이 크면 `BUDGET_EXCEEDED`. 30분 넘는 영상은 워커가 `VIDEO_TOO_LONG` 으로 거부한다.
- 예산 숫자는 예약·정산 기준의 관리 값이다. LLM Proxy 도입 전에는 Gemini 실제 청구와 차이가 날 수 있다(주간 대조로 확인).
- 본인 작업만 보인다(남의 작업은 `JOB_NOT_FOUND`). 결과는 `report.pdf`·`report.md`·`report.json`.
- 토큰·`~/.aws` 내용을 다른 사람에게 보내지 않는다.
- `LAVCCA_API` 는 `https://` 만 받는다. 서버가 리디렉션(3xx)하면 따라가지 않고 오류로 끝낸다(서명 헤더를 다른 곳에 보내지 않기 위해).

## 오류
| 화면 | 뜻 |
|---|---|
| `AWS 로그인이 필요합니다` | `aws sso login --profile <프로필>` |
| `HTTP 403` (code 없음) | 서명 거부 — 다시 로그인. 그래도 같으면 PM 에게 |
| `HTTP 403 PRINCIPAL_NOT_ALLOWED` | 등록 안 된 팀원 — PM 에게 |
| `HTTP 403 SUBMIT_DISABLED` | 제출이 꺼져 있음(정상) — PM 승인 대기 |
| `HTTP 403 SANDBOX_NOT_ALLOWED` | `--sandbox` 를 쓸 수 있는 팀원이 아님 — PM 에게 |
| `HTTP 400 INVALID_OPTION` | Sandbox 에 저작권 검사를 요청함 — CLI 는 늘 끄므로 직접 호출할 때만 |
| `HTTP 429 DAILY_LIMIT` | 오늘 한도 다 씀 |
| `HTTP 402 BUDGET_EXCEEDED` | 이번 달 내 예산 부족 — `budget` 으로 확인, 다음 달 또는 PM |
| `HTTP 423 BUDGET_HOLD` | 예산 보류(정산 초과·누락) — PM 확인 대기 |
| `HTTP 503 HALTED` · `BUDGET_UNAVAILABLE` | 긴급 중단 / 예산 확인 불가 — 잠시 후, 계속되면 PM |

테스트: `apps/lambdas/tests/test_lavcca_cli.py`(네트워크 없음).
