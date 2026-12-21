"""
P0-03 고객 API: GET /jobs/{id}(작업 객체 r3.4 §2-1)·GET /jobs/{id}/result(lavcca.result/v1). 가짜 S3·Supabase.
"""
import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import api   # noqa: E402
import customer_result as cr   # noqa: E402
from test_lambdas import FakeS3, FakeSupa, _ev, env   # noqa: E402,F401

FIX = json.loads((Path(__file__).parent / "fixtures/engine_v238_synthetic.json").read_text(encoding="utf-8"))["cases"]
JOB_KEYS = {"job_id", "status", "display_status", "input_name", "source_id", "include_copyright", "created_at",
            "submitted_at", "started_at", "finished_at", "risk_model", "error"}
LEAK = ("s3://", "ai-output", "_internal", "attempts/", "RuntimeError", "secret", "usd")


@pytest.fixture(autouse=True)
def _env(env):
    pass


def _call(status, case="ok_copyright_care", route="", error="RuntimeError: secret at s3://lake/x", mutate=None, user="u-1"):
    c = copy.deepcopy(FIX[case])
    if mutate:
        mutate(c["report"], c["job_result"])
    job = {"id": "j1", "user_id": user, "status": status, "input_name": "a.mp4", "include_copyright": True,
           "created_at": "2026-12-20T01:00:00+00:00", "submitted_at": None, "started_at": None, "finished_at": None,
           "error": error, "input_key": "uploads/j1/a.mp4", "report_prefix": None, "llm_cost_usd": 0.3}
    objs = {"ai-output/j1/_internal/report.json": json.dumps(c["report"]).encode(),
            "ai-output/j1/_internal/job_result.json": json.dumps(c["job_result"]).encode()}
    api._clients = {"supa": FakeSupa(jobs={"j1": job}), "s3": FakeS3(objs)}
    r = api.handler(_ev("GET", f"/jobs/j1{route}"))
    assert not [t for t in LEAK if t in r["body"]], r["body"]
    return r["statusCode"], json.loads(r["body"])


@pytest.mark.parametrize("status,display", [("uploading", "waiting_upload"), ("queued", "queued"), ("running", "analyzing"),
                                            ("ok", "done"), ("partial", "done_partial"), ("failed", "failed"),
                                            ("retry_later", "failed")])
def test_job_object_shape_and_display_status(status, display):
    code, body = _call(status, "partial_b_failed" if status == "partial" else "ok_copyright_care")
    assert code == 200 and set(body) == JOB_KEYS
    assert (body["status"], body["display_status"], body["source_id"]) == (status, display, None)
    assert body["risk_model"] == ("risk-labels/v2.3.8" if status in ("ok", "partial") else None)
    if status in ("partial", "failed", "retry_later"):   # §2-1: 이 상태들에서 error non-null
        assert set(body["error"]) == {"code", "message", "retryable", "fault"}
    else:
        assert body["error"] is None


def test_job_object_error_codes():
    assert _call("failed", error="VIDEO_TOO_LONG: 2000초")[1]["error"]["code"] == "VIDEO_TOO_LONG"
    assert _call("failed", error="LLM_BUDGET_EXCEEDED: x")[1]["error"]["retryable"] is False   # R3 보류: 재시도·재과금 유도 금지
    assert _call("partial", "partial_b_failed")[1]["error"]["code"] == "ANALYSIS_INCOMPLETE"
    assert _call("partial", "copyright_failed_c_uncertain")[1]["error"]["code"] == "COPYRIGHT_FAILED"


def test_job_object_partial_never_shown_complete():
    """R2: 워커 partial(C축만 미완료) → 고객 결과 ok 라도 작업 객체는 미완료 오류를 둔다."""
    body = _call("partial", "c_only_uncertain")[1]
    assert body["display_status"] == "done_partial" and body["error"]["code"] == "ANALYSIS_INCOMPLETE"


def test_job_object_survives_unreadable_internal_files():
    """리뷰 I3: 원본이 없거나 깨져도 상태 조회는 된다(risk_model null). 결과는 500."""
    api._clients = {"supa": FakeSupa(jobs={"j1": {"id": "j1", "user_id": "u-1", "status": "ok", "include_copyright": True,
                                                  "report_prefix": None}}),
                    "s3": FakeS3({"ai-output/j1/_internal/report.json": b"{broken"})}
    r = api.handler(_ev("GET", "/jobs/j1"))
    body = json.loads(r["body"])
    assert r["statusCode"] == 200 and body["display_status"] == "done" and body["risk_model"] is None
    assert api.handler(_ev("GET", "/jobs/j1/result"))["statusCode"] == 500


