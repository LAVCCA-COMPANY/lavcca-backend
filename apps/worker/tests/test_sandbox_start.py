"""
P3-6 안정화: Sandbox 시작 경로(D4 상태 기록 제한 재시도, D5 signer 준비 대기, D3 signer SIGTERM).
엔진·AWS·Supabase 는 가짜(test_attempt_isolation 의 lab).
"""
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_attempt_isolation import A, Resp, lab  # noqa: E402,F401
from test_worker import worker  # noqa: E402

HERE = Path(__file__).resolve().parents[1]


def _patches(lab, codes):
    """PATCH 응답을 codes 순서대로(정수=HTTP, 'exc'=연결 예외), 다 쓰면 원래 DB. 시도 수를 센다."""
    real, seen = lab.db.request, []

    def req(method, url, **kw):
        if method == "PATCH":
            seen.append(url)
            if codes:
                c = codes.pop(0)
                if c == "exc":
                    raise ConnectionError("down")
                return Resp(c)
        return real(method, url, **kw)
    lab.db.request = req
    return seen


@pytest.fixture
def no_sleep(monkeypatch):
    slept = []
    monkeypatch.setattr(worker.time, "sleep", slept.append)
    return slept


@pytest.mark.parametrize("codes", [[503, 502], ["exc", 504], [429]])
def test_start_write_retries_transient(lab, no_sleep, codes):
    seen = _patches(lab, list(codes))
    assert lab.run(A, b"A") == 0 and lab.db.job["status"] == "ok"
    assert no_sleep[:len(codes)] == [1, 2, 4][:len(codes)]           # 지수 백오프
    assert len(seen) >= len(codes) + 1


@pytest.mark.parametrize("code", [401, 403, 400, 404, 500])   # 500: P3-6 D4 대로 재시도 안 함(PM AP-10c)
def test_start_write_never_retries_denials(lab, no_sleep, code):
    seen = _patches(lab, [code])
    assert lab.run(A, b"A") == 1
    assert len(seen) == 1 and not no_sleep                            # 인증·권한·예산 거부는 한 번에 끝
    assert lab.db.job["status"] == "running" and not lab.s3.objects  # 분석·업로드 없음


def test_start_write_gives_up_after_max_tries(lab, no_sleep):
    seen = _patches(lab, [503] * 10)
    assert lab.run(A, b"A") == 1
    assert len(seen) == worker.START_WRITE_TRIES and no_sleep == [1, 2, 4]
    assert not lab.s3.objects


def test_lost_ownership_is_not_retried(lab, no_sleep):
    lab.db.job["attempt_id"] = "0b7f2a3e-9999-4c1a-9d2e-00000000000f"   # 다른 시도가 소유 → 0행
    assert lab.run(A, b"A") == 1 and not no_sleep


# ── D5: signer 준비 ─────────────────────────────────────────────────
class _Ok:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_wait_for_signer_skips_non_loopback():
    called = []
    assert worker.wait_for_signer("https://x.supabase.co", opener=lambda *a, **k: called.append(1))
    assert not called


def test_wait_for_signer_until_ready():
    tries = []

    def opener(url, timeout):
        tries.append(url)
        if len(tries) < 3:
            raise ConnectionRefusedError()
        return _Ok()
    assert worker.wait_for_signer("http://127.0.0.1:8787", limit_sec=10, opener=opener, sleep=lambda s: None)
    assert tries == ["http://127.0.0.1:8787/healthz"] * 3


def test_wait_for_signer_times_out():
    now = [0.0]

    def sleep(s):
        now[0] += s

    def opener(url, timeout):
        raise ConnectionRefusedError()
    assert not worker.wait_for_signer("http://localhost:8787", limit_sec=5, opener=opener, sleep=sleep, clock=lambda: now[0])
    assert now[0] == 5


def test_main_stops_when_signer_never_ready(lab, monkeypatch):
    monkeypatch.setattr(worker, "wait_for_signer", lambda url, *a, **k: False)
    seen = _patches(lab, [])
    assert lab.run(A, b"A") == 1 and not seen and not lab.s3.objects


