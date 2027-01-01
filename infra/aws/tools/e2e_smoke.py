"""
e2e_smoke.py — 배포된 dev 백엔드로 영상 1건을 끝까지 흘려 본다(docs/AWS_DEPLOY_PLAN.md 단계 H). **유료 — PM 승인 후에만.**

  python infra/aws/tools/e2e_smoke.py <비고객 테스트 영상> [--include-copyright] [--timeout-min 60]

환경변수(없으면 숨김 입력): E2E_API_URL(lavcca-api-dev 출력 ApiEndpoint), SUPABASE_URL,
  SUPABASE_PUBLISHABLE_KEY(sb_publishable_…), E2E_EMAIL, E2E_PASSWORD(Supabase 테스트 사용자).
흐름(계약: docs/AWS_BACKEND_CONTRACTS.md): 토큰 없는 요청 401 → POST /jobs → presigned POST 업로드 → submit 202 →
  두 번째 submit 409 → Supabase jobs(RLS, 자기 것) 상태를 끝날 때까지 조회 → ok/partial 이면 GET /files 에 리포트 2개.
출력은 단계·HTTP 코드·상태·오류 코드뿐이다. 토큰·키·서명 URL·업로드 필드는 출력하지 않는다.
종료 코드: 0 = ok/partial + 리포트, 1 = 계약 위반·실패·시간 초과, 2 = 입력 문제.
"""
import getpass
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

SAFE_CODE = re.compile(r"[a-z_]{1,64}")
TERMINAL = {"ok", "partial", "failed", "retry_later", "canceled"}
RANK = {"uploading": 0, "queued": 1, "running": 2, **{t: 3 for t in TERMINAL}}   # 정상 흐름은 앞으로만 간다


def call(opener, method, url, headers=None, body=None, raw=None):
    """(HTTP 코드, JSON 또는 None). 본문·헤더는 밖으로 내지 않는다."""
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    h = dict(headers or {})
    if body is not None:
        h.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with opener(req, timeout=60) as r:
            text = r.read()
            status = r.status
    except urllib.error.HTTPError as e:
        text, status = e.read() or b"", e.code
    except OSError as e:   # 연결 실패·시간 초과: 예외 종류만(URL·본문은 출력하지 않는다)
        return 0, {"code": type(e).__name__}
    try:
        return status, json.loads(text) if text else None
    except ValueError:
        return status, None


def multipart(fields: dict, file_name: str, content: bytes, content_type: str):
    """S3 presigned POST 본문(필드 먼저, file 은 마지막 — S3 규칙)."""
    boundary = uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{file_name}"\r\n'
                 f"Content-Type: {content_type}\r\n\r\n".encode() + content + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


