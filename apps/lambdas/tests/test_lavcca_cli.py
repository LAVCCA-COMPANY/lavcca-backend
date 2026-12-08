"""
tools/lavcca_cli/lavcca.py — 내부 팀원 CLI. 네트워크·AWS 없이(가짜 opener·고정 자격증명) 서명·업로드 본문·명령 흐름을 본다.
"""
import email
import io
import json
import sys
import urllib.error
from pathlib import Path

import pytest
from botocore.credentials import Credentials

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools/lavcca_cli"))

import lavcca   # noqa: E402

AKID = "ASIAEXAMPLEEXAMPLE00"


class Sess:
    def __init__(self, creds=Credentials(AKID, "secret/value+x", "session-token-xyz"), error=None):
        self.creds, self.error = creds, error

    def get_credentials(self):
        if self.error:
            raise self.error
        return self.creds


class Resp(io.BytesIO):
    def __init__(self, status, body=b""):
        super().__init__(body if isinstance(body, bytes) else json.dumps(body).encode())
        self.status = status


class Opener:
    """요청을 기록하고 (메서드, URL 앞부분) 순서대로 준비한 응답을 준다."""
    def __init__(self, *responses):
        self.responses, self.reqs, self.bodies = list(responses), [], []

    def __call__(self, req, timeout=None):
        data = req.data
        if hasattr(data, "read"):
            data = b"".join(iter(lambda: data.read(7), b""))   # 작은 조각으로 읽어 스트림 이음새도 본다
        self.reqs.append(req)
        self.bodies.append(data)
        status, body = self.responses.pop(0)
        if status >= 400:
            raise urllib.error.HTTPError(req.full_url, status, "err", {}, io.BytesIO(json.dumps(body).encode()))
        return Resp(status, body)


def run(argv, opener, sess=None, capsys=None):
    out = io.StringIO()
    code = lavcca.main(argv, session=sess or Sess(), opener=opener, out=out)
    return code, out.getvalue()


# ── 서명 ────────────────────────────────────────────────────────────
def test_me_is_sigv4_signed_for_execute_api_seoul():
    op = Opener((200, {"principal_id": "jihu"}))
    code, out = run(["me"], op)
    assert code == 0 and json.loads(out) == {"principal_id": "jihu"}
    req = op.reqs[0]
    assert (req.get_method(), req.full_url) == ("GET", lavcca.DEFAULT_API + "/internal/v1/me")
    h = {k.lower(): v for k, v in req.header_items()}
    assert h["authorization"].startswith(f"AWS4-HMAC-SHA256 Credential={AKID}/")
    assert "/ap-northeast-2/execute-api/aws4_request" in h["authorization"]
    assert h["x-amz-security-token"] == "session-token-xyz" and "x-amz-date" in h
    assert "secret/value+x" not in json.dumps(h)                               # 비밀 키는 헤더에 없다(서명만)


def test_api_override_and_list_all_query(monkeypatch):
    monkeypatch.setenv("LAVCCA_API", "https://example.invalid/")
    op = Opener((200, {"jobs": []}))
    assert run(["list", "--all"], op)[0] == 0
    assert op.reqs[0].full_url == "https://example.invalid/internal/v1/jobs?all=1"


def test_no_credentials_or_expired_sso_is_clear_error(capsys):
    assert run(["me"], Opener(), Sess(creds=None))[0] == 1
    assert "aws sso login" in capsys.readouterr().err

    class TokenExpired(Exception):
        pass
    assert run(["me"], Opener(), Sess(error=TokenExpired("x")))[0] == 1
    assert "aws sso login" in capsys.readouterr().err


def test_http_error_shows_code_and_exit_1(capsys):
    op = Opener((403, {"error": "지금은 내부 분석 제출이 꺼져 있습니다(PM 승인 필요).", "code": "SUBMIT_DISABLED"}))
    assert run(["submit", "j1"], op)[0] == 1
    err = capsys.readouterr().err
    assert "HTTP 403 SUBMIT_DISABLED" in err
    assert op.reqs[0].get_method() == "POST" and op.reqs[0].full_url.endswith("/internal/v1/jobs/j1/submit")


