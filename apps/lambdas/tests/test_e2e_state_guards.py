"""
infra/aws/tools/e2e_smoke.py 회귀 테스트: 잘못된 로그인, 금지된 상태 전이, HTTP 오류 처리, 자격 증명 값 비노출.

모든 자격 증명은 합성 값이다(실제 값 없음). HTTP 경계는 예상 밖 요청을 거부하는 스텁이고, 네트워크·AWS·Supabase 호출은 없다.
이 체커는 보고서 파일을 쓰지 않고 stdout 으로만 단계 결과를 낸다 — 임시 디렉터리에 아무 파일도 생기지 않음을 확인한다.

실행:  cd apps/lambdas && python -m pytest tests/test_e2e_state_guards.py -q
"""
import io
import json
import re
import sys
import urllib.error
from pathlib import Path
from urllib.parse import urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "infra/aws/tools"))

import e2e_smoke   # noqa: E402


def _fake(kind):
    return "fake-" + kind + "-not-a-real-credential"


PASSWORD = _fake("password")
TOKEN = _fake("token")
SIGNATURE = _fake("signature")
EMAIL = "e2e-user@example.invalid"
PUBLIC_PREFIX = "sb_publishable_"
PUBLISHABLE_KEY = PUBLIC_PREFIX + _fake("key")

API, SUPA, BUCKET = "https://api.example.invalid", "https://ref.example.invalid", "https://bucket.example.invalid"
CFG = {"api": API, "supabase": SUPA, "publishable": PUBLISHABLE_KEY, "email": EMAIL, "password": PASSWORD}
VALUES = {"password": PASSWORD, "token": TOKEN, "signature": SIGNATURE, "email": EMAIL, "publishable key": PUBLISHABLE_KEY}

JWT_SHAPE = re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*")
# AQ.: Gemini Auth Key(2026-05-28부터 AI Studio 기본 발급, AIza 를 대체)
LIVE_PREFIXES = ("sk-", "sk_live_", "sk_test_", "AKIA", "ASIA", "ghp_", "gho_", "AIza", "AQ.", "xoxb-", "eyJ", "sb_secret_")


def _redact(text):
    for value in VALUES.values():
        text = text.replace(value, "<redacted>")
    return text


def _check(cond, msg):
    """실패 메시지에서 자격 증명 값을 가린다(pytest 의 식 재작성이 값을 싣지 않도록 명시적으로 실패시킨다)."""
    if not cond:
        pytest.fail(_redact(msg), pytrace=False)


def _leaked(text):
    return sorted(name for name, value in VALUES.items() if value in text)


def _assert_no_leak(label, text):
    names = _leaked(text)
    _check(not names, f"{label} exposes credential value(s): {names}")


# ---------- 합성 픽스처 자체 검증 ----------

def test_fixtures_are_recognizably_fake():
    for name, value in (("password", PASSWORD), ("token", TOKEN), ("signature", SIGNATURE)):
        _check(value == "fake-" + name + "-not-a-real-credential", f"fixture {name} lost its fake marker")
    _check(EMAIL.endswith("@example.invalid"), "email fixture must use the .invalid domain")
    _check(PUBLISHABLE_KEY.startswith(PUBLIC_PREFIX), "publishable fixture lacks public prefix")
    suffix = PUBLISHABLE_KEY[len(PUBLIC_PREFIX):]
    _check(suffix == _fake("key") and suffix.startswith("fake-") and suffix.endswith("-not-a-real-credential"),
           "publishable suffix is not synthetic")
    for name, value in VALUES.items():
        _check(not JWT_SHAPE.search(value), f"{name} fixture looks like a JWT")
        _check(not value.startswith(LIVE_PREFIXES), f"{name} fixture starts with a live credential prefix")
        if name != "email":
            _check("fake-" in value and "not-a-real-credential" in value, f"{name} fixture lacks fake markers")


# ---------- 스텁 HTTP 경계 ----------

