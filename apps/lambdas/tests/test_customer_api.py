"""
P0-03 고객 API: GET /jobs/{id}(작업 객체 r3.4 §2-1)·GET /jobs/{id}/result(lavcca.result/v2). 가짜 S3·Supabase.
"""
import copy
import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import api   # noqa: E402
import customer_result as cr   # noqa: E402
from test_lambdas import FakeS3, FakeSupa, _ev, env   # noqa: E402,F401

FIX = json.loads((Path(__file__).parent / "fixtures/engine_v239_synthetic.json").read_text(encoding="utf-8"))["cases"]
JOB_KEYS = {"job_id", "status", "display_status", "input_name", "source_id", "include_copyright", "created_at",
            "submitted_at", "started_at", "finished_at", "size_bytes", "duration_sec", "risk_model", "error"}
LEAK = ("s3://", "ai-output", "_internal", "attempts/", "RuntimeError", "secret", "usd")


@pytest.fixture(autouse=True)
def _env(env):
    pass


def _call(status, case="ok_copyright_care", route="", error="RuntimeError: secret at s3://lake/x", mutate=None, user="u-1", **row):
    c = copy.deepcopy(FIX[case])
    if mutate:
        mutate(c["report"], c["job_result"])
    job = {"id": "j1", "user_id": user, "status": status, "input_name": "a.mp4", "include_copyright": True,
           "created_at": "2026-12-20T01:00:00+00:00", "submitted_at": None, "started_at": None, "finished_at": None,
           "error": error, "input_key": "uploads/j1/a.mp4", "report_prefix": None, "llm_cost_usd": 0.3, **row}
    objs = {"ai-output/j1/_internal/report.json": json.dumps(c["report"]).encode(),
            "ai-output/j1/_internal/job_result.json": json.dumps(c["job_result"]).encode()}
    api._clients = {"supa": FakeSupa(jobs={"j1": job}), "s3": FakeS3(objs)}
    r = api.handler(_ev("GET", f"/jobs/j1{route}"))
    assert not [t for t in LEAK if t in r["body"]], r["body"]
    return r["statusCode"], json.loads(r["body"])


@pytest.mark.parametrize("status,display", [("uploading", "waiting_upload"), ("queued", "queued"), ("running", "analyzing"),
                                            ("ok", "done"), ("partial", "done_partial"), ("failed", "failed"),
                                            ("retry_later", "failed"), ("canceled", "canceled")])
def test_job_object_shape_and_display_status(status, display):
    code, body = _call(status, "partial_b_failed" if status == "partial" else "ok_copyright_care")
    assert code == 200 and set(body) == JOB_KEYS
    # M2(PM 2026-12-21 4차): 다시 돌지 않는 retry_later 고객 작업은 최종 실패로 보인다
    assert (body["status"], body["display_status"], body["source_id"]) == ("failed" if status == "retry_later" else status, display, None)
    assert body["risk_model"] is None   # ai#49: 엔진·라벨 버전은 고객에게 내보내지 않는다(키는 웹 검증 때문에 남긴다)
    if status == "canceled":
        code, body = _call(status, error=None)
    if status in ("partial", "failed", "retry_later"):   # §2-1: 이 상태들에서 error non-null
        assert set(body["error"]) == {"code", "message", "retryable", "fault"}
    else:
        assert body["error"] is None


@pytest.mark.parametrize("raw,shown", [(1418116, 1418116), (None, None), (0, None), (-1, None), (True, None), ("1418116", None), (1.5, None)])
def test_job_size_is_the_stored_number_or_null(raw, shown):
    assert _call("queued", input_bytes=raw)[1]["size_bytes"] == shown
    assert _call("uploading")[1]["size_bytes"] is None   # 저장된 값이 없음


@pytest.mark.parametrize("raw,shown", [(60.0, 60.0), (720, 720), (None, None), (0, None), (-3, None), (True, None), ("60", None), (float("inf"), None)])
def test_job_length_is_the_result_number_or_null(raw, shown):
    def put(r, j):
        r["meta"]["duration_sec"] = j["duration_sec"] = raw
    code, body = _call("ok", mutate=put)
    assert (code, body["display_status"], body["duration_sec"]) == (200, "done", shown)
    assert _call("partial", "partial_b_failed", mutate=put)[1]["duration_sec"] == shown


def test_job_length_only_after_a_readable_result():
    def put(r, j):
        r["meta"]["duration_sec"] = 60.0

    def legacy(r, j):
        put(r, j)
        r["risk_scoring"]["version"] = "risk-labels/v2.3.1"

    def broken(r, j):
        put(r, j)
        r["risk_scoring"]["version"] = None
    for st in ("uploading", "queued", "running", "failed", "retry_later", "canceled"):
        assert _call(st, mutate=put)[1]["duration_sec"] is None
    for each in (legacy, broken):
        body = _call("ok", mutate=each, input_bytes=5)[1]
        assert (body["duration_sec"], body["size_bytes"]) == (None, 5)


