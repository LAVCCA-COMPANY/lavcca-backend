"""Phase 5 D2: 엔진 전에 영상 길이 확인(ffprobe). 30분(1800초) + 허용 1초 초과·읽기 불가는 엔진을 부르지 않고 failed, llm 비용 0."""
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import worker  # noqa: E402
from test_worker import _fake_engine, _report, _run  # noqa: E402

REAL_PROBE = worker.probe_duration   # conftest 가 바꾸기 전(모듈 import 시점)의 진짜 함수


class Done:
    def __init__(self, rc=0, out=""):
        self.returncode, self.stdout = rc, out


@pytest.mark.parametrize("reply,want", [
    (Done(0, "123.456000\n"), 123.456), (Done(0, "1800\n"), 1800.0),
    (Done(1, ""), None), (Done(0, "N/A\n"), None), (Done(0, ""), None), (Done(0, "0.000000\n"), None),
    (Done(0, "-3\n"), None), (Done(0, "nan\n"), None), (Done(0, "inf\n"), None),
])
def test_probe_duration_parses_ffprobe(reply, want):
    seen = []

    def run(cmd, **kw):
        seen.append((cmd, kw))
        return reply
    assert REAL_PROBE("/tmp/v.mp4", run=run) == want
    cmd, kw = seen[0]
    assert cmd[0] == "ffprobe" and cmd[-1] == "/tmp/v.mp4" and "format=duration" in cmd and kw["timeout"] == 60


@pytest.mark.parametrize("exc", [FileNotFoundError("ffprobe"), subprocess.TimeoutExpired("ffprobe", 60), PermissionError()])
def test_probe_duration_errors_are_unreadable(exc):
    def run(cmd, **kw):
        raise exc
    assert REAL_PROBE("/tmp/v.mp4", run=run) is None


def test_check_duration_limits():
    assert worker.check_duration("v", 1800, probe=lambda p: 1800.0) == 1800.0
    assert worker.check_duration("v", 1800, probe=lambda p: 1800.128) == 1800.1   # mkv 명목 30분(실측)
    assert worker.check_duration("v", 1800, probe=lambda p: 1801.0) == 1801.0     # 허용 1초 경계는 통과
    with pytest.raises(worker.VideoRejected) as e:
        worker.check_duration("v", 1800, probe=lambda p: 1801.01)
    assert e.value.code == "VIDEO_TOO_LONG" and e.value.status == "failed" and "1801.0초 > 상한 1800초(+허용 1초)" in e.value.reason
    with pytest.raises(worker.VideoRejected) as e:
        worker.check_duration("v", 600, probe=lambda p: 601.5)                    # MAX_VIDEO_SEC 를 낮춰도 허용은 1초
    assert e.value.code == "VIDEO_TOO_LONG"
    with pytest.raises(worker.VideoRejected) as e:
        worker.check_duration("v", 1800, probe=lambda p: None)
    assert e.value.code == "VIDEO_UNREADABLE"
    assert isinstance(e.value, worker.WorkerInterrupted)   # 엔진의 except Exception 에 삼켜지지 않는다


def test_limits_match_cost_estimate():
    # 예약(0011 estimate_params)과 워커가 같은 길이를 쓰는지: max_video_sec·video_tolerance_sec 를 마이그레이션에서 읽어 비교
    import re
    from pathlib import Path
    mig = Path(__file__).resolve().parents[3] / "infra/supabase/migrations/0011_cost_ledger.sql"
    if not mig.exists():   # shortcut: 0011 이 없는 이미지 빌드 브랜치(0eee7c2 + P5-3)에서는 비교 대상이 없다. main 에서는 항상 돈다
        pytest.skip("0011 migration not in this checkout")
    sql = mig.read_text(encoding="utf-8")
    got = {k: int(v) for k, v in re.findall(r"'(max_video_sec|video_tolerance_sec)', (\d+)", sql)}
    assert got == {"max_video_sec": worker.MAX_VIDEO_SEC_CAP, "video_tolerance_sec": worker.VIDEO_TOLERANCE_SEC}


@pytest.mark.parametrize("bad", ["0", "1801", "x"])
def test_customer_limit_argument_is_validated(tmp_path, monkeypatch, bad):
    with pytest.raises(SystemExit):
        _run(tmp_path, monkeypatch, "--max-video-sec", bad)