class _Resp:
    def __init__(self, status, raw):
        self.status, self._raw = status, raw

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class StubHttp:
    """(method, host+path) → 응답 목록(소진되면 마지막 응답 반복). 등록되지 않은 요청은 즉시 실패."""

    def __init__(self, routes):
        self.routes = {k: list(v) for k, v in routes.items()}
        self.requests = []

    def __call__(self, req, timeout=None):
        parts = urlsplit(req.full_url)
        key = (req.get_method(), f"{parts.scheme}://{parts.netloc}{parts.path}")
        headers = {k.lower(): v for k, v in req.header_items()}
        self.requests.append((key, headers, req.data))
        self.urls = getattr(self, "urls", []) + [req.full_url]
        if key not in self.routes:
            pytest.fail(f"unexpected request {key[0]} {key[1]}", pytrace=False)
        queue = self.routes[key]
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, BaseException):
            raise item
        status, body = item
        raw = body if isinstance(body, bytes) else (b"" if body is None else json.dumps(body).encode())
        if status >= 400:
            raise urllib.error.HTTPError(req.full_url, status, "err", {}, io.BytesIO(raw))
        return _Resp(status, raw)

    def count(self, method, url):
        return sum(1 for key, _, _ in self.requests if key == (method, url))

    def authenticated(self):
        return [key for key, h, _ in self.requests if "authorization" in h]


LOGIN = ("POST", f"{SUPA}/auth/v1/token")
JOBS = ("POST", f"{API}/jobs")
UPLOAD = ("POST", f"{BUCKET}/")
SUBMIT = ("POST", f"{API}/jobs/j1/submit")
POLL = ("GET", f"{SUPA}/rest/v1/jobs")
FILES = ("GET", f"{API}/jobs/j1/files")
RESULT = ("GET", f"{API}/jobs/j1/result")


def routes(**over):
    base = {
        LOGIN: [(200, {"access_token": TOKEN})],
        JOBS: [(401, {"error": "login", "code": "UNAUTHENTICATED"}),
               (201, {"job_id": "j1", "upload": {"url": f"{BUCKET}/", "fields": {
                   "key": "uploads/j1/v.mp4", "Content-Type": "video/mp4", "policy": SIGNATURE}}})],
        UPLOAD: [(204, None)],
        SUBMIT: [(202, {"job_id": "j1", "status": "queued"}), (409, {"error": "again", "code": "ALREADY_SUBMITTED"})],
        POLL: [(200, [{"status": "queued"}]), (200, [{"status": "running"}]), (200, [{"status": "ok"}])],
        FILES: [(200, {"files": []})],
        RESULT: [(200, {"schema": "lavcca.result/v1", "status": "ok"})],
    }
    base.update(over)
    return base


def _urls(stub):
    return [key for key, _, _ in stub.requests]


def _run(tmp_path, stub, **kw):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"\x00synthetic-video-bytes")
    lines, clock = [], [0.0]
    code = e2e_smoke.smoke(CFG, video, opener=stub, sleep=lambda s: clock.__setitem__(0, clock[0] + s),
                           now=lambda: clock[0], out=lines.append, **kw)
    out = "\n".join(lines)
    _assert_no_leak("smoke output", out)
    return code, out


def _expect_line(out, text):
    _check(text in out, f"expected output line missing: {text!r}; output: {out}")


def _expect_no_report_files(tmp_path):
    _check(sorted(p.name for p in tmp_path.iterdir()) == ["v.mp4"], "checker unexpectedly wrote files")


def test_baseline_stub_flow_passes_without_leaks(tmp_path):
    stub = StubHttp(routes())
    code, out = _run(tmp_path, stub)
    _check(code == 0, f"baseline flow failed: {out}")
    _expect_line(out, "PASS  submit again → 409")
    _expect_no_report_files(tmp_path)


# ---------- 잘못된 로그인 ----------

# A server error that echoes every credential value back; the leak checks compare values (VALUES), not labels.
LEAKY_MSG = " ".join(['Invalid login credentials for', EMAIL, PASSWORD, TOKEN, PUBLISHABLE_KEY])


@pytest.mark.parametrize("login,shown", [
    ((400, {"code": 400, "error_code": "invalid_credentials", "msg": LEAKY_MSG}), "HTTP 400 invalid_credentials"),
    ((401, {"message": LEAKY_MSG}), "HTTP 401"),
    ((400, LEAKY_MSG.encode()), "HTTP 400"),                       # JSON 이 아닌 본문
    ((200, {"user": {"email": EMAIL}}), "HTTP 200"),               # 200 이지만 access_token 없음
    ((500, {"msg": LEAKY_MSG}), "HTTP 500"),
    (urllib.error.URLError(f"refused {LEAKY_MSG}"), "HTTP 0"),     # 연결 실패
])
def test_invalid_login_fails_without_authenticated_followup(tmp_path, login, shown):
    stub = StubHttp(routes(**{}) | {LOGIN: [login]})
    code, out = _run(tmp_path, stub)
    _check(code == 1, f"invalid login must exit 1, got {code}")
    _check(out.splitlines()[-1].rstrip() == f"FAIL  login  {shown}", f"unexpected login result: {out}")
    _check(_urls(stub) == [LOGIN], f"requests after failed login: {_urls(stub)}")
    _check(stub.authenticated() == [], "authenticated request sent after failed login")
    _expect_no_report_files(tmp_path)


