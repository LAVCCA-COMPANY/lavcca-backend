"""
worker.py 테스트 — 분석 엔진·AWS·Supabase 는 실행하지 않는다.
S3 클라이언트와 HTTP 세션은 가짜로 바꿔 인자 검사, 업로드 순서, 상태 기록 형식만 본다.

실행:  cd "apps/worker" && python -m pytest tests -q
"""
import os
import sys
from pathlib import Path

import pytest

APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

import worker  # noqa: E402  (가벼운 import 만 한다 — 엔진은 run_job 안에서)


class FakeS3:
    def __init__(self):
        self.uploads = []
        self.downloads = []

    def upload_file(self, path, bucket, key, ExtraArgs=None):
        self.uploads.append((bucket, key, ExtraArgs["ContentType"]))

    def download_file(self, bucket, key, path):
        self.downloads.append((bucket, key))
        Path(path).write_bytes(b"video")


class FakeResp:
    status_code = 204
    text = ""

    def __init__(self, headers=None):
        self.headers = headers or {}


class FakeSession:
    def __init__(self, content_range="0-0/1"):
        self.calls = []
        self.content_range = content_range   # PATCH 응답 Content-Range(None 이면 헤더 없음)

    def request(self, method, url, json=None, timeout=None, headers=None):
        self.calls.append((method, url, json, headers))
        cr = self.content_range if method == "PATCH" else None
        return FakeResp({"Content-Range": cr} if cr else {})


def test_split_s3():
    assert worker.split_s3("s3://b/uploads/j1/a b.mp4") == ("b", "uploads/j1/a b.mp4")
    assert worker.split_s3("s3://b") == ("b", "")
    for bad in ("http://b/k", "s3:///k", "/local/path"):
        with pytest.raises(ValueError):
            worker.split_s3(bad)


def test_parse_args(tmp_path):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    a = worker.parse_args(["--job-id", "j_1-A", "--input", str(video), "--output-dir", str(tmp_path / "o")])
    assert a.input == video.resolve() and a.output_s3 is None

    a = worker.parse_args(["--job-id", "j1", "--input", "s3://b/uploads/j1/v.mp4",
                           "--output-dir", "o", "--output-s3", "s3://b/reports/j1/"])
    assert a.input == "s3://b/uploads/j1/v.mp4"     # s3 입력은 문자열 그대로(로컬 존재 검사 안 함)

    for argv in (["--job-id", "a b", "--input", str(video), "--output-dir", "o"],      # job_id 형식
                 ["--job-id", "../x", "--input", str(video), "--output-dir", "o"],
                 ["--job-id", "j1", "--input", str(tmp_path / "none.mp4"), "--output-dir", "o"],
                 ["--job-id", "j1", "--input", str(video), "--output-dir", "o", "--output-s3", "b/k"]):
        with pytest.raises(SystemExit):
            worker.parse_args(argv)


def test_download_keeps_file_name(tmp_path):
    s3 = FakeS3()
    p = worker.download_input("s3://b/uploads/j1/[ZZZ] 영상.mp4", tmp_path, s3=s3)
    assert p == tmp_path / "[ZZZ] 영상.mp4" and p.read_bytes() == b"video"
    assert s3.downloads == [("b", "uploads/j1/[ZZZ] 영상.mp4")]


def test_upload_layout(tmp_path):
    (tmp_path / "job_result.json").write_text("{}")
    (tmp_path / "report_[ZZZ] 영상.json").write_text("{}")
    (tmp_path / "FINAL_REPORT_ZZZ_영상.md").write_text("#")
    (tmp_path / "FINAL_REPORT_ZZZ_영상.pdf").write_bytes(b"%PDF")
    (tmp_path / "transcripts").mkdir()
    (tmp_path / "transcripts" / "x_raw.json").write_text("{}")
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "worker_1.log").write_text("log")
    outputs = {"json": str(tmp_path / "report_[ZZZ] 영상.json"),
               "md": str(tmp_path / "FINAL_REPORT_ZZZ_영상.md"),
               "pdf": str(tmp_path / "FINAL_REPORT_ZZZ_영상.pdf"),
               "log": str(tmp_path / "logs" / "worker_1.log")}
    s3 = FakeS3()
    n = worker.upload_outputs(tmp_path, "s3://lake/ai-output/j1", outputs, s3=s3)
    keys = [k for _, k, _ in s3.uploads]
    assert n == 5 and sorted(keys) == sorted([
        "ai-output/j1/report.pdf", "ai-output/j1/report.md", "ai-output/j1/_internal/report.json",
        "ai-output/j1/_internal/transcripts/x_raw.json", "ai-output/j1/_internal/job_result.json"])
    assert keys[-1] == "ai-output/j1/_internal/job_result.json"   # 완료 표시는 맨 마지막
    assert {b for b, _, _ in s3.uploads} == {"lake"}
    ctypes = {k: c for _, k, c in s3.uploads}
    assert ctypes["ai-output/j1/report.pdf"] == "application/pdf"
    assert ctypes["ai-output/j1/report.md"].startswith("text/markdown")


@pytest.mark.parametrize("content", ['{"type": "service_account"}', "not json", ""])
def test_google_credentials_are_dropped_not_written(monkeypatch, content):
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "/operator/path.json")
    monkeypatch.setenv("GOOGLE_CREDENTIALS_JSON", content)
    worker.drop_google_credentials()
    assert "GOOGLE_CREDENTIALS_JSON" not in worker.os.environ          # 하위 프로세스로 내용이 새지 않게
    assert worker.os.environ["GOOGLE_APPLICATION_CREDENTIALS"] == "/operator/path.json"   # 직접 준 경로는 그대로


def test_run_does_not_pass_the_service_account_key_on(tmp_path, monkeypatch):
    for k in ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "GOOGLE_APPLICATION_CREDENTIALS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GOOGLE_CREDENTIALS_JSON", '{"type": "service_account"}')   # _run 은 이 값을 미리 지우므로 main 을 직접 부른다
    seen = []

    def report(out):
        seen.append([k for k in ("GOOGLE_CREDENTIALS_JSON", "GOOGLE_APPLICATION_CREDENTIALS") if k in worker.os.environ])
        return _report(out, adjudicated=[{"is_controversy": False}])
    _fake_engine(monkeypatch, report)
    (tmp_path / "v.mp4").write_bytes(b"x")
    code = worker.main(["--job-id", "j1", "--input", str(tmp_path / "v.mp4"), "--output-dir", str(tmp_path / "out"),
                        "--no-copyright"])
    assert (code, seen) == (0, [[]])


