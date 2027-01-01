"""분석이 끝난 유료 결과를 잃지 않고, 판정 없는 결과를 부분 분석으로 보이지 않는다(PM 77차 C-18·C-20 점검에서 재현한 결함)."""
import copy
import json
import sys
from pathlib import Path

import pytest

APPS = Path(__file__).resolve().parents[2]
for p in ("lambdas/tests", "lambdas", "worker/tests", "worker"):
    sys.path.insert(0, str(APPS / p))

import test_attempt_isolation as iso
from test_attempt_isolation import lab, A  # noqa
from test_worker import _fake_engine, _report, _run, worker, EVT
import customer_result as cr
import llm_proxy


@pytest.fixture(autouse=True)
def _base(monkeypatch, tmp_path):
    monkeypatch.setattr(worker, "probe_duration", lambda path, run=None: 60.0)
    monkeypatch.setattr(worker, "__file__", str(tmp_path / "home" / "worker.py"))
    monkeypatch.setattr(worker.time, "sleep", lambda s: None)


@pytest.mark.parametrize("n_fail", [0, 3, 4])
def test_preupload_write_outage_keeps_paid_result(lab, monkeypatch, tmp_path, n_fail):
    """분석이 끝난 뒤 업로드 전 확인 PATCH 가 503 n 번. 그 뒤 DB 는 정상."""
    real, seen = lab.db.request, {"running": 0}
    def flaky(method, url, **kw):
        if method == "PATCH" and (kw.get("json") or {}) == {"status": "running"}:
            seen["running"] += 1
            if 1 < seen["running"] <= 1 + n_fail:
                return iso.Resp(503)
        return real(method, url, **kw)
    monkeypatch.setattr(lab.db, "request", flaky)
    code = lab.run(A, b"A")
    local = (tmp_path / "A" / "job_result.json").exists()
    assert (code, len(lab.s3.objects) > 0, local, lab.db.job["status"]) == (0, True, True, "ok")


V239 = json.loads((APPS / "lambdas/tests/fixtures/engine_v239_synthetic.json").read_text(encoding="utf-8"))["cases"]


def _c_only():
    c = copy.deepcopy(V239["partial_b_failed"])
    rep = c["report"]
    for k, v in rep["risk_scoring"]["items"].items():
        if k[0] in "AB" and v.get("status_reason") != "copyright_detector":
            v.update(status="NOT_CHECKED", status_reason="evaluation_failed", level="UNKNOWN", hold_count=0)
    rep["risk_scoring"].update(hits=[], evaluation_status="partial")
    rep["meta"].update(natam_evaluation_status="partial", natam_transient=False, natam_failed_axes=["A", "B"], duration_sec=60.0)   # 시험용 영상 길이(conftest)와 맞춘다
    return c


@pytest.mark.parametrize("why", ["permanent", "transient", "budget"])
def test_no_required_judgment_is_failed(tmp_path, monkeypatch, why):
    c = _c_only()
    rep = c["report"]
    rep["meta"]["natam_transient"] = why == "transient"
    if why == "budget":
        rep["meta"]["llm_budget_exceeded"] = [dict(EVT[0], stage="risk")]
        for k, v in rep["risk_scoring"]["items"].items():
            if v.get("status_reason") == "evaluation_failed":
                v["status_reason"] = "budget_exceeded"
    def analyze(out):
        p = out / "report_x.json"; p.write_text("{}"); return rep, str(p)
    _fake_engine(monkeypatch, analyze)
    _, res = _run(tmp_path, monkeypatch)
    valid = worker.has_valid_judgment(rep)
    jr = dict(c["job_result"], status=res["status"], quality=res["quality"])
    job = {"id": "j1", "status": res["status"], "include_copyright": jr["copyright_requested"], "input_name": "a.mp4",
           "finished_at": None, "error": res["error"]}
    shown = None
    if res["status"] == "partial":
        out = cr.build(job, rep, jr)
        shown = (out["status"], [i["level"] for i in out["items"] if i["axis"] in "AB" and i["item_id"] != "item-11"].count(None))
    assert (valid, res["status"], shown) == (False, "failed", None), res["error"]


@pytest.mark.parametrize("bad", ["report.md", "transcripts/x_raw.json"])
def test_one_failed_upload_keeps_other_evidence(lab, monkeypatch, bad):
    orig = _report
    def rep(out, **k):
        (out / "transcripts").mkdir(); (out / "transcripts" / "x_raw.json").write_text("{}")
        return orig(out, **k)
    monkeypatch.setattr(iso, "_report", rep)
    real = lab.s3.upload_file
    def up(path, bucket, key, ExtraArgs=None):
        if key.endswith(bad):
            raise ConnectionError("one key")
        real(path, bucket, key, ExtraArgs)
    lab.s3.upload_file = up
    lab.run(A, b"A")
    keys = {k.split(A + "/")[1] for k in lab.s3.objects}
    assert {"_internal/report.json", "_internal/job_result.json"} <= keys, (sorted(keys), lab.db.job["status"], lab.db.job["error"])


@pytest.mark.parametrize("n", [100, 3000])
def test_long_engine_error_is_recorded_through_proxy(lab, monkeypatch, n):
    """상태 기록을 실제 Proxy update_job 검사로 보낸다."""
    monkeypatch.setenv("OUTPUT_BUCKET", "lake")
    real = lab.db.request
    ctx = {"job": "j1", "attempt": A, "lane": "public"}
    def via_proxy(method, url, json=None, **kw):
        import json as J
        if method != "PATCH":
            return iso.Resp(201)
        class D:
            def call(self, fn, job, att, f):
                return 1 if real("PATCH", url, json=f).headers["Content-Range"] == "0-0/1" else 0
        monkeypatch.setattr(llm_proxy, "db", lambda: D())
        r = llm_proxy.update_job(ctx, url.split("?", 1)[1], J.dumps(json).encode())
        return iso.Resp(r["statusCode"], (r.get("headers") or {}).get("content-range"))
    monkeypatch.setattr(lab.db, "request", via_proxy)
    fake_engine = iso._fake_engine
    def boom(mp, analyze):
        def a(out):
            raise RuntimeError("x" * n)
        fake_engine(mp, a)
    monkeypatch.setattr(iso, "_fake_engine", boom)
    lab.run(A, b"A")
    assert lab.db.job["status"] == "failed", lab.db.job


def test_engine_without_a_report_keeps_its_own_error(tmp_path, monkeypatch):
    _fake_engine(monkeypatch, lambda out: (None, None))
    _, res = _run(tmp_path, monkeypatch)
    assert res["status"] == "failed" and res["error"].startswith("리포트 3종 중 누락")
