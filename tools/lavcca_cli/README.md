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
```
`--profile` 대신 `AWS_PROFILE` 환경변수도 된다.

## 규칙
- 하루 3건(PM 포함, KST 자정 기준). 넘으면 `DAILY_LIMIT`.
- `submit` 은 Phase 5(예산 원장) 전까지 PM 이 서버에서 켠 시간에만 된다. 꺼져 있으면 `SUBMIT_DISABLED` — 아무것도 큐에 들어가지 않는다.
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
| `HTTP 429 DAILY_LIMIT` | 오늘 한도 다 씀 |

테스트: `apps/lambdas/tests/test_lavcca_cli.py`(네트워크 없음).