def test_job_status_disabled_without_env(monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    st = worker.JobStatus.from_env()
    st.session = FakeSession()
    st.update("j1", status="running")
    assert not st.enabled and st.session.calls == []


def test_job_status_requests():
    sess = FakeSession()
    st = worker.JobStatus("https://x.supabase.co/", "k", session=sess)
    st.update("j1", status="ok", llm_cost_usd=0.2)
    st.add_steps("j1", [{"name": "analyze", "sec": 1.0, "maxrss_mb": None}])
    st.add_steps("j1", [])                        # 빈 목록은 호출 안 함
    (m1, u1, b1, h1), (m2, u2, b2, _) = sess.calls
    assert (m1, u1, b1) == ("PATCH", "https://x.supabase.co/rest/v1/jobs?id=eq.j1",
                            {"status": "ok", "llm_cost_usd": 0.2})
    assert h1["Authorization"] == "Bearer k"
    assert (m2, u2) == ("POST", "https://x.supabase.co/rest/v1/job_steps")
    assert b2 == [{"name": "analyze", "sec": 1.0, "maxrss_mb": None, "job_id": "j1"}]



@pytest.mark.parametrize("key, bearer", [("sb_secret_TEST", None), ("eyJ.legacy.test", "Bearer eyJ.legacy.test")])
def test_job_status_auth_headers(key, bearer):
    sess = FakeSession()
    st = worker.JobStatus("https://x.supabase.co", key, session=sess)
    st.update("j1", status="running")
    st.add_steps("j1", [{"name": "download", "sec": 1.0, "maxrss_mb": 10.0}])
    assert len(sess.calls) == 2
    for *_, h in sess.calls:
        assert h["apikey"] == key and h.get("Authorization") == bearer


def test_job_status_rejects_publishable_key(capsys):
    sess = FakeSession()
    st = worker.JobStatus("https://x.supabase.co", "sb_publishable_TEST", session=sess)
    st.update("j1", status="running")
    assert not st.enabled and sess.calls == []
    assert "sb_publishable_TEST" not in capsys.readouterr().out


def test_job_status_http_error_only_warns(capsys):
    class Resp401:
        status_code = 401
        text = '{"message":"Invalid API key"}'

    class Sess(FakeSession):
        def request(self, *a, **k):
            super().request(*a, **k)
            return Resp401()

    st = worker.JobStatus("https://x.supabase.co", "sb_secret_TEST", session=Sess())
    st.update("j1", status="ok")                 # 상태 기록 실패는 작업을 멈추지 않는다
    out = capsys.readouterr().out
    assert "HTTP 401" in out and "sb_secret_TEST" not in out


# ── 상태 기록 관측성: 0행 갱신, 부분 설정, 실패 집계 ─────────────────────
@pytest.mark.parametrize("cr, n", [("0-0/1", 1), ("*/0", 0), ("0-2/*", 3), ("*/*", 0),
                                   (None, None), ("", None), ("bogus", None), ("a-b/*", None)])
def test_affected_rows(cr, n):
    assert worker.affected_rows(cr) == n


@pytest.mark.parametrize("cr, errors, warn", [
    ("0-0/1", 0, None),                     # 정상 갱신
    ("*/0", 1, "실행 세대 불일치"),                  # jobs 행 없음 → 실패로 센다
    (None, 1, "갱신 행 수 확인 불가"),         # 헤더 누락 → 확인 불가 경고만
])
def test_job_status_patch_rows(cr, errors, warn, capsys):
    sess = FakeSession(content_range=cr)
    st = worker.JobStatus("https://x.supabase.co", "sb_secret_TEST", session=sess)
    st.update("j1", status="running")
    assert "count=exact" in sess.calls[0][3]["Prefer"]
    out = capsys.readouterr().out
    assert st.error_count() == errors
    assert (warn in out) if warn else out == ""
    assert "sb_secret_TEST" not in out


@pytest.mark.parametrize("env, missing", [({"SUPABASE_URL": "https://x.supabase.co"}, "SUPABASE_SERVICE_ROLE_KEY"),
                                          ({"SUPABASE_SERVICE_ROLE_KEY": "sb_secret_TEST"}, "SUPABASE_URL")])
def test_job_status_partial_config_warns(env, missing, monkeypatch, capsys):
    for k in ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    st = worker.JobStatus.from_env()
    out = capsys.readouterr().out
    assert missing in out and "sb_secret_TEST" not in out
    assert not st.enabled and st.error_count() is None      # 꺼짐(None) ≠ 실패 0회


def test_job_status_exception_hides_message(capsys):
    class Boom(FakeSession):
        def request(self, *a, **k):
            raise ConnectionError("https://x.supabase.co apikey=sb_secret_TEST")

    st = worker.JobStatus("https://x.supabase.co", "sb_secret_TEST", session=Boom())
    st.update("j1", status="ok")
    st.add_steps("j1", [{"name": "x"}])
    out = capsys.readouterr().out
    assert st.error_count() == 2 and "ConnectionError" in out and "sb_secret_TEST" not in out

# ── retry_later (Gemini 일시 장애) ──────────────────────────────────────
class TransientAPIError(RuntimeError):
    """엔진(mvp_ver_1_9_2)의 같은 이름 예외 흉내 — worker 는 retry_after 속성으로 판정한다."""

    def __init__(self, msg, retry_after=None):
        super().__init__(msg)
        self.retry_after = retry_after


def test_transient_error():
    assert worker.transient_error(TransientAPIError("x", 30.0)) == (True, 30.0)
    assert worker.transient_error(RuntimeError("503 UNAVAILABLE")) == (False, None)   # 문자열만으로는 판정 안 함
    errors = pytest.importorskip("google.genai.errors")
    body = {"error": {"code": 0, "message": "m", "status": "S"}}
    assert worker.transient_error(errors.ClientError(429, body))[0]
    assert worker.transient_error(errors.ServerError(503, body))[0]
    assert not worker.transient_error(errors.ClientError(400, body))[0]   # 잘못된 요청·키 → failed


@pytest.mark.parametrize("rows,count,want", [([], 2, ["Tier2 판정 보류 2건"]), ([{"adjudication": "unverified"}], 3, ["Tier2 판정 보류 3건"]),
                                             ([{"adjudication": "unverified"}], 1, ["Tier2 판정 보류 1건"]), ([], 0, []), ([], None, [])])
def test_sentences_never_put_to_tier2_count_as_held(rows, count, want):   # PM 95차 C45: 한도를 넘어 묻지 못한 문장은 tier2_hold 에만 있다
    report = {"meta": {"natam_evaluation_status": "ok"}, "two_tier": {"adjudicated": rows}, "risk_scoring": {"tier2_hold": {"count": count}}}
    assert worker.quality_issues(report)[2] == want


def test_quality_issues():
    report = {"meta": {"natam_evaluation_status": "ok"},
              "two_tier": {"adjudicated": [{"adjudication": "unverified"}, {"is_controversy": True}]}}
    summary, retry, fail = worker.quality_issues(report)
    assert summary == {"natam_evaluation_status": "ok", "tier2_unverified": 1, "tier2_transient": 0, "tier2_rejected_held": 0,
                       "tier2_budget_held": 0, "llm_budget_exceeded": [], "llm_result_unknown": []}
    assert retry == [] and fail == ["Tier2 판정 보류 1건"]

    report = {"meta": {"natam_evaluation_status": "ok"},
              "two_tier": {"adjudicated": [{"adjudication": "unverified", "transient": True}]}}
    summary, retry, fail = worker.quality_issues(report)
    assert summary["tier2_transient"] == 1 and retry == ["Tier2 일시 장애 1건"] and fail == []

    # 영구 실패가 섞이면 일시 장애가 있어도 재시도하지 않는다
    report = {"meta": {"natam_evaluation_status": "failed", "natam_transient": True},
              "two_tier": {"adjudicated": [{"adjudication": "unverified"}]}}
    _, retry, fail = worker.quality_issues(report)
    assert retry == []
    assert any("NATAM" in s for s in fail) and any("Tier2" in s for s in fail)

    report = {"meta": {"natam_evaluation_status": "failed"}, "two_tier": {"adjudicated": []}}
    assert worker.quality_issues(report)[1] == []
    assert worker.quality_issues(report)[2] == ["NATAM 평가 실패(전 항목 미판정)"]
    assert worker.quality_issues({"meta": {"natam_evaluation_status": "coarse"}})[1] == []


def _fake_engine(monkeypatch, analyze):
    """run_job 이 import 하는 mvp_ver_1_9_3 을 가짜로 — 분석 대신 analyze(out_dir) 결과를 쓴다."""
    import types

    def analyze_only(system, video, on_video_ready=None, transcript_dir=None):
        return analyze(Path(system.report_dir))

    def finalize_reports(report, json_path, copyright_results, include_copyright, report_dir):
        md, pdf = Path(report_dir) / "FINAL.md", Path(report_dir) / "FINAL.pdf"
        md.write_text("#")
        pdf.write_bytes(b"%PDF")
        return str(md), str(pdf)

    class System:
        def __init__(self, report_dir):
            self.report_dir = report_dir
            self.cost = types.SimpleNamespace(summary=lambda: {"est_usd": 0.01})

    fake = types.SimpleNamespace(mvp=types.SimpleNamespace(CrisisConsultantSystem=System),
                                 run_logging=None, CopyrightRunner=None,
                                 analyze_only=analyze_only, finalize_reports=finalize_reports)
    monkeypatch.setitem(sys.modules, "mvp_ver_1_9_3", fake)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")   # worker.require_env 통과용(가짜 엔진)


def _report(out, natam="ok", adjudicated=(), natam_transient=False):
    p = out / "report_x.json"
    p.write_text("{}")
    return {"meta": {"natam_evaluation_status": natam, "natam_transient": natam_transient},
            "two_tier": {"adjudicated": list(adjudicated)}}, str(p)


def _run(tmp_path, monkeypatch, *extra):
    for k in ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "GOOGLE_CREDENTIALS_JSON"):
        monkeypatch.delenv(k, raising=False)
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    out = tmp_path / "out"
    code = worker.main(["--job-id", "j1", "--input", str(video), "--output-dir", str(out), "--no-copyright",
                        *extra])
    import json
    return code, json.loads((out / "job_result.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("system,want", [
    ({}, 0.01), ({"client": {"lavcca_unknown_events": []}}, 0.01), ({"client": {"lavcca_unknown_events": ["x"]}}, None),   # 증거 없는 옛 엔진
    ({"ev": {"required": {"risk": {"answered": 3, "unknown": 0}}, "optional": {}}}, 0.01),
    ({"ev": {"required": {"risk": {"answered": 3, "unknown": 1}}, "optional": {}}}, None),
    ({"ev": {"required": {}, "optional": {"case_summary": {"unknown": 2}}}}, None),
    ({"ev": {"required": None, "optional": {}}}, None), ({"ev": None}, None)])   # 증거를 못 읽으면 0 이 아니라 모름
def test_unknown_billing_settles_reserved_llm_share(tmp_path, monkeypatch, system, want):
    import types
    _fake_engine(monkeypatch, lambda out: _report(out, adjudicated=[{"is_controversy": False}]))
    S = sys.modules["mvp_ver_1_9_3"].mvp.CrisisConsultantSystem
    if "client" in system:
        monkeypatch.setattr(S, "client", types.SimpleNamespace(**system["client"]), raising=False)
    if "ev" in system:
        monkeypatch.setattr(S, "call_evidence", lambda self: system["ev"], raising=False)
    code, r = _run(tmp_path, monkeypatch)
    assert (code, r["status"]) == (0, "ok") and r["llm_cost"]["est_usd"] == 0.01   # 분석 결과·추정액은 그대로
    assert worker.settle_llm_usd(r) == want


def test_lost_answer_failure_and_engine_not_started():
    assert worker.settle_llm_usd({"error": worker.RESULT_UNKNOWN + ": x", "llm_cost": {"est_usd": 0.2}}) is None
    assert worker.settle_llm_usd({"error": "VIDEO_TOO_LONG", "llm_cost": {"est_usd": 0.0}}) == 0.0
    assert worker.settle_llm_usd({}) is None


@pytest.mark.parametrize("now,price,est,want", [
    ("2026-12-31T14:59:59+00:00", 0.00075, 0.2, 0.2), ("2026-12-31T15:00:00+00:00", 0.00075, 0.2, None),   # KST 새해 0시부터
    ("2027-03-01T00:00:00+00:00", 0.0015, 0.2, 0.2), ("2027-03-01T00:00:00+00:00", None, 0.2, 0.2),         # 새 단가, 단가 기록 없음
    ("2027-03-01T00:00:00+00:00", 0.00075, 0.0, 0.0),                                                       # 부른 것이 없으면 그대로 0
])
def test_an_old_price_is_not_settled_in_2027(monkeypatch, now, price, est, want):
    monkeypatch.setattr(worker, "_now", lambda: now)
    assert worker.settle_llm_usd({"llm_cost": {"est_usd": est, "price_per_1k": {"in": price, "out": 1}}}) == want


def test_run_ok(tmp_path, monkeypatch):
    _fake_engine(monkeypatch, lambda out: _report(out, adjudicated=[{"is_controversy": False}]))
    code, res = _run(tmp_path, monkeypatch)
    assert res["quality"].pop("axis_completeness") == {}   # C-12: 축 정보 없는 결과(별도 줄 — #144 의 같은 단언 변경과 겹치지 않게)

    assert (code, res["status"]) == (0, "ok")
    assert res["quality"] == {"natam_evaluation_status": "ok", "tier2_unverified": 0, "tier2_transient": 0, "tier2_rejected_held": 0,
                                 "tier2_budget_held": 0, "llm_budget_exceeded": [], "llm_result_unknown": []}
    assert res["status_write_errors"] is None                     # 기록 꺼짐


@pytest.mark.parametrize("value", [None, "", "aws", "AWS", "on"])
def test_paid_aws_transcribe_stays_off_whatever_the_deployment_says(tmp_path, monkeypatch, value):
    """설정이 빠졌거나 틀려도, 엔진이 읽기 전에 워커가 끈다(PM 89차)."""
    seen = []
    monkeypatch.setenv("TRANSCRIBE_FALLBACK", value or "")
    if value is None:
        monkeypatch.delenv("TRANSCRIBE_FALLBACK")
    _fake_engine(monkeypatch, lambda out: seen.append(os.environ.get("TRANSCRIBE_FALLBACK")) or _report(out))
    assert _run(tmp_path, monkeypatch)[1]["status"] == "ok" and seen == ["off"]


@pytest.mark.parametrize("value", [0, 3])
def test_refine_failure_count_is_recorded_without_changing_the_outcome(value):
    quality, retry, fail = worker.quality_issues({"meta": {"natam_evaluation_status": "ok", "refine_failed_segments": value}})
    assert (quality["refine_failed_segments"], retry, fail) == (value, [], [])


@pytest.mark.parametrize("meta", [{}, {"refine_failed_segments": None}, {"refine_failed_segments": "3"},
                                  {"refine_failed_segments": -1}, {"refine_failed_segments": 1.5},
                                  {"refine_failed_segments": True}, {"refine_failed_segments": [1]}])
def test_missing_or_broken_refine_failure_count_is_left_out(meta):
    quality, retry, fail = worker.quality_issues({"meta": {"natam_evaluation_status": "ok", **meta}})
    assert "refine_failed_segments" not in quality and (retry, fail) == ([], [])


def test_run_records_status_write_errors(tmp_path, monkeypatch, capsys):
    _fake_engine(monkeypatch, lambda out: _report(out, adjudicated=[{"is_controversy": False}]))
    sess = FakeSession(content_range="*/0")                   # jobs 행이 없는 수동 실행 흉내
    monkeypatch.setattr(worker.JobStatus, "from_env",
                        classmethod(lambda cls: cls("https://x.supabase.co", "sb_secret_TEST", session=sess)))
    uploads = []
    monkeypatch.setattr(worker, "upload_outputs",
                        lambda out_dir, uri, outputs, s3=None, only=None: uploads.append(only) or 1)
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    out = tmp_path / "out"
    code = worker.main(["--job-id", "j1", "--input", str(video), "--output-dir", str(out), "--no-copyright",
                        "--output-s3", "s3://b/ai-output/j1/"])
    raw = (out / "job_result.json").read_text(encoding="utf-8")
    import json
    res = json.loads(raw)
    assert code == 0 and res["status"] == "ok"                  # 기록 실패는 분석 결과를 바꾸지 않는다
    assert res["status_write_errors"] == 2                      # running·최종 PATCH 둘 다 0행
    assert [m for m, *_ in sess.calls] == ["PATCH", "POST", "PATCH"]
    assert uploads == [None, {"job_result.json"}]               # 최종 실패 뒤 job_result.json 만 재업로드
    assert "sb_secret_TEST" not in raw and "sb_secret_TEST" not in capsys.readouterr().out


