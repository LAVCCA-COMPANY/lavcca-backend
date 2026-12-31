"""
infra/aws/tools 의 배포 도구 테스트(가짜 HTTP·가짜 aws CLI — 네트워크·AWS 호출 없음).

실행:  cd apps/lambdas && python -m pytest tests -q
"""
import email
import io
import json
import sys
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "infra/aws/tools"))

import check_worker_secret   # noqa: E402
import e2e_smoke             # noqa: E402

TOKEN, PUB, PASSWORD = "user-jwt-SECRET", "sb_publishable_SECRET", "pw-SECRET"
CFG = {"api": "https://api.example", "supabase": "https://ref.supabase.co", "publishable": PUB,
       "email": "e2e@test.invalid", "password": PASSWORD}


class Resp:
    def __init__(self, status, body):
        self.status, self._body = status, body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeBackend:
    """배포된 API·S3·Supabase 를 흉내: 상태는 statuses 순서로 바뀐다."""
    def __init__(self, statuses=("queued", "running", "ok"), files=(), unauth_code="UNAUTHENTICATED"):
        self.statuses, self.files, self.unauth_code = list(statuses), list(files), unauth_code
        self.submitted, self.uploads = 0, []

    def __call__(self, req, timeout=None):
        url, m, h = req.full_url, req.get_method(), {k.lower(): v for k, v in req.header_items()}
        auth = h.get("authorization") == f"Bearer {TOKEN}"
        if url.endswith("/auth/v1/token?grant_type=password"):
            ok = json.loads(req.data)["password"] == PASSWORD and h.get("apikey") == PUB
            return self._r(200, {"access_token": TOKEN}) if ok else self._r(400, {})
        if url == "https://bucket.s3/" and m == "POST":
            msg = email.message_from_bytes(b"Content-Type: " + h["content-type"].encode() + b"\r\n\r\n" + req.data)
            self.uploads.append({p.get_param("name", header="content-disposition"): p.get_payload(decode=True)
                                 for p in msg.get_payload()})
            return self._r(204, None)
        if not auth and url.startswith("https://api.example"):
            return self._r(401, {"error": "로그인", "code": self.unauth_code})
        if url == "https://api.example/jobs" and m == "POST":
            return self._r(201, {"job_id": "j1", "upload": {"url": "https://bucket.s3/", "fields": {
                "key": "uploads/j1/v.mp4", "Content-Type": "video/mp4", "policy": "SIGNED"}}, "expires_in": 900})
        if url.endswith("/jobs/j1/submit"):
            self.submitted += 1
            return self._r(202, {"job_id": "j1", "status": "queued"}) if self.submitted == 1 else \
                self._r(409, {"error": "이미", "code": "ALREADY_SUBMITTED"})
        if "/rest/v1/jobs?id=eq.j1" in url and auth:
            s = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
            return self._r(200, [{"status": s, "error": None}])
        if url.endswith("/jobs/j1/files") and auth:
            return self._r(200, {"files": [{"name": n, "url": "https://signed/SECRET-SIG"} for n in self.files]})
        if url.endswith("/jobs/j1/result") and auth:
            return self._r(200, {"schema": "lavcca.result/v2", "status": "ok"})
        return self._r(404, {"code": "ROUTE_NOT_FOUND"})

    @staticmethod
    def _r(status, body):
        raw = json.dumps(body).encode() if body is not None else b""
        if status >= 400:
            raise urllib.error.HTTPError("u", status, "e", {}, io.BytesIO(raw))
        return Resp(status, raw)


def _run(tmp_path, backend, **kw):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"\x00video-bytes")
    lines, clock = [], [0.0]
    code = e2e_smoke.smoke(CFG, video, opener=backend, sleep=lambda s: clock.__setitem__(0, clock[0] + s),
                           now=lambda: clock[0], out=lines.append, **kw)
    return code, "\n".join(lines)


def test_e2e_smoke_happy_path(tmp_path):
    backend = FakeBackend()
    code, out = _run(tmp_path, backend)
    assert code == 0, out
    up = backend.uploads[0]
    assert up["file"] == b"\x00video-bytes" and up["key"] == b"uploads/j1/v.mp4" and up["Content-Type"] == b"video/mp4"
    assert "status → queued" in out and "status → ok" in out and out.rstrip().endswith("job=j1")
    for secret in (TOKEN, PUB, PASSWORD, "SECRET-SIG", "SIGNED"):    # 토큰·키·서명은 출력하지 않는다
        assert secret not in out