# ── D3: signer 는 SIGTERM 에 바로 정상 종료(0) ────────────────────────
def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_signer_exits_cleanly_on_sigterm():
    pytest.importorskip("botocore")
    port = _free_port()
    env = dict(os.environ, LLM_PROXY_URL="https://proxy.invalid/", LAVCCA_JOB_TOKEN="t", SIGNER_PORT=str(port),
               AWS_ACCESS_KEY_ID="AKIAFAKE", AWS_SECRET_ACCESS_KEY="fake", AWS_REGION="ap-northeast-2")
    p = subprocess.Popen([sys.executable, str(HERE / "sandbox_signer.py")], env=env, stderr=subprocess.PIPE)
    try:
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
                break
            except OSError:
                time.sleep(0.1)
        p.send_signal(signal.SIGTERM)
        assert p.wait(timeout=5) == 0      # 신호 처리 없으면 -15(여기) 또는 PID 1 에서는 무시 → 137
    finally:
        p.kill()


# ── 0015: Sandbox 만 영상 길이 보고(최선 노력) ─────────────────────────
@pytest.fixture
def sandbox_lab(lab, monkeypatch):
    monkeypatch.setattr(worker.JobStatus, "from_env", classmethod(
        lambda cls: cls("http://127.0.0.1:8080", "sb_secret_TEST", session=lab.db)))
    monkeypatch.setattr(worker, "wait_for_signer", lambda url, **k: True)
    return lab


def _video_patches(lab):
    return [(i, body) for i, (q, body, _) in enumerate(lab.db.patches) if "video_sec" in (body or {})]


def test_sandbox_reports_video_sec_once_before_engine(sandbox_lab):
    assert sandbox_lab.run(A, b"A") == 0 and sandbox_lab.db.job["status"] == "ok"
    v = _video_patches(sandbox_lab)
    assert len(v) == 1 and v[0][1] == {"video_sec": 60.0}                       # conftest: 60초
    statuses = [b.get("status") for _, b, _ in sandbox_lab.db.patches]
    assert statuses.index("running") < v[0][0] < len(statuses) - 1            # 시작 기록 뒤, 최종 기록 전


def test_sandbox_video_report_failure_is_not_fatal_nor_counted(sandbox_lab, no_sleep, tmp_path):
    real = sandbox_lab.db.request

    def req(method, url, json=None, **kw):
        if method == "PATCH" and json and "video_sec" in json:
            return Resp(400)                                                    # 이전 Proxy: FIELDS
        return real(method, url, json=json, **kw)
    sandbox_lab.db.request = req
    assert sandbox_lab.run(A, b"A") == 0 and sandbox_lab.db.job["status"] == "ok"
    import json as _j
    res = _j.loads((tmp_path / "A" / "job_result.json").read_text())
    assert res["status_write_errors"] == 0


def test_public_lane_never_sends_video_sec(lab):
    assert lab.run(A, b"A") == 0 and _video_patches(lab) == []


def test_signer_forwards_stage_header_signed_and_drops_others():
    pytest.importorskip("botocore")
    from botocore.credentials import Credentials
    sys.path.insert(0, str(HERE))
    import sandbox_signer
    seen = {}

    class _R(_Ok):
        headers = {}

        def read(self):
            return b"{}"

    def opener(req, timeout):
        seen.update({k.lower(): v for k, v in req.header_items()})
        return _R()
    sandbox_signer.forward("POST", "/v1beta/models/m:generateContent",
                           {"X-Lavcca-Stage": "risk", "X-Lavcca-Risk-Calls": "6", "x-goog-api-key": "K", "Content-Type": "application/json"}, b"{}",
                           url="https://proxy.example", token="T", creds=Credentials("AK", "SK"), region="ap-northeast-2",
                           opener=opener)
    assert seen["x-lavcca-stage"] == "risk" and "x-goog-api-key" not in seen
    assert "x-lavcca-stage" in seen["authorization"]          # 서명 대상(SignedHeaders)에 들어가 중간 변조 불가
    assert seen["x-lavcca-risk-calls"] == "6" and "x-lavcca-risk-calls" in seen["authorization"]
