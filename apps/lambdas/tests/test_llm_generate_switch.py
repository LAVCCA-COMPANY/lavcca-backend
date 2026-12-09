"""LLM_GENERATE_ENABLED — 인증은 그대로, generate 만 예약·Gemini 전에 차단."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_llm_proxy import ATT, JOB, Q, ev, err, w  # noqa: E402,F401
import llm_proxy  # noqa: E402


@pytest.mark.parametrize("val", ["false", "FALSE", " false "])
def test_disabled_blocks_generate_before_reservation_and_gemini(w, monkeypatch, val):
    monkeypatch.setenv("LLM_GENERATE_ENABLED", val)
    r = llm_proxy.handler(ev())
    assert r["statusCode"] == 403 and err(r) == "LLM_DISABLED"
    assert w.ecs.calls == 1                      # 소유 확인은 했다(인증 유지)
    assert not w.sb.rpcs and not w.gem.reqs      # gate(예약)·Gemini 0


@pytest.mark.parametrize("val", ["0", "no", "", "off", "ture", "1"])
def test_invalid_value_is_blocked(w, monkeypatch, val):
    monkeypatch.setenv("LLM_GENERATE_ENABLED", val)
    r = llm_proxy.handler(ev())
    assert r["statusCode"] == 403 and not w.sb.rpcs and not w.gem.reqs


def test_missing_keeps_current_behavior(w, monkeypatch):
    monkeypatch.delenv("LLM_GENERATE_ENABLED", raising=False)
    assert llm_proxy.handler(ev())["statusCode"] == 200 and w.gem.reqs


def test_disabled_still_requires_auth(w, monkeypatch):
    monkeypatch.setenv("LLM_GENERATE_ENABLED", "false")
    r = llm_proxy.handler(ev(token="v1.cHJvYmU.not-a-signature"))
    assert r["statusCode"] == 403 and err(r) == "OWNERSHIP"      # 가짜 토큰은 스위치보다 먼저 거부
    r = llm_proxy.handler(ev(arn="arn:aws:iam::111122223333:user/example-user"))
    assert err(r) == "OWNERSHIP" and w.ecs.calls == 1


def test_disabled_allows_status_and_steps(w, monkeypatch):
    monkeypatch.setenv("LLM_GENERATE_ENABLED", "false")
    assert llm_proxy.handler(ev("/rest/v1/jobs", method="PATCH", query=Q, body={"status": "running"}))["statusCode"] == 204
    ok = [{"job_id": JOB, "name": "analyze", "sec": 1.5, "maxrss_mb": 100.0}]
    assert llm_proxy.handler(ev("/rest/v1/job_steps", body=ok))["statusCode"] == 201


def test_template_param_defaults_true_and_reaches_proxy_env():
    t = (Path(__file__).resolve().parents[3] / "infra/aws/cloudformation/lavcca-sandbox-dev.yaml").read_text()
    assert 'LLM_GENERATE_ENABLED: !Ref LlmGenerateEnabled' in t
    block = t.split("  LlmGenerateEnabled:", 1)[1].split("\n  L", 1)[0]
    assert 'Default: "true"' in block and 'AllowedValues: ["true", "false"]' in block