@pytest.mark.parametrize("backend,expect", [
    (FakeBackend(statuses=("queued", "failed")), "finished ok/partial"),
    (FakeBackend(files=("report.pdf",)), "no raw report files"),
    (FakeBackend(unauth_code="SOMETHING_ELSE"), "no token → 401"),
])
def test_e2e_smoke_fails_on_contract_breaks(tmp_path, backend, expect):
    code, out = _run(tmp_path, backend)
    assert code == 1 and f"FAIL  {expect}" in out


def test_e2e_smoke_times_out(tmp_path):
    code, out = _run(tmp_path, FakeBackend(statuses=("running",)), timeout_min=1, poll_sec=30)
    assert code == 1 and "FAIL  finished ok/partial" in out and "path=running" in out


def test_check_worker_secret_requires_supabase_when_template_injects_it(tmp_path):
    tpl = tmp_path / "t.yaml"
    tpl.write_text('''
            - { Name: GEMINI_API_KEY, ValueFrom: !Sub "${WorkerSecret}:GEMINI_API_KEY::" }
            - { Name: SUPABASE_URL, ValueFrom: !Sub "${WorkerSecret}:SUPABASE_URL::" }
            - { Name: SUPABASE_SERVICE_ROLE_KEY, ValueFrom: !Sub "${WorkerSecret}:SUPABASE_SERVICE_ROLE_KEY::" }
            - { Name: YOUTUBE_API_KEY, ValueFrom: !Sub "${WorkerSecret}:YOUTUBE_API_KEY::" }
''', encoding="utf-8")

    def aws(value):
        return lambda *a, **k: SimpleNamespace(returncode=0, stdout=json.dumps(value), stderr="")
    full = {"GEMINI_API_KEY": "g", "SUPABASE_URL": "u", "SUPABASE_SERVICE_ROLE_KEY": "k", "YOUTUBE_API_KEY": ""}
    assert check_worker_secret.main(run=aws(full), template=tpl) == 0                      # YouTube 는 비어도 됨
    assert check_worker_secret.main(run=aws(dict(full, SUPABASE_URL="")), template=tpl) == 1   # 비면 상태 기록 꺼짐
    assert check_worker_secret.main(run=aws({k: v for k, v in full.items() if k != "SUPABASE_SERVICE_ROLE_KEY"}),
                                    template=tpl) == 1


def test_check_worker_secret_repo_template_requires_supabase():
    """저장소 템플릿(CS-1b)은 Supabase 두 키를 주입한다 — 워커(#54·#55)는 ECS 에서 상태 기록 없이 시작하지 않으므로 둘 다 set 이어야 OK."""
    keys = check_worker_secret.required_keys(check_worker_secret.TEMPLATE.read_text(encoding="utf-8"))
    assert {"GEMINI_API_KEY", "SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY"} <= set(keys)

    def run_with(value):
        return lambda *a, **k: SimpleNamespace(returncode=0, stdout=json.dumps(value), stderr="")
    gemini_only = {k: ("g" if k == "GEMINI_API_KEY" else "") for k in keys}
    assert check_worker_secret.main(run=run_with(gemini_only)) == 1                       # 지금 dev 시크릿 상태(키 없음·빈 값)
    assert check_worker_secret.main(run=run_with({k: v for k, v in gemini_only.items()
                                                  if not k.startswith("SUPABASE_")})) == 1   # MISSING
    ready = dict(gemini_only, SUPABASE_URL="u", SUPABASE_SERVICE_ROLE_KEY="k")
    assert check_worker_secret.main(run=run_with(ready)) == 0


def test_e2e_smoke_flags_requeue_even_if_it_ends_ok(tmp_path):
    """running→queued(재조정 재투입)는 결과가 ok 여도 실패 — 워커 상태 기록 누락·중복 실행의 신호."""
    code, out = _run(tmp_path, FakeBackend(statuses=("queued", "running", "queued", "running", "ok")))
    assert code == 1 and "FAIL  state path forward-only" in out and "running→queued" in out


class ExpiringToken(FakeBackend):
    """첫 상태 조회에서 토큰 만료(401) → 다시 로그인해야 이어진다."""
    def __init__(self):
        super().__init__()
        self.logins, self.polls = 0, 0

    def __call__(self, req, timeout=None):
        if req.full_url.endswith("grant_type=password"):
            self.logins += 1
        if "/rest/v1/jobs?" in req.full_url:
            self.polls += 1
            if self.polls == 1:
                return self._r(401, {"message": "JWT expired"})
        return super().__call__(req, timeout)