def test_login_request_carries_only_synthetic_inputs(tmp_path):
    stub = StubHttp(routes())
    _run(tmp_path, stub)
    key, headers, data = stub.requests[0]
    _check(key == LOGIN and headers.get("apikey") == PUBLISHABLE_KEY, "login must use the publishable key header")
    _check(json.loads(data) == {"email": EMAIL, "password": PASSWORD}, "login body differs from the synthetic fixture")


# ---------- 금지된 상태 전이 ----------

def test_first_submit_rejected_stops_before_polling(tmp_path):
    stub = StubHttp(routes(**{}) | {SUBMIT: [(409, {"code": "ALREADY_SUBMITTED"})]})
    code, out = _run(tmp_path, stub)
    _check(code == 1, "rejected submit must exit 1")
    _expect_line(out, "FAIL  submit → 202")
    _check(stub.count(*SUBMIT) == 1 and stub.count(*POLL) == 0 and stub.count(*FILES) == 0,
           "state-changing or follow-up requests after rejected submit")


@pytest.mark.parametrize("status", [403, 404, 500])
def test_submit_error_status_stops_without_further_state_changes(tmp_path, status):
    stub = StubHttp(routes(**{}) | {SUBMIT: [(status, {"code": "X", "error": LEAKY_MSG})]})
    code, out = _run(tmp_path, stub)
    _check(code == 1, "submit error must exit 1")
    _expect_line(out, f"FAIL  submit → 202  HTTP {status}")
    _check(stub.count(*SUBMIT) == 1 and stub.count(*POLL) == 0, "requests continued after submit error")


def test_resubmit_not_rejected_is_flagged(tmp_path):
    ok = (202, {"job_id": "j1", "status": "queued"})
    stub = StubHttp(routes(**{}) | {SUBMIT: [ok, ok]})
    code, out = _run(tmp_path, stub)
    _check(code == 1, "accepted resubmit must exit 1")
    _expect_line(out, "FAIL  submit again → 409")


def test_resubmit_with_wrong_error_code_is_flagged(tmp_path):
    stub = StubHttp(routes(**{}) | {SUBMIT: [(202, {"status": "queued"}), (409, {"code": "SOMETHING_ELSE"})]})
    code, out = _run(tmp_path, stub)
    _check(code == 1, "wrong 409 code must exit 1")
    _expect_line(out, "FAIL  submit again → 409")


def test_unauthenticated_request_must_be_rejected_with_401(tmp_path):
    stub = StubHttp(routes(**{}) | {JOBS: [(403, {"code": "UNAUTHENTICATED"}),
                                          routes()[JOBS][1]]})
    code, out = _run(tmp_path, stub)
    _check(code == 1, "non-401 for missing token must exit 1")
    _expect_line(out, "FAIL  no token → 401")


def test_failed_upload_prevents_submit(tmp_path):
    stub = StubHttp(routes(**{}) | {UPLOAD: [(403, b"<Error>" + SIGNATURE.encode() + b"</Error>")]})
    code, out = _run(tmp_path, stub)
    _check(code == 1, "failed upload must exit 1")
    _expect_line(out, "FAIL  upload (presigned POST)  HTTP 403")
    _check(stub.count(*SUBMIT) == 0 and stub.count(*POLL) == 0, "submit/poll after failed upload")


@pytest.mark.parametrize("path,back", [
    (("queued", "running", "queued", "running", "ok"), "running→queued"),
    (("running", "queued", "ok"), "running→queued"),
    (("running", "queued", "running", "partial"), "running→queued"),
])
def test_backward_state_transition_fails_even_if_job_ends_ok(tmp_path, path, back):
    stub = StubHttp(routes(**{}) | {POLL: [(200, [{"status": s}]) for s in path]})
    code, out = _run(tmp_path, stub)
    _check(code == 1, "backward transition must exit 1")
    _expect_line(out, "FAIL  state path forward-only")
    _expect_line(out, back)