def test_job_size_and_length_are_not_given_to_another_user():
    code, body = _call("ok", user="u-2", input_bytes=1418116)
    assert code == 404 and body["code"] == "JOB_NOT_FOUND" and not {"size_bytes", "duration_sec"} & set(body)


def test_job_object_error_codes():
    assert _call("failed", error="VIDEO_TOO_LONG: 2000초")[1]["error"]["code"] == "VIDEO_TOO_LONG"
    limit = _call("failed", error="LLM_BUDGET_EXCEEDED: x")[1]["error"]
    assert (limit["code"], limit["retryable"]) == ("ANALYSIS_LIMIT_REACHED", False)   # R3: 재시도·재과금 유도 금지
    assert _call("failed", error="RuntimeError: secret at s3://lake/x")[1]["error"]["retryable"] is False   # S-13
    assert _call("partial", "partial_b_failed")[1]["error"]["code"] == "ANALYSIS_INCOMPLETE"
    assert _call("partial", "copyright_failed_c_uncertain")[1]["error"]["code"] == "COPYRIGHT_FAILED"


def test_job_object_partial_never_shown_complete():
    """R2: 워커 partial(C축만 미완료) → 작업 객체와 결과가 같은 partial·같은 오류."""
    body = _call("partial", "c_only_uncertain", error="PARTIAL_RECORD_ONLY: C02")[1]
    assert body["display_status"] == "done_partial" and body["error"]["code"] == "REFERENCE_INCOMPLETE"
    result = _call("partial", "c_only_uncertain", route="/result", error="PARTIAL_RECORD_ONLY: C02")[1]
    assert (result["status"], result["error"]) == (body["status"], body["error"])


def test_job_object_survives_unreadable_internal_files():
    """S-5(PM 2026-12-21): 원본이 없거나 깨져 결과를 못 만들면 상태 조회는 되지만 완료로 보이지 않는다. 결과는 500."""
    api._clients = {"supa": FakeSupa(jobs={"j1": {"id": "j1", "user_id": "u-1", "status": "ok", "include_copyright": True,
                                                  "report_prefix": None}}),
                    "s3": FakeS3({"ai-output/j1/_internal/report.json": b"{broken"})}
    r = api.handler(_ev("GET", "/jobs/j1"))
    body = json.loads(r["body"])
    assert r["statusCode"] == 200 and body["display_status"] == "failed" and body["risk_model"] is None
    assert (body["error"]["code"], body["error"]["retryable"]) == ("ANALYSIS_FAILED", False)
    assert api.handler(_ev("GET", "/jobs/j1/result"))["statusCode"] == 500


@pytest.mark.parametrize("response", [None, {"Error": {"Code": "SlowDown"}}])
def test_a_passing_s3_error_is_not_a_final_failure(response):
    """잠깐 못 읽으면 503(다시 조회). 200 + failed 로 답하면 웹이 조회를 멈춘다."""
    assert _call("ok")[1]["display_status"] == "done"
    s3, real = api._clients["s3"], api._clients["s3"].get_object
    class Slow(Exception): ...
    Slow.response = response
    def down(**k): raise Slow()
    s3.get_object = down
    r = api.handler(_ev("GET", "/jobs/j1"))
    assert (r["statusCode"], json.loads(r["body"])["code"]) == (503, "UPSTREAM_UNAVAILABLE")
    s3.get_object = real
    assert json.loads(api.handler(_ev("GET", "/jobs/j1"))["body"])["display_status"] == "done"


@pytest.mark.parametrize("path", ["submit", "cancel"])
@pytest.mark.parametrize("st", ["retry_later", "partial"])
def test_refusal_text_has_no_internal_status(st, path):
    _call(st, "partial_b_failed")
    r = api.handler(_ev("POST", f"/jobs/j1/{path}", {}))
    assert r["statusCode"] == 409 and "status" not in json.loads(r["body"])["error"] and st not in r["body"]


def test_job_object_ok_but_customer_partial_is_not_done():
    body = _call("ok", "partial_b_failed")[1]
    assert body["status"] == "partial" and body["display_status"] == "done_partial" and body["error"]["code"] == "ANALYSIS_INCOMPLETE"