def test_e2e_smoke_relogs_in_when_token_expires(tmp_path):
    backend = ExpiringToken()
    code, out = _run(tmp_path, backend)
    assert code == 0, out
    assert backend.logins == 2 and "re-login HTTP 200" in out and TOKEN not in out


class LoginLost(FakeBackend):
    """토큰이 만료된 뒤 다시 로그인되지 않는다(relogin=400), 또는 로그인은 되는데 조회가 계속 401(200)."""
    def __init__(self, relogin):
        super().__init__()
        self.relogin, self.logins = relogin, 0

    def __call__(self, req, timeout=None):
        if req.full_url.endswith("grant_type=password"):
            self.logins += 1
            assert self.logins < 10, "쉬지 않고 로그인을 되풀이한다"
            if self.logins > 1 and self.relogin != 200:
                return self._r(self.relogin, {})
        if "/rest/v1/jobs?" in req.full_url:
            return self._r(401, {"message": "JWT expired"})
        return super().__call__(req, timeout)


@pytest.mark.parametrize("relogin", [400, 200])
def test_e2e_smoke_waits_between_relogins(tmp_path, relogin):
    """N-102: 재로그인이 통하지 않아도 조회 간격을 지키고 제한 시간에 끝난다."""
    backend = LoginLost(relogin)
    code, out = _run(tmp_path, backend, timeout_min=1, poll_sec=30)
    assert code == 1 and backend.logins == 3 and "FAIL  finished ok/partial" in out


@pytest.mark.parametrize("before", [("queued",), ("queued", "running")])
def test_e2e_smoke_stops_when_job_is_canceled(tmp_path, before):
    """N-102: 취소도 끝난 상태다(0016). 제한 시간까지 기다리지 않고 실패로 끝낸다."""
    code, out = _run(tmp_path, FakeBackend(statuses=(*before, "canceled", "ok")))   # 취소 뒤에도 조회하면 ok 를 본다
    assert code == 1 and "PASS  state path forward-only" in out and f"path={'→'.join(before)}→canceled\n" in out and "status → ok" not in out


def test_e2e_smoke_network_error_is_reported_without_traceback(tmp_path):
    def down(req, timeout=None):
        if req.full_url.endswith("grant_type=password"):
            return FakeBackend()(req, timeout)
        raise urllib.error.URLError("connection refused to https://api.example/jobs?SECRET-SIG")
    code, out = _run(tmp_path, down)
    assert code == 1 and "HTTP 0" in out and "SECRET-SIG" not in out and "Traceback" not in out


class LoginError(FakeBackend):
    """로그인 400: Supabase Auth 오류 본문(메시지에 이메일이 들어 있어도 내보내지 않는다)."""
    def __init__(self, error_code):
        super().__init__()
        self.error_code = error_code

    def __call__(self, req, timeout=None):
        if req.full_url.endswith("grant_type=password"):
            return self._r(400, {"code": 400, "error_code": self.error_code,
                                 "msg": f"Invalid login credentials for {CFG['email']}"})
        return super().__call__(req, timeout)


@pytest.mark.parametrize("error_code,shown", [
    ("invalid_credentials", "HTTP 400 invalid_credentials"),
    ("email_not_confirmed", "HTTP 400 email_not_confirmed"),
    ("Bad-Code <x>", "HTTP 400"),          # 허용 문자 밖 → 코드 생략
    ("a" * 65, "HTTP 400"),                # 64자 초과 → 생략
    (None, "HTTP 400"),
    (123, "HTTP 400"),
])
def test_e2e_smoke_login_failure_shows_only_safe_error_code(tmp_path, error_code, shown):
    code, out = _run(tmp_path, LoginError(error_code))
    assert code == 1 and out.splitlines()[-1].rstrip() == f"FAIL  login  {shown}", out
    for secret in (CFG["email"], PASSWORD, PUB, "Invalid login credentials", "Bad-Code", "a" * 65):
        assert secret not in out


def test_e2e_smoke_login_failure_with_non_json_body(tmp_path):
    def broken(req, timeout=None):
        raise urllib.error.HTTPError("u", 502, "e", {}, io.BytesIO(b"<html>gateway</html>"))
    code, out = _run(tmp_path, broken)
    assert code == 1 and "FAIL  login  HTTP 502" in out and "gateway" not in out


def test_check_worker_secret_whitespace_is_empty():
    assert check_worker_secret.check(json.dumps({"SUPABASE_URL": "   ", "GEMINI_API_KEY": "g"}),
                                     ["SUPABASE_URL", "GEMINI_API_KEY", "X"]) == {
        "SUPABASE_URL": "EMPTY", "GEMINI_API_KEY": "set", "X": "MISSING"}