def test_job_object_ok_but_customer_partial_is_not_done():
    body = _call("ok", "partial_b_failed")[1]
    assert body["status"] == "ok" and body["display_status"] == "done_partial" and body["error"]["code"] == "ANALYSIS_INCOMPLETE"


def test_job_object_out_of_contract_status_is_500():
    code, body = _call("canceled")
    assert code == 500 and body["code"] == "INTERNAL"


def test_result_out_of_contract_status_is_500_not_not_ready():
    """M3: canceled 는 r3.4·contract.ts 상태 7개 밖 — 409 RESULT_NOT_READY(곧 나옴)로 보이지 않고 상태 조회와 같이 500."""
    code, body = _call("canceled", route="/result")
    assert code == 500 and body["code"] == "INTERNAL"


def test_result_ok_and_partial():
    code, body = _call("ok", route="/result")
    assert code == 200 and body["schema"] == "lavcca.result/v1" and body["status"] == "ok" and len(body["items"]) == 15
    code, body = _call("partial", "partial_b_failed", route="/result")
    assert code == 200 and body["status"] == "partial" and body["axes"]["B"]["level"] is None


def test_result_failed_job():
    code, body = _call("failed", route="/result", error="VIDEO_UNREADABLE: ffprobe")
    assert code == 200 and body["status"] == "failed" and body["error"]["code"] == "VIDEO_UNREADABLE" and body["items"] == []


@pytest.mark.parametrize("status", ["uploading", "queued", "running", "retry_later"])
def test_result_not_ready(status):
    code, body = _call(status, route="/result")
    assert code == 409 and body["code"] == "RESULT_NOT_READY"


def test_result_legacy():
    code, body = _call("ok", route="/result", mutate=lambda r, j: r["risk_scoring"].update(version="risk-labels/v2.3.1"))
    assert code == 409 and body["code"] == "LEGACY_RESULT"


@pytest.mark.parametrize("case", ["budget_exceeded", "transcript_gaps"])
def test_result_out_of_contract_is_500_not_safe(case, capsys):
    code, body = _call("partial", case, route="/result")
    assert code == 500 and body["code"] == "INTERNAL"
    assert "결과 변환 실패" in capsys.readouterr().out   # 운영 로그에 사유


def test_result_missing_internal_report_is_500():
    c = copy.deepcopy(FIX["ok_copyright_care"])
    api._clients = {"supa": FakeSupa(jobs={"j1": {"id": "j1", "user_id": "u-1", "status": "ok", "include_copyright": True,
                                                  "report_prefix": None}}),
                    "s3": FakeS3({"ai-output/j1/_internal/report.json": json.dumps(c["report"]).encode()})}
    assert api.handler(_ev("GET", "/jobs/j1/result"))["statusCode"] == 500


@pytest.mark.parametrize("route", ["", "/result", "/files"])
def test_other_users_job_is_404(route):
    code, body = _call("ok", route=route, user="u-2")
    assert code == 404 and body["code"] == "JOB_NOT_FOUND"


@pytest.mark.parametrize("method,path", [("POST", "/jobs/j1"), ("POST", "/jobs/j1/result"), ("GET", "/jobs"),
                                         ("GET", "/jobs/j1/result/x"), ("GET", "/jobs/j1/"), ("DELETE", "/jobs/j1")])
def test_undefined_routes_404(method, path):
    """GET /jobs 목록은 만들지 않는다(금지 사항)."""
    api._clients = {"supa": FakeSupa()}
    r = api.handler(_ev(method, path))
    assert r["statusCode"] == 404 and json.loads(r["body"])["code"] == "ROUTE_NOT_FOUND"


def test_job_object_reads_only_customer_columns():
    """DB 조회 열 = 허용 목록 + 결과 폴더(report_prefix)·원문 오류(error, 코드로만 바꿈). user_id·비용·입력 경로 없음."""
    assert set(api.CUSTOMER_JOB_FIELDS.split(",")) == {"id", "status", "input_name", "include_copyright", "created_at",
                                                       "submitted_at", "started_at", "finished_at", "error", "report_prefix"}
    assert api.CUSTOMER_FILES == () and "_internal/report.json" in api.INTERNAL_FILES
    assert set(api.DISPLAY_STATUS) == {"uploading", "queued", "running", "ok", "partial", "failed", "retry_later"}
    assert cr.SCHEMA == "lavcca.result/v1"