def test_job_object_unverified_engine_version_is_not_done():
    """S-5: 검증 안 된 엔진 버전(v2.4.0 등) — 결과는 500, 상태는 완료가 아니다. 구 엔진(D6)은 r3.4 그대로 done + 409."""
    def newer(r, j):
        r["risk_scoring"]["version"] = "risk-labels/v2.4.0"

    def older(r, j):
        r["risk_scoring"]["version"] = "risk-labels/v2.3.1"
    assert _call("ok", mutate=newer)[1]["display_status"] == "failed" and _call("ok", route="/result", mutate=newer)[0] == 500
    assert (_call("ok", mutate=older)[1]["display_status"], _call("ok", mutate=older)[1]["error"]) == ("done", None)
    for v in ("risk-labels/v2.3.8", "risk-labels/v2.3.5", "risk-labels/v2.3.2"):   # v2.3.9 미만은 이전 결과 형식 — 완료 유지, 결과는 409(재분석을 권하지 않는다)
        def old(r, j, v=v):
            r["risk_scoring"]["version"] = v
        assert _call("ok", mutate=old)[1]["display_status"] == "done"
        code, body = _call("ok", route="/result", mutate=old)
        assert (code, body["code"]) == (409, "LEGACY_RESULT") and "다시 분석" not in body["error"] and "보존" not in body["error"]   # L-6(PM 6차)
    for v in ("risk-labels/v2.3", None, "risk-labels/v2.3.8-rc1"):   # N-3: 손상된 결과는 구버전 완료가 아니라 변환 실패
        def bad(r, j, v=v):
            r["risk_scoring"]["version"] = v
        st = _call("ok", mutate=bad)[1]
        assert (st["status"], st["display_status"], st["error"]["code"], st["error"]["retryable"]) == ("ok", "failed", "ANALYSIS_FAILED", False)
        assert _call("ok", route="/result", mutate=bad)[0] == 500
        assert st["risk_model"] is None   # 형식이 깨진 값을 그대로 돌려주지 않는다

    def v238(r, j):   # 독립 재검수 차단 지적: main v2.3.8 의 reason 은 내부 근거 — 결과로 나가지 않는다
        r["risk_scoring"]["version"] = "risk-labels/v2.3.8"
        for h in r["risk_scoring"]["hits"]:
            h.pop("score_note", None)
            h["reason"] = "S=0.8 P=0.8 CM2 내부근거MARK"
    code, body = _call("ok", route="/result", mutate=v238)
    assert (code, body["code"]) == (409, "LEGACY_RESULT") and "내부근거MARK" not in json.dumps(body, ensure_ascii=False)
    st = _call("ok", mutate=v238)[1]
    assert st["display_status"] == "done" and "내부근거MARK" not in json.dumps(st, ensure_ascii=False)
    legacy_partial = _call("partial", mutate=older)[1]   # 구 엔진 부분 분석: error 없이 보이지 않는다
    assert (legacy_partial["display_status"], legacy_partial["error"]["code"]) == ("done_partial", "ANALYSIS_INCOMPLETE")


def test_job_object_out_of_contract_status_is_500():
    code, body = _call("weird")
    assert code == 500 and body["code"] == "INTERNAL"


@pytest.mark.parametrize("route", ["/result", "/files"])
def test_canceled_job_has_no_result_and_is_not_waiting(route):
    """M3(PM 2026-12-21): canceled 는 끝난 상태 — 409 RESULT_NOT_READY(곧 나옴)·500 이 아니라 409 JOB_CANCELED."""
    code, body = _call("canceled", route=route)
    assert code == 409 and body["code"] == "JOB_CANCELED"
    job = _call("canceled")[1]
    assert (job["status"], job["display_status"], job["error"]) == ("canceled", "canceled", None)


def test_result_ok_and_partial():
    code, body = _call("ok", route="/result")
    assert code == 200 and body["schema"] == "lavcca.result/v2" and body["status"] == "ok" and len(body["items"]) == 15
    assert "engine" not in body and not re.search(r"risk-labels|label_code|hit_score|[A-CG][0-9]{2}L[0-9]{2}", json.dumps(body, ensure_ascii=False))
    code, body = _call("partial", "partial_b_failed", route="/result")
    assert code == 200 and body["status"] == "partial" and body["axes"]["B"]["level"] is None


def test_result_failed_job():
    code, body = _call("failed", route="/result", error="VIDEO_UNREADABLE: ffprobe")
    assert code == 200 and body["status"] == "failed" and body["error"]["code"] == "VIDEO_UNREADABLE" and body["items"] == []


def test_retry_later_is_a_final_failure_in_both_status_and_result():
    """M2(PM 2026-12-21 4차): 상태 조회와 결과 조회가 같은 뜻 — 실패, 재요청 권장 없음. DB 상태는 바꾸지 않는다."""
    for err, want in (("Gemini 일시 장애로 판정 누락: B", "UPSTREAM_TRANSIENT"), ("태스크 중지 요청(SIGTERM)", "INTERRUPTED")):
        (c1, job), (c2, res) = _call("retry_later", error=err), _call("retry_later", route="/result", error=err)
        assert (c1, c2) == (200, 200) and job["status"] == res["status"] == "failed" and job["display_status"] == "failed"
        assert job["error"] == res["error"] and (job["error"]["code"], job["error"]["retryable"]) == (want, False)
        assert res["items"] == [] and res["axes"] is None


@pytest.mark.parametrize("status", ["uploading", "queued", "running"])
def test_result_not_ready(status):
    code, body = _call(status, route="/result")
    assert code == 409 and body["code"] == "RESULT_NOT_READY" and status not in body["error"] and "status" not in body["error"]   # PD-04 22번


def test_result_legacy():
    code, body = _call("ok", route="/result", mutate=lambda r, j: r["risk_scoring"].update(version="risk-labels/v2.3.1"))
    assert code == 409 and body["code"] == "LEGACY_RESULT"


