"""
C-7(AI-07 RAG): 유사 사례 질의 임베딩(:batchEmbedContents)을 generate 와 같은 인증·예약·기록으로. 유료 호출 없음(전부 가짜).
본문 모양은 google-genai 1.72.0 embed_content 가 실제로 보내는 것(로컬 캡처 2026-12-22).
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "worker"))

from test_llm_proxy import CALL, ev, w  # noqa: E402,F401
from test_public_proxy_lane import pev, pw  # noqa: E402,F401

import llm_proxy  # noqa: E402
import sandbox_signer  # noqa: E402

M = "gemini-embedding-2"
PATH = f"/v1beta/models/{M}:batchEmbedContents"


def body(text="질의", **kw):
    return {"requests": [{"content": {"parts": [{"text": text}], "role": "user"}, "taskType": "RETRIEVAL_QUERY",
                          "outputDimensionality": 768, "model": f"models/{M}", **kw}]}


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("EMBED_PRICES_PER_1M", json.dumps({M: 0.2}))


def _reply(gem, usage=True):
    gem.gen = (200, {"embeddings": [{"values": [0.1] * 3}], **({"usageMetadata": {"promptTokenCount": 40}} if usage else {})})


def test_signer_forwards_embed_only_as_exact_path():
    assert sandbox_signer.route("POST", PATH + "?key=x") == PATH
    for m, p in (("GET", PATH), ("POST", PATH.replace("batch", "asyncBatch")), ("POST", PATH + "/x"), ("POST", f"/v1beta/models/{M}:embedContent")):
        assert sandbox_signer.route(m, p) is None


@pytest.mark.parametrize("val", [None, "", "{}", "[]", "x", '{"gemini-embedding-2": 0}', '{"gemini-embedding-2": true}', '{"gemini-embedding-2": "0.2"}'])
def test_off_or_bad_setting_is_404_without_any_call(pw, monkeypatch, val):
    _, db, gem = pw
    if val is not None:
        monkeypatch.setenv("EMBED_PRICES_PER_1M", val)
    assert llm_proxy.handler(pev(path=PATH, body=body()))["statusCode"] == 404 and db.calls == [] and gem.reqs == []


def test_public_embed_reserves_then_records_actual(pw, on):
    _, db, gem = pw
    _reply(gem)
    r = llm_proxy.handler(pev(path=PATH, body=body("가" * 100)))
    assert r["statusCode"] == 200 and len(json.loads(r["body"])["embeddings"]) == 1
    assert db.fns() == ["lavcca_public_llm_gate", "lavcca_public_llm_record"]   # countTokens·authorize 없음
    gate, rec = db.calls[0][1], db.calls[1][1]
    assert gate[2:] == (CALL, M, pytest.approx(0.000073), "other")              # (300바이트 + 64) x $0.2/100만
    assert rec[:5] == (CALL, "done", pytest.approx(0.000008), 40, 0)
    assert [x[0] for x in gem.reqs] == ["batchEmbedContents"] and gem.reqs[0][1]["x-goog-api-key"] == "PROXY-KEY"
    assert gem.reqs[0][2] == body("가" * 100)


def test_missing_usage_is_charged_at_worst(pw, on):
    _, db, gem = pw
    _reply(gem, usage=False)
    assert llm_proxy.handler(pev(path=PATH, body=body()))["statusCode"] == 200
    assert db.calls[1][1][1:3] == ("failed", None)


def test_no_response_is_504_and_worst(pw, on, monkeypatch):
    _, db, _ = pw
    def boom(*a, **k):
        raise TimeoutError()
    monkeypatch.setattr(llm_proxy, "_open", boom)
    assert llm_proxy.handler(pev(path=PATH, body=body()))["statusCode"] == 504 and db.calls[1][1][1] == "failed"


@pytest.mark.parametrize("code,http", [("LLM_BUDGET_EXCEEDED", 403), ("HALTED", 403), ("BUDGET_HOLD", 403), ("NOT_CURRENT_ATTEMPT", 403),
                                       ("DUPLICATE", 409), ("TOO_MANY_INFLIGHT", 429)])
def test_gate_denial_never_calls_gemini(pw, on, monkeypatch, code, http):
    _, db, gem = pw
    monkeypatch.setattr(db, "call", lambda fn, *a: {"ok": False, "code": code})
    assert llm_proxy.handler(pev(path=PATH, body=body()))["statusCode"] == http and gem.reqs == []


def test_ownership_and_generate_switch_apply(pw, on, monkeypatch):
    _, db, gem = pw
    assert llm_proxy.handler(pev(path=PATH, body=body(), principal="jihu"))["statusCode"] == 403
    monkeypatch.setenv("LLM_GENERATE_ENABLED", "false")
    assert "LLM_DISABLED" in llm_proxy.handler(pev(path=PATH, body=body()))["body"] and db.calls == [] and gem.reqs == []


BAD = [{}, [], {"requests": []}, {"requests": body()["requests"] * 2}, body(""), body("  "), body("a" * 32769), body(model="models/other"),
       body(taskType="RETRIEVAL_DOCUMENT"), body(outputDimensionality=0), body(outputDimensionality=True), body(outputDimensionality="768"),
       body(content={"parts": [{"inlineData": {"mimeType": "image/png", "data": "AA"}}]}), body(content={"parts": [{"text": "a"}, {"text": "b"}]}),
       body(content={"parts": [{"text": "a", "inlineData": {}}]}), body(content={"parts": [{"text": 1}]}), body(content={"parts": ["a"]})]


@pytest.mark.parametrize("b", BAD)
def test_only_one_short_text(pw, on, b):
    _, db, gem = pw
    assert llm_proxy.handler(pev(path=PATH, body=b))["statusCode"] == 400 and db.calls == [] and gem.reqs == []


def test_unknown_fields_are_not_forwarded_and_other_model_denied(pw, on):
    _, _, gem = pw
    _reply(gem)
    assert llm_proxy.handler(pev(path=PATH, body=body(title="x", extra=1)))["statusCode"] == 200
    assert set(gem.reqs[0][2]["requests"][0]) == {"model", "content", "taskType", "outputDimensionality"}
    assert "MODEL_NOT_ALLOWED" in llm_proxy.handler(pev(path=PATH.replace(M, "gemini-3.8-flash"), body=body()))["body"]
    assert "MODEL_NOT_ALLOWED" in llm_proxy.handler(pev(path=f"/v1beta/models/{M}:generateContent"))["body"]


def test_sandbox_lane_uses_sandbox_gate(w, on):
    _reply(w.gem)
    assert llm_proxy.handler(ev(PATH, body=body()))["statusCode"] == 200
    assert [f for f, _ in w.sb.rpcs] == ["lavcca_llm_gate", "lavcca_llm_record"]


def test_ledger_down_sends_no_embedding(pw, on, monkeypatch):   # PM 99차 C17
    _, db, gem = pw
    _reply(gem)
    monkeypatch.setattr(db, "call", lambda fn, *a: (_ for _ in ()).throw(llm_proxy.Unavailable("db")))
    assert llm_proxy.handler(pev(path=PATH, body=body()))["statusCode"] == 503 and gem.reqs == []
