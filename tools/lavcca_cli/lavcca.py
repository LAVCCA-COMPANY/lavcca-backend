#!/usr/bin/env python3
"""
lavcca — 내부 팀원용 분석 CLI (Phase 2). 본인 AWS SSO 세션으로 /internal/v1/* 를 SigV4 서명해 부른다. 새 계정·키 없음.

  lavcca [--profile P] me                         내 신원·권한
  lavcca [--profile P] upload 파일 [--no-copyright] 작업 생성 + 업로드(제출은 하지 않는다)
  lavcca [--profile P] submit 작업ID [--genre G08] 분석 제출(서버에서 PM 이 켠 동안만 — 아니면 SUBMIT_DISABLED).
                                                  --genre = 리스크 라벨 장르(auto·G01~G20, 없으면 엔진 기본값)
  lavcca [--profile P] status 작업ID              상태
  lavcca [--profile P] list [--all]               내 작업 목록(--all 은 관리자만)
  lavcca [--profile P] files 작업ID [--download 폴더]   결과 파일 링크(받기)
  lavcca [--profile P] budget [--all] [--json]    이번 달(KST) 내 분석 예산(--all 은 관리자: 전체 버킷)
  lavcca --sandbox upload|submit|status|list|files …   같은 명령을 AI Sandbox(/internal/v1/sandbox/*)로 — 허용 팀원만,
                                                     저작권 검사는 늘 끔. 작업은 공용과 섞이지 않는다(서로 보이지 않음)

필요: Python 3.10+, `pip install botocore`, 먼저 `aws sso login --profile P`. 프로필 기본값은 AWS_PROFILE.
자격증명·토큰은 화면·파일에 쓰지 않는다. 서버 주소는 LAVCCA_API(기본 dev).
"""
import argparse
import io
import json
import os
import re
import sys
import unicodedata
import urllib.error
import urllib.request
import uuid

DEFAULT_API = "https://f2dacenubd.execute-api.ap-northeast-2.amazonaws.com"
REGION = "ap-northeast-2"
TIMEOUT = 30
UPLOAD_TIMEOUT = 3600
JOB_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")   # 서버(api.py)와 같은 규칙