def test_run_retry_later_on_unbilled_transient_error(tmp_path, monkeypatch):
    def analyze(out):
        raise TransientAPIError("Gemini 전사 일시 장애: 429 RESOURCE_EXHAUSTED lavcca-proxy: LLM_BUDGET_BUSY", 42.0)
    _fake_engine(monkeypatch, analyze)
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"], res["retry_after_sec"]) == (75, "retry_later", 42.0)
    assert "429" in res["error"]


@pytest.mark.parametrize("name,msg", [("NoSpeechError", "말소리를 찾지 못함(전사 0구간) — 분석할 발화 없음"),
                                      ("NoAudioError", "오디오 트랙 없음 — 소리가 없는 영상은 분석할 수 없음")])
def test_run_no_speech_no_audio_is_failed_not_retried(tmp_path, monkeypatch, name, msg):
    """ai #27 의 입력 오류(ValueError 하위) → failed, 재시도 없음, 리포트 없음. 오류 앞머리는 4d 분류(C-1)가 읽는다."""
    err = type(name, (ValueError,), {})
    def analyze(out):
        raise err(msg)
    _fake_engine(monkeypatch, analyze)
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"]) == (1, "failed") and "retry_after_sec" not in res
    assert res["error"] == f"{name}: {msg}"
    assert not res["outputs"].get("pdf")


def test_run_failed_on_permanent_gap(tmp_path, monkeypatch):
    _fake_engine(monkeypatch, lambda out: _report(out, natam="failed",
                                                  adjudicated=[{"adjudication": "unverified"}]))
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"]) == (1, "failed")
    assert "판정 누락" in res["error"] and "retry_after_sec" not in res
    assert res["outputs"]["pdf"]                 # 리포트는 남긴다(로그·디버깅용)


def test_run_transient_gap_is_not_rerun(tmp_path, monkeypatch):
    _fake_engine(monkeypatch, lambda out: _report(
        out, natam="failed", natam_transient=True,
        adjudicated=[{"adjudication": "unverified", "transient": True}]))
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"]) == (1, "failed") and "retry_after_sec" not in res   # PM 60차: 미과금을 입증하지 못하면 재실행 없음
    assert res["error"].startswith("LLM_RESULT_UNKNOWN: 전 항목 미판정") and "일시 장애" in res["error"]


# ── P0(12/6): ai risk-labels/v2.3 의 partial(축 일부 미검사·판정 불가)이 깨끗한 ok 로 끝나지 않는다 ──
def _partial_report(out, transient, failed_axes):
    p = out / "report_x.json"
    p.write_text("{}")
    return {"meta": {"natam_evaluation_status": "partial", "natam_transient": transient,
                     "natam_failed_axes": failed_axes},
            "two_tier": {"adjudicated": []}}, str(p)


def test_quality_issues_partial_axis():
    meta = {"natam_evaluation_status": "partial", "natam_transient": True, "natam_failed_axes": ["B"]}
    _, retry, fail = worker.quality_issues({"meta": meta})
    assert retry and "B" in retry[0] and fail == []
    meta = {"natam_evaluation_status": "partial", "natam_transient": False, "natam_failed_axes": ["C"]}
    assert worker.quality_issues({"meta": meta})[1:] == ([], [])   # 영구 미검사는 재시도 안 함 → partial


def test_run_partial_transient_axis_without_valid_judgment_is_failed(tmp_path, monkeypatch):
    _fake_engine(monkeypatch, lambda out: _partial_report(out, True, ["B"]))
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"]) == (1, "failed")
    assert res["error"].startswith("LLM_RESULT_UNKNOWN: ") and "B" in res["error"] and "SAFE" in res["error"]


@pytest.mark.parametrize("failed_axes", [["C"], []])   # 영구 축 미검사 / UNCERTAIN 항목만
def test_run_partial_evaluation_is_not_plain_ok(tmp_path, monkeypatch, failed_axes):
    _fake_engine(monkeypatch, lambda out: _partial_report(out, False, failed_axes))
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"]) == (0, "partial")       # 리포트는 내려받을 수 있지만 ok 는 아님
    assert "일부 미검사" in res["error"]
    assert res["quality"]["natam_evaluation_status"] == "partial"


# ── C-12(PM 2026-12-18): 축별 검사 완전성 — 상태는 그대로, 기록 전용 축만 빈 경우 표기만 나눈다 ──
def _axes_report(out, axes, failed_axes=(), where="risk_scoring"):
    p = out / "report_x.json"
    p.write_text("{}")
    return {"meta": {"natam_evaluation_status": "partial", "natam_transient": False, "natam_failed_axes": list(failed_axes)},
            where: {"axes": axes}, "two_tier": {"adjudicated": []}}, str(p)


_A = {"level": "SAFE", "incomplete": False, "incomplete_items": [], "record_only": False}
_C_GAP = {"level": "ALERT", "incomplete": True, "incomplete_items": ["C01"], "record_only": True}   # B2(346fef1c) 모양


@pytest.mark.parametrize("where", ["risk_scoring", "natam_risk"])
def test_record_only_gap_is_partial_with_record_only_code(tmp_path, monkeypatch, where):
    _fake_engine(monkeypatch, lambda out: _axes_report(out, {"A": _A, "B": _A, "C": _C_GAP}, where=where))
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"]) == (0, "partial")                       # ok 로 바꾸지 않는다
    assert res["error"].startswith("PARTIAL_RECORD_ONLY: ") and "C01" in res["error"] and "SAFE 로 읽지 말 것" in res["error"]
    assert res["quality"]["axis_completeness"] == {
        "A": {"complete": True, "record_only": False, "incomplete_items": []},
        "B": {"complete": True, "record_only": False, "incomplete_items": []},
        "C": {"complete": False, "record_only": True, "incomplete_items": ["C01"]}}


@pytest.mark.parametrize("axes,failed", [
    ({"A": dict(_A, incomplete=True, incomplete_items=["A03"]), "C": _C_GAP}, ()),   # 최종 등급 축도 빔
    ({"A": _A, "C": _C_GAP}, ("C",)),                                                 # 축 판정 실패
    ({}, ()),                                                                         # 옛 엔진: 축 정보 없음
])
def test_other_partials_keep_old_text(tmp_path, monkeypatch, axes, failed):
    _fake_engine(monkeypatch, lambda out: _axes_report(out, axes, failed))
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"]) == (0, "partial") and res["error"].startswith("NATAM 일부 미검사")


def test_complete_axes_stay_ok_and_record_completeness(tmp_path, monkeypatch):
    def rep(out):
        r, p = _axes_report(out, {"A": _A, "C": dict(_C_GAP, incomplete=False, incomplete_items=[])})
        r["meta"]["natam_evaluation_status"] = "ok"
        return r, p
    _fake_engine(monkeypatch, rep)
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"], res.get("error")) == (0, "ok", None)
    assert all(v["complete"] for v in res["quality"]["axis_completeness"].values())


def test_run_failed_on_other_error(tmp_path, monkeypatch):
    def analyze(out):
        raise RuntimeError("Gemini 전사 실패: 400 INVALID_ARGUMENT")
    _fake_engine(monkeypatch, analyze)
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"]) == (1, "failed") and "retry_after_sec" not in res


def test_scope_transcribe_prefix(monkeypatch):
    monkeypatch.delenv("AWS_TRANSCRIBE_S3", raising=False)
    assert worker.scope_transcribe_prefix("J1") == ""
    monkeypatch.setenv("AWS_TRANSCRIBE_S3", "s3://up/transcribe-tmp/")
    assert worker.scope_transcribe_prefix("J1") == "s3://up/transcribe-tmp/J1/"
    assert os.environ["AWS_TRANSCRIBE_S3"] == "s3://up/transcribe-tmp/J1/"


def test_require_env(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "  ")
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        worker.require_env(worker.REQUIRED_ENV)
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    worker.require_env(worker.REQUIRED_ENV)


# ── 제한 시간·중지 신호 ────────────────────────────────────────────────
def test_sigterm_before_engine_start_can_be_rerun(tmp_path, monkeypatch):
    import signal
    _fake_engine(monkeypatch, lambda out: pytest.fail("엔진이 시작됐음"))
    monkeypatch.setattr(worker, "probe_duration", lambda *a, **k: signal.raise_signal(signal.SIGTERM))
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"]) == (75, "retry_later")


def test_run_interrupted_by_sigterm(tmp_path, monkeypatch, capsys):
    import signal

    def analyze(out):
        signal.raise_signal(signal.SIGTERM)       # ECS 중지·Spot 회수
        raise AssertionError("SIGTERM 뒤에도 계속 돌았음")
    _fake_engine(monkeypatch, analyze)
    before = signal.getsignal(signal.SIGTERM)
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"]) == (1, "failed") and res["error"].startswith("태스크 중지 요청(SIGTERM)")   # PM 61차: 과금 여부 모름
    assert "→ retry_later" not in capsys.readouterr().out   # 실패로 끝났는데 RetryLater 알람이 울리지 않는다
    assert worker._last_deadline.interrupted
    assert signal.getsignal(signal.SIGTERM) == before      # 처리기는 원래대로
    assert worker._last_deadline._hard.finished.is_set()    # 강제 종료 타이머 취소


def test_interrupt_not_swallowed_by_engine(tmp_path, monkeypatch):
    def analyze(out):
        try:
            raise worker.WorkerInterrupted("failed", "제한 시간 1초 초과")
        except Exception:                          # 엔진의 흔한 넓은 except 에 안 잡혀야 한다
            raise AssertionError("삼켜짐")
    _fake_engine(monkeypatch, analyze)
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"], res["error"]) == (1, "failed", "제한 시간 1초 초과")


@pytest.mark.skipif(not hasattr(__import__("signal"), "SIGALRM"), reason="SIGALRM 은 Linux/macOS 만")
def test_run_times_out(tmp_path, monkeypatch):
    import time

    def analyze(out):
        time.sleep(10)
    _fake_engine(monkeypatch, analyze)
    t = time.time()
    code, res = _run(tmp_path, monkeypatch, "--timeout-sec", "1")
    assert time.time() - t < 5
    assert (code, res["status"]) == (1, "failed") and "제한 시간 1초" in res["error"]


def test_timeout_arg(tmp_path, monkeypatch):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    base = ["--job-id", "j1", "--input", str(video), "--output-dir", "o"]
    monkeypatch.setenv("WORKER_TIMEOUT_SEC", "120")
    assert worker.parse_args(base).timeout_sec == 120
    assert worker.parse_args(base + ["--timeout-sec", "0"]).timeout_sec == 0     # 끔
    with pytest.raises(SystemExit):
        worker.parse_args(base + ["--timeout-sec", "-1"])



def test_worker_attempt_patch_requires_matching_running_generation():
    sess = FakeSession(content_range="0-0/1")
    st = worker.JobStatus("https://x.supabase.co", "sb_secret_TEST", session=sess)
    assert st.update("j1", attempt_id="0b7f2a3e-1111-4c1a-9d2e-00000000000a", status="ok") is True
    method, url, body, _ = sess.calls[0]
    assert method == "PATCH" and url.endswith("jobs?id=eq.j1&status=eq.running&attempt_id=eq.0b7f2a3e-1111-4c1a-9d2e-00000000000a")
    assert body == {"status": "ok"}