@pytest.mark.parametrize("case", ["budget_exceeded", "transcript_gaps"])
def test_result_limit_and_transcript_gaps_are_partial_not_500(case):
    """R1·R4(PM 2026-12-21): 결과를 막지 않고 부분 분석으로 낸다. 작업 객체도 같은 상태."""
    code, body = _call("partial", case, route="/result", error=None)
    assert code == 200 and body["status"] == "partial" and body["error"]["code"] == "ANALYSIS_INCOMPLETE"
    assert _call("partial", case, error=None)[1]["display_status"] == "done_partial"


@pytest.mark.parametrize("name", ["report", "job_result"])
@pytest.mark.parametrize("bad", [None, b"", b"{", b"[]", b'"x"'])
@pytest.mark.parametrize("st", ["ok", "partial"])
def test_lost_or_broken_original_is_never_shown_as_done(name, bad, st):   # PM 90차 C12: 목록·상세·결과가 서로 다른 말을 하지 않는다
    _call(st)
    key = f"ai-output/j1/_internal/{name}.json"
    class Gone(Exception): response = {"Error": {"Code": "NoSuchKey"}}
    real = api._clients["s3"].get_object
    def get(**k):
        if k["Key"] != key:
            return real(**k)
        if bad is None:
            raise Gone()
        return {"Body": __import__("io").BytesIO(bad)}
    api._clients["s3"].get_object = get
    detail, result = (api.handler(_ev("GET", "/jobs/j1" + r)) for r in ("", "/result"))
    assert (detail["statusCode"], json.loads(detail["body"])["display_status"], result["statusCode"]) == (200, "failed", 500)
    listed = json.loads(api.handler(_ev("GET", "/jobs"))["body"])["jobs"]
    assert [j["display_status"] for j in listed if j["job_id"] == "j1"][0] in ("finished", "failed")   # 목록은 완료라고 단정하지 않는다


def test_result_out_of_contract_is_500_not_safe(capsys):
    code, body = _call("ok", route="/result", mutate=lambda r, j: r["risk_scoring"]["items"].pop("C02"))
    assert code == 500 and body["code"] == "INTERNAL"
    assert "결과 변환 실패" in capsys.readouterr().out   # 운영 로그에 사유


def test_result_missing_internal_report_is_500():
    c = copy.deepcopy(FIX["ok_copyright_care"])
    api._clients = {"supa": FakeSupa(jobs={"j1": {"id": "j1", "user_id": "u-1", "status": "ok", "include_copyright": True,
                                                  "report_prefix": None}}),
                    "s3": FakeS3({"ai-output/j1/_internal/report.json": json.dumps(c["report"]).encode()})}
    class Gone(Exception): response = {"Error": {"Code": "NoSuchKey"}}   # 실제 S3 의 없는 객체
    def gone(**k): raise Gone()
    api._clients["s3"].get_object = gone
    assert api.handler(_ev("GET", "/jobs/j1/result"))["statusCode"] == 500


@pytest.mark.parametrize("route", ["", "/result", "/files"])
def test_other_users_job_is_404(route):
    code, body = _call("ok", route=route, user="u-2")
    assert code == 404 and body["code"] == "JOB_NOT_FOUND"


@pytest.mark.parametrize("method,path", [("POST", "/jobs/j1"), ("POST", "/jobs/j1/result"), ("DELETE", "/jobs"),
                                         ("GET", "/jobs/j1/result/x"), ("GET", "/jobs/j1/"), ("DELETE", "/jobs/j1")])
def test_undefined_routes_404(method, path):
    """정의하지 않은 경로는 404. 목록 GET /jobs 는 S-8 승인으로 있다(test_customer_job_list) — 여기에는 없다."""
    api._clients = {"supa": FakeSupa()}
    r = api.handler(_ev(method, path))
    assert r["statusCode"] == 404 and json.loads(r["body"])["code"] == "ROUTE_NOT_FOUND"


def test_every_customer_route_in_template_is_handled():
    """PM 9차: API 템플릿의 고객 경로(내부 제외)는 전부 api.handler 가 처리한다 — 템플릿만 있고 코드가 404 인 경로 없음."""
    import re as _re
    tpl = (Path(__file__).resolve().parents[3] / "infra/aws/cloudformation/lavcca-api-dev.yaml").read_text(encoding="utf-8")
    routes = [r for r in _re.findall(r'RouteKey:\s*"?([A-Z]+ /[^",]+)', tpl) if "/internal/" not in r]
    assert "GET /jobs" in routes
    for route in routes:
        method, path = route.split(" ", 1)
        api._clients = {"supa": FakeSupa()}
        r = api.handler(_ev(method, path.replace("{id}", "j1"), body={} if method == "POST" else None))
        assert json.loads(r["body"]).get("code") != "ROUTE_NOT_FOUND", route