@pytest.mark.parametrize("terminal", ["failed", "retry_later"])
def test_non_ok_terminal_state_does_not_fetch_reports(tmp_path, terminal):
    stub = StubHttp(routes(**{}) | {POLL: [(200, [{"status": "queued"}]), (200, [{"status": terminal}])]})
    code, out = _run(tmp_path, stub)
    _check(code == 1, "non-ok terminal must exit 1")
    _expect_line(out, "FAIL  finished ok/partial")
    _check(stub.count(*FILES) == 0, "report files requested for non-ok job")


def test_unknown_status_is_not_treated_as_terminal(tmp_path):
    stub = StubHttp(routes(**{}) | {POLL: [(200, [{"status": "bogus"}])]})
    code, out = _run(tmp_path, stub, timeout_min=1, poll_sec=30)
    _check(code == 1, "unknown status must time out with exit 1")
    _expect_line(out, "FAIL  finished ok/partial")
    _check(stub.count(*FILES) == 0, "report files requested for unknown status")


# ---------- HTTP 오류 처리 ----------

@pytest.mark.parametrize("status", [400, 403, 429, 500, 503])
def test_create_job_http_errors_stop_before_upload(tmp_path, status):
    err = (status, {"code": "BOOM", "error": LEAKY_MSG})
    stub = StubHttp(routes(**{}) | {JOBS: [routes()[JOBS][0], err]})
    code, out = _run(tmp_path, stub)
    _check(code == 1, "create job error must exit 1")
    _expect_line(out, f"FAIL  create job → 201  HTTP {status} BOOM")
    _check(stub.count(*UPLOAD) == 0 and stub.count(*SUBMIT) == 0, "upload/submit after create job error")


def test_network_error_mid_flow_is_reported_without_traceback_or_urls(tmp_path):
    boom = urllib.error.URLError(f"refused https://api.example.invalid/jobs?sig={SIGNATURE} {LEAKY_MSG}")
    stub = StubHttp(routes(**{}) | {JOBS: [routes()[JOBS][0], boom]})
    code, out = _run(tmp_path, stub)
    _check(code == 1, "network error must exit 1")
    _expect_line(out, "FAIL  create job → 201  HTTP 0 URLError")
    _check("Traceback" not in out and "api.example.invalid" not in out, "output exposes traceback or URL")


def test_poll_errors_time_out_without_exposing_error_bodies(tmp_path):
    stub = StubHttp(routes(**{}) | {POLL: [(500, {"message": LEAKY_MSG})]})
    code, out = _run(tmp_path, stub, timeout_min=1, poll_sec=30)
    _check(code == 1, "poll errors must exit 1 after the timeout")
    _expect_line(out, "FAIL  finished ok/partial  path=-")
    _check(stub.count(*FILES) == 0, "report files requested after poll errors")


def test_expired_token_relogin_does_not_expose_tokens(tmp_path):
    stub = StubHttp(routes(**{}) | {POLL: [(401, {"message": "JWT expired " + TOKEN}),
                                          (200, [{"status": "queued"}]), (200, [{"status": "ok"}])],
                                   LOGIN: [(200, {"access_token": TOKEN})]})
    code, out = _run(tmp_path, stub)
    _check(code == 0, f"relogin flow failed: {out}")
    _check(stub.count(*LOGIN) == 2, "expected exactly one re-login")
    _expect_line(out, "re-login HTTP 200")


@pytest.mark.parametrize("files_resp,detail", [
    ((200, {"files": [{"name": "report.pdf", "url": f"https://signed.example.invalid/{SIGNATURE}"}]}), "HTTP 200 ['report.pdf']"),
    ((500, {"error": LEAKY_MSG}), "HTTP 500 []"),
    ((403, b"not json " + TOKEN.encode()), "HTTP 403 []"),
])
def test_report_files_errors_are_flagged(tmp_path, files_resp, detail):
    stub = StubHttp(routes(**{}) | {FILES: [files_resp]})
    code, out = _run(tmp_path, stub)
    _check(code == 1, "report file problem must exit 1")
    _expect_line(out, f"FAIL  no raw report files  {detail}")