def test_worker_stale_attempt_fails_closed(capsys):
    sess = FakeSession(content_range="*/0")
    st = worker.JobStatus("https://x.supabase.co", "sb_secret_TEST", session=sess)
    assert st.update("j1", attempt_id="0b7f2a3e-1111-4c1a-9d2e-00000000000a", status="ok") is False
    assert st.error_count() == 1
    assert "실행 세대 불일치" in capsys.readouterr().out


@pytest.mark.parametrize("claim,has_status", [
    (None, True), ("0b7f2a3e-1111-4c1a-9d2e-00000000000a", False),
])
def test_cloud_worker_requires_claim_and_supabase(monkeypatch, tmp_path, claim, has_status):
    # 분석 엔진을 import하기 전에 fail-closed.
    video = "s3://uploads/jobs/j1/a.mp4"
    out = tmp_path / "out"
    monkeypatch.setattr(worker.JobStatus, "from_env", classmethod(
        lambda cls: cls("https://x.supabase.co" if has_status else "",
                        "sb_secret_TEST" if has_status else "", session=FakeSession())))
    args = ["--job-id", "j1", "--input", video, "--output-dir", str(out)]
    if claim:
        args.extend(["--attempt-id", claim])
    assert worker.main(args) == 1
    assert not (out / "job_result.json").exists()


def test_genre_passed_to_engine_only_when_given(tmp_path, monkeypatch):
    _fake_engine(monkeypatch, lambda out: _report(out, adjudicated=[{"is_controversy": False}]))
    fake, seen = sys.modules["mvp_ver_1_9_3"], []
    real = fake.analyze_only
    fake.analyze_only = lambda system, video, **kw: seen.append(kw.get("genre", "없음")) or real(
        system, video, **{k: v for k, v in kw.items() if k != "genre"})
    code, res = _run(tmp_path, monkeypatch, "--genre", "G08")
    assert (code, res["status"], res["genre_requested"]) == (0, "ok", "G08")
    _run(tmp_path, monkeypatch)
    _run(tmp_path, monkeypatch, "--genre", "auto")   # 사용자가 'AI 자동 선택'을 고름 — 엔진에 auto 를 명시로 넘긴다
    assert seen == ["G08", "없음", "auto"]   # 안 골랐으면 인자를 넘기지 않는다(장르 인자 없는 옛 엔진도 동작)
    video = tmp_path / "v.mp4"
    for bad in ("G21", "off", "g08"):
        with pytest.raises(SystemExit):
            worker.parse_args(["--job-id", "j1", "--input", str(video), "--output-dir", "o", "--genre", bad])


# ── 엔진 v2.3.5(E2) 예산 소진(Proxy 403 LLM_BUDGET_EXCEEDED) — PM 2026-12-15 결정 ─────────────────
EVT = [{"stage": "tier2", "scope": "risk_reserved", "model": "gemini-3.8-flash"}]
# ── C15 교차 검수(PM89, main 이식 PM90 AP-09): 상태 판정 결함 재현. W1 은 main 의 all_lost 로 이미 반영 → 회귀 시험만 ──
def test_w1_budget_with_natam_failed_transient_is_failed(tmp_path, monkeypatch):
    """필수 판정 전부 실패는 일시 장애 표시가 있어도 failed(예산 분기)."""
    _fake_engine(monkeypatch, lambda out: _budget_report(out, natam="failed", natam_transient=True, adjudicated=(),
                                                          events=[{"stage": "risk", "scope": "job_cap"}]))
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"]) == (1, "failed") and res["error"].startswith("LLM_BUDGET_EXCEEDED: ")
    assert "retry_after_sec" not in res


def test_w1_result_unknown_with_natam_failed_transient_is_failed(tmp_path, monkeypatch):
    def analyze(out):
        rep, p = _report(out, natam="failed", natam_transient=True)
        rep["meta"]["llm_result_unknown"] = UNK
        return rep, p
    _fake_engine(monkeypatch, analyze)
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"]) == (1, "failed") and res["error"].startswith("LLM_RESULT_UNKNOWN: ")


@pytest.mark.parametrize("natam", [None, "", "coarse", "OK"])
def test_w2_unknown_natam_status_is_never_ok(tmp_path, monkeypatch, natam):
    """완전성을 알 수 없는 결과는 ok 가 아니다: failed(PM AP-10a). 이전: ok."""
    _fake_engine(monkeypatch, lambda out: _report(out, natam=natam, adjudicated=[{"is_controversy": False}]))
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"]) == (1, "failed") and "NATAM 상태 미기록·알 수 없음" in res["error"], res


def test_w4_budget_hold_marked_transient_does_not_hide_a_permanent_gap():
    """예산 보류에 transient 가 같이 붙어도 두 번 세지 않는다. 이전: 영구 실패 1건이 0건으로 상쇄."""
    report = {"meta": {"natam_evaluation_status": "ok"},
              "two_tier": {"adjudicated": [dict(HELD, transient=True), {"adjudication": "unverified"}]}}
    summary, retry, fail = worker.quality_issues(report)
    assert (summary["tier2_budget_held"], summary["tier2_transient"]) == (1, 0)
    assert retry == [] and fail == ["Tier2 판정 보류 1건"]


def test_w5_broken_cost_summary_still_writes_the_result(tmp_path, monkeypatch):
    _fake_engine(monkeypatch, lambda out: _report(out, adjudicated=[{"is_controversy": False}]))
    fake = sys.modules["mvp_ver_1_9_3"]
    base = fake.mvp.CrisisConsultantSystem

    class Broken(base):
        def __init__(self, report_dir):
            super().__init__(report_dir)
            self.cost.summary = lambda: (_ for _ in ()).throw(KeyError("est"))
    monkeypatch.setattr(fake.mvp, "CrisisConsultantSystem", Broken)
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"]) == (0, "ok") and res["llm_cost"] == {"est_usd": None, "note": "비용 요약 실패: KeyError"}


def test_w6_status_write_retry_follows_d4_and_genai_keeps_500():
    # PM AP-10c: 기존 승인 정책 우선. 상태 기록 재시도 = P3-6 D4(500 없음), genai 일시 장애 판정 = PM 60차 표(500 포함)
    assert worker.STATUS_TRANSIENT_HTTP == frozenset({429, 502, 503, 504})
    assert worker.TRANSIENT_HTTP == frozenset({429, 500, 502, 503, 504})


HELD = {"adjudication": "unverified", "transient": False, "hold_reason": "budget_exceeded"}


def _budget_report(out, natam="ok", adjudicated=(HELD,), events=EVT, failed_axes=(), natam_transient=False):
    rep, p = _report(out, natam=natam, adjudicated=adjudicated, natam_transient=natam_transient)
    rep["meta"].update(llm_budget_exceeded=list(events), natam_failed_axes=list(failed_axes))
    return rep, p


# ── G-05(PM 58차): Tier2 보류가 유효한 다른 판정을 버리지 않는다 ─────────────────
PERM = {"adjudication": "unverified", "transient": False, "hold_reason": None}
TRANS = {"adjudication": "unverified", "transient": True}
REJ = {"adjudication": "label_rejected", "label_record": "unknown_label", "is_controversy": True, "severity": "DANGER"}
UNKNOWN_EVT = [{"stage": "tier2", "reason": "UPSTREAM_ERROR", "model": "gemini-3.8-flash"}]


def _judged(**levels):
    """항목 → 등급. None = 미검사, "UNKNOWN" = 보류만 남음. 저작권 항목 B03 은 탐지기 결과로 적는다."""
    def item(code, lv):
        if lv is None:
            return {"status": "NOT_CHECKED", "status_reason": "evaluation_failed", "level": "UNKNOWN"}
        return {"status": "CHECKED", "status_reason": "copyright_detector" if code == "B03" else None, "level": lv,
                "hold_count": 1 if lv == "UNKNOWN" else 0}
    return {"items": {k: item(k, v) for k, v in levels.items()}}


def _partly_seen(level, code="B01"):
    """일부 구간을 못 본 항목 하나와 미검사 항목만 있는 결과. 확정 히트가 있으면 CARE 이상, 없으면 엔진이 UNKNOWN 으로 적는다."""
    s = _judged(A01=None, **{code: None})
    s["items"][code] = {"status": "UNCERTAIN", "status_reason": "evaluation_failed", "level": level, "hit_count": int(level != "UNKNOWN")}
    return s


def _held_run(tmp_path, monkeypatch, adjudicated, scoring, natam="ok", **meta):
    def analyze(out):
        rep, p = _report(out, natam=natam, adjudicated=adjudicated)
        rep["risk_scoring"] = scoring
        rep["meta"].update(meta)
        return rep, p
    _fake_engine(monkeypatch, analyze)
    return _run(tmp_path, monkeypatch)