@pytest.mark.parametrize("bad", ["../me", "a/b", "j 1", "x" * 65, ""])
def test_job_id_validated_before_any_request(bad, capsys):
    op = Opener()
    assert run(["status", bad], op)[0] == 2 and op.reqs == []


# ── 업로드 ──────────────────────────────────────────────────────────
def test_upload_creates_then_posts_multipart_and_does_not_submit(tmp_path):
    video = tmp_path / "영상.mp4"
    video.write_bytes(b"\x00\x01binary-video\r\n--not-a-boundary" * 50)
    fields = {"Content-Type": "video/mp4", "key": "uploads/abc/영상.mp4", "policy": "p", "x-amz-signature": "s"}
    op = Opener((201, {"job_id": "abc", "upload": {"url": "https://bucket.s3/", "fields": fields}}), (204, b""))
    code, out = run(["upload", str(video), "--no-copyright"], op)
    assert code == 0 and "abc" in out and "제출 전" in out
    create, post = op.reqs
    assert json.loads(op.bodies[0]) == {"file_name": "영상.mp4", "size_bytes": video.stat().st_size, "include_copyright": False}
    assert post.full_url == "https://bucket.s3/" and "authorization" not in {k.lower() for k, _ in post.header_items()}   # presigned: 서명 헤더 없음
    body = op.bodies[1]
    assert int(post.get_header("Content-length")) == len(body)
    msg = email.message_from_bytes(b"Content-Type: " + post.get_header("Content-type").encode() + b"\r\n\r\n" + body)
    parts = msg.get_payload()
    names = [pt.get_param("name", header="content-disposition") for pt in parts]
    assert names == list(fields) + ["file"]                                      # S3 규칙: file 은 마지막
    assert parts[1].get_payload(decode=True).decode() == "uploads/abc/영상.mp4"
    assert parts[-1].get_payload(decode=True) == video.read_bytes()
    assert len(op.reqs) == 2                                                     # submit 안 함


def test_upload_missing_file_makes_no_request(capsys):
    op = Opener()
    assert run(["upload", "/nonexistent/x.mp4"], op)[0] == 1 and op.reqs == []


def test_upload_s3_failure_reports_job_id(tmp_path, capsys):
    v = tmp_path / "a.mp4"
    v.write_bytes(b"x")
    op = Opener((201, {"job_id": "j9", "upload": {"url": "https://b/", "fields": {"Content-Type": "video/mp4"}}}), (403, {}))
    assert run(["upload", str(v)], op)[0] == 1
    assert "j9" in capsys.readouterr().err


def test_daily_limit_message(tmp_path, capsys):
    v = tmp_path / "a.mp4"
    v.write_bytes(b"x")
    op = Opener((429, {"error": "오늘 내부 분석 한도(1인 3건)를 다 썼습니다.", "code": "DAILY_LIMIT"}))
    assert run(["upload", str(v)], op)[0] == 1 and len(op.reqs) == 1
    assert "DAILY_LIMIT" in capsys.readouterr().err


# ── 결과 받기 ───────────────────────────────────────────────────────
def test_files_download_uses_basename_only(tmp_path):
    files = [{"name": "report.pdf", "url": "https://s/1"}, {"name": "_internal/report.json", "url": "https://s/2"},
             {"name": "../../evil.txt", "url": "https://s/3"}]
    op = Opener((200, {"job_id": "j1", "files": files}), (200, b"%PDF"), (200, b"{}"), (200, b"x"))
    code, out = run(["files", "j1", "--download", str(tmp_path / "out")], op)
    assert code == 0
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == ["evil.txt", "report.json", "report.pdf"]
    assert not (tmp_path / "evil.txt").exists()                                  # 폴더 밖으로 나가지 않는다
    assert all("authorization" not in {k.lower() for k, _ in r.header_items()} for r in op.reqs[1:])