def test_job_object_reads_only_customer_columns():
    """DB 조회 열 = 허용 목록 + 결과 폴더(report_prefix)·원문 오류(error, 코드로만 바꿈)·크기(input_bytes, size_bytes 로 냄). user_id·비용·입력 경로 없음."""
    assert set(api.CUSTOMER_JOB_FIELDS.split(",")) == {"id", "status", "input_name", "include_copyright", "created_at",
                                                       "submitted_at", "started_at", "finished_at", "error", "report_prefix", "input_bytes"}
    assert api.CUSTOMER_FILES == () and "_internal/report.json" in api.INTERNAL_FILES
    assert set(api.DISPLAY_STATUS) == {"uploading", "queued", "running", "ok", "partial", "failed", "retry_later", "canceled"}
    assert cr.SCHEMA == "lavcca.result/v2"


@pytest.mark.parametrize("status, msg", [("running", "아직 결과가 준비되지 않았습니다."), ("failed", "결과 파일이 없습니다."),
                                         ("retry_later", "결과 파일이 없습니다.")])
def test_files_not_ready_wording_hides_internal_state(status, msg):
    """PD-04 22번(PM 6차): 고객 문구에 내부 작업 상태값(retry_later 등)을 넣지 않는다. 실패한 작업에 "아직"이라고 하지 않는다."""
    code, body = _call(status, route="/files")
    assert (code, body) == (409, {"code": "RESULT_NOT_READY", "error": msg})


# ── 과거 partial 인데 필수 분석이 전부 미판정인 작업(DEF-BE-PARTIAL-HIST) ─────────────────────────
def _lost(r, j):
    """저장된 원본을 '전부 일시 실패 + 불명확' 모양으로. 저작권은 실패."""
    r["risk_scoring"].update(evaluation_status="failed", hits=[])
    for v in r["risk_scoring"]["items"].values():
        v.update(status="NOT_CHECKED", status_reason="evaluation_failed", level=None)
    r["meta"]["natam_evaluation_status"] = "failed"
    j.update(job_id="j1", status="partial", copyright_ok=False, quality={"natam_evaluation_status": "failed"})


@pytest.mark.parametrize("error,want", [("LLM_RESULT_UNKNOWN: x(단계 risk)", "RESULT_UNCONFIRMED"),
                                        ("LLM_BUDGET_EXCEEDED: x(단계 risk) — y", "ANALYSIS_LIMIT_REACHED")])
def test_old_partial_without_any_judgment_reads_as_failed(monkeypatch, error, want):
    code, res = _call("partial", route="/result", error=error, mutate=_lost)
    assert (code, res["status"], res["error"]["code"], res["items"], res["axes"]) == (200, "failed", want, [], None)
    assert res["copyright"]["check_status"] == "failed" and res["copyright"]["status"] == "failed"   # 저작권 검사도 실패한 작업
    code, job = _call("partial", error=error, mutate=_lost)
    assert (code, job["status"], job["display_status"], job["error"]) == (200, "failed", "failed", res["error"])
    code, body = _call("partial", route="/files", error=error, mutate=_lost)
    assert code == 409 and (body["code"], body["error"]) == ("RESULT_NOT_READY", "결과 파일이 없습니다.")
    assert api._clients["supa"].jobs["j1"]["status"] == "partial"             # 저장된 상태는 그대로
    rows = [dict(api._clients["supa"].jobs["j1"])]                             # 가짜 DB 는 in.(…) 목록 조회를 모른다
    monkeypatch.setattr(api._clients["supa"], "select", lambda table, params: rows)
    assert api._unconvertible_recent("u-1") == ["j1"]                          # 일일 한도 면제 자격도 그대로


def _lost_copyright_ok(r, j):
    """실제 엔진 모양(v2.3.9·v2.4.2 확인): 필수 분석이 전부 실패해도 저작권이 유효하면 B03 만 저작권 등급으로 채워진다."""
    _lost(r, j)
    r["risk_scoring"]["items"]["B03"].update(status="CHECKED", status_reason="copyright_detector", level="CARE")
    j.update(copyright_ok=True)


@pytest.mark.parametrize("error,want", [("LLM_RESULT_UNKNOWN: x(단계 risk)", "RESULT_UNCONFIRMED"),
                                        ("LLM_BUDGET_EXCEEDED: x(단계 risk) — y", "ANALYSIS_LIMIT_REACHED")])
def test_old_partial_with_only_copyright_reads_as_failed(monkeypatch, error, want):
    """DEF-BE-COPYRIGHT-ONLY-HIST: 500 이 아니라 전체 분석 실패. 저작권 결과는 고객에게 주지 않고(별도 계약 전) 원본은 그대로 둔다."""
    code, res = _call("partial", route="/result", error=error, mutate=_lost_copyright_ok)
    assert (code, res["status"], res["error"]["code"], res["items"], res["axes"]) == (200, "failed", want, [], None)
    assert (res["copyright"]["level"], res["copyright"]["suggestion"]) == (None, None)
    # PM 57차: 검사는 됐으나 제공하지 않음을 선택 칸으로 알린다. 기존 칸과 값은 그대로
    assert res["copyright"] == {"requested": True, "status": "failed", "level": None, "suggestion": None, "check_status": "checked"}
    code, job = _call("partial", error=error, mutate=_lost_copyright_ok)
    assert (code, job["status"], job["display_status"], job["error"]) == (200, "failed", "failed", res["error"])
    code, body = _call("partial", route="/files", error=error, mutate=_lost_copyright_ok)
    assert (code, body["code"]) == (409, "RESULT_NOT_READY")
    assert api._clients["supa"].jobs["j1"]["status"] == "partial"
    raw = json.loads(api._clients["s3"].objects["ai-output/j1/_internal/report.json"])
    assert raw["copyright"]["summary"]["overall_risk_level"] == "LOW"
    rows = [dict(api._clients["supa"].jobs["j1"])]
    monkeypatch.setattr(api._clients["supa"], "select", lambda table, params: rows)
    assert api._unconvertible_recent("u-1") == ["j1"]