class Run:
    def __init__(self, opener, out=print):
        self.opener, self.out, self.problems = opener, out, []

    def expect(self, name, ok, detail):
        self.out(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")
        if not ok:
            self.problems.append(name)
        return ok


def smoke(cfg, video: Path, opener=urllib.request.urlopen, sleep=time.sleep, now=time.monotonic,
          include_copyright=False, timeout_min=60, poll_sec=30, out=print) -> int:
    run = Run(opener, out)
    api, sb, pub = cfg["api"].rstrip("/"), cfg["supabase"].rstrip("/"), cfg["publishable"]
    def login():
        st, body = call(opener, "POST", f"{sb}/auth/v1/token?grant_type=password", {"apikey": pub},
                        {"email": cfg["email"], "password": cfg["password"]})
        body = body if isinstance(body, dict) else {}
        token, code = body.get("access_token"), body.get("error_code")
        # Supabase Auth error_code 만(예: invalid_credentials). 본문·메시지는 이메일 등을 담을 수 있어 내지 않는다
        why = f"HTTP {st}" + (f" {code}" if isinstance(code, str) and SAFE_CODE.fullmatch(code) else "")
        return why, ({"Authorization": f"Bearer {token}"} if st == 200 and token else None)

    why, auth = login()
    if not run.expect("login", auth is not None, why):
        return 1

    st, body = call(opener, "POST", f"{api}/jobs", {}, {})
    run.expect("no token → 401", st == 401 and (body or {}).get("code") == "UNAUTHENTICATED", f"HTTP {st} {(body or {}).get('code')}")

    content = video.read_bytes()
    st, body = call(opener, "POST", f"{api}/jobs", auth,
                    {"file_name": video.name, "size_bytes": len(content), "include_copyright": include_copyright})
    if not run.expect("create job → 201", st == 201 and body and body.get("job_id"), f"HTTP {st} {(body or {}).get('code', '')}"):
        return 1
    job_id, upload = body["job_id"], body["upload"]
    form, ctype = multipart(upload["fields"], video.name, content, upload["fields"].get("Content-Type", "application/octet-stream"))
    st, _ = call(opener, "POST", upload["url"], {"Content-Type": ctype}, raw=form)
    if not run.expect("upload (presigned POST)", st in (200, 201, 204), f"HTTP {st} job={job_id}"):
        return 1

    st, body = call(opener, "POST", f"{api}/jobs/{job_id}/submit", auth)
    if not run.expect("submit → 202", st == 202 and (body or {}).get("status") == "queued", f"HTTP {st}"):
        return 1
    st, body = call(opener, "POST", f"{api}/jobs/{job_id}/submit", auth)
    run.expect("submit again → 409", st == 409 and (body or {}).get("code") == "ALREADY_SUBMITTED", f"HTTP {st}")

    deadline, status, seen = now() + timeout_min * 60, None, []
    while now() < deadline:
        # 0017: 사용자 토큰은 허용 열만 읽는다 — error(원문 오류) 열을 같이 고르면 요청 전체가 거부된다
        st, rows = call(opener, "GET", f"{sb}/rest/v1/jobs?id=eq.{job_id}&select=status",
                        dict(auth, apikey=pub))
        if st == 401:   # 사용자 토큰 수명(기본 1시간)이 폴링보다 짧을 수 있다 → 다시 로그인
            why2, new = login()
            auth = new or auth
            out(f"      re-login {why2}")
            sleep(poll_sec)   # 재로그인이 통하지 않아도 로그인 요청을 몰아 보내지 않는다(N-102)
            continue
        status = (rows or [{}])[0].get("status") if st == 200 else None
        if status and (not seen or seen[-1] != status):
            seen.append(status)
            out(f"      status → {status}")
        if status in TERMINAL:
            break
        sleep(poll_sec)
    forward = all(RANK.get(a, 9) < RANK.get(b, -1) for a, b in zip(seen, seen[1:]))
    # 뒤로 가는 전이(running→queued = reconciler 재투입 등)는 성공해도 FAIL — 중복 실행·상태 기록 누락의 신호
    run.expect("state path forward-only", forward, f"path={'→'.join(seen) or '-'}")
    if not run.expect("finished ok/partial", status in ("ok", "partial"), f"path={'→'.join(seen) or '-'}"):
        return 1

    st, body = call(opener, "GET", f"{api}/jobs/{job_id}/files", auth)
    names = sorted(f.get("name") for f in (body or {}).get("files", []))
    # 고객은 엔진 원본 리포트를 받지 않는다(PM A2) — 결과는 /result 하나
    run.expect("no raw report files", st == 200 and names == [], f"HTTP {st} {names}")
    st, body = call(opener, "GET", f"{api}/jobs/{job_id}/result", auth)
    body = body if isinstance(body, dict) else {}
    run.expect("result lavcca.result/v2", st == 200 and body.get("schema") == "lavcca.result/v2"
               and body.get("status") in ("ok", "partial"), f"HTTP {st} {body.get('status', '')}")
    out(f"\n{'OK' if not run.problems else 'FAILED: ' + ', '.join(run.problems)}  job={job_id}")
    return 0 if not run.problems else 1


def _ask(env, prompt, secret=False):
    v = os.getenv(env) or (getpass.getpass if secret else input)(f"{prompt}: ")
    return v.strip()


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or not Path(args[0]).is_file():
        print(__doc__)
        return 2
    video = Path(args[0])
    timeout = int(args[args.index("--timeout-min") + 1]) if "--timeout-min" in args else 60
    cfg = {"api": _ask("E2E_API_URL", "API endpoint"), "supabase": _ask("SUPABASE_URL", "Supabase URL"),
           "publishable": _ask("SUPABASE_PUBLISHABLE_KEY", "publishable key", secret=True),
           "email": _ask("E2E_EMAIL", "test user email"), "password": _ask("E2E_PASSWORD", "test user password", secret=True)}
    if not cfg["publishable"].startswith("sb_publishable_"):
        print("publishable 키 형식이 아님 - 중단")
        return 2
    if urllib.parse.urlsplit(cfg["api"]).scheme != "https":
        print("API endpoint 는 https 여야 함 - 중단")
        return 2
    return smoke(cfg, video, include_copyright="--include-copyright" in args, timeout_min=timeout)


if __name__ == "__main__":
    sys.exit(main())