def test_poll_reads_only_granted_columns_and_result_is_checked(tmp_path):
    """0017: 폴링이 허용 열(status)만 고른다 — error 를 같이 고르면 사용자 토큰 조회가 통째로 거부된다. 결과는 /result 로 확인."""
    stub = StubHttp(routes())
    code, out = _run(tmp_path, stub)
    polls = [u for u in stub.urls if "/rest/v1/jobs" in u]
    _check(code == 0 and polls and all(u.endswith("select=status") for u in polls), f"poll query: {polls[:1]}")
    _expect_line(out, "PASS  result lavcca.result/v1")
    stub = StubHttp(routes() | {RESULT: [(500, {"code": "INTERNAL"})]})
    code, out = _run(tmp_path, stub)
    _check(code == 1, "unbuildable result must exit 1")
    _expect_line(out, "FAIL  result lavcca.result/v1  HTTP 500 ")


# ---------- main(): 입력 검증과 stdout/stderr 비노출 ----------

@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for name, value in (("E2E_API_URL", API), ("SUPABASE_URL", SUPA), ("SUPABASE_PUBLISHABLE_KEY", PUBLISHABLE_KEY),
                        ("E2E_EMAIL", EMAIL), ("E2E_PASSWORD", PASSWORD)):
        monkeypatch.setenv(name, value)
    video = tmp_path / "v.mp4"
    video.write_bytes(b"\x00synthetic-video-bytes")
    return video


def _forbid_smoke(monkeypatch):
    def never(*a, **k):
        pytest.fail("smoke must not run for rejected input", pytrace=False)
    monkeypatch.setattr(e2e_smoke, "smoke", never)


def _stub_smoke(monkeypatch, stub):
    real = e2e_smoke.smoke
    monkeypatch.setattr(e2e_smoke, "smoke", lambda cfg, video, **kw: real(
        cfg, video, opener=stub, sleep=lambda s: None, now=lambda: 0.0, **kw))


def _no_leak_in_streams(capsys):
    cap = capsys.readouterr()
    _assert_no_leak("stdout", cap.out)
    _assert_no_leak("stderr", cap.err)
    return cap


def test_main_rejects_non_publishable_key_without_echoing_it(env, monkeypatch, capsys):
    _forbid_smoke(monkeypatch)
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", _fake("key"))   # 공개 접두사 없음
    _check(e2e_smoke.main([str(env)]) == 2, "bad key format must exit 2")
    cap = _no_leak_in_streams(capsys)
    _check(_fake("key") not in cap.out + cap.err, "stream exposes the rejected key value")


def test_main_rejects_non_https_endpoint(env, monkeypatch, capsys):
    _forbid_smoke(monkeypatch)
    monkeypatch.setenv("E2E_API_URL", "http://api.example.invalid")
    _check(e2e_smoke.main([str(env)]) == 2, "non-https endpoint must exit 2")
    _no_leak_in_streams(capsys)


def test_main_without_video_prints_usage_and_exits_2(env, monkeypatch, capsys):
    _forbid_smoke(monkeypatch)
    _check(e2e_smoke.main([]) == 2 and e2e_smoke.main([str(env.parent / "missing.mp4")]) == 2, "missing video must exit 2")
    _no_leak_in_streams(capsys)


def test_main_invalid_login_exits_1_and_streams_stay_clean(env, monkeypatch, capsys):
    stub = StubHttp(routes(**{}) | {LOGIN: [(400, {"error_code": "invalid_credentials", "msg": LEAKY_MSG})]})
    _stub_smoke(monkeypatch, stub)
    _check(e2e_smoke.main([str(env)]) == 1, "invalid login via main must exit 1")
    cap = _no_leak_in_streams(capsys)
    _check("FAIL  login  HTTP 400 invalid_credentials" in cap.out, "login failure line missing")
    _check(_urls(stub) == [LOGIN] and stub.authenticated() == [], "follow-up requests after failed login")
    _check(sorted(p.name for p in env.parent.iterdir()) == ["v.mp4"], "main wrote report files unexpectedly")


def test_main_success_streams_and_directory_stay_clean(env, monkeypatch, capsys):
    stub = StubHttp(routes())
    _stub_smoke(monkeypatch, stub)
    _check(e2e_smoke.main([str(env)]) == 0, "main happy path must exit 0")
    cap = _no_leak_in_streams(capsys)
    _check(cap.out.rstrip().endswith("job=j1") and cap.err == "", "unexpected stdout tail or stderr output")
    _check(sorted(p.name for p in env.parent.iterdir()) == ["v.mp4"], "main wrote report files unexpectedly")
