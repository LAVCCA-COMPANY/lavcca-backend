"""
0015 Proxy 쪽: 단계(x-lavcca-stage) 전달·검증, 예산 거부의 기계용 표시(ErrorInfo), 영상 길이 중계, LLM_STAGE_BUDGET 스위치.
DB 쪽 의미(보호 몫·길이 상한·위조·동시성·14건 재생)는 infra/supabase/tests/0015_test.sql·run_isolated_0015.sh.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_llm_proxy import ATT, JOB, Q, ev, w  # noqa: E402,F401

import llm_proxy  # noqa: E402


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("LLM_STAGE_BUDGET", "true")


def fns(w):
    return [f for f, _ in w.sb.rpcs]


def details(r):
    return json.loads(r["body"])["error"].get("details") or []


# ── 스위치 ────────────────────────────────────────────────────────
@pytest.mark.parametrize("val", [None, "false", "TRUE ", "yes", "1"])
def test_switch_off_or_invalid_uses_0014_functions(w, monkeypatch, val):
    if val is not None:
        monkeypatch.setenv("LLM_STAGE_BUDGET", val)
    r = llm_proxy.handler(ev(headers={"x-lavcca-stage": "risk"}))
    want_on = val is not None and val.strip().lower() == "true"
    assert r["statusCode"] == 200
    assert fns(w)[0] == ("lavcca_llm_gate_v2" if want_on else "lavcca_llm_gate")
    assert all(len(a) == (5 if want_on else 4) for a in w.sb.auths)


# ── 단계 전달·검증 ────────────────────────────────────────────────
@pytest.mark.parametrize("hdr,stage", [
    ("risk", "risk"), ("tier2", "tier2"), ("transcribe", "transcribe"), ("genre", "genre"), ("visual", "visual"),
    (None, "other"), ("", "other"), ("RISK", "other"), (" risk", "other"), ("risk,tier2", "other"), ("x" * 500, "other"),
])
def test_stage_header_allowlist_else_other(w, on, hdr, stage):
    r = llm_proxy.handler(ev(headers={} if hdr is None else {"x-lavcca-stage": hdr}))
    assert r["statusCode"] == 200
    gate = next(a for f, a in w.sb.rpcs if f == "lavcca_llm_gate_v2")
    assert gate["p_stage"] == stage and w.sb.auths[0][4] == stage


@pytest.mark.parametrize("hdr,want", [
    ("6", 6), ("1", 1), ("24", 24), (None, None), ("0", None), ("25", None), ("-3", None), ("6.0", None),
    (" 6", None), ("٣", None), ("999999999999", None), ("", None),
])
def test_risk_calls_header_is_strict_int_1_24_else_none(w, on, hdr, want):
    h = {"x-lavcca-stage": "tier2"} | ({} if hdr is None else {"x-lavcca-risk-calls": hdr})
    assert llm_proxy.handler(ev(headers=h))["statusCode"] == 200
    gate = next(a for f, a in w.sb.rpcs if f == "lavcca_llm_gate_v2")
    assert gate["p_risk_calls"] == want


def test_stage_is_not_forwarded_to_gemini(w, on):
    llm_proxy.handler(ev(headers={"x-lavcca-stage": "risk"}))
    assert all("x-lavcca-stage" not in h for _, h, _ in w.gem.reqs)


# ── 예산 거부: 403 EXCEEDED(재시도 없음) / 429 BUSY(retryDelay) + ErrorInfo ──
@pytest.mark.parametrize("where", ["auth", "gate"])
def test_exceeded_is_403_with_errorinfo_and_no_gemini(w, on, where):
    deny = {"ok": False, "code": "LLM_BUDGET_EXCEEDED", "scope": "risk_reserved", "stage": "tier2"}
    setattr(w.sb, where, deny)
    r = llm_proxy.handler(ev(headers={"x-lavcca-stage": "tier2"}))
    assert r["statusCode"] == 403 and not w.gem.generated()
    assert json.loads(r["body"])["error"]["message"] == "lavcca-proxy: LLM_BUDGET_EXCEEDED"   # 메시지 형식은 그대로
    info = [d for d in details(r) if d["@type"].endswith("ErrorInfo")]
    assert info == [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "LLM_BUDGET_EXCEEDED",
                     "domain": "lavcca-proxy", "metadata": {"scope": "risk_reserved", "stage": "tier2", "provider_sent": "false", "reserved": "false"}}]


def test_busy_429_has_retryinfo_and_errorinfo(w, on, monkeypatch):
    monkeypatch.setenv("LLM_BUDGET_WAIT_SEC", "0")
    w.sb.gate = {"ok": False, "code": "LLM_BUDGET_BUSY", "scope": "job_cap", "stage": "risk"}
    r = llm_proxy.handler(ev(headers={"x-lavcca-stage": "risk"}))
    types = [d["@type"].rsplit(".", 1)[1] for d in details(r)]
    assert r["statusCode"] == 429 and types == ["RetryInfo", "ErrorInfo"] and details(r)[1]["metadata"] == {"scope": "job_cap", "stage": "risk"}   # 기다리면 풀리는 거부에는 '보내지 않음' 표시를 넣지 않는다


@pytest.mark.parametrize("fail", [TimeoutError("t"), ConnectionResetError("r")])
def test_lost_provider_answer_never_claims_not_sent(w, on, fail, monkeypatch):
    real = llm_proxy._gemini
    monkeypatch.setattr(llm_proxy, "_gemini", lambda m, method, *a, **k: real(m, method, *a, **k) if method == "countTokens" else (_ for _ in ()).throw(fail))
    r = llm_proxy.handler(ev(headers={"x-lavcca-stage": "risk"}))
    assert r["statusCode"] == 504 and "provider_sent" not in r["body"] and "reserved" not in r["body"]


def test_old_db_reply_without_scope_defaults(w):
    w.sb.gate = {"ok": False, "code": "LLM_BUDGET_EXCEEDED"}   # 0014 DB(스위치 꺼짐): scope 없음 → job_cap·other
    r = llm_proxy.handler(ev())
    assert r["statusCode"] == 403 and details(r)[0]["metadata"] == {"scope": "job_cap", "stage": "other", "provider_sent": "false", "reserved": "false"}


def test_non_budget_denials_have_only_plain_proxy_errorinfo(w, on):
    w.sb.gate = {"ok": False, "code": "HALTED"}
    r = llm_proxy.handler(ev())
    assert r["statusCode"] == 403 and details(r) == [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "HALTED", "domain": "lavcca-proxy"}]


# ── 영상 길이 중계 ────────────────────────────────────────────────
def patch(body):
    return llm_proxy.handler(ev("/rest/v1/jobs", method="PATCH", query=Q, body=body))


def test_video_sec_on_calls_db_once(w, on):
    r = patch({"video_sec": 868.9})
    assert r["statusCode"] == 204 and r["headers"]["content-range"] == "*/1"
    assert w.sb.videos == [(JOB, ATT, 868.9)] and not w.sb.updates


def test_video_sec_off_is_noop_zero_rows(w):
    r = patch({"video_sec": 868.9})
    assert r["statusCode"] == 204 and r["headers"]["content-range"] == "*/0" and not w.sb.videos


@pytest.mark.parametrize("code,http", [("ALREADY_SET", 409), ("NOT_CURRENT_ATTEMPT", 403), ("NO_BOUND_RESERVATION", 403)])
def test_video_sec_db_codes(w, on, code, http):
    w.sb.video = {"ok": False, "code": code}
    assert patch({"video_sec": 60})["statusCode"] == http


@pytest.mark.parametrize("body", [{"video_sec": 0}, {"video_sec": -1}, {"video_sec": 3601}, {"video_sec": True},
                                  {"video_sec": "60"}, {"video_sec": None}, {"video_sec": 60, "status": "running"}])
def test_video_sec_bad_values_or_mixed_fields_400(w, on, body):
    r = patch(body)
    assert r["statusCode"] == 400 and not w.sb.videos and not w.sb.updates


def test_video_sec_needs_same_ownership(w, on):
    r = llm_proxy.handler(ev("/rest/v1/jobs", method="PATCH", query=Q, body={"video_sec": 60}, token="bad"))
    assert r["statusCode"] == 403 and not w.sb.videos


# ── Proxy 자체 429(동시 호출 초과)는 domain=lavcca-proxy. Gemini 응답은 손대지 않고 중계하므로 이 표시가 없다 ──
def test_proxy_own_429_carries_lavcca_domain(w, on):
    w.sb.gate = {"ok": False, "code": "TOO_MANY_INFLIGHT"}
    r = llm_proxy.handler(ev(headers={"x-lavcca-stage": "tier2"}))
    d = json.loads(r["body"])["error"]["details"]
    assert r["statusCode"] == 429 and {"reason": "TOO_MANY_INFLIGHT", "domain": "lavcca-proxy"}.items() <= d[0].items()
