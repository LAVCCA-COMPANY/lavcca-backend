"""Phase 5 D2: 엔진 전에 영상 길이 확인(ffprobe). 30분(1800초) + 허용 1초 초과·읽기 불가는 엔진을 부르지 않고 failed, llm 비용 0."""
import copy
import shutil
import subprocess
import sys
import types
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
    assert cmd.index("-protocol_whitelist") < cmd.index("/tmp/v.mp4")


# 확장자는 api.py 업로드 허용 8종. 진짜 ffmpeg 로 만든 파일이 전과 같은 길이로 읽히는지
@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg 없음(CI pytest 러너)")
@pytest.mark.parametrize("name,codec", [
    ("a.mp4", ["-c:v", "mpeg4", "-c:a", "aac"]), ("a.mov", ["-c:v", "mpeg4", "-c:a", "aac"]),
    ("frag.mp4", ["-c:v", "mpeg4", "-c:a", "aac", "-movflags", "frag_keyframe+empty_moov"]),
    ("a.avi", ["-c:v", "mpeg4", "-c:a", "libmp3lame"]), ("a.mkv", ["-c:v", "mpeg4", "-c:a", "aac"]),
    ("a.webm", ["-c:v", "libvpx", "-c:a", "libopus"]), ("a.m4a", ["-vn", "-c:a", "aac"]),
    ("a.mp3", ["-vn", "-c:a", "libmp3lame"]), ("a.wav", ["-vn"]), ("영상 이름.mp4", ["-c:v", "mpeg4", "-c:a", "aac"]),
])
def test_real_media_is_still_readable(tmp_path, name, codec):
    p = tmp_path / name
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=64x64:r=10:d=2", "-f", "lavfi", "-i", "sine=d=2",
                    *codec, str(p)], check=True, timeout=60)
    assert REAL_PROBE(p) == pytest.approx(2.0, abs=0.2)


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg 없음(CI pytest 러너)")
@pytest.mark.parametrize("name", ["late.mp4", "late.mov", "late.mkv"])
def test_a_screen_that_starts_late_does_not_shorten_the_file(tmp_path, name):
    """소리 6초, 화면은 4초 뒤에 시작해 5초 → 파일은 9초. ffprobe 판이 바뀌어도 끝을 짧게 읽으면 길이 상한을 넘은 파일이 통과한다."""
    p = tmp_path / name
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=d=6", "-itsoffset", "4", "-f", "lavfi", "-i", "testsrc=s=64x64:r=10:d=5",
                    "-map", "0:a", "-map", "1:v", "-fps_mode", "vfr", "-c:v", "mpeg4", "-c:a", "aac", str(p)], check=True, timeout=60)
    first = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time", "-of", "csv=p=0", str(p)],
                           capture_output=True, text=True, check=True).stdout.split()[0].strip(",")
    assert float(first) == pytest.approx(4.0, abs=0.2)   # 앞을 같은 화면으로 채우지 않았다(vfr)
    assert REAL_PROBE(p) == pytest.approx(9.0, abs=0.2)


DASH = ('<?xml version="1.0"?><MPD xmlns="urn:mpeg:dash:schema:mpd:2011" profiles="urn:mpeg:dash:profile:isoff-on-demand:2011" '
        'type="static" mediaPresentationDuration="PT2S"><Period><AdaptationSet mimeType="video/mp4"><Representation id="1" bandwidth="1">'
        '<BaseURL>seg.mp4</BaseURL></Representation></AdaptationSet></Period></MPD>')


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg 없음(CI pytest 러너)")
@pytest.mark.parametrize("kind", ["concat", "dash", "mpegts", "flv", "ogg", "png", "text", "empty"])
def test_disguised_files_are_unreadable(tmp_path, kind):
    """이름만 .mp4 인 파일. concat·dash 는 안에 적힌 다른 파일까지 여는 형식이다. 앞의 여섯은 형식을 알아본 뒤 목록에 없어 거부돼야 한다."""
    seg, p = tmp_path / "seg.mp4", tmp_path / "v.mp4"
    ff = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=64x64:r=10:d=2", "-f", "lavfi", "-i", "sine=r=44100:d=2"]
    subprocess.run([*ff, "-c:v", "mpeg4", "-c:a", "aac", str(seg)], check=True, timeout=60)
    made = {"mpegts": ["-c:v", "mpeg4", "-f", "mpegts"], "flv": ["-c:v", "flv", "-f", "flv"], "ogg": ["-vn", "-c:a", "libvorbis", "-f", "ogg"],
            "png": ["-frames:v", "1", "-c:v", "png", "-f", "image2pipe"]}
    if kind in made:
        subprocess.run([*ff, *made[kind], str(p)], check=True, timeout=60)
    else:
        p.write_text({"concat": "ffconcat version 1.0\nfile seg.mp4\nduration 2\n", "dash": DASH, "text": "hello", "empty": ""}[kind])
    seen = []

    def run(cmd, **kw):
        seen.append(subprocess.run(cmd, **kw))
        return seen[-1]
    assert REAL_PROBE(p, run=run) is None
    assert ("not on whitelist" in seen[0].stderr) == (kind not in ("text", "empty")), seen[0].stderr
    with pytest.raises(worker.VideoRejected) as e:
        worker.check_duration(p, 1800, probe=REAL_PROBE)
    assert e.value.code == "VIDEO_UNREADABLE"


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
    for bad in ("1801", "0", "-1", "", "십분"):
        monkeypatch.setenv("MAX_VIDEO_SEC", bad)
        with pytest.raises(worker.ServerConfigError):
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
    assert res["error"].startswith(worker.SERVER_CONFIG + ": ") and res["llm_cost"]["est_usd"] == 0.0