CLASH = {   # 저작권 기록끼리 어긋나면 단정하지 않는다
    "저작권 등급과 B03 이 다름": lambda r, j: r["risk_scoring"]["items"]["B03"].update(level="ALERT"),
    "B03 이 다른 판정으로 검사됨": lambda r, j: r["risk_scoring"]["items"]["B03"].update(status_reason=None),
    "저작권 실패인데 B03 검사됨": lambda r, j: j.update(copyright_ok=False),
    "저작권 요청 여부가 다름": lambda r, j: j.update(copyright_requested=False),
    "다른 항목도 판정됨": lambda r, j: r["risk_scoring"]["items"]["A01"].update(status="CHECKED", level="SAFE"),
}


@pytest.mark.parametrize("name", CLASH)
def test_clashing_copyright_records_keep_the_old_behaviour(name):
    def mutate(r, j):
        _lost_copyright_ok(r, j)
        CLASH[name](r, j)
    assert _call("partial", route="/result", mutate=mutate)[0] == 500
    assert _call("partial", mutate=mutate)[1]["error"]["code"] == "ANALYSIS_FAILED"


DOUBT = {   # 하나라도 어긋나거나 없으면 단정하지 않는다
    "항목 하나는 판정됨": lambda r, j: r["risk_scoring"]["items"]["A01"].update(status="CHECKED", level="SAFE"),
    "등급이 남아 있음": lambda r, j: r["risk_scoring"]["items"]["A01"].update(level="CARE"),
    "판정 불가 항목": lambda r, j: r["risk_scoring"]["items"]["A01"].update(status="UNCERTAIN"),
    "히트가 있음": lambda r, j: r["risk_scoring"].update(hits=[{"label": "A01L01", "score_note": "x"}]),
    "항목이 빠짐": lambda r, j: r["risk_scoring"]["items"].pop("C02"),
    "리포트 기록 없음": lambda r, j: r["meta"].pop("natam_evaluation_status"),
    "리포트 기록 어긋남": lambda r, j: r["meta"].update(natam_evaluation_status="partial"),
    "워커 기록 없음": lambda r, j: j.pop("quality"),
    "워커 기록 어긋남": lambda r, j: j["quality"].update(natam_evaluation_status="ok"),
    "다른 작업의 기록": lambda r, j: j.update(job_id="j2"),
    "저작권은 유효한데 B03 미검사": lambda r, j: j.update(copyright_ok=True),
    "저작권 기록 없음": lambda r, j: j.pop("copyright_ok"),
    "저작권 요청 여부가 다름": lambda r, j: j.update(copyright_requested=False),
    "검증 안 된 엔진": lambda r, j: r["risk_scoring"].update(version="risk-labels/v9.9.9"),
}


@pytest.mark.parametrize("name", DOUBT)
def test_doubtful_old_partial_keeps_the_old_behaviour(name):
    def mutate(r, j):
        _lost(r, j)
        DOUBT[name](r, j)
    assert _call("partial", route="/result", mutate=mutate)[0] == 500
    code, job = _call("partial", mutate=mutate)
    assert (code, job["status"], job["display_status"], job["error"]["code"]) == (200, "partial", "failed", "ANALYSIS_FAILED")
    assert _call("partial", route="/files", mutate=mutate)[0] == 200


@pytest.mark.parametrize("status,case", [("partial", "partial_b_failed"), ("partial", "c_only_uncertain"), ("ok", "ok_copyright_care")])
def test_judged_jobs_keep_result_and_files(status, case):
    assert _call(status, case, route="/result")[1]["status"] == status
    assert _call(status, case, route="/files")[0] == 200


def test_files_still_served_when_internal_record_is_unreadable(monkeypatch):
    monkeypatch.setattr(api, "_load_internal", lambda job: (_ for _ in ()).throw(TimeoutError("x")))
    assert _call("partial", route="/files", mutate=_lost)[0] == 200


def test_copyright_check_status_is_only_on_failed_results_read_from_stored_originals():
    """PM 57차 선택 칸: DB 가 failed 인 작업(원본을 읽지 않음)·정상 결과·요청하지 않은 작업에는 없다."""
    assert "check_status" not in _call("failed", route="/result", error="판정 누락: x")[1]["copyright"]
    assert "check_status" not in _call("ok", route="/result")[1]["copyright"]
    job = {"id": "j1", "include_copyright": False}
    assert "check_status" not in api.customer_result.build_failed(job, api.customer_result.error_obj("ANALYSIS_FAILED"), True)["copyright"]
    assert api.customer_result.copyright_checked({"id": "j1", "include_copyright": True}, {"copyright": 3}, None) is None   # 읽을 수 없으면 단정하지 않는다


