"""
LLM Proxy(llm_proxy.py)·작업 토큰(jobtoken.py) 단위 시험. AWS·Supabase·Gemini 호출 없음(전부 가짜).
PM 요구: 작업 소유권 검증(4겹), Proxy 우회 방지(키 헤더 미전달·상한 강제), 중복 호출 방지(call_id → DB), 원자적 비용 통제
(gate 결과를 HTTP 로 정확히 — 예산·중단은 403 으로 엔진 재시도를 막는다), 공용 격리(상태 기록은 sandbox·그 작업·그 시도만).
DB 쪽 의미(잠금·상한·중복·정산)는 infra/supabase/tests/0012_test.sql·run_isolated_0012.sh.
"""
import http.client
import base64
import io
import json
import sys
import urllib.error
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import jobtoken     # noqa: E402
import llm_proxy    # noqa: E402

KEY = "k" * 40
JOB, ATT = "sbx1", "aaaaaaaa-0000-4000-8000-000000000001"
TASK = "0123456789abcdef0123456789abcdef"
CALL = "cccccccc-0000-4000-8000-000000000001"
ROLE = "LavccaSandboxTaskRole"
PRICES = {"gemini-3.8-flash": {"in": 0.75, "out": 3.75}}


class FakeECS:
    def __init__(self):
        self.calls = 0
        self.task = {"taskArn": f"arn:aws:ecs:ap-northeast-2:111122223333:task/lavcca-sandbox/{TASK}", "lastStatus": "RUNNING",
                     "taskDefinitionArn": "arn:aws:ecs:ap-northeast-2:111122223333:task-definition/lavcca-sandbox-worker:4",
                     "startedBy": f"job-{JOB}",
                     "overrides": {"containerOverrides": [
                         {"name": "worker", "command": ["--job-id", JOB, "--input", "s3://up/internal/jihu/sbx1/a.mp4",
                                                        "--attempt-id", ATT, "--no-copyright"]},
                         {"name": "signer", "environment": [{"name": "LAVCCA_JOB_TOKEN", "value": "x"}]}]}}

    def describe_tasks(self, cluster, tasks):
        self.calls += 1
        assert cluster == "lavcca-sandbox" and tasks == [TASK]
        return {"tasks": [self.task] if self.task else [], "failures": []}


ARGN = {"lavcca_llm_gate": ("p_job_id", "p_attempt_id", "p_call_id", "p_model", "p_max_usd"),
        "lavcca_llm_gate_v2": ("p_job_id", "p_attempt_id", "p_call_id", "p_model", "p_max_usd", "p_stage", "p_risk_calls"),
        "lavcca_llm_record": ("p_call_id", "p_status", "p_cost_usd", "p_in_tokens", "p_out_tokens", "p_detail")}


class FakeDb:
    """lavcca_llm_proxy 역할로 부르는 0012 함수 5개의 흉내(의미는 SQL 시험이 본다)."""

    def __init__(self):
        self.gate = {"ok": True, "code": "GRANTED"}
        self.auth = {"ok": True, "code": "LIVE"}
        self.rpcs, self.auths, self.updates, self.inserts, self.videos = [], [], [], [], []
        self.video = {"ok": True, "code": "SET"}
        self.fail = set()
        self.reject = {}          # 함수 → DbRejected http
        self.running = True

    def call(self, fn, *args):
        assert fn in llm_proxy.SIGS and len(args) == len(llm_proxy.SIGS[fn]), fn
        if fn in self.fail:
            raise llm_proxy.Unavailable(f"db {fn}")
        if fn in self.reject:
            raise llm_proxy.DbRejected(self.reject[fn], "22023")
        if fn in ("lavcca_sandbox_authorize", "lavcca_sandbox_authorize_v2"):
            self.auths.append(args)
            return self.auth
        if fn == "lavcca_sandbox_set_video_sec":
            self.videos.append(args)
            return self.video
        if fn == "lavcca_sandbox_job_update":
            self.updates.append(args)
            return 1 if self.running else 0
        if fn == "lavcca_sandbox_add_steps":
            self.inserts.append(args)
            return len(args[2]) if self.running else 0
        self.rpcs.append((fn, dict(zip(ARGN[fn], args))))
        return self.gate if fn in ("lavcca_llm_gate", "lavcca_llm_gate_v2") else {"ok": True, "code": "RECORDED"}