@pytest.mark.parametrize("name,adjudicated,scoring,natam,meta,want", [
    ("정상 완료, 위험 없음", [], _judged(A01="SAFE", B01="SAFE"), "ok", {}, (0, "ok", None)),
    ("보류 + 위험 없음", [PERM], _judged(A01="SAFE", B01="SAFE"), "ok", {}, (0, "partial", "Tier2 판정 보류: Tier2 판정 보류 1건")),
    ("보류 + 위험 있음", [PERM, {"is_controversy": True}], _judged(A01="DANGER"), "ok", {}, (0, "partial", "Tier2 판정 보류: ")),
    ("보류 + 일시 장애", [PERM, TRANS], _judged(A01="SAFE"), "ok", {}, (0, "partial", "Tier2 판정 보류: Tier2 일시 장애 1건, Tier2 판정 보류 1건")),
    ("일시 장애만", [TRANS], _judged(A01="SAFE"), "ok", {}, (0, "partial", "Tier2 판정 보류: Tier2 일시 장애 1건")),   # PM 60차: 재실행 없이 결과를 남긴다
    ("일시 장애만 + 0건", [TRANS], _judged(A01=None, B01=None), "partial", {}, (1, "failed", "LLM_RESULT_UNKNOWN: ")),
    ("축 일시 장애만", [], _judged(A01="SAFE", B01=None), "partial", {"natam_failed_axes": ["B"], "natam_transient": True},
     (0, "partial", "NATAM 일부 미검사: B축")),
    ("보류 + 축 일부 미검사", [PERM], _judged(A01="SAFE", B01=None), "partial", {"natam_failed_axes": ["B"]}, (0, "partial", "NATAM 일부 미검사: B축")),
    ("보류 + 축 일시 장애", [PERM], _judged(A01="SAFE", B01=None), "partial",
     {"natam_failed_axes": ["B"], "natam_transient": True}, (0, "partial", "NATAM 일부 미검사: B축")),
    ("보류 + C 축 기록만", [PERM], _judged(A01=None, B01=None, C01="CARE"), "partial", {"natam_failed_axes": ["A", "B"]}, (1, "failed", "판정 누락: ")),
    ("보류 + 저작권만 유효", [PERM], _judged(A01=None, B01=None, B03="DANGER"), "partial", {"natam_failed_axes": ["A", "B"]}, (1, "failed", "판정 누락: ")),
    ("보류 + 위험 히트도 전부 보류", [PERM], _judged(A01="UNKNOWN", B01=None), "partial", {}, (1, "failed", "판정 누락: ")),
    ("보류 + 일부 구간 미검사, 확정 위험 있음", [PERM], _partly_seen("DANGER"), "partial", {}, (0, "partial", "NATAM 일부 미검사: ")),
    ("보류 + 일부 구간 미검사, 확정 위험 없음", [PERM], _partly_seen("UNKNOWN"), "partial", {}, (1, "failed", "판정 누락: ")),
    ("보류 + 일부 구간 미검사인데 SAFE(형식 밖)", [PERM], _partly_seen("SAFE"), "partial", {}, (1, "failed", "판정 누락: ")),
    ("보류 + C 축만 일부 구간 확정", [PERM], _partly_seen("CARE", "C01"), "partial", {}, (1, "failed", "판정 누락: ")),
    ("보류 + 필수 판정 0건", [PERM], _judged(A01=None, B01=None), "failed", {}, (1, "failed", "판정 누락: ")),
    ("보류 + 항목 정보 없음(추정하지 않는다)", [PERM], None, "ok", {}, (1, "failed", "판정 누락: ")),
    ("보류 + 예산 소진", [PERM, HELD], _judged(A01="SAFE"), "ok", {"llm_budget_exceeded": EVT}, (0, "partial", "LLM_BUDGET_EXCEEDED: ")),
    ("보류 + 예산 소진 + 0건", [PERM, HELD], _judged(A01=None), "failed", {"llm_budget_exceeded": EVT}, (1, "failed", "LLM_BUDGET_EXCEEDED: ")),
    ("보류 + 결과 불명확", [PERM, TRANS], _judged(A01="SAFE"), "ok", {"llm_result_unknown": UNKNOWN_EVT}, (0, "partial", "LLM_RESULT_UNKNOWN: ")),
    ("라벨을 못 읽어 기각된 DANGER + 유효 판정", [REJ], _judged(A01="SAFE"), "ok", {}, (0, "partial", "Tier2 판정 보류: ")),   # D60-07
    ("라벨을 못 읽어 기각된 DANGER + 0건", [REJ], _judged(A01=None, B01=None), "failed", {}, (1, "failed", "판정 누락: ")),
    ("라벨도 등급도 못 읽어 기각 + 유효 판정", [{**REJ, "severity": "UNKNOWN"}], _judged(A01="SAFE"), "ok", {}, (0, "partial", "Tier2 판정 보류: ")),   # PM 61차
    ("라벨도 등급도 못 읽어 기각 + 0건", [{**REJ, "severity": "UNKNOWN"}], _judged(A01=None, B01=None), "failed", {}, (1, "failed", "판정 누락: ")),
    ("Tier2 가 논란 아님으로 판정", [{"is_controversy": False, "severity": "NONE"}], _judged(A01="SAFE"), "ok", {}, (0, "ok", None)),
    ("라벨을 못 읽어 기각된 다른 등급", [{**REJ, "severity": "CAUTION"}], _judged(A01="SAFE"), "ok", {}, (0, "ok", None)),
    ("보류 + 결과 불명확 + 0건", [PERM], _judged(A01=None), "failed", {"llm_result_unknown": UNKNOWN_EVT}, (1, "failed", "LLM_RESULT_UNKNOWN: ")),
])
def test_tier2_hold_keeps_other_valid_judgments(tmp_path, monkeypatch, name, adjudicated, scoring, natam, meta, want):
    code, res = _held_run(tmp_path, monkeypatch, adjudicated, scoring, natam, **meta)
    assert (code, res["status"]) == want[:2]
    assert not res.get("error") if want[2] is None else res["error"].startswith(want[2])
    if PERM in adjudicated:   # 보류 기록은 어느 앞머리로 끝나든 남고, 자동 재실행은 없다
        assert "Tier2 판정 보류 1건" in res["error"] and "retry_after_sec" not in res
        assert res["quality"]["tier2_unverified"] == len([a for a in adjudicated if a.get("adjudication") == "unverified"])
        assert res["outputs"]["pdf"]
    if REJ in adjudicated:   # 근거 보존: 몇 건이 이 까닭인지 남는다
        assert res["quality"]["tier2_rejected_held"] == 1 and "Tier2 판정 보류 1건" in res["error"]
    if meta.get("llm_result_unknown"):
        assert res["quality"]["llm_result_unknown"] == ["tier2"]   # 과금 불명확 기록 보존


def test_record_only_gap_keeps_its_marker_when_tier2_is_held(tmp_path, monkeypatch):
    """C 축만 판정 불가 + 보류: 앞머리 PARTIAL_RECORD_ONLY 가 남아야 변환기가 A·B 를 완전으로 읽는다."""
    scoring = dict(_judged(A01="SAFE", B01="SAFE", C01=None), axes={
        "A": {}, "B": {}, "C": {"incomplete": True, "record_only": True, "incomplete_items": ["C01"]}})
    code, res = _held_run(tmp_path, monkeypatch, [PERM], scoring, "partial")
    assert (code, res["status"]) == (0, "partial")
    assert res["error"].startswith("PARTIAL_RECORD_ONLY: ") and "Tier2 판정 보류 1건" in res["error"]


@pytest.mark.parametrize("judged,item,want", [
    (["A01"], {}, "partial"),                          # 장르만 실패, 기본 라벨 검사는 끝남 → 유효(PM 64차)
    (["A01"], {"level": "SAFE"}, "partial"),
    ([], {}, "failed"), (None, {}, "failed"),          # 유효 판정 0건 / 칸 없는 엔진은 전과 같음
    (["C01"], {}, "failed"),                           # 참고 축은 필수 판정이 아니다
    (["A01"], {"hold_count": 1}, "failed"),            # 보류 = 위험을 찾았을 수 있다
    (["A01"], {"status": "NOT_CHECKED"}, "failed"),    # 항목 기록과 어긋나면 믿지 않는다
    ("A01", {}, "failed"), ([["A01"]], {}, "failed"),  # 형식이 다름
])
def test_genre_failure_counts_finished_base_checks_as_valid(tmp_path, monkeypatch, judged, item, want):
    unknown = {"status": "UNCERTAIN", "level": "UNKNOWN", "hold_count": 0}
    scoring = {"genre_status": {"status": "failed", "reason": "evaluation_failed", "judged_items": judged},
               "items": {"A01": {**unknown, **item}, "B01": dict(unknown, status="NOT_CHECKED"), "C01": dict(unknown)}}
    code, res = _held_run(tmp_path, monkeypatch, [PERM], scoring, "partial")
    assert (code, res["status"]) == (0 if want == "partial" else 1, want)
    assert "SAFE" not in str(res.get("quality"))


@pytest.mark.parametrize("item,want", [
    ({"judged_level": "SAFE"}, "partial"),                          # 전사 누락으로 최종 등급만 거뒀다 — 들은 말의 판정은 했다(PM 105차 4항)
    ({"judged_level": "SAFE", "status": "UNCERTAIN"}, "partial"),     # 필수 Tier2 실패로 엔진이 말로 본 항목을 모두 거뒀다(PM12300 6절)
    ({}, "failed"), ({"judged_level": "UNKNOWN"}, "failed"),
    ({"judged_level": "SAFE", "status": "NOT_CHECKED"}, "failed"),
    ({"judged_level": "SAFE", "status_reason": "copyright_detector"}, "failed"),
])
def test_a_safe_withdrawn_for_a_transcript_gap_is_still_a_valid_judgment(tmp_path, monkeypatch, item, want):
    scoring = {"items": {"A01": {"status": "CHECKED", "level": "UNKNOWN", "hold_count": 0, **item}, "C01": {"status": "CHECKED", "level": "SAFE"}}}
    code, res = _held_run(tmp_path, monkeypatch, [PERM], scoring, "partial")
    assert (code, res["status"]) == (0 if want == "partial" else 1, want)


def test_budget_hold_with_valid_judgment_is_partial_not_failed_nor_retry(tmp_path, monkeypatch):
    _fake_engine(monkeypatch, lambda out: _budget_report(out, adjudicated=(HELD, HELD, {"is_controversy": True})))
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"]) == (0, "partial")                       # 유효한 위험 판정이 있다 → PARTIAL
    assert res["error"].startswith("LLM_BUDGET_EXCEEDED: ") and "Tier2 보류 2건" in res["error"] and "SAFE" in res["error"]
    assert res["quality"]["tier2_budget_held"] == 2 and res["quality"]["llm_budget_exceeded"] == ["tier2"]


def test_budget_axis_not_checked_is_partial(tmp_path, monkeypatch):
    _fake_engine(monkeypatch, lambda out: _budget_report(out, natam="partial", adjudicated=(), failed_axes=["C"],
                                                          events=[{"stage": "risk", "scope": "job_cap"}]))
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"]) == (0, "partial") and "단계 risk" in res["error"]


def test_budget_with_all_required_judgment_failed_is_failed(tmp_path, monkeypatch):
    _fake_engine(monkeypatch, lambda out: _budget_report(out, natam="failed", adjudicated=(),
                                                          events=[{"stage": "risk", "scope": "job_cap"}]))
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"]) == (1, "failed") and res["error"].startswith("LLM_BUDGET_EXCEEDED: ")


def test_budget_never_becomes_retry_later_even_with_transient_gaps(tmp_path, monkeypatch):
    _fake_engine(monkeypatch, lambda out: _budget_report(
        out, natam="partial", natam_transient=True, failed_axes=["B"],
        adjudicated=(HELD, {"adjudication": "unverified", "transient": True})))
    code, res = _run(tmp_path, monkeypatch)
    assert res["status"] == "partial" and code == 0 and "retry_after_sec" not in res   # 자동 재실행 금지


def test_budget_exception_stops_without_retry(tmp_path, monkeypatch):
    def analyze(out):
        raise RuntimeError("전사 실패: 403 PERMISSION_DENIED lavcca-proxy: LLM_BUDGET_EXCEEDED")
    _fake_engine(monkeypatch, analyze)
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"]) == (1, "failed") and res["error"].startswith("LLM_BUDGET_EXCEEDED: ")


def test_refine_only_budget_is_partial(tmp_path, monkeypatch):
    _fake_engine(monkeypatch, lambda out: _budget_report(out, adjudicated=(), events=[{"stage": "refine", "scope": "job_cap"}]))
    code, res = _run(tmp_path, monkeypatch)
    assert res["status"] == "partial" and "단계 refine" in res["error"]   # 교정 일부 원문 유지 — 결과는 있지만 완전하지 않다


def test_no_budget_event_keeps_old_behavior(tmp_path, monkeypatch):
    _fake_engine(monkeypatch, lambda out: _budget_report(out, adjudicated=(), events=()))
    assert _run(tmp_path, monkeypatch)[1]["status"] == "ok"


def test_budget_text_in_transient_wrapper_is_not_retried(tmp_path, monkeypatch):
    def analyze(out):   # 엔진이 조각 실패를 일시 장애로 감싸도 원인이 예산 소진이면 다시 돌리지 않는다
        raise TransientAPIError("전사 조각 실패: lavcca-proxy: LLM_BUDGET_EXCEEDED", 30.0)
    _fake_engine(monkeypatch, analyze)
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"]) == (1, "failed") and "retry_after_sec" not in res


# ── R-4e(PM R-D4 2026-12-18): 결과 불명확 재시도 상한 소진은 자동 재실행하지 않는다. 다른 일시 장애는 그대로 ─────
@pytest.mark.parametrize("msg", [
    "Gemini 전사 일시 장애: 504 DEADLINE_EXCEEDED. {'error': {'message': 'lavcca-proxy: UPSTREAM_ERROR'}}",
    "Gemini 전사 일시 장애: 502 UNAVAILABLE lavcca-proxy: SIGNER_UPSTREAM",
])
def test_result_unknown_exhausted_is_failed_not_retry_later(tmp_path, monkeypatch, msg):
    def analyze(out):
        raise TransientAPIError(msg, None)
    _fake_engine(monkeypatch, analyze)
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"]) == (1, "failed") and "retry_after_sec" not in res
    assert res["error"].startswith("LLM_RESULT_UNKNOWN: ") and "자동 재실행 안 함" in res["error"]