def test_customer_cancel_route_exists_only_behind_an_off_by_default_switch():
    """고객 취소 경로는 템플릿에 있지만 CustomerCancelEnabled=true 일 때만 생긴다 — 기본 배포에서는 게이트웨이가 404."""
    import re as _re
    tpl = (Path(__file__).resolve().parents[3] / "infra/aws/cloudformation/lavcca-api-dev.yaml").read_text(encoding="utf-8")
    block = tpl[tpl.index("  RouteCancelJob:"):tpl.index("  RouteMe:")]
    assert "Condition: CustomerCancelOn" in block and 'RouteKey: "POST /jobs/{id}/cancel"' in block
    assert _re.search(r'CustomerCancelEnabled:\n    Type: String\n    Default: "false"\n    AllowedValues: \["true", "false"\]', tpl)
    assert 'CustomerCancelOn: !Equals [!Ref CustomerCancelEnabled, "true"]' in tpl
    assert len(_re.findall(r"CustomerCancelOn", tpl)) == 2   # 조건 정의 1 + 경로 1 — 다른 자원은 이 스위치에 걸리지 않는다


@pytest.mark.parametrize("response", [None, {"Error": {"Code": "SlowDown"}}])
def test_result_passing_s3_error_is_503_like_status(response):
    """/result 도 잠깐 못 읽으면 503(상태 조회와 같음). 500 이면 웹이 다시 조회하지 않는다."""
    _call("ok")
    s3, real = api._clients["s3"], api._clients["s3"].get_object
    class Slow(Exception): ...
    Slow.response = response
    def down(**k): raise Slow()
    s3.get_object = down
    r = api.handler(_ev("GET", "/jobs/j1/result"))
    assert (r["statusCode"], json.loads(r["body"])["code"]) == (503, "UPSTREAM_UNAVAILABLE")
    class Gone(Exception): response = {"Error": {"Code": "NoSuchKey"}}
    def gone(**k): raise Gone()
    s3.get_object = gone   # 원본이 없는 것은 그대로 500
    assert api.handler(_ev("GET", "/jobs/j1/result"))["statusCode"] == 500
    s3.get_object = real
    assert api.handler(_ev("GET", "/jobs/j1/result"))["statusCode"] == 200


def test_every_api_switch_is_in_the_template_or_listed():
    """api.py 가 읽는 환경값이 템플릿에 없으면 손으로 넣은 값이 다음 스택 갱신 때 조용히 사라진다."""
    import pathlib, re
    root = pathlib.Path(api.__file__).resolve().parents[2]
    names = set(re.findall(r'(?:_env|getenv)\(\s*"([A-Z0-9_]+)"', pathlib.Path(api.__file__).read_text(encoding="utf-8")))
    names |= set(re.findall(r'_env="([A-Z0-9_]+)"', pathlib.Path(api.__file__).read_text(encoding="utf-8")))
    template = (root / "infra/aws/cloudformation/lavcca-api-dev.yaml").read_text(encoding="utf-8")
    # 아래 넷은 지금 모두 꺼짐·기본값이고 템플릿에 없다. 켜는 승인이 나면 같은 변경에서 템플릿 입력값을 추가하고 여기서 뺀다
    # (콘솔에서 손으로만 넣으면 다음 스택 갱신 때 사라진다).
    by_hand = {"PUBLIC_GENRE_ENABLED", "CUSTOMER_MAX_VIDEO_SEC", "CREATE_IDEMPOTENCY_ENABLED", "DAILY_FAULT_EXEMPT_MAX"}
    by_runtime = {n for n in names if n.startswith("AWS_")}
    missing = {n for n in names - by_hand - by_runtime if not re.search(rf"^\s+{n}:", template, re.M)}
    assert not missing, missing
    assert by_hand <= names and not {n for n in by_hand if re.search(rf"^\s+{n}:", template, re.M)}


# ── PM 99차 C08: 같은 작업이 화면마다 다른 상태로 보이지 않는다 ─────────────────────────
def _held_only(r, j):
    """옛 엔진이 ok 로 끝낸 결과인데, 하나뿐인 위험의 근거와 인용이 모두 비었다 → 고객 결과는 partial."""
    r["risk_scoring"]["hits"] = [dict(h, score_note="", evidence="", flags=["evidence_missing"]) for h in r["risk_scoring"]["hits"]]


@pytest.mark.parametrize("status,case,mutate", [("ok", "ok_copyright_care", None), ("ok", "ok_copyright_care", _held_only),
                                                ("partial", "partial_b_failed", None), ("partial", "c_only_uncertain", None)])
def test_job_result_and_files_say_the_same_status(status, case, mutate):
    seen = {route: _call(status, case, route=route, mutate=mutate)[1]["status"] for route in ("", "/result", "/files")}
    assert len(set(seen.values())) == 1, seen
    assert seen[""] == ("partial" if mutate else status)