def test_status_and_list_print_json():
    op = Opener((200, {"job_id": "j1", "status": "ok"}), (200, {"jobs": [{"job_id": "j1"}]}))
    assert json.loads(run(["status", "j1"], op)[1])["status"] == "ok"
    assert json.loads(run(["list"], op)[1])["jobs"][0]["job_id"] == "j1"
    assert op.reqs[1].full_url.endswith("/internal/v1/jobs")


# ── 자격증명 보호 ───────────────────────────────────────────────────
@pytest.mark.parametrize("api", ["http://example.invalid", "ftp://x", "example.invalid"])
def test_non_https_api_refused_before_any_request(api, monkeypatch, capsys):
    monkeypatch.setenv("LAVCCA_API", api)
    op = Opener()
    assert run(["me"], op)[0] == 1 and op.reqs == []
    assert "https://" in capsys.readouterr().err


def test_default_opener_does_not_follow_redirect_with_signed_headers():
    import http.server
    import threading
    import urllib.request
    seen = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Authorization")))
            self.send_response(302)
            self.send_header("Location", "/stolen")
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{srv.server_port}/internal/v1/me",
                                     headers={"Authorization": "AWS4-HMAC-SHA256 x", "X-Amz-Security-Token": "tok"})
        status, _ = lavcca._http(req, 5, lavcca._open)
    finally:
        srv.shutdown()
    assert status == 302 and seen == [("/internal/v1/me", "AWS4-HMAC-SHA256 x")]   # /stolen 으로 가지 않음


# ── budget (P5-4) ───────────────────────────────────────────────────
ST = {"month": "2026-12-01", "halt": False, "program_hold": False, "program": {"cap_usd": 60, "used_usd": 9.1},
      "buckets": [{"bucket": "pm", "limit_usd": 10, "used_usd": 8.2, "open_reserved_usd": 1.4, "hold": False}]}


def test_budget_summary_and_warning_thresholds():
    op = Opener((200, ST))
    code, out = run(["budget"], op)
    assert code == 0 and op.reqs[0].full_url == lavcca.DEFAULT_API + "/internal/v1/budget"
    assert "pm: 한도 $10.00 · 사용 $8.20(82%" in out and "⚠️ 80% 이상" in out and "남음 $1.80" in out
    assert "절대 상한이 아닙니다" in out                                           # Proxy 전 한계 표시


@pytest.mark.parametrize("used,want", [(4.9, None), (5.0, "50%"), (8.0, "80%"), (10.0, "100%"), (11.0, "100%")])
def test_budget_thresholds(used, want):
    lines = lavcca.budget_lines(dict(ST, buckets=[dict(ST["buckets"][0], used_usd=used)]))
    assert ("⚠️" in lines[1]) == bool(want) and (not want or f"⚠️ {want} 이상" in lines[1])
    assert "남음 $0.00" in lines[1] if used >= 10 else True


def test_budget_flags_zero_bucket_and_all_json():
    lines = lavcca.budget_lines(dict(ST, halt=True, program_hold=True,
                                     buckets=[{"bucket": "customer_beta", "limit_usd": 0, "used_usd": 0, "hold": True}]))
    assert any("긴급 중단" in x for x in lines) and any("프로그램 보류" in x for x in lines)
    assert "제출 불가" in lines[3] and "⛔ 보류" in lines[3]
    op = Opener((200, ST))
    code, out = run(["budget", "--all", "--json"], op)
    assert code == 0 and json.loads(out) == ST and op.reqs[0].full_url.endswith("/internal/v1/budget?all=1")


def test_budget_errors_are_reported():
    op = Opener((403, {"code": "ADMIN_REQUIRED", "error": "관리자만"}))
    assert run(["budget", "--all"], op)[0] == 1


# ── AI Sandbox (--sandbox, P3-6) ─────────────────────────────────────
SB = "/internal/v1/sandbox/jobs"