def test_result_unknown_found_in_wrapped_cause(tmp_path, monkeypatch):
    class APIError(Exception):
        pass

    def analyze(out):
        try:
            raise APIError("504 DEADLINE_EXCEEDED lavcca-proxy: UPSTREAM_ERROR")
        except APIError as e:
            raise TransientAPIError("Gemini 전사 일시 장애", 5.0) from e
    _fake_engine(monkeypatch, analyze)
    code, res = _run(tmp_path, monkeypatch)
    assert res["status"] == "failed" and res["error"].startswith("LLM_RESULT_UNKNOWN: ")


@pytest.mark.parametrize("msg,want", [
    ("429 RESOURCE_EXHAUSTED lavcca-proxy: LLM_BUDGET_BUSY", "retry_later"),   # Proxy 가 보내기 전에 거절 = 과금 없음
    ("429 lavcca-proxy: TOO_MANY_INFLIGHT", "retry_later"), ("429 lavcca-proxy: COUNT_TOKENS_RATE", "retry_later"),
    ("502 lavcca-proxy: COUNT_TOKENS_FAILED", "retry_later"),
    ("503 UNAVAILABLE overloaded", "failed"), ("500 INTERNAL", "failed"), ("429 RESOURCE_EXHAUSTED", "failed"),   # 상태 코드만으로는 모른다
    ("503 lavcca-proxy: UNAVAILABLE", "failed"), ("LLM_BUDGET_BUSY 단어만 있고 Proxy 표시 없음", "failed")])
def test_transient_error_is_rerun_only_when_unbilled(tmp_path, monkeypatch, msg, want):
    def analyze(out):
        raise TransientAPIError("Gemini 전사 일시 장애: " + msg, 30.0)
    _fake_engine(monkeypatch, analyze)
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"], res.get("retry_after_sec")) == ((75, "retry_later", 30.0) if want == "retry_later" else (1, "failed", None))
    assert res["error"].startswith(worker.RESULT_UNKNOWN) is (want == "failed")


def test_budget_wins_over_result_unknown(tmp_path, monkeypatch):
    def analyze(out):
        raise TransientAPIError("lavcca-proxy: UPSTREAM_ERROR → lavcca-proxy: LLM_BUDGET_EXCEEDED", 30.0)
    _fake_engine(monkeypatch, analyze)
    res = _run(tmp_path, monkeypatch)[1]
    assert res["status"] == "failed" and res["error"].startswith("LLM_BUDGET_EXCEEDED: ")


UNK = [{"stage": "risk", "reason": "UPSTREAM_ERROR", "model": "gemini-3.8-flash"}]


def test_meta_result_unknown_with_transient_gap_is_partial_not_retry(tmp_path, monkeypatch):
    def analyze(out):
        rep, p = _partial_report(out, True, ["B"])
        rep["meta"]["llm_result_unknown"] = UNK
        return rep, p
    _fake_engine(monkeypatch, analyze)
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"]) == (0, "partial") and "retry_after_sec" not in res
    assert res["error"].startswith("LLM_RESULT_UNKNOWN: ") and "단계 risk" in res["error"] and "SAFE" in res["error"]
    assert res["quality"]["llm_result_unknown"] == ["risk"]


@pytest.mark.parametrize("unknown", [None, UNK])
@pytest.mark.parametrize("level,want", [("DANGER", "partial"), (None, "failed")])
def test_screen_risk_survives_when_all_speech_judging_failed(tmp_path, monkeypatch, unknown, level, want):   # PM 89차 1절
    """세 축의 말 판정이 모두 실패해도 화면에서 확정한 등급이 있으면 일부 결과로 올린다. 없으면 전체 실패."""
    def analyze(out):
        rep, p = _partial_report(out, bool(unknown), ["A", "B", "C"])
        rep["meta"]["llm_result_unknown"] = unknown or []
        lost = {"status": "NOT_CHECKED", "status_reason": "evaluation_failed", "level": None}
        rep["risk_scoring"] = {"items": {"A01": lost, "B01": lost, "C01": lost,
                                         "A03": {"status": "UNCERTAIN", "status_reason": "evaluation_failed", "level": level} if level else lost}}
        return rep, p
    _fake_engine(monkeypatch, analyze)
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"]) == (0 if want == "partial" else 1, want) and "SAFE 로 읽지 말 것" in res["error"]
    assert "retry_after_sec" not in res and (want == "failed" or res["outputs"]["json"] and res["outputs"]["md"])


def test_meta_result_unknown_with_all_required_failed_is_failed(tmp_path, monkeypatch):
    def analyze(out):
        rep, p = _report(out, natam="failed", natam_transient=True)
        rep["meta"]["llm_result_unknown"] = UNK
        return rep, p
    _fake_engine(monkeypatch, analyze)
    assert _run(tmp_path, monkeypatch)[1]["status"] in ("partial", "failed")


def test_meta_result_unknown_without_gap_keeps_status(tmp_path, monkeypatch):
    """결과 불명확이 있었어도 판정 누락이 없으면(뒤 시도에서 성공 등) 상태를 바꾸지 않는다."""
    def analyze(out):
        rep, p = _report(out)
        rep["meta"]["llm_result_unknown"] = UNK
        return rep, p
    _fake_engine(monkeypatch, analyze)
    assert _run(tmp_path, monkeypatch)[1]["status"] == "ok"


def test_engine_without_unknown_meta_is_not_rerun(tmp_path, monkeypatch):
    _fake_engine(monkeypatch, lambda out: _partial_report(out, True, ["B"]))
    assert _run(tmp_path, monkeypatch)[1]["status"] == "failed"     # 옛 엔진도 재실행 없음(유효한 판정 정보가 없는 결과)


# ── ai #51(PM 136차): 선택 기능(사례 검색·요약) 실패는 작업 상태에 반영하지 않고 job_result.json 에 증거만 남긴다 ─────
OPT = {"stage": "other", "purpose": "case_summary", "scope": "job_cap", "model": "m"}
UNK_OPT = {"stage": "other", "purpose": "case_search", "reason": "UPSTREAM_ERROR", "model": "m"}
T2 = [{"is_controversy": False, "adjudication": "unverified", "transient": True}]


@pytest.mark.parametrize("budget,unknown,adj,want", [
    ([OPT], [], [], "ok"),                       # 단독 실패 → 재투입 없음
    ([], [UNK_OPT], [], "ok"),
    ([OPT], [UNK_OPT], [], "ok"),
    ([], [], T2, "failed"),                     # PM 60차: 미과금을 입증하지 못한 일시 장애 → 재투입 안 함
    ([], [UNK_OPT], T2, "partial"),              # 과금 불명확 동반 → 재투입 안 함(PM 12-23)
    ([OPT], [], T2, "partial"),                  # 예산 초과 동반 → 재투입 안 함
    ([OPT], [UNK_OPT], T2, "partial"),
    ([{**OPT, "purpose": "risk"}], [], [], "partial"),          # 허용 안 된 용도 = 필수 실패로 읽음
    ([{**OPT, "stage": "risk"}], [], [], "partial"),            # 필수 단계가 선택 목록에 들어옴
    ([OPT, "x"], [], [], "partial"), ("깨진 값", [], [], "partial"),
    ([], [{**UNK_OPT, "purpose": None}], T2, "partial"),         # 필수의 결과 불명확 → 재투입 안 함
])
def test_optional_failures(tmp_path, monkeypatch, budget, unknown, adj, want):
    def analyze(out):
        rep, p = _report(out, adjudicated=adj)
        rep["meta"]["similar_index"] = {"status": "search_failed", "limits": ["SUMMARY_FAILED"], "llm_budget_exceeded": budget, "llm_result_unknown": unknown}
        return rep, p
    _fake_engine(monkeypatch, analyze)
    code, res = _run(tmp_path, monkeypatch)
    assert res["status"] == want and (code == 75) == (want == "retry_later")
    if adj and (budget or unknown) and want == "partial" and budget in ([], [OPT]) and unknown in ([], [UNK_OPT]):   # 정산 표시·고객 등급이 필수 실패로 읽지 않는 앞머리
        assert res["error"].startswith("판정 누락: Tier2 일시 장애 1건") and "SAFE" in res["error"]
        assert (res["casedb"]["search"]["llm_budget_exceeded"], res["casedb"]["search"]["llm_result_unknown"]) == (budget, unknown)
    if want == "ok":
        assert res.get("error") is None
        assert res["casedb"]["search"] == {"status": "search_failed", "reason": None, "limits": ["SUMMARY_FAILED"],
                                           "llm_budget_exceeded": budget, "llm_result_unknown": unknown, "rejected": []}


@pytest.mark.parametrize("idx,search,status", [
    (None, None, "ok"), ({"used": True, "count": 3}, None, "ok"),                     # 옛 엔진: 검색 상태 없음 → null, 상태 그대로
    ({"status": "no_match"}, {"status": "no_match", "reason": None, "limits": [], "llm_budget_exceeded": [], "llm_result_unknown": [], "rejected": []}, "ok"),
    ("깨진 값", None, "partial")])
def test_casedb_search_never_guesses(tmp_path, monkeypatch, idx, search, status):
    def analyze(out):
        rep, p = _report(out)
        rep["meta"]["similar_index"] = idx
        return rep, p
    _fake_engine(monkeypatch, analyze)
    res = _run(tmp_path, monkeypatch)[1]
    assert (res["casedb"]["search"], res["status"]) == (search, status) and "similar_cases_index" in res


@pytest.mark.parametrize("key,event", [("llm_budget_exceeded", OPT), ("llm_result_unknown", UNK_OPT)])
def test_optional_failure_with_no_required_judgment_is_failed(tmp_path, monkeypatch, key, event):
    def analyze(out):
        rep, p = _report(out, natam="failed", natam_transient=True)
        rep["meta"]["similar_index"] = {"status": "search_failed", key: [event]}
        return rep, p
    _fake_engine(monkeypatch, analyze)
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"]) == (1, "failed") and res["error"].startswith("판정 누락: ")


def test_optional_evidence_survives_report_failure(tmp_path, monkeypatch):
    def analyze(out):
        rep, p = _report(out)
        rep["meta"]["similar_index"] = {"status": "matched", "llm_result_unknown": [UNK_OPT]}
        return rep, p
    _fake_engine(monkeypatch, analyze)
    monkeypatch.setattr(sys.modules["mvp_ver_1_9_3"], "finalize_reports", lambda *a, **k: 1 / 0)
    res = _run(tmp_path, monkeypatch)[1]
    assert res["status"] == "failed" and res["casedb"]["search"]["llm_result_unknown"] == [UNK_OPT]