class FakeGemini:
    """urlopen 흉내. countTokens·generateContent 를 기록하고 정해진 응답을 돌려준다."""

    def __init__(self):
        self.reqs = []
        self.count = (200, {"totalTokens": 1000})
        self.gen = (200, {"candidates": [{"content": {"parts": [{"text": "{}"}]}}],
                          "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 200, "thoughtsTokenCount": 50}})
        self.raise_on_gen = None

    def __call__(self, req, timeout=None):
        method = req.full_url.rsplit(":", 1)[1]
        self.reqs.append((method, {k.lower(): v for k, v in req.header_items()}, json.loads(req.data)))
        if method == "generateContent" and self.raise_on_gen:
            raise self.raise_on_gen
        st, body = self.count if method == "countTokens" else self.gen
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        if st >= 400:
            raise urllib.error.HTTPError(req.full_url, st, "x", {}, io.BytesIO(raw))
        return _Resp(st, raw)

    def generated(self):
        return [r for r in self.reqs if r[0] == "generateContent"]


class _Resp(io.BytesIO):
    def __init__(self, status, raw):
        super().__init__(raw)
        self.status = status


@pytest.fixture
def w(monkeypatch):
    for k, v in {"SANDBOX_TASK_ROLES": json.dumps({"jihu": f"arn:aws:iam::111122223333:role/{ROLE}"}), "SANDBOX_CLUSTER": "lavcca-sandbox", "SANDBOX_TASK_FAMILY": "lavcca-sandbox-worker",
                 "LLM_PRICES_PER_1M": json.dumps(PRICES), "LLM_MAX_OUTPUT_TOKENS": "65536", "OUTPUT_BUCKET": "lake",
                 "LLM_PROXY_SECRET_ARN": "arn:secret"}.items():
        monkeypatch.setenv(k, v)
    ecs, sb, gem = FakeECS(), FakeDb(), FakeGemini()
    monkeypatch.setattr(llm_proxy, "_clients", {"ecs": ecs, "db": sb,
                                                "secret": (float("inf"), {"gemini_api_key": "PROXY-KEY"}), "token_key": (float("inf"), KEY)})
    monkeypatch.setattr(llm_proxy, "_owner_cache", {})
    monkeypatch.setattr(llm_proxy, "_count_calls", {})
    monkeypatch.setattr(llm_proxy, "_open", gem)

    class W:
        pass
    x = W()
    x.ecs, x.sb, x.gem = ecs, sb, gem
    return x


def tok(job=JOB, att=ATT, key=KEY, ttl=600):
    return jobtoken.mint(key, job, att, "jihu", ttl=ttl)


def ev(path=f"/v1beta/models/gemini-3.8-flash:generateContent", body=None, method="POST", query="", token=None,
       arn=f"arn:aws:sts::111122223333:assumed-role/{ROLE}/{TASK}", headers=None, b64=False):
    h = {"x-lavcca-job-token": tok() if token is None else token, "x-lavcca-call-id": CALL, "content-type": "application/json",
         "x-goog-api-key": "DUMMY-FROM-SANDBOX", **(headers or {})}
    raw = json.dumps({"contents": [{"role": "user", "parts": [{"text": "hi"}]}]} if body is None else body)
    if b64:
        raw = base64.b64encode(raw.encode()).decode()
    return {"requestContext": {"http": {"method": method}, "authorizer": {"iam": {"userArn": arn}}},
            "rawPath": path, "rawQueryString": query, "headers": h, "body": raw, "isBase64Encoded": b64}


def gate_args(w):
    return next(a for f, a in w.sb.rpcs if f == "lavcca_llm_gate")


def err(r):
    return json.loads(r["body"])["error"]["message"].split(": ", 1)[1]


# ── 작업 토큰 ─────────────────────────────────────────────────────
def test_token_roundtrip_and_rejections():
    t = tok()
    assert jobtoken.verify(KEY, t)["j"] == JOB
    body = t.split(".")[1]
    forged = json.loads(base64.urlsafe_b64decode(body + "=="))
    forged["j"] = "other"
    fb = base64.urlsafe_b64encode(json.dumps(forged).encode()).rstrip(b"=").decode()
    assert jobtoken.verify(KEY, f"v1.{fb}.{t.split('.')[2]}") is None          # 내용 바꿈
    assert jobtoken.verify("z" * 40, t) is None                                  # 다른 키
    assert jobtoken.verify(KEY, tok(ttl=-1)) is None                             # 만료
    assert jobtoken.verify(KEY, "v2" + t[2:]) is None and jobtoken.verify(KEY, "") is None and jobtoken.verify(KEY, "a.b") is None
    with pytest.raises(ValueError):
        jobtoken.mint("short", JOB, ATT, "jihu")
    with pytest.raises(ValueError):
        jobtoken.mint(KEY, "bad id!", ATT, "jihu")


# ── 경로·형식 ─────────────────────────────────────────────────────
@pytest.mark.parametrize("method,path", [
    ("GET", "/v1beta/models/gemini-3.8-flash:generateContent"),
    ("POST", "/v1beta/models/gemini-3.8-flash:batchEmbedContents"),
    ("POST", "/v1beta/models/gemini-3.8-flash:streamGenerateContent"),
    ("POST", "/upload/v1beta/files"),
    ("POST", "/rest/v1/rpc/lavcca_budget_settle"),
    ("PATCH", "/rest/v1/cost_ledger"),
    ("DELETE", "/rest/v1/jobs"),
])
def test_unknown_routes_404_without_any_call(w, method, path):
    r = llm_proxy.handler(ev(path, method=method))
    assert r["statusCode"] == 404
    assert w.ecs.calls == 0 and not w.sb.rpcs and not w.gem.reqs


def test_body_too_large_413(w):
    r = llm_proxy.handler(ev(body={"contents": "x" * (6 * 1024 * 1024)}))
    assert r["statusCode"] == 413 and not w.gem.reqs


# ── 소유권 4겹 ────────────────────────────────────────────────────
@pytest.mark.parametrize("arn", [
    "",                                                                             # IAM 정보 없음
    f"arn:aws:sts::111122223333:assumed-role/LavccaWorkerTaskRole/{TASK}",          # 공용 워커 역할
    "arn:aws:sts::111122223333:assumed-role/AWSReservedSSO_AI-Dev_abc/jihu",        # 노트북(SSO)
    f"arn:aws:iam::111122223333:user/{TASK}",
    f"arn:aws:sts::111122223333:assumed-role/{ROLE}/not-a-task-id",
])
def test_caller_must_be_sandbox_task(w, arn):
    r = llm_proxy.handler(ev(arn=arn))
    assert r["statusCode"] == 403 and err(r) == "OWNERSHIP"
    assert w.ecs.calls == 0 and not w.sb.rpcs and not w.gem.reqs


@pytest.mark.parametrize("mutate", [
    lambda t: t.update(lastStatus="STOPPED"),
    lambda t: t.update(startedBy="job-other"),
    lambda t: t.update(startedBy="ecs-svc"),
    lambda t: t.update(taskDefinitionArn="arn:aws:ecs:ap-northeast-2:1:task-definition/lavcca-worker:7"),   # 공용 family
    lambda t: t["overrides"]["containerOverrides"][0].update(command=["--job-id", JOB, "--attempt-id", "aaaaaaaa-0000-4000-8000-000000000009"]),
    lambda t: t["overrides"]["containerOverrides"][0].update(command=["--job-id", "other", "--attempt-id", ATT]),
    lambda t: t.clear(),                                                             # 다른 클러스터(조회 결과 없음)
])
def test_task_must_be_this_jobs_running_sandbox_task(w, mutate):
    mutate(w.ecs.task)
    r = llm_proxy.handler(ev())
    assert r["statusCode"] == 403 and not w.sb.rpcs and not w.gem.reqs


@pytest.mark.parametrize("token", [
    "",                                                         # 없음
    "v1.garbage.sig",
    "TOKEN_OTHER_JOB", "TOKEN_OTHER_ATTEMPT", "TOKEN_EXPIRED", "TOKEN_OTHER_KEY",
])
def test_job_token_must_match_task(w, token):
    t = {"TOKEN_OTHER_JOB": tok(job="sbx2"), "TOKEN_OTHER_ATTEMPT": tok(att="aaaaaaaa-0000-4000-8000-000000000002"),
         "TOKEN_EXPIRED": tok(ttl=-5), "TOKEN_OTHER_KEY": tok(key="q" * 40)}.get(token, token)
    r = llm_proxy.handler(ev(token=t))
    assert r["statusCode"] == 403 and not w.sb.rpcs and not w.gem.reqs


def test_describe_tasks_cached_and_failure_is_503(w):
    assert llm_proxy.handler(ev())["statusCode"] == 200
    assert llm_proxy.handler(ev())["statusCode"] == 200
    assert w.ecs.calls == 1
    llm_proxy._owner_cache.clear()
    w.ecs.describe_tasks = lambda **k: (_ for _ in ()).throw(RuntimeError("throttled"))
    n = len(w.gem.reqs)
    r = llm_proxy.handler(ev())
    assert r["statusCode"] == 503 and len(w.gem.reqs) == n


# ── 호출 형식·상한 ─────────────────────────────────────────────────
def test_model_allowlist_and_call_id(w):
    assert llm_proxy.handler(ev("/v1beta/models/gemini-9-ultra:generateContent"))["statusCode"] == 400
    assert llm_proxy.handler(ev(headers={"x-lavcca-call-id": ""}))["statusCode"] == 400
    assert llm_proxy.handler(ev(headers={"x-lavcca-call-id": "CCCCCCCC-0000-4000-8000-000000000001"}))["statusCode"] == 400
    assert llm_proxy.handler(ev(body=[1, 2]))["statusCode"] == 400
    assert llm_proxy.handler(ev(body={"generationConfig": {"maxOutputTokens": "9"}}))["statusCode"] == 400
    assert not w.sb.rpcs and not w.gem.generated()


def test_key_header_replaced_and_output_cap_enforced(w):
    r = llm_proxy.handler(ev(body={"contents": [], "generationConfig": {"maxOutputTokens": 10_000_000, "seed": 42}}))
    assert r["statusCode"] == 200
    for method, h, body in w.gem.reqs:
        assert h["x-goog-api-key"] == "PROXY-KEY"                       # sandbox 의 더미 키는 절대 나가지 않는다
        assert "x-lavcca-job-token" not in h and "authorization" not in h
    gen = w.gem.generated()[0][2]
    assert gen["generationConfig"] == {"maxOutputTokens": 65536, "seed": 42}
    # 최악값 = 1000 × 0.75/1M + 65536 × 2(생각 토큰 여유, 실측 전 기본) × 3.75/1M = 0.00075 + 0.49152
    assert gate_args(w)["p_max_usd"] == pytest.approx(0.49227)
    assert w.sb.auths[0] == (JOB, ATT, True, pytest.approx(0.49152))       # 외부 호출 전 DB 확인(출력분 최소 비용)
    assert gate_args(w) == {"p_job_id": JOB, "p_attempt_id": ATT, "p_call_id": CALL, "p_model": "gemini-3.8-flash",
                            "p_max_usd": gate_args(w)["p_max_usd"]}


def test_reserve_factor_1_after_verification(w, monkeypatch):
    monkeypatch.setenv("LLM_OUTPUT_RESERVE_FACTOR", "1")
    llm_proxy.handler(ev(body={"contents": [], "generationConfig": {"maxOutputTokens": 8192}}))
    assert gate_args(w)["p_max_usd"] == pytest.approx(0.00075 + 8192 * 3.75e-6)


def test_missing_max_output_gets_cap_and_smaller_is_kept(w):
    llm_proxy.handler(ev(body={"contents": [], "generationConfig": {"maxOutputTokens": 1024}}))
    llm_proxy.handler(ev(body={"contents": []}, headers={"x-lavcca-call-id": "cccccccc-0000-4000-8000-000000000002"}))
    assert [g[2]["generationConfig"]["maxOutputTokens"] for g in w.gem.generated()] == [1024, 65536]


def test_count_tokens_failure_is_502_before_gate(w):
    w.gem.count = (500, {"error": {}})
    r = llm_proxy.handler(ev())
    assert r["statusCode"] == 502 and not w.sb.rpcs and not w.gem.generated()


def test_call_too_expensive_403_before_gate(w):
    w.gem.count = (200, {"totalTokens": 2_000_000})   # 1.5 + 0.25 > 1
    r = llm_proxy.handler(ev())
    assert r["statusCode"] == 403 and err(r) == "CALL_TOO_EXPENSIVE" and not w.sb.rpcs and not w.gem.generated()


# ── 외부 호출 전 DB 확인(authorize): 토큰은 작업 종료·정산·attempt 변경 즉시 무효 ──
@pytest.mark.parametrize("code,http", [("NOT_CURRENT_ATTEMPT", 403), ("NO_BOUND_RESERVATION", 403), ("HALTED", 403),
                                       ("BUDGET_HOLD", 403), ("LLM_BUDGET_EXCEEDED", 403), ("TOO_MANY_INFLIGHT", 429)])
def test_authorize_denial_stops_before_count_tokens(w, code, http):
    w.sb.auth = {"ok": False, "code": code}
    r = llm_proxy.handler(ev())
    assert r["statusCode"] == http and not w.gem.reqs and not w.sb.rpcs


def test_count_tokens_rate_limited_per_job(w, monkeypatch):
    monkeypatch.setenv("COUNT_TOKENS_PER_MIN", "3")
    w.sb.gate = {"ok": False, "code": "LLM_BUDGET_EXCEEDED"}          # 계속 거부돼도 countTokens 가 무한히 나가지 않는다
    codes = [llm_proxy.handler(ev(headers={"x-lavcca-call-id": f"cccccccc-0000-4000-8000-00000000000{i}"}))["statusCode"]
             for i in range(5)]
    assert codes == [403, 403, 403, 429, 429]
    assert sum(1 for r in w.gem.reqs if r[0] == "countTokens") == 3


def test_db_rejection_maps_to_http(w):
    w.sb.reject["lavcca_sandbox_job_update"] = 400
    r = llm_proxy.handler(ev("/rest/v1/jobs", method="PATCH", query=Q, body={"status": "ok"}))
    assert r["statusCode"] == 400


# ── gate 결과 → HTTP (엔진 재시도 집합 {429,5xx} 와 맞춤) ──────────────
@pytest.mark.parametrize("code,http", [
    ("DUPLICATE", 409), ("TOO_MANY_INFLIGHT", 429), ("HALTED", 403), ("LLM_BUDGET_EXCEEDED", 403), ("BUDGET_HOLD", 403),
    ("NO_BOUND_RESERVATION", 403), ("NOT_CURRENT_ATTEMPT", 403), (None, 403), ("SOMETHING_NEW", 403),
])
def test_gate_denials_never_call_gemini(w, code, http):
    w.sb.gate = {"ok": False, "code": code}
    r = llm_proxy.handler(ev())
    assert r["statusCode"] == http and not w.gem.generated()
    assert [f for f, _ in w.sb.rpcs] == ["lavcca_llm_gate"]             # 기록도 없음(행이 없다)


@pytest.mark.parametrize("where", ["auth", "gate"])
def test_refusal_after_an_unclear_bill_tells_the_engine_its_reach(w, where):   # PM 95차 C44·C50: 0030 의 거절
    setattr(w.sb, where, {"ok": False, "code": "BILLING_UNCLEAR", "scope": "job"})
    r = llm_proxy.handler(ev())
    info = json.loads(r["body"])["error"]["details"][0]
    assert r["statusCode"] == 403 and not w.gem.generated() and (info["reason"], info["metadata"]["scope"]) == ("BILLING_UNCLEAR", "job")


def test_gate_db_error_is_503_and_no_call(w):
    w.sb.fail.add("lavcca_llm_gate")
    r = llm_proxy.handler(ev())
    assert r["statusCode"] == 503 and not w.gem.generated()


# ── 호출 뒤 기록 ──────────────────────────────────────────────────
def rec(w):
    return next(a for f, a in w.sb.rpcs if f == "lavcca_llm_record")


def test_success_records_actual_cost_and_passes_response(w):
    w.gem.gen = (200, {"usageMetadata": {"promptTokenCount": 1000, "toolUsePromptTokenCount": 100,
                                         "candidatesTokenCount": 200, "thoughtsTokenCount": 300}, "candidates": []})
    r = llm_proxy.handler(ev())
    assert r["statusCode"] == 200 and json.loads(r["body"])["usageMetadata"]["thoughtsTokenCount"] == 300
    a = rec(w)
    assert a["p_status"] == "done" and a["p_in_tokens"] == 1100 and a["p_out_tokens"] == 500
    assert a["p_cost_usd"] == pytest.approx(1100 * 0.75e-6 + 500 * 3.75e-6)
    assert a["p_call_id"] == CALL and a["p_detail"] == {"http": 200, "thinking": 300}


def test_2027_price_setting_doubles_reserve_and_cost_and_needs_smaller_output_cap(w, monkeypatch):
    """2027-01-01 단가(docs/PRICE_CHANGE_20270101.md): 설정값만 바꾸면 예약과 정산에 함께 적용된다. 출력 상한 65536 이면 호출당 $1 을 넘어 거부된다."""
    w.gem.gen = (200, {"usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 500}, "candidates": []})
    monkeypatch.setenv("LLM_MAX_OUTPUT_TOKENS", "16384")
    llm_proxy.handler(ev())
    before = gate_args(w)["p_max_usd"], rec(w)["p_cost_usd"]
    monkeypatch.setenv("LLM_PRICES_PER_1M", json.dumps({"gemini-3.8-flash": {"in": 1.5, "out": 7.5}}))
    w.sb.rpcs.clear()
    llm_proxy.handler(ev())
    assert (gate_args(w)["p_max_usd"], rec(w)["p_cost_usd"]) == (pytest.approx(before[0] * 2, abs=2e-6), pytest.approx(before[1] * 2))
    monkeypatch.setenv("LLM_MAX_OUTPUT_TOKENS", "65536")
    w.gem.count = (200, {"totalTokens": 12000})
    assert err(llm_proxy.handler(ev())) == "CALL_TOO_EXPENSIVE"


def _quota(*ids, message="m"):
    return {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": message, "details": [
        {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [{"quotaId": i} for i in ids]}]}}


DAY, MINUTE = "GenerateRequestsPerDayPerProjectPerModel", "GenerateRequestsPerMinutePerProjectPerModel"


@pytest.mark.parametrize("st,body", [(st, {"error": {"code": st, "status": "X", "message": "m"}}) for st in (400, 401, 402, 403, 404)] + [
    (429, _quota(DAY)), (429, {"error": {"code": 429, "message": "m", "details": [{"@type": "x/google.rpc.QuotaFailure", "violations": [
        {"quotaMetric": "generativelanguage.googleapis.com/generate_requests_per_day"}]}]}})])
def test_clear_refusal_is_recorded_zero(w, st, body):
    w.gem.gen = (st, body)
    r = llm_proxy.handler(ev())
    assert r["statusCode"] == st and json.loads(r["body"]) == body
    a = rec(w)
    assert a["p_status"] == "done" and a["p_cost_usd"] == 0.0 and a["p_detail"] == {"http": st}
    assert r["headers"]["x-lavcca-billing"] == "none"


@pytest.mark.parametrize("st,body", [(st, {"error": {"code": st, "status": "X", "message": "m"}}) for st in (408, 409, 429, 499, 500, 502, 503, 504)] + [
    (429, _quota(MINUTE)), (429, _quota(DAY, MINUTE)), (429, _quota()), (429, b"<html>"),
    (429, {"error": {"code": 429, "message": "Your project has exceeded its monthly spending cap."}}),   # 문구뿐 → 모름(PM 91차 C23)
     (429, b"[]"), (429, {"error": "x"}),
    (429, {"error": {"code": 429, "details": [{"@type": "x/google.rpc.QuotaFailure", "violations": ["x"]}, 3]}}), (503, b"")])
def test_unknown_billing_keeps_the_reservation(w, st, body):
    """PM 88차: 5xx·분당 429·종류 불명 429 는 0달러로 확정하지 않는다. 엔진이 받는 답은 그대로, 전송은 1번."""
    w.gem.gen = (st, body)
    r = llm_proxy.handler(ev())
    assert r["statusCode"] == st and len(w.gem.generated()) == 1
    a = rec(w)
    assert a["p_status"] == "failed" and a["p_cost_usd"] is None and a["p_detail"] == {"http": st, "billing": "unknown"}
    assert "x-lavcca-billing" not in r["headers"]


@pytest.mark.parametrize("exc", [TimeoutError("t"), urllib.error.URLError("down"), ConnectionResetError(), http.client.IncompleteRead(b"x", 9)])
def test_no_response_records_failed_max(w, exc):
    w.gem.raise_on_gen = exc
    r = llm_proxy.handler(ev())
    assert r["statusCode"] == 504
    a = rec(w)
    assert a["p_status"] == "failed" and a["p_cost_usd"] is None      # DB 가 max_usd 로 확정


def test_200_without_usage_is_failed_max(w):
    w.gem.gen = (200, {"candidates": []})
    llm_proxy.handler(ev())
    assert rec(w)["p_status"] == "failed"


def test_record_db_failure_still_returns_response(w):
    w.sb.fail.add("lavcca_llm_record")
    r = llm_proxy.handler(ev())
    assert r["statusCode"] == 200     # pending 행은 상한으로 남아 정산된다(과소 집계 없음)


def test_base64_body_accepted(w):
    assert llm_proxy.handler(ev(b64=True))["statusCode"] == 200


# ── 상태 기록(sandbox·그 작업·그 시도만) ─────────────────────────────
Q = f"id=eq.{JOB}&status=eq.running&attempt_id=eq.{ATT}"
PREFIX = f"s3://lake/sandbox-output/jihu/{JOB}/attempts/{ATT}/"


def test_job_update_ok_only_own_job_and_attempt(w):
    r = llm_proxy.handler(ev("/rest/v1/jobs", method="PATCH", query=Q,
                             body={"status": "ok", "finished_at": "2026-12-08T00:00:00Z", "error": None,
                                   "report_prefix": PREFIX, "llm_cost_usd": 0.01}))
    assert r["statusCode"] == 204 and r["headers"]["content-range"] == "*/1"
    job, att, fields = w.sb.updates[0]
    assert (job, att) == (JOB, ATT) and set(fields) == {"status", "finished_at", "error", "report_prefix", "llm_cost_usd"}
    w.sb.running = False
    r = llm_proxy.handler(ev("/rest/v1/jobs", method="PATCH", query=Q, body={"status": "running"}))
    assert r["headers"]["content-range"] == "*/0"     # 워커는 0행 = 소유권 잃음으로 읽는다


@pytest.mark.parametrize("query", [
    "", f"id=eq.{JOB}", f"id=eq.other&status=eq.running&attempt_id=eq.{ATT}",
    f"id=eq.{JOB}&status=eq.running&attempt_id=eq.aaaaaaaa-0000-4000-8000-000000000002",
    f"id=eq.{JOB}&status=eq.running&attempt_id=eq.{ATT}&lane=eq.public", f"id=in.({JOB},x)&status=eq.running&attempt_id=eq.{ATT}",
])
def test_job_update_filter_must_be_exact(w, query):
    r = llm_proxy.handler(ev("/rest/v1/jobs", method="PATCH", query=query, body={"status": "running"}))
    assert r["statusCode"] == 403 and not w.sb.updates


@pytest.mark.parametrize("fields", [
    {}, {"lane": "public"}, {"owner_principal": "minkyu"}, {"include_copyright": True}, {"attempt_id": ATT},
    {"status": "queued"}, {"status": "uploading"}, {"report_prefix": f"s3://lake/ai-output/{JOB}/"},
    {"llm_cost_usd": -1}, {"llm_cost_usd": True}, {"error": "x" * 2001},
])
def test_job_update_fields_restricted(w, fields):
    r = llm_proxy.handler(ev("/rest/v1/jobs", method="PATCH", query=Q, body=fields))
    assert r["statusCode"] == 400 and not w.sb.updates


def test_steps_only_for_this_running_job(w):
    ok = [{"job_id": JOB, "name": "analyze", "sec": 1.5, "maxrss_mb": 100.0}]
    assert llm_proxy.handler(ev("/rest/v1/job_steps", body=ok))["statusCode"] == 201
    assert w.sb.inserts == [(JOB, ATT, ok)]
    for bad in ([{"job_id": "other", "name": "x"}], [{"job_id": JOB, "name": "x", "id": 1}], [], [{"job_id": JOB, "name": ""}]):
        assert llm_proxy.handler(ev("/rest/v1/job_steps", body=bad))["statusCode"] == 400
    w.sb.running = False
    assert llm_proxy.handler(ev("/rest/v1/job_steps", body=ok))["statusCode"] == 403   # DB 가 0행(작업 끝남·시도 바뀜)


def test_status_routes_need_same_ownership(w):
    r = llm_proxy.handler(ev("/rest/v1/jobs", method="PATCH", query=Q, body={"status": "ok"}, token=tok(job="sbx2")))
    assert r["statusCode"] == 403 and not w.sb.updates


# ── DB 클라이언트(lavcca_llm_proxy 역할, pg8000) — SQL 모양·형변환·오류 매핑 ─────
def test_db_call_typed_sql_and_errors(monkeypatch):
    pgx = pytest.importorskip("pg8000.exceptions")
    seen, plan = [], []

    class Con:
        def run(self, sql, **p):
            seen.append((sql, p))
            nxt = plan.pop(0) if plan else None
            if isinstance(nxt, Exception):
                raise nxt
            return [['{"ok": true, "code": "GRANTED"}']]

        def close(self):
            pass

    d = llm_proxy.Db({})
    monkeypatch.setattr(d, "_connect", lambda: Con())
    assert d.call("lavcca_llm_gate", JOB, ATT, CALL, "gemini-3.8-flash", 0.25)["code"] == "GRANTED"
    assert seen[0] == ("select public.lavcca_llm_gate(cast(:p0 as text), cast(:p1 as text), cast(:p2 as text), cast(:p3 as text), "
                       "cast(:p4 as numeric))", {"p0": JOB, "p1": ATT, "p2": CALL, "p3": "gemini-3.8-flash", "p4": "0.25"})
    d.call("lavcca_llm_record", CALL, "failed", None, None, None, {"http": 504})
    assert seen[1][1] == {"p0": CALL, "p1": "failed", "p2": None, "p3": None, "p4": None, "p5": '{"http": 504}'}
    d.call("lavcca_sandbox_authorize", JOB, ATT, False, None)
    assert seen[2][1]["p2"] == "false"
    with pytest.raises(KeyError):
        d.call("lavcca_budget_settle", JOB, ATT, 1, None, None)      # 목록 밖 함수는 부르지 않는다
    plan[:] = [pgx.DatabaseError({"C": "22023", "M": "x"})]
    with pytest.raises(llm_proxy.DbRejected) as e:
        d.call("lavcca_sandbox_job_update", JOB, ATT, {"lane": "public"})
    assert e.value.http == 400
    plan[:] = [pgx.DatabaseError({"C": "42501"})]
    with pytest.raises(llm_proxy.DbRejected) as e:
        d.call("lavcca_llm_gate", JOB, ATT, CALL, "m", 0.1)
    assert e.value.http == 403
    plan[:] = [pgx.DatabaseError({"C": "57014"})]                     # statement_timeout 등 → 503, 연결 버림
    with pytest.raises(llm_proxy.Unavailable):
        d.call("lavcca_llm_gate", JOB, ATT, CALL, "m", 0.1)
    assert d.con is None
    plan[:] = [pgx.InterfaceError("closed")]                           # 끊긴 연결: 한 번 다시 붙어 성공
    assert d.call("lavcca_llm_gate", JOB, ATT, CALL, "m", 0.1)["code"] == "GRANTED"
    plan[:] = [pgx.InterfaceError("closed"), pgx.InterfaceError("closed")]
    with pytest.raises(llm_proxy.Unavailable):
        d.call("lavcca_llm_gate", JOB, ATT, CALL, "m", 0.1)


# ── 키 유출 방지: Gemini Auth Key(AQ.…, 길이 비공개)를 그대로 헤더에만 싣고 로그·응답에는 남기지 않는다 ──
AQ_KEY = "AQ.Ab8RN6" + "fakeNotARealKey_-" * 4


@pytest.mark.parametrize("case", ["ok", "google_error", "timeout", "record_fail", "count_fail"])
def test_aq_auth_key_only_in_upstream_header(w, monkeypatch, capsys, case):
    monkeypatch.setitem(llm_proxy._clients, "secret", (float("inf"), {"gemini_api_key": AQ_KEY}))
    if case == "google_error":
        w.gem.gen = (403, {"error": {"code": 403, "status": "PERMISSION_DENIED", "message": "m"}})
    elif case == "timeout":
        w.gem.raise_on_gen = TimeoutError("t")
    elif case == "record_fail":
        w.sb.fail.add("lavcca_llm_record")
    elif case == "count_fail":
        w.gem.count = (500, {"error": {"code": 500}})
    r = llm_proxy.handler(ev())
    sent = [h["x-goog-api-key"] for _, h, _ in w.gem.reqs]
    assert sent and all(k == AQ_KEY for k in sent)                     # 형식 검사·변형 없이 그대로
    out = capsys.readouterr()
    for text in (out.out, out.err, json.dumps(r)):
        assert AQ_KEY not in text and "AQ.Ab8RN6" not in text


@pytest.mark.parametrize("body", [b"not json", json.dumps({"usageMetadata": {"promptTokenCount": -1}}).encode(),
                                  json.dumps({"usageMetadata": {"candidatesTokenCount": "9"}}).encode()])
def test_200_with_bad_body_or_usage_passes_through_and_records_failed(w, body):
    """이미 과금됐을 수 있는 200 을 504 로 바꾸면 엔진이 재시도해 과금이 겹친다 → 그대로 돌려주고 최악값으로 기록."""
    w.gem.gen = (200, body)
    r = llm_proxy.handler(ev())
    assert r["statusCode"] == 200 and r["body"] == body.decode()
    a = rec(w)
    assert a["p_status"] == "failed" and a["p_cost_usd"] is None


def test_gemini_key_read_once_before_reservation(w, monkeypatch):
    n = []
    real = llm_proxy._secret
    monkeypatch.setattr(llm_proxy, "_secret", lambda: n.append(1) or real())
    llm_proxy.handler(ev())
    assert len(n) == 1 and rec(w)["p_status"] == "done"


def test_secret_failure_before_reservation_makes_no_gate_or_gemini_call(w, monkeypatch):
    def boom():
        raise llm_proxy.Unavailable("secret secret: x")
    monkeypatch.setattr(llm_proxy, "_secret", boom)
    r = llm_proxy.handler(ev())
    assert r["statusCode"] == 503 and not w.gem.reqs and "lavcca_llm_gate" not in [c[0] for c in w.sb.rpcs]


@pytest.mark.parametrize("change,free", [
    ({}, True),
    ({"quotaId": MINUTE, "quotaMetric": "generate_requests_per_day"}, False),   # quotaId 가 있으면 그것만 믿는다
    ("top", False), ("error", False)])                                          # 토큰을 썼다고 함께 적혀 있다
def test_a_daily_refusal_is_free_only_without_usage_and_by_its_quota_id(change, free):   # PM 98차, 이지후 패치 14번 2판에서 가져온 두 조건
    row = change if isinstance(change, dict) and change else {"quotaId": DAY}
    body = {"error": {"code": 429, "details": [{"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [row]}]}}
    if isinstance(change, str):
        (body if change == "top" else body["error"])["usageMetadata"] = {"promptTokenCount": 1}
    assert llm_proxy.unbilled(429, json.dumps(body).encode()) is free