class CliError(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """리디렉션을 따라가지 않는다 — urllib 은 따라갈 때 Authorization·세션 토큰 헤더를 새 주소로 그대로 보낸다."""
    def redirect_request(self, *args, **kwargs):
        return None   # 3xx 는 HTTPError 로 올라와 _http 가 상태 코드로 돌려준다


_open = urllib.request.build_opener(_NoRedirect).open


def _session(profile):
    try:
        import botocore.session
    except ImportError:
        raise CliError("botocore 가 필요합니다: pip install botocore")
    return botocore.session.Session(profile=profile or os.getenv("AWS_PROFILE") or None)


def _http(req, timeout, opener):
    """(상태 코드, 본문 bytes). HTTP 오류도 상태 코드로 돌려준다(네트워크 오류만 예외)."""
    try:
        with opener(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read() or b""
    except urllib.error.URLError as e:
        raise CliError(f"서버에 연결할 수 없습니다: {e.reason}")


def call(session, method, path, body=None, query=None, api=None, opener=_open):
    """서명한 내부 API 호출 → (상태, JSON). 서명 범위는 execute-api / ap-northeast-2 고정."""
    from botocore.auth import SigV4Auth
    from botocore.awsrequest import AWSRequest
    try:
        creds = session.get_credentials()
        frozen = creds.get_frozen_credentials() if creds else None
    except Exception as e:   # SSO 토큰 만료 등 — 예외 문장에 비밀은 없지만 종류만 알린다
        raise CliError(f"AWS 로그인이 필요합니다({type(e).__name__}): aws sso login --profile <프로필>")
    if not frozen:
        raise CliError("AWS 자격증명이 없습니다: aws sso login --profile <프로필>")
    base = (api or os.getenv("LAVCCA_API") or DEFAULT_API).rstrip("/")
    if not base.startswith("https://"):
        raise CliError("LAVCCA_API 는 https:// 주소여야 합니다(서명 헤더를 평문으로 보내지 않는다)")
    url = base + path
    if query:
        url += "?" + "&".join(f"{k}={v}" for k, v in query.items())
    data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    aws_req = AWSRequest(method=method, url=url, data=data, headers={"Content-Type": "application/json"} if data else {})
    SigV4Auth(frozen, "execute-api", REGION).add_auth(aws_req)
    status, raw = _http(urllib.request.Request(url, data=data, method=method, headers=dict(aws_req.headers.items())),
                        TIMEOUT, opener)
    try:
        return status, json.loads(raw) if raw else {}
    except ValueError:
        return status, {"error": raw[:200].decode("utf-8", "replace"), "code": "NOT_JSON"}


def _ok(status, body, expect):
    if status != expect:
        code, msg = body.get("code"), body.get("error") or body.get("message")
        raise CliError(" ".join(x for x in (f"HTTP {status}", code, msg and f"— {msg}") if x))
    return body


class _Chain(io.RawIOBase):
    """여러 스트림을 이어 읽기(500 MB 영상을 메모리에 올리지 않는다)."""
    def __init__(self, parts):
        self.parts = list(parts)

    def readable(self):
        return True

    def read(self, n=-1):
        while self.parts:
            chunk = self.parts[0].read(n if n and n > 0 else 1 << 20)
            if chunk:
                return chunk
            self.parts.pop(0).close()
        return b""


def multipart(fields: dict, path: str):
    """S3 presigned POST 본문: 필드들 → file(마지막). (본문 스트림, Content-Type, 길이)."""
    boundary = uuid.uuid4().hex
    head = b"".join(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n'.encode() + str(v).encode() + b"\r\n"
                    for k, v in fields.items())
    head += (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="upload"\r\n'
             f'Content-Type: {fields.get("Content-Type", "application/octet-stream")}\r\n\r\n').encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    size = len(head) + os.path.getsize(path) + len(tail)
    return _Chain([io.BytesIO(head), open(path, "rb"), io.BytesIO(tail)]), f"multipart/form-data; boundary={boundary}", size


def jobs_path(sandbox=False):
    return "/internal/v1/sandbox/jobs" if sandbox else "/internal/v1/jobs"


def upload(session, path, include_copyright=True, api=None, opener=_open, sandbox=False):
    if not os.path.isfile(path):
        raise CliError(f"파일 없음: {path}")
    job = _ok(*call(session, "POST", jobs_path(sandbox), {"file_name": unicodedata.normalize("NFC", os.path.basename(path)), "size_bytes": os.path.getsize(path),
                                                          "include_copyright": include_copyright}, api=api, opener=opener), 201)
    body, ctype, size = multipart(job["upload"]["fields"], path)
    req = urllib.request.Request(job["upload"]["url"], data=body, method="POST",
                                 headers={"Content-Type": ctype, "Content-Length": str(size)})
    status, raw = _http(req, UPLOAD_TIMEOUT, opener)
    if status not in (200, 201, 204):
        raise CliError(f"업로드 실패 HTTP {status} (작업 {job['job_id']} 은 만들어졌고 업로드만 실패 — 다시 upload 하면 새 작업)")
    return job["job_id"]


def download(files, folder, opener=_open):
    """서버가 준 링크를 폴더에 받는다. 파일 이름은 마지막 부분만(경로 조작 방지)."""
    os.makedirs(folder, exist_ok=True)
    saved = []
    for f in files:
        name = os.path.basename(str(f["name"]))
        if not name or name in (".", ".."):
            continue
        status, raw = _http(urllib.request.Request(f["url"]), UPLOAD_TIMEOUT, opener)
        if status != 200:
            raise CliError(f"받기 실패 {name}: HTTP {status}")
        dest = os.path.join(folder, name)
        with open(dest, "wb") as out:
            out.write(raw)
        saved.append(dest)
    return saved


def budget_lines(st: dict) -> list:
    """서버(0011 lavcca_budget_status)가 계산한 금액을 사람이 읽는 줄로. 경고 50·80·100%."""
    lines = [f"{st.get('month', '?')[:7]} 분석 예산(KST 월, 매월 1일 자동 초기화)"]
    if st.get("halt"):
        lines.append("⛔ 긴급 중단 중 — 새 분석이 실행되지 않습니다(PM)")
    if st.get("program_hold"):
        lines.append("⛔ 프로그램 보류 중 — 정산 누락 반복(PM 확인 필요)")
    for b in st.get("buckets") or []:
        lim, used, opened = (float(b.get(k) or 0) for k in ("limit_usd", "used_usd", "open_reserved_usd"))
        pct = used / lim * 100 if lim > 0 else (100.0 if used > 0 else 0.0)
        warn = next((f"  ⚠️ {t}% 이상" for t in (100, 80, 50) if pct >= t), "") if lim > 0 else "  (한도 $0 — 제출 불가)"
        hold = "  ⛔ 보류" if b.get("hold") else ""
        lines.append(f"  {b.get('bucket')}: 한도 ${lim:.2f} · 사용 ${used:.2f}({pct:.0f}%, 진행 중 예약 ${opened:.2f} 포함)"
                     f" · 남음 ${max(lim - used, 0):.2f}{warn}{hold}")
    lines.append("  참고: 사용액은 예약·정산 기준(Fargate 실측 + 엔진 LLM 추정 + Vision 고정)이며 실제 청구의 절대 상한이 아닙니다.")
    return lines


def main(argv=None, session=None, opener=_open, out=sys.stdout):
    p = argparse.ArgumentParser(prog="lavcca", description="LAVCCA 내부 분석 CLI(AWS SSO 서명)")
    p.add_argument("--profile", help="AWS SSO 프로필(기본 AWS_PROFILE)")
    p.add_argument("--sandbox", action="store_true", help="AI Sandbox 작업(허용 팀원만, 저작권 검사 없음)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("me")
    u = sub.add_parser("upload")
    u.add_argument("file")
    u.add_argument("--no-copyright", action="store_true", help="저작권 검사 끄기")
    sub.add_parser("status").add_argument("job_id")
    sb = sub.add_parser("submit")
    sb.add_argument("job_id")
    sb.add_argument("--genre", help="리스크 라벨 장르: auto 또는 G01~G20 (서버가 검증)")
    sub.add_parser("list").add_argument("--all", action="store_true", help="관리자: 내부 작업 전체")
    f = sub.add_parser("files")
    f.add_argument("job_id")
    f.add_argument("--download", metavar="폴더")
    b = sub.add_parser("budget")
    b.add_argument("--all", action="store_true", help="관리자: 전체 버킷")
    b.add_argument("--json", action="store_true", help="서버 응답 그대로")
    a = p.parse_args(argv)
    if getattr(a, "job_id", None) is not None and not JOB_ID_RE.fullmatch(a.job_id):
        print("오류: 작업 ID 형식이 아닙니다(영문·숫자·_·- 1~64자)", file=sys.stderr)
        return 2

    jobs = jobs_path(a.sandbox)
    pre = "lavcca --sandbox" if a.sandbox else "lavcca"
    show = lambda v: print(json.dumps(v, ensure_ascii=False, indent=2), file=out)   # noqa: E731
    try:
        s = session or _session(a.profile)
        if a.cmd == "me":
            show(_ok(*call(s, "GET", "/internal/v1/me", opener=opener), 200))
        elif a.cmd == "upload":
            # Sandbox 는 저작권 검사(외부 유료 API)를 하지 않는다 — 서버는 true 를 400 으로 거부하므로 늘 false 로 보낸다
            jid = upload(s, a.file, not (a.no_copyright or a.sandbox), opener=opener, sandbox=a.sandbox)
            print(f"업로드 완료: 작업 {jid} (아직 제출 전 — 분석은 {pre} submit {jid})", file=out)
        elif a.cmd == "submit":
            show(_ok(*call(s, "POST", f"{jobs}/{a.job_id}/submit", {"genre": a.genre} if a.genre else None,
                           opener=opener), 202))
        elif a.cmd == "status":
            show(_ok(*call(s, "GET", f"{jobs}/{a.job_id}", opener=opener), 200))
        elif a.cmd == "list":
            show(_ok(*call(s, "GET", jobs, query={"all": "1"} if a.all else None, opener=opener), 200))
        elif a.cmd == "budget":
            st = _ok(*call(s, "GET", "/internal/v1/budget", query={"all": "1"} if a.all else None, opener=opener), 200)
            if a.json:
                show(st)
            else:
                print("\n".join(budget_lines(st)), file=out)
        elif a.cmd == "files":
            body = _ok(*call(s, "GET", f"{jobs}/{a.job_id}/files", opener=opener), 200)
            if a.download:
                for path in download(body["files"], a.download, opener=opener):
                    print(f"받음: {path}", file=out)
            else:
                show(body)
        return 0
    except CliError as e:
        print(f"오류: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