def test_casedb_search_keeps_codes_only_and_records_what_it_rejected():
    """SESSION C 검수(PR #166): 엔진이 오류 원문을 넣어도 결과 파일에 남기지 않고, 필수 실패로 되돌린 기록은 무엇이었는지 남긴다."""
    leak = "Traceback /srv/app/x.py: 고객이 한 말"
    meta = {"similar_index": {"status": leak, "reason": "LOAD_ERROR", "limits": ["PARTIAL_INDEX", leak],
                              "llm_budget_exceeded": [OPT, {**OPT, "purpose": "risk"}, "x"],
                              "llm_result_unknown": [{**UNK_OPT, "reason": leak, "model": "gemini-2.5-flash"}]}}
    out = worker.casedb_search(meta)
    assert "고객" not in str(out) and "/srv" not in str(out)
    assert (out["status"], out["reason"], out["limits"]) == ("UNKNOWN_CODE", "LOAD_ERROR", ["PARTIAL_INDEX", "UNKNOWN_CODE"])
    assert out["llm_budget_exceeded"] == [OPT]
    assert out["llm_result_unknown"][0]["reason"] == "UNKNOWN_CODE" and out["llm_result_unknown"][0]["model"] == "gemini-2.5-flash"
    assert out["rejected"] == [{"list": "llm_budget_exceeded", "stage": "other", "purpose": "risk"}, {"list": "llm_budget_exceeded"}]


@pytest.mark.parametrize("finalize", [lambda *a, **k: 1 / 0, lambda *a, **k: (None, None)], ids=["예외", "MD·PDF 없음"])
@pytest.mark.parametrize("idx", [{"status": "matched", "llm_budget_exceeded": [{**OPT, "purpose": "risk"}]}, "깨진 값"])
def test_rejected_evidence_survives_report_failure(tmp_path, monkeypatch, idx, finalize):
    """PM 5항(T8): 리포트 생성이 실패해도 원본은 _internal/report.json 에, 필수 실패로 읽은 사실은 job_result.json 에 남는다."""
    import json
    def analyze(out):
        rep, p = _report(out)
        rep["meta"]["similar_index"] = idx
        Path(p).write_text(json.dumps(rep), encoding="utf-8")
        return rep, p
    _fake_engine(monkeypatch, analyze)
    monkeypatch.setattr(sys.modules["mvp_ver_1_9_3"], "finalize_reports", finalize)
    sent = {}   # 실제로 업로드에 넘어가는 값(job_result.json 의 outputs 가 아니라)
    monkeypatch.setattr(worker, "upload_outputs", lambda d, uri, outputs, **k: sent.update({n: f for f, n in worker.upload_layout(d, outputs)}) or 1)
    code, res = _run(tmp_path, monkeypatch, "--output-s3", "s3://b/reports/j1/")
    assert (code, res["status"], res["quality"]["llm_budget_exceeded"]) == (1, "failed", ["other"])
    assert json.loads(sent["_internal/report.json"].read_text(encoding="utf-8"))["meta"]["similar_index"] == idx


@pytest.mark.parametrize("key,prefix", [("llm_result_unknown", "LLM_RESULT_UNKNOWN: "), ("llm_budget_exceeded", "LLM_BUDGET_EXCEEDED: ")])
@pytest.mark.parametrize("natam,axes,want", [("failed", ["A", "B", "C"], ("failed", 1)), ("partial", ["B"], ("partial", 0))])
def test_required_gap_without_any_judgment_is_failed(tmp_path, monkeypatch, key, prefix, natam, axes, want):
    """전 항목 미판정(failed)과 일부 판정(partial)을 가른다. 어느 쪽도 자동 재투입(75)이 아니다."""
    def analyze(out):
        rep, p = _report(out, natam=natam, natam_transient=True)
        rep["meta"].update({"natam_failed_axes": axes, key: [{"stage": "risk", "reason": "UPSTREAM_ERROR", "scope": "job_cap", "model": "m"}]})
        return rep, p
    _fake_engine(monkeypatch, analyze)
    code, res = _run(tmp_path, monkeypatch)
    assert (res["status"], code) == want and res["error"].startswith(prefix)
    # 한도 면제 문구는 새로 failed 가 된 작업에만(customer_result.SYSTEM_FAULT_PREFIXES 와 같은 글자)
    assert res["error"].startswith(prefix + "전 항목 미판정(단계 risk") == (natam == "failed")


@pytest.mark.parametrize("key", ["llm_result_unknown", "llm_budget_exceeded"])
def test_permanent_failure_does_not_get_the_exempt_wording(tmp_path, monkeypatch, key):
    """일시 장애가 아닌 전부 실패는 전에도 failed·차감이었다 — 면제 대상을 넓히지 않는다."""
    def analyze(out):
        rep, p = _report(out, natam="failed", natam_transient=False)
        rep["meta"][key] = [{"stage": "risk", "reason": "UPSTREAM_ERROR", "scope": "job_cap", "model": "m"}]
        return rep, p
    _fake_engine(monkeypatch, analyze)
    res = _run(tmp_path, monkeypatch)[1]
    assert res["status"] == "failed" and res["error"].startswith("LLM_") and "일부 미판정(단계" in res["error"]


def test_all_judgments_failed_transiently_is_failed(tmp_path, monkeypatch):
    _fake_engine(monkeypatch, lambda out: _report(out, natam="failed", natam_transient=True))
    res = _run(tmp_path, monkeypatch)[1]
    assert res["status"] == "failed" and res["error"].startswith("LLM_RESULT_UNKNOWN: 전 항목 미판정")   # 한도 면제 자격은 그대로


# ── PM 59차: 보낸 뒤 응답을 잃으면(과금 여부 모름) 작업 전체를 다시 돌리지 않는다. 연결 전 실패는 전처럼 retry_later ─────
@pytest.mark.parametrize("name,want", [
    ("ReadTimeout", "failed"), ("WriteTimeout", "failed"), ("ReadError", "failed"), ("WriteError", "failed"),
    ("CloseError", "failed"), ("RemoteProtocolError", "failed"),
    ("ConnectError", "retry_later"), ("ConnectTimeout", "retry_later"), ("PoolTimeout", "retry_later")])
def test_lost_response_is_not_rerun(tmp_path, monkeypatch, name, want):
    lost = type(name, (Exception,), {"__module__": "httpx"})

    def analyze(out):   # 엔진 _gemini_generate_retry 와 같은 모양
        try:
            raise lost("")
        except Exception as e:
            raise TransientAPIError("Gemini 전사 일시 장애: ", None) from e
    _fake_engine(monkeypatch, analyze)
    code, res = _run(tmp_path, monkeypatch)
    assert res["status"] == want and code == (1 if want == "failed" else 75)
    assert res["error"].startswith(worker.RESULT_UNKNOWN) is (want == "failed")

# ── PM 59차: PDF 만 실패하면 분석 결과를 버리지 않는다. JSON·MD 누락은 전처럼 failed ─────
def _break_files(monkeypatch, *, pdf="none", md=True):
    """가짜 엔진의 리포트 생성 뒤 PDF(또는 MD)를 없앤다. none=None 반환, gone=경로만 있고 파일 없음, empty=0바이트."""
    fake = sys.modules["mvp_ver_1_9_3"]
    real = fake.finalize_reports

    def finalize(*a, **k):
        m, p = real(*a, **k)
        if pdf == "empty":
            Path(p).write_bytes(b"")
        elif pdf != "ok":
            Path(p).unlink()
        if not md:
            Path(m).unlink()
        return m, (None if pdf == "none" else p)
    monkeypatch.setattr(fake, "finalize_reports", finalize)


ONE_HELD = [{"adjudication": "unverified"}]
SOFT = [{"adjudication": "unverified", "transient": True}]


@pytest.mark.parametrize("pdf", ["none", "gone", "empty"])
@pytest.mark.parametrize("report,want", [
    (dict(), "ok"),
    (dict(natam="partial"), "partial"),
    (dict(natam="failed"), "failed"),
    (dict(adjudicated=ONE_HELD), "failed"),        # 유효한 판정 정보가 없는 보류
    (dict(natam="failed", natam_transient=True), "failed"),   # 과금 여부 모름(PM 60차)
    (dict(adjudicated=SOFT), "failed"),
])
def test_pdf_failure_never_changes_status(tmp_path, monkeypatch, pdf, report, want):
    """PDF 가 있을 때와 상태·오류·종료 코드가 같다. 업로드 목록에는 report.pdf 가 없다."""
    runs = []
    for name in ("ok", pdf):
        d = tmp_path / name
        d.mkdir()
        _fake_engine(monkeypatch, lambda out: _report(out, **report))
        _break_files(monkeypatch, pdf=name)
        code, res = _run(d, monkeypatch)
        assert res["pdf_ok"] is (name == "ok") and res["outputs"]["json"] and res["outputs"]["md"]
        local = {"json": "report_x.json", "md": "FINAL.md", "pdf": "FINAL.pdf"}   # job_result.json 의 이름은 로컬 경로가 아닐 수 있다
        keys = {k for _, k in worker.upload_layout(d / "out", {k: str(d / "out" / v) for k, v in local.items() if res["outputs"][k]})}
        assert {"report.md", "_internal/report.json"} <= keys
        assert [k for k in keys if k.endswith(".pdf")] == (["report.pdf"] if name == "ok" else [])   # _internal/ 에도 없다
        runs.append((code, res["status"], res.get("error")))
    assert runs[0] == runs[1] and runs[0][1] == want


@pytest.mark.parametrize("stage,want", [("natam", "partial"), ("refine", "partial")])
def test_pdf_failure_keeps_budget_record(tmp_path, monkeypatch, stage, want):
    """전에는 PDF 누락 문구가 예산 소진 기록을 덮었다."""
    _fake_engine(monkeypatch, lambda out: _budget_report(out, adjudicated=(), events=[{"stage": stage, "scope": "job_cap"}]))
    _break_files(monkeypatch)
    code, res = _run(tmp_path, monkeypatch)
    assert res["status"] == want and res["error"].startswith(worker.BUDGET_EXCEEDED)


@pytest.mark.parametrize("pdf", ["ok", "none"])
def test_missing_md_is_still_failed(tmp_path, monkeypatch, pdf):
    _fake_engine(monkeypatch, lambda out: _report(out))
    _break_files(monkeypatch, pdf=pdf, md=False)
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"]) == (1, "failed") and res["error"].startswith("리포트 3종 중 누락")


def test_pdf_not_reached_is_none(tmp_path, monkeypatch):
    def analyze(out):
        raise ValueError("x")
    _fake_engine(monkeypatch, analyze)
    assert _run(tmp_path, monkeypatch)[1]["pdf_ok"] is None


LOST = "LLM_RESULT_UNKNOWN: "


@pytest.mark.parametrize("msg,cause,head", [
    ("503 UNAVAILABLE", None, LOST), ("429 RESOURCE_EXHAUSTED", None, LOST),
    ("lavcca-proxy: UPSTREAM_ERROR", None, LOST), ("timed out", "ReadTimeout", LOST), ("lavcca-proxy: LLM_BUDGET_EXCEEDED", None, "LLM_BUDGET_EXCEEDED: ")])
def test_transient_transcription_failure_keeps_daily_limit_exemption(tmp_path, monkeypatch, msg, cause, head):
    """PM 62차: 전사가 일시 장애로 실패하면 다시 돌리지 않되, retry_later 이던 때의 한도 면제 자격은 잇는다. 응답을 잃은 것도 면제 후보(PM 72차), 한도 도달도 같다(PM12200 2.3절)."""
    import ast
    src = (Path(__file__).parents[2] / "lambdas" / "customer_result.py").read_text(encoding="utf-8")
    kept = next(ast.literal_eval(n.value) for n in ast.parse(src).body
                if isinstance(n, ast.Assign) and n.targets[0].id == "KEPT_EXEMPT_PREFIXES")

    lost = type(cause, (Exception,), {"__module__": "httpx"})("") if cause else None

    def analyze(out):
        raise TransientAPIError(f"Gemini 전사 일시 장애: {msg}", 30.0) from lost
    _fake_engine(monkeypatch, analyze)
    code, res = _run(tmp_path, monkeypatch)
    assert code != 75 and res["status"] == "failed" and res["error"].startswith(head)
    assert res["error"].startswith(kept)