def test_check_duration_sandbox_15min():
    """P3-6 D: MAX_VIDEO_SEC=900 — T2 실측 900.24초 영상은 통과, 허용 1초를 넘으면(901.01) 엔진 전에 거부."""
    assert worker.check_duration("v", 900, probe=lambda p: 900.24) == 900.2
    assert worker.check_duration("v", 900, probe=lambda p: 901.0) == 901.0
    with pytest.raises(worker.VideoRejected) as e:
        worker.check_duration("v", 900, probe=lambda p: 901.01)
    assert e.value.code == "VIDEO_TOO_LONG" and "상한 900초(+허용 1초)" in e.value.reason


# N-002: 길이 표 없는 VBR MP3 — ffprobe 가 어림한 길이(46.9초·222.5초)가 아니라 실제 소리 끝(100초)
@pytest.mark.parametrize("guess", ["46.863684\n", "222.493099\n"])
def test_estimated_mp3_duration_is_measured_from_packets(guess):
    warn = Done(0, guess)
    warn.stderr = "[mp3 @ 0] Estimating duration from bitrate, this may be inaccurate\n"
    replies = [warn, Done(0, "99.996735,0.026122\n100.022857,0.026122\n")]
    cmds = []
    assert REAL_PROBE("/tmp/v.mp3", run=lambda cmd, **kw: cmds.append(cmd) or replies.pop(0)) == pytest.approx(100.05, abs=0.01)
    for cmd in cmds:   # 두 번째 호출도 입력 형식·프로토콜 제한을 받는다
        assert " ".join(worker.PROBE_INPUT_ARGS) in " ".join(cmd)
    assert len(cmds) == 2


def test_estimated_duration_is_kept_when_packets_are_unreadable():
    warn = Done(0, "46.8\n")
    warn.stderr = "Estimating duration from bitrate, this may be inaccurate"
    replies = [warn, Done(1, "")]
    assert REAL_PROBE("/tmp/v.mp3", run=lambda cmd, **kw: replies.pop(0)) == 46.8


# ── N-002(PM11700 2절): 엔진이 읽은 길이가 워커가 잰 길이와 다르면 다 들었다고 하지 않는다 ─────────────
def _rep(heard, gaps=()):
    return {"meta": {"duration_sec": heard, "natam_evaluation_status": "ok"}, "rule_scan": {"unchecked": []},
            "risk_scoring": {"items": {"A01": {}}, "evaluation_status": "ok", "transcript_gaps": list(gaps),
                             "scan_scope": {"speech": {"status": "checked", "reason": None}}}}


@pytest.fixture
def rollup(monkeypatch):
    """엔진의 축 재계산 자리. 실제 엔진과의 결합은 저장소 밖 시험이 본다(엔진은 비공개 저장소)."""
    calls = []
    monkeypatch.setitem(sys.modules, "risk_labels", types.SimpleNamespace(
        rollup=lambda s: (calls.append(list(s["transcript_gaps"])), s.update(evaluation_status="partial"))))
    return calls


@pytest.mark.parametrize("heard,start,end,reason", [(139.4, 139.4, 300.0, "transcript_truncated"), (519.5, 300.0, 519.5, "transcript_skipped"), (0, 0.0, 300.0, "transcript_truncated")])
def test_a_length_the_engine_misread_is_marked_unheard(rollup, heard, start, end, reason):
    rep = _rep(heard, [{"start": 10.0, "end": 20.0, "reason": "audio_unreadable"}])
    gap = worker.hold_length_mismatch(rep, 300.0)
    assert gap == {"start": start, "end": end, "reason": reason, "cause": "length_mismatch"}
    assert rollup == [rep["risk_scoring"]["transcript_gaps"]] and len(rollup[0]) == 2 and rep["meta"]["transcript_gaps"] == rollup[0]
    assert rep["meta"]["natam_evaluation_status"] == "partial" and rep["rule_scan"]["unchecked"] == ["speech"]
    assert rep["risk_scoring"]["scan_scope"]["speech"]["status"] == "partial"


@pytest.mark.parametrize("heard,gaps", [
    (300.0, []), (298.1, []), (301.9, []), (None, []), ("300", []), (True, []),   # 같음, 허용 오차, 기록 없음(옛 엔진), 형식 이상
    (124.0, [{"start": 124.0, "end": None, "reason": "audio_unreadable", "cause": "file_cut"}]), (124.0, [{"start": 120.0, "end": 300.0, "reason": "transcript_truncated"}]),   # 엔진이 이미 적음
])
def test_a_matching_unknown_or_already_marked_length_changes_nothing(rollup, heard, gaps):
    rep = _rep(heard, gaps); before = copy.deepcopy(rep)
    assert worker.hold_length_mismatch(rep, 300.0) is None and rep == before and rollup == []


@pytest.mark.parametrize("odd", [{"start": 124.0}, {"end": None}, {}, "124~300"])
def test_an_odd_gap_entry_neither_fails_the_job_nor_hides_the_mismatch(rollup, odd):
    rep = _rep(124.0, [odd])
    assert worker.hold_length_mismatch(rep, 300.0)["start"] == 124.0 and rep["risk_scoring"]["transcript_gaps"][0] == odd


def test_a_misread_length_never_ends_as_ok(tmp_path, monkeypatch, rollup):
    def analyze(out):
        rep, p = _report(out)
        return {**rep, **_rep(20.0)}, p
    _fake_engine(monkeypatch, analyze)
    _, res = _run(tmp_path, monkeypatch)
    assert res["status"] == "partial" and res["length_mismatch"]["end"] == 60.0 and "SAFE 로 읽지 말 것" in res["error"]