@pytest.mark.parametrize("mutate,want", [(_lost, "failed"), (_lost_copyright_ok, "checked")])
def test_failed_job_tells_whether_the_copyright_check_finished(monkeypatch, mutate, want):
    """새 워커는 전 항목 미판정을 failed 로 끝낸다 — 과거 partial 과 같은 선택 칸을 싣는다. 등급은 여전히 주지 않는다."""
    monkeypatch.setenv("OUTPUT_BUCKET", "lake")
    real = api._job_by_owner
    monkeypatch.setattr(api, "_job_by_owner", lambda *a, **k: dict(real(*a, **k), report_prefix="s3://lake/ai-output/j1/"))
    code, res = _call("failed", route="/result", error="LLM_RESULT_UNKNOWN: x", mutate=mutate)
    assert (code, res["status"], res["copyright"]["check_status"], res["copyright"]["status"], res["copyright"]["level"]) == (200, "failed", want, "failed", None)
    monkeypatch.setattr(api, "_load_internal", lambda job: (_ for _ in ()).throw(TimeoutError("x")))
    code, res = _call("failed", route="/result", error="LLM_RESULT_UNKNOWN: x", mutate=mutate)
    assert code == 200 and "check_status" not in res["copyright"]                # 읽지 못하면 단정하지 않는다


# ── PM 100차 C09~C15: 실패 작업에서 원본을 읽는 것은 저작권 검사 상태 하나뿐이다 ─────────────────
def _failed_result(monkeypatch, mutate=None, prefix="s3://lake/ai-output/j1/", **over):
    monkeypatch.setenv("OUTPUT_BUCKET", "lake")
    real = api._job_by_owner
    monkeypatch.setattr(api, "_job_by_owner", lambda *a, **k: (j := real(*a, **k)) and dict(j, report_prefix=prefix, **over))
    def stored(r, j):
        j["job_id"] = "j1"                                                                  # 워커가 늘 적는 칸
        if mutate:
            mutate(r, j)
    return _call("failed", route="/result", error="LLM_RESULT_UNKNOWN: x", mutate=stored)


def test_failed_result_adds_only_the_check_status(monkeypatch):
    """등급·위험·증거가 든 원본이어도 고객에게 더 나가는 것은 checked·failed 한 단어다."""
    code, got = _failed_result(monkeypatch)
    monkeypatch.undo()
    monkeypatch.setenv("OUTPUT_BUCKET", "lake")
    base = _call("failed", route="/result", error="LLM_RESULT_UNKNOWN: x")[1]                # 결과 폴더가 없는 실패 작업
    assert code == 200 and got["copyright"].pop("check_status") in ("checked", "failed") and "check_status" not in base["copyright"]
    assert {k: v for k, v in got.items() if k != "generated_at"} == {k: v for k, v in base.items() if k != "generated_at"}


def _set(where, key, value):
    def change(r, j):
        (j if where == "job" else r["risk_scoring"] if where == "scoring" else r)[key] = value
    return change


@pytest.mark.parametrize("mutate", [
    _set("job", "copyright_ok", None), _set("job", "copyright_ok", "true"), _set("job", "copyright_requested", False), _set("job", "job_id", "other"),
    lambda r, j: j.clear(), lambda r, j: r.clear(), _set("scoring", "version", "risk-labels/v2.3.7"), _set("scoring", "version", "risk-labels/v9.9.9"),
    _set("scoring", "version", None), _set("report", "risk_scoring", None)],
    ids=["안 적힘", "형식 틀림", "요청 불일치", "다른 작업", "빈 기록", "빈 리포트", "옛 판", "모르는 판", "판 없음", "판정 없음"])
def test_damaged_or_old_originals_never_guess_the_check_status(monkeypatch, mutate):
    code, res = _failed_result(monkeypatch, mutate)
    assert code == 200 and res["status"] == "failed" and "check_status" not in res["copyright"]


def test_other_users_and_other_folders_are_never_read(monkeypatch):
    read = []
    real = api._load_internal
    monkeypatch.setattr(api, "_load_internal", lambda job: read.append(1) or real(job))
    monkeypatch.setenv("OUTPUT_BUCKET", "lake")
    assert _call("failed", route="/result", user="someone-else")[0] == 404 and read == []      # 소유 확인이 먼저
    code, res = _failed_result(monkeypatch, prefix="s3://lake/ai-output/j2/")
    assert code == 200 and "check_status" not in res["copyright"]                            # 남의 폴더를 가리키는 기록은 읽지 않는다


def test_failed_job_looks_failed_everywhere_and_gives_no_files(monkeypatch):
    monkeypatch.setenv("OUTPUT_BUCKET", "lake")
    seen = {r: _call("failed", route=r, error="LLM_RESULT_UNKNOWN: x") for r in ("", "/result", "/files")}
    assert (seen[""][1]["status"], seen["/result"][1]["status"]) == ("failed", "failed")
    assert seen["/files"][0] == 409 and "files" not in seen["/files"][1]