@pytest.mark.parametrize("extra,env,probe,ok", [
    (("--max-video-sec", "900"), "1800", 901.5, False),   # 고객 작업: 워커에서도 900초
    (("--max-video-sec", "900"), "1800", 900.5, True),
    ((), "1800", 1500.0, True),                             # 내부(공용): 인자 없음 → 1800 그대로
    (("--max-video-sec", "1800"), "900", 901.5, False),     # 인자로 환경 상한(Sandbox 900)을 올릴 수 없다
])
def test_customer_limit_is_enforced_in_worker(tmp_path, monkeypatch, extra, env, probe, ok):
    called = _engine_spy(monkeypatch)
    monkeypatch.setenv("MAX_VIDEO_SEC", env)
    monkeypatch.setattr(worker, "probe_duration", lambda path, run=None: probe)
    rc, res = _run(tmp_path, monkeypatch, *extra)
    if ok:
        assert (rc, res["status"]) == (0, "ok") and len(called) == 1
    else:
        assert res["status"] == "failed" and res["error"].startswith("VIDEO_TOO_LONG: ") and called == []


def test_max_video_sec_env(monkeypatch):
    monkeypatch.delenv("MAX_VIDEO_SEC", raising=False)
    assert worker.max_video_sec() == 1800
    monkeypatch.setenv("MAX_VIDEO_SEC", "600")
    assert worker.max_video_sec() == 600
    for bad in ("1801", "0", "-1"):
        monkeypatch.setenv("MAX_VIDEO_SEC", bad)
        with pytest.raises(RuntimeError):
            worker.max_video_sec()


def _engine_spy(monkeypatch):
    called = []

    def analyze(out):
        called.append(out)
        return _report(out, adjudicated=[{"is_controversy": False}])
    _fake_engine(monkeypatch, analyze)
    return called


@pytest.mark.parametrize("probe,code", [(1801.5, "VIDEO_TOO_LONG"), (7200.0, "VIDEO_TOO_LONG"), (None, "VIDEO_UNREADABLE")])
def test_rejected_video_skips_engine_and_costs_no_llm(tmp_path, monkeypatch, probe, code):
    called = _engine_spy(monkeypatch)
    monkeypatch.setattr(worker, "probe_duration", lambda path, run=None: probe)
    rc, res = _run(tmp_path, monkeypatch)
    assert (rc, res["status"]) == (1, "failed") and res["error"].startswith(code + ": ")
    assert called == [] and res["llm_cost"]["est_usd"] == 0.0           # 최종 기록 llm_cost_usd = 0.0(예약의 LLM 상한을 쓰지 않음)
    names = [s["name"] for s in res["steps"]]
    assert "duration_check" in names and "load" not in names and "analyze" not in names


def test_short_video_records_duration_before_engine(tmp_path, monkeypatch):
    called = _engine_spy(monkeypatch)
    rc, res = _run(tmp_path, monkeypatch)   # conftest: 60초
    assert (rc, res["status"]) == (0, "ok") and res["duration_sec"] == 60.0 and len(called) == 1
    names = [s["name"] for s in res["steps"]]
    assert names.index("duration_check") < names.index("load") < names.index("analyze")


def test_bad_limit_config_fails_without_engine(tmp_path, monkeypatch):
    called = _engine_spy(monkeypatch)
    monkeypatch.setenv("MAX_VIDEO_SEC", "5000")
    rc, res = _run(tmp_path, monkeypatch)
    assert (rc, res["status"]) == (1, "failed") and "MAX_VIDEO_SEC" in res["error"] and called == []


def test_check_duration_sandbox_15min():
    """P3-6 D: MAX_VIDEO_SEC=900 — T2 실측 900.24초 영상은 통과, 허용 1초를 넘으면(901.01) 엔진 전에 거부."""
    assert worker.check_duration("v", 900, probe=lambda p: 900.24) == 900.2
    assert worker.check_duration("v", 900, probe=lambda p: 901.0) == 901.0
    with pytest.raises(worker.VideoRejected) as e:
        worker.check_duration("v", 900, probe=lambda p: 901.01)
    assert e.value.code == "VIDEO_TOO_LONG" and "상한 900초(+허용 1초)" in e.value.reason
