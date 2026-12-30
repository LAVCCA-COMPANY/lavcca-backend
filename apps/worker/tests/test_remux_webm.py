"""길이가 적히지 않은 WebM 을 다시 싸서 검사하고(PM11900 11절), 오류 글에서 파일 이름·경로를 가린다(K-03)."""
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import worker  # noqa: E402
from test_duration_check import REAL_PROBE, _engine_spy  # noqa: E402

need_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg 없음")


def _webm(path, sec=6, extra=(), fmt="webm"):
    """파이프로 써서 길이를 되돌아가 적지 못한 WebM — 브라우저가 조각으로 녹화한 것과 같은 상태."""
    r = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc=s=160x90:r=10:d={sec}", "-f", "lavfi", "-i", f"sine=d={sec}",
                        "-c:v", "libvpx", "-c:a", "libopus", *extra, "-f", fmt, "-live", "1", "-"], capture_output=True, check=True)
    path.write_bytes(r.stdout)
    return path


def _go(tmp_path, monkeypatch, video, *extra):
    seen = []
    monkeypatch.setattr(worker, "probe_duration", REAL_PROBE)
    called = _engine_spy(monkeypatch)
    v193 = sys.modules["mvp_ver_1_9_3"]
    inner = v193.analyze_only
    monkeypatch.setattr(v193, "analyze_only", lambda s, v, **k: (seen.append((v, REAL_PROBE(v))), inner(s, v, **k))[1])
    worker.main(["--job-id", "j1", "--input", str(video), "--output-dir", str(tmp_path / "out"), "--no-copyright", *extra])
    return json.loads((tmp_path / "out" / "job_result.json").read_text(encoding="utf-8")), seen, called


@need_ffmpeg
def test_webm_without_length_is_analyzed_whole(tmp_path, monkeypatch):
    video = _webm(tmp_path / "녹화.webm")
    before = hashlib.sha256(video.read_bytes()).hexdigest()
    assert REAL_PROBE(video) is None
    res, seen, _ = _go(tmp_path, monkeypatch, video)
    assert res["status"] == "ok" and abs(res["duration_sec"] - 6) < 0.2 and "remux" in [s["name"] for s in res["steps"]]
    path, sec = seen[0]
    assert Path(path).name == "녹화.webm" and path != str(video) and abs(sec - 6) < 0.2   # 리포트 이름은 그대로
    assert not Path(path).exists() and hashlib.sha256(video.read_bytes()).hexdigest() == before   # 임시 파일은 지우고 원본은 그대로


@need_ffmpeg
def test_h264_webm_whose_packets_are_rewrapped_still_counts_as_the_same(tmp_path):
    """크롬처럼 H.264 를 시작 표시(Annex B) 그대로 담은 .webm. 다시 싸면 포장만 바뀐다."""
    video = _webm(tmp_path / "v.webm", extra=("-c:v", "libx264", "-bsf:v", "h264_mp4toannexb"), fmt="matroska")
    assert worker.remux_webm(video, tmp_path) != video


@need_ffmpeg
def test_remux_still_obeys_length_limit(tmp_path, monkeypatch):
    res, _, called = _go(tmp_path, monkeypatch, _webm(tmp_path / "v.webm"), "--max-video-sec", "3")
    assert res["error"].startswith("VIDEO_TOO_LONG: ") and called == []


@need_ffmpeg
@pytest.mark.parametrize("damage", [lambda b: b[:len(b) * 2 // 3], lambda b: b[:len(b) // 2] + bytes(3000) + b[len(b) // 2 + 3000:], lambda b: b"x" * 5000])
def test_damaged_webm_is_still_rejected(tmp_path, monkeypatch, damage):
    video = _webm(tmp_path / "v.webm")
    video.write_bytes(damage(video.read_bytes()))
    res, _, called = _go(tmp_path, monkeypatch, video)
    assert res["status"] == "failed" and res["error"].startswith("VIDEO_UNREADABLE: ") and called == []
    assert not list(tmp_path.glob("**/remux"))


def test_our_own_limits_are_not_blamed_on_the_file(tmp_path, monkeypatch):
    video = tmp_path / "v.webm"
    video.write_bytes(b"x")

    def slow(cmd, **k):
        raise subprocess.TimeoutExpired(cmd, 1)
    with pytest.raises(worker.WorkerInterrupted) as e:
        worker.remux_webm(video, tmp_path, run=slow)
    assert e.value.reason.startswith("제한 시간") and not (tmp_path / "remux").exists()   # customer_result.SYSTEM_FAULT_PREFIXES
    monkeypatch.setattr(worker.shutil, "disk_usage", lambda p: type("U", (), {"free": 0}))
    with pytest.raises(worker.WorkerInterrupted, match="^워커 시작 실패"):
        worker.remux_webm(video, tmp_path)


@pytest.mark.parametrize("text,want", [
    ("Command '['ffprobe', '/tmp/natam_in_x/홍길동 상담.mp4']' failed", "Command '['ffprobe', <경로>]' failed"),
    ("/tmp/natam_in_x/홍길동 상담.mp4: Invalid data", "<경로>: Invalid data"),
    ("s3://bucket/uploads/j/홍길동 상담.mp4 없음", "<경로> 없음"),
    ("429 Gemini 일시 장애, 3/5회, A/B축, image/jpeg", "429 Gemini 일시 장애, 3/5회, A/B축, image/jpeg"),
    ("ClientError (AccessDenied) RequestId: ABC/123=", "ClientError (AccessDenied) RequestId: ABC/123="),
])
def test_error_text_hides_file_name_and_path(text, want):
    assert worker.safe_error(RuntimeError(text), "s3://bucket/uploads/j/홍길동 상담.mp4") == "RuntimeError: " + want


def test_job_error_and_log_hide_file_name(tmp_path, monkeypatch, capfd):
    video = tmp_path / "홍길동.mp4"
    video.write_bytes(b"x")
    _engine_spy(monkeypatch)

    def boom(*a, **k):
        try:
            open(tmp_path / "natam" / video.name)
        except OSError as e:
            raise RuntimeError(f"읽기 실패 {video}") from e
    monkeypatch.setattr(sys.modules["mvp_ver_1_9_3"], "analyze_only", boom)
    worker.main(["--job-id", "j1", "--input", str(video), "--output-dir", str(tmp_path / "out"), "--no-copyright"])
    res, err = json.loads((tmp_path / "out" / "job_result.json").read_text(encoding="utf-8")), capfd.readouterr().err
    assert res["error"] == "RuntimeError: 읽기 실패 <경로>"
    assert "홍길동" not in err and "FileNotFoundError: [Errno 2]" in err and "in boom" in err   # 종류와 코드 위치는 남는다