def test_sandbox_upload_uses_sandbox_path_and_never_asks_for_copyright(tmp_path):
    v = tmp_path / "a.mp4"
    v.write_bytes(b"x")
    fields = {"Content-Type": "video/mp4", "key": "internal/jihu/s1/a.mp4"}
    op = Opener((201, {"job_id": "s1", "upload": {"url": "https://bucket.s3/", "fields": fields}}), (204, b""))
    code, out = run(["--sandbox", "upload", str(v)], op)                      # --no-copyright 없이도
    assert code == 0 and "lavcca --sandbox submit s1" in out
    assert (op.reqs[0].get_method(), op.reqs[0].full_url) == ("POST", lavcca.DEFAULT_API + SB)
    assert json.loads(op.bodies[0])["include_copyright"] is False               # 서버는 true 를 400 으로 거부
    assert len(op.reqs) == 2                                                     # 제출 안 함


@pytest.mark.parametrize("argv,method,path", [
    (["submit", "s1"], "POST", SB + "/s1/submit"),
    (["status", "s1"], "GET", SB + "/s1"),
    (["list"], "GET", SB),
    (["list", "--all"], "GET", SB + "?all=1"),
    (["files", "s1"], "GET", SB + "/s1/files"),
])
def test_sandbox_commands_route_to_sandbox_lane(argv, method, path):
    op = Opener((202 if method == "POST" else 200, {"job_id": "s1", "jobs": [], "files": []}))
    assert run(["--sandbox"] + argv, op)[0] == 0
    assert (op.reqs[0].get_method(), op.reqs[0].full_url) == (method, lavcca.DEFAULT_API + path)


@pytest.mark.parametrize("argv,path", [(["me"], "/internal/v1/me"), (["budget", "--json"], "/internal/v1/budget")])
def test_sandbox_flag_keeps_shared_me_and_budget(argv, path):
    op = Opener((200, {"month": "2026-12-01"}))
    assert run(["--sandbox"] + argv, op)[0] == 0 and op.reqs[0].full_url == lavcca.DEFAULT_API + path


def test_without_flag_public_paths_are_unchanged(tmp_path):
    v = tmp_path / "a.mp4"
    v.write_bytes(b"x")
    op = Opener((201, {"job_id": "p1", "upload": {"url": "https://b/", "fields": {}}}), (204, b""), (202, {}), (200, {}))
    run(["upload", str(v)], op)
    run(["submit", "p1"], op)
    run(["files", "p1"], op)
    assert [r.full_url.removeprefix(lavcca.DEFAULT_API) for r in op.reqs if r.full_url.startswith(lavcca.DEFAULT_API)] == \
        ["/internal/v1/jobs", "/internal/v1/jobs/p1/submit", "/internal/v1/jobs/p1/files"]
    assert json.loads(op.bodies[0])["include_copyright"] is True                 # 공용 기본값 그대로


@pytest.mark.parametrize("status,code,argv", [
    (403, "SANDBOX_NOT_ALLOWED", ["upload"]),       # 허용 팀원(sandbox_principals)이 아님 — 업로드까지 가지 않는다
    (403, "SUBMIT_DISABLED", ["submit", "s1"]),     # PM 스위치 꺼짐
    (404, "JOB_NOT_FOUND", ["status", "s1"]),        # 남의 작업·공용 작업
    (429, "DAILY_LIMIT", ["upload"]),                # Sandbox 1인 하루 3건
])
def test_sandbox_errors_are_reported_with_code(status, code, argv, tmp_path, capsys):
    v = tmp_path / "a.mp4"
    v.write_bytes(b"x")
    argv = argv + ([str(v)] if argv == ["upload"] else [])
    op = Opener((status, {"error": "e", "code": code}))
    assert run(["--sandbox"] + argv, op)[0] == 1 and len(op.reqs) == 1
    assert f"HTTP {status} {code}" in capsys.readouterr().err