@pytest.mark.parametrize("copyright_started,llm_calls,events,want", [
    (False, 0, [], "retry_later"), (True, 0, [], "failed"), (False, 2, [], "failed"), (False, 0, [{"stage": "transcribe"}], "failed")])
def test_refusal_before_send_is_not_rerun_when_the_job_already_spent(tmp_path, monkeypatch, copyright_started, llm_calls, events, want):
    """마지막 호출이 보내기 전에 거절됐어도(LLM_BUDGET_BUSY) 이 작업이 이미 쓴 유료 호출이 있으면 자동 재실행하지 않는다."""
    import json
    import types

    def analyze(out):
        raise TransientAPIError("Gemini 전사 일시 장애: 429 lavcca-proxy: LLM_BUDGET_BUSY", 30.0)
    _fake_engine(monkeypatch, analyze)
    fake = sys.modules["mvp_ver_1_9_3"]
    fake.CopyrightRunner = lambda job_id: types.SimpleNamespace(started=copyright_started, start=None, result=None)
    make = fake.mvp.CrisisConsultantSystem

    def system(report_dir):
        made = make(report_dir)
        made.cost = types.SimpleNamespace(summary=lambda: {"est_usd": 0.01, "llm_calls": llm_calls})
        made.client = types.SimpleNamespace(lavcca_unknown_events=events)
        return made
    fake.mvp.CrisisConsultantSystem = system
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    for k in ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "GOOGLE_CREDENTIALS_JSON"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(worker, "require_env", lambda *a, **k: None)
    code = worker.main(["--job-id", "j1", "--input", str(video), "--output-dir", str(tmp_path / "out")])
    res = json.loads((tmp_path / "out" / "job_result.json").read_text(encoding="utf-8"))
    assert (res["status"], code) == (want, 75 if want == "retry_later" else 1)
    if want == "failed":
        assert res["error"].startswith("LLM_RESULT_UNKNOWN: 전 항목 미판정")   # 재투입 금지, 한도 면제 자격은 유지


# ── PM 70차 3절: 저작권 검사가 늦어도 끝난 위험 분석은 남긴다 ─────────────────────────────
def _copyright_run(tmp_path, monkeypatch, runner_cls, timeout="1000"):
    import json
    _fake_engine(monkeypatch, _report)
    sys.modules["mvp_ver_1_9_3"].CopyrightRunner = runner_cls
    for k in ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "GOOGLE_CREDENTIALS_JSON"):
        monkeypatch.delenv(k, raising=False)
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    code = worker.main(["--job-id", "j1", "--input", str(video), "--output-dir", str(tmp_path / "out"), "--timeout-sec", timeout])
    return code, json.loads((tmp_path / "out" / "job_result.json").read_text(encoding="utf-8"))


def test_late_copyright_check_keeps_the_finished_risk_analysis(tmp_path, monkeypatch):
    import time
    seen = []

    class Runner:
        started, fail_reason = True, "timeout"

        def __init__(self, job_id=None, stop_at=None):
            seen.append(stop_at - time.time())

        def start(self, path):
            pass

        def result(self):
            return None
    code, res = _copyright_run(tmp_path, monkeypatch, Runner)
    assert (code, res["status"], res.get("error"), res["copyright_ok"], res["copyright_fail_reason"]) == (0, "partial", None, False, "timeout")
    assert 1000 - worker.HARD_GRACE_SEC - 30 < seen[0] <= 1000 - worker.HARD_GRACE_SEC   # 리포트를 쓰고 올릴 시간을 남긴다


def test_report_step_gets_the_copyright_reason_when_the_engine_takes_it(tmp_path, monkeypatch):
    class Runner:
        started, fail_reason = True, "timeout"

        def __init__(self, job_id=None, stop_at=None):
            pass

        def start(self, path):
            pass

        def result(self):
            return None
    _fake_engine(monkeypatch, _report)
    fake, seen = sys.modules["mvp_ver_1_9_3"], []
    old = fake.finalize_reports

    def finalize(report, json_path, copyright_results, include_copyright, report_dir, copyright_fail_reason=None):
        seen.append(copyright_fail_reason)
        return old(report, json_path, copyright_results, include_copyright, report_dir)
    monkeypatch.setattr(sys.modules[__name__], "_fake_engine", lambda *a: monkeypatch.setattr(fake, "finalize_reports", finalize))
    code, res = _copyright_run(tmp_path, monkeypatch, Runner)
    assert (code, res["status"], seen) == (0, "partial", ["timeout"])


@pytest.mark.parametrize("answer,status", [({"summary": {}}, "ok"), (None, "partial")])
def test_engine_without_a_stop_time_works_as_before(tmp_path, monkeypatch, answer, status):
    class Old:
        started = True

        def __init__(self, force=False, job_id=None):
            pass

        def start(self, path):
            pass

        def result(self):
            return answer
    code, res = _copyright_run(tmp_path, monkeypatch, Old)
    assert (code, res["status"], res["copyright_fail_reason"]) == (0, status, None)   # 까닭을 모르면 추정하지 않는다


@pytest.mark.parametrize("timeout, takes", [("1000", True), ("1000", False), ("0", True)])
def test_engine_gets_the_job_end_time_only_when_it_takes_one(tmp_path, monkeypatch, timeout, takes):   # PM 80차 6절
    import time
    _fake_engine(monkeypatch, _report)
    fake, seen = sys.modules["mvp_ver_1_9_3"], []
    system, finalize = fake.mvp.CrisisConsultantSystem, fake.finalize_reports
    if takes:
        class Timed(system):
            def __init__(self, report_dir, stop_at=None):
                super().__init__(report_dir)
                seen.append(stop_at)

        def timed(report, json_path, copyright_results, include_copyright, report_dir, stop_at=None):
            seen.append(stop_at)
            return finalize(report, json_path, copyright_results, include_copyright, report_dir)
        fake.mvp.CrisisConsultantSystem, fake.finalize_reports = Timed, timed
    code, _ = _run(tmp_path, monkeypatch, "--timeout-sec", timeout)
    assert code == 0 and len(seen) == (2 if takes else 0)
    if takes:
        assert seen == [None, None] if timeout == "0" else seen[0] == seen[1] and 970 < seen[0] - time.time() <= 1000   # 여유를 빼지 않은 값


@pytest.mark.parametrize("when, takes, want", [("pdf", True, "ok"), ("pdf", False, "failed"), ("md", True, "failed")])
def test_stop_after_json_and_md_keeps_the_result(tmp_path, monkeypatch, when, takes, want):   # PM 81차 6절
    """JSON·MD 를 다 쓴 뒤의 중지 신호는 PDF 만 버린다. 그 전이거나 알려 주지 않는 엔진이면 전처럼 failed."""
    import signal
    _fake_engine(monkeypatch, _report)
    fake = sys.modules["mvp_ver_1_9_3"]

    def finalize(report, json_path, copyright_results, include_copyright, report_dir, on_saved=None):
        md = Path(report_dir) / "FINAL.md"
        md.write_text("# 쓰는 중")
        if when == "md":
            signal.raise_signal(signal.SIGTERM)
        if on_saved:
            on_saved(str(md))
        signal.raise_signal(signal.SIGTERM)
        raise AssertionError("중지 신호 뒤에도 계속 돌았음")

    def old(report, json_path, copyright_results, include_copyright, report_dir):
        return finalize(report, json_path, copyright_results, include_copyright, report_dir)
    monkeypatch.setattr(fake, "finalize_reports", finalize if takes else old)
    code, res = _run(tmp_path, monkeypatch)
    assert (res["status"], code) == (want, 0 if want == "ok" else 1) and bool(res["outputs"].get("md")) is (want == "ok")
    assert res["outputs"].get("pdf") is None and res["llm_cost"]["est_usd"] == 0.01
    if want == "ok":
        assert res["pdf_ok"] is False and not res.get("error")


@pytest.mark.parametrize("env,ok", [
    ({"GOOGLE_GEMINI_BASE_URL": "http://127.0.0.1:8787"}, True),
    ({"GOOGLE_GEMINI_BASE_URL": "http://127.0.0.1:8787", "VISION_API_URL": "http://127.0.0.1:8787/v1/images:annotate"}, True),
    ({}, False), ({"GOOGLE_GEMINI_BASE_URL": "https://generativelanguage.googleapis.com"}, False),
    ({"GOOGLE_GEMINI_BASE_URL": "http://127.0.0.1:8787", "VISION_API_URL": "https://vision.googleapis.com/v1/images:annotate"}, False),
    ({"GOOGLE_GEMINI_BASE_URL": "http://127.0.0.1:8787", "GOOGLE_GENAI_USE_VERTEXAI": "True"}, False)])
def test_managed_run_never_sends_paid_requests_around_the_proxy(tmp_path, monkeypatch, env, ok):   # PM 99차 C16·C41
    for k in ("GOOGLE_GEMINI_BASE_URL", "VISION_API_URL", "GOOGLE_GENAI_USE_VERTEXAI"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    worker.require_proxy_route(None)                                    # 로컬 실행은 그대로
    if ok:
        return worker.require_proxy_route("a")
    called = []
    _fake_engine(monkeypatch, lambda out: called.append(1) or _report(out))
    monkeypatch.setattr(worker, "check_vision_route", lambda engine: None)
    args = worker.parse_args(["--job-id", "j1", "--input", str(_video(tmp_path)), "--output-dir", str(tmp_path / "out"), "--no-copyright",
                              "--attempt-id", "00000000-0000-4000-8000-000000000001"])
    result = worker.run_job(args)
    assert result["status"] == "failed" and "Proxy" in result["error"] and not called and worker.settle_llm_usd(result) == 0.0
    assert result["error"].startswith(worker.SERVER_CONFIG + ": ")


@pytest.mark.parametrize("when,exc,config", [
    ("load", RuntimeError("설정 오류: ENABLE_TIER2='maybe' — 1 또는 0"), True),
    ("load", ValueError("invalid literal for int() with base 10: '열'"), True),                       # 엔진이 이름을 적지 않는 숫자 설정
    ("load", RuntimeError("모델 파일 없음"), False), ("load", ImportError("설정 오류: x"), False),   # 다른 시작 실패는 원인 불명 그대로
    ("analyze", RuntimeError("설정 오류: x"), False)])                                               # 분석을 시작한 뒤의 오류는 이 까닭이 아니다
def test_only_a_setting_that_stops_the_start_is_marked_as_a_server_setting_error(tmp_path, monkeypatch, when, exc, config):   # PM12100 4.4절
    import builtins
    real, called = builtins.__import__, []

    def analyze(out):
        called.append(1)
        raise exc
    _fake_engine(monkeypatch, analyze)

    def load(name, *a, **k):
        if when == "load" and name == "mvp_ver_1_9_3":
            raise exc
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", load)
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"], bool(called)) == (1, "failed", when == "analyze") and str(exc) in res["error"]
    assert res["error"].startswith(worker.SERVER_CONFIG + ": ") is config


def test_server_setting_prefix_is_the_one_the_daily_limit_reads():
    src = (Path(__file__).parents[2] / "lambdas" / "customer_result.py").read_text(encoding="utf-8")
    assert f'SERVER_CONFIG = "{worker.SERVER_CONFIG}"' in src


def _video(tmp_path):
    p = tmp_path / "v.mp4"
    p.write_bytes(b"x")
    return p
