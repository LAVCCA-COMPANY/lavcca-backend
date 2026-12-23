"""
Sandbox LLM 경로 계약 시험(로컬, 네트워크·AWS·DB 없음):
  google-genai 1.72(엔진과 같은 SDK, base_url=signer) / worker.JobStatus(SUPABASE_URL=signer)
    → sandbox_signer(진짜 HTTP 서버, SigV4 서명) → 가짜 함수 URL(서명 형식 확인 후 이벤트로 바꿈) → llm_proxy.handler → 가짜 Gemini
엔진 쪽 재시도 규칙(ai ca30843: {429,500,502,503,504} 재시도)과 맞물리는지를 SDK 의 실제 예외 코드로 본다.
"""
import http.server
import json
import urllib.error
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "worker"))

import llm_proxy        # noqa: E402
import sandbox_signer   # noqa: E402
import worker           # noqa: E402
from test_llm_proxy import ATT, JOB, KEY, ROLE, TASK, FakeDb, FakeECS, FakeGemini, tok, w   # noqa: E402,F401

genai = pytest.importorskip("google.genai")
from google.genai import errors as genai_errors   # noqa: E402


class _Creds:
    def get_frozen_credentials(self):
        from botocore.credentials import ReadOnlyCredentials
        return ReadOnlyCredentials("ASIATESTKEY", "secret", "session-token")


class _Session:
    def get_credentials(self):
        return _Creds()


def _serve(handler_cls):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


@pytest.fixture
def chain(w):
    seen = []

    class FnUrl(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _go(self):
            h = {k.lower(): v for k, v in self.headers.items()}
            seen.append(h)
            body = self.rfile.read(int(h.get("content-length") or 0))
            ok = (h.get("authorization", "").startswith("AWS4-HMAC-SHA256 Credential=ASIATESTKEY/")
                  and "/ap-northeast-2/lambda/aws4_request" in h["authorization"]
                  and h.get("x-amz-security-token") == "session-token" and h.get("x-amz-date"))
            if not ok:   # 함수 URL(AWS_IAM)이 서명 없는 요청을 막는 것을 흉내
                self.send_response(403)
                self.end_headers()
                return
            path, _, query = self.path.partition("?")
            r = llm_proxy.handler({"requestContext": {"http": {"method": self.command},
                                                      "authorizer": {"iam": {"userArn": f"arn:aws:sts::111122223333:assumed-role/{ROLE}/{TASK}"}}},
                                   "rawPath": path, "rawQueryString": query, "headers": h,
                                   "body": body.decode(), "isBase64Encoded": False})
            out = (r.get("body") or "").encode()
            self.send_response(r["statusCode"])
            for k, v in (r.get("headers") or {}).items():
                self.send_header(k, v)
            self.send_header("content-length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        do_POST = do_PATCH = _go

    fn, fn_url = _serve(FnUrl)
    sandbox_signer.Handler.cfg = {"url": fn_url, "token": tok(), "region": "ap-northeast-2", "session": _Session()}
    sg, sg_url = _serve(sandbox_signer.Handler)
    client = genai.Client(api_key="sandbox-dummy", http_options=genai.types.HttpOptions(base_url=sg_url))
    yield {"w": w, "seen": seen, "client": client, "signer": sg_url}
    fn.shutdown()
    sg.shutdown()


def _gen(client, **cfg):
    return client.models.generate_content(model="gemini-3.8-flash", contents="hi", config=cfg or None)


def test_sdk_call_goes_through_signer_and_is_metered(chain):
    w = chain["w"]
    r = _gen(chain["client"], max_output_tokens=8192, seed=42)
    assert r.usage_metadata.prompt_token_count == 1000
    h = chain["seen"][-1]
    assert "x-goog-api-key" not in h and "apikey" not in h                      # 더미 키는 signer 에서 버려진다
    assert h["x-lavcca-job-token"] == sandbox_signer.Handler.cfg["token"]
    assert len(h["x-lavcca-call-id"]) == 36
    assert [f for f, _ in w.sb.rpcs] == ["lavcca_llm_gate", "lavcca_llm_record"]
    assert all(m[1]["x-goog-api-key"] == "PROXY-KEY" for m in w.gem.reqs)        # Google 로는 Proxy 키만
    assert w.gem.generated()[0][2]["generationConfig"]["maxOutputTokens"] == 8192


def test_each_sdk_call_gets_new_call_id(chain):
    _gen(chain["client"])
    _gen(chain["client"])
    ids = [a["p_call_id"] for f, a in chain["w"].sb.rpcs if f == "lavcca_llm_gate"]
    assert len(ids) == 2 and ids[0] != ids[1]


@pytest.mark.parametrize("code,http", [("LLM_BUDGET_EXCEEDED", 403), ("HALTED", 403), ("TOO_MANY_INFLIGHT", 429), ("DUPLICATE", 409)])
def test_sdk_sees_proxy_codes(chain, code, http):
    chain["w"].sb.gate = {"ok": False, "code": code}
    with pytest.raises(genai_errors.APIError) as e:
        _gen(chain["client"])
    assert e.value.code == http and code in str(e.value)
    assert http not in {500, 502, 503, 504} and (http == 429) == (code == "TOO_MANY_INFLIGHT")   # 예산·중단은 엔진이 재시도하지 않는다
    assert not chain["w"].gem.generated()


def test_signer_blocks_other_paths_locally(chain):
    import urllib.request
    import urllib.error
    for method, path in (("POST", "/v1beta/models/gemini-3.8-flash:embedContent"), ("POST", "/upload/v1beta/files"),
                         ("GET", "/v1beta/models"), ("POST", "/rest/v1/rpc/lavcca_budget_settle")):
        req = urllib.request.Request(chain["signer"] + path, data=b"{}" if method == "POST" else None, method=method)
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)
        assert e.value.code == 404
    assert not chain["seen"]                                                     # Proxy 까지 가지 않았다


def test_embedding_path_reaches_proxy_but_is_404_when_off(chain):
    import urllib.request
    import urllib.error
    req = urllib.request.Request(chain["signer"] + "/v1beta/models/gemini-embedding-2:batchEmbedContents", data=b"{}", method="POST")
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req, timeout=5)
    assert e.value.code == 404 and not chain["w"].gem.reqs and not chain["w"].sb.rpcs


def test_sdk_query_embedding_through_signer_and_proxy_is_metered(chain, monkeypatch):
    """엔진 similar_case_engine.GeminiEmbedder 가 쓰는 호출 그대로(실제 google-genai → 실제 signer 서명 → 실제 Proxy, Gemini 만 가짜)."""
    w = chain["w"]
    monkeypatch.setenv("EMBED_PRICES_PER_1M", '{"gemini-embedding-2": 0.2}')
    w.gem.gen = (200, {"embeddings": [{"values": [0.5] * 768}], "usageMetadata": {"promptTokenCount": 40}})
    cfg = genai.types.EmbedContentConfig(task_type="RETRIEVAL_QUERY", output_dimensionality=768)
    r = chain["client"].models.embed_content(model="models/gemini-embedding-2", contents=["논란 질의"], config=cfg)
    assert len(r.embeddings) == 1 and len(r.embeddings[0].values) == 768
    assert [f for f, _ in w.sb.rpcs] == ["lavcca_llm_gate", "lavcca_llm_record"]
    assert w.gem.reqs[-1][0] == "batchEmbedContents" and w.gem.reqs[-1][1]["x-goog-api-key"] == "PROXY-KEY"


def test_worker_status_writer_through_signer(chain):
    w = chain["w"]
    st = worker.JobStatus(url=chain["signer"], key="sandbox-dummy")
    assert st.update(JOB, attempt_id=ATT, status="running") is True
    assert st.update(JOB, attempt_id="aaaaaaaa-0000-4000-8000-000000000002", status="running") is not True   # 다른 시도
    st.add_steps(JOB, [{"name": "analyze", "sec": 1.0, "maxrss_mb": None}])
    assert w.sb.updates[0][:2] == (JOB, ATT) and w.sb.inserts[0][2][0]["job_id"] == JOB
    assert all("apikey" not in h for h in chain["seen"])
    w.sb.running = False
    assert st.update(JOB, attempt_id=ATT, status="ok") is False                  # 0행 = 소유권 잃음


# ── R-4e 1단계(2026-12-18): 논리 호출 식별자·결과 불명확(과금 모름) 모의 장애 ─────────────────────────
RID = "11111111-2222-4333-8444-555555555555"


def _engine_proxy_reason(err) -> str | None:
    """ai mvp_ver_1_9_2._proxy_error(fe9ee9e) 의 판별 규칙 사본: details 의 ErrorInfo domain=lavcca-proxy → reason."""
    body = getattr(err, "details", None)
    body = body.get("error", body) if isinstance(body, dict) else {}
    for d in (body.get("details") if isinstance(body, dict) else None) or []:
        if isinstance(d, dict) and d.get("domain") == "lavcca-proxy":
            return d.get("reason")
    return None


def _tagged(client, attempt, rid=RID):
    return _gen(client, http_options={"headers": {"x-lavcca-request-id": rid, "x-lavcca-request-attempt": str(attempt)}})


def _proxy_logs(out: str) -> list:
    return [json.loads(x)["proxy"] for x in out.splitlines() if x.startswith('{"proxy"')]


def test_request_tags_are_signed_and_logged_not_stored(chain, capsys):
    _tagged(chain["client"], 1)
    h = chain["seen"][-1]
    assert h["x-lavcca-request-id"] == RID and h["x-lavcca-request-attempt"] == "1"
    assert "x-lavcca-request-id" in h["authorization"] and "x-lavcca-request-attempt" in h["authorization"]   # 서명 대상
    logs = _proxy_logs(capsys.readouterr().out)
    assert any(x.get("gate") == "GRANTED" and x.get("req") == RID and x.get("try") == 1 for x in logs)
    assert any(x.get("record") == "RECORDED" and x.get("req") == RID for x in logs)
    gate = [a for f, a in chain["w"].sb.rpcs if f == "lavcca_llm_gate"][0]
    assert RID not in json.dumps(gate)                                           # DB 로는 안 간다(마이그레이션 없음)


@pytest.mark.parametrize("rid,att", [("not-a-uuid", "1"), (RID.upper(), "1"), (RID, "0"), (RID, "17"), (RID, "1x"), ("", "")])
def test_bad_request_tags_are_ignored_not_rejected(chain, capsys, rid, att):
    _gen(chain["client"], http_options={"headers": {"x-lavcca-request-id": rid, "x-lavcca-request-attempt": att}})
    logs = _proxy_logs(capsys.readouterr().out)
    g = [x for x in logs if x.get("gate")][0]
    want_try = att.isdigit() and 1 <= int(att) <= 16
    assert g["gate"] == "GRANTED" and ("req" in g) == (rid == RID) and ("try" in g) == want_try


def test_upstream_timeout_is_unknown_billing_and_worst_case(chain, capsys):
    """A: Proxy 가 Gemini 응답을 못 받음 → 504 UPSTREAM_ERROR(ErrorInfo) · 기록 failed(최악값) · 로그 billing=unknown."""
    chain["w"].gem.raise_on_gen = TimeoutError("t")
    with pytest.raises(genai_errors.APIError) as e:
        _tagged(chain["client"], 1)
    assert e.value.code == 504 and _engine_proxy_reason(e.value) == "UPSTREAM_ERROR"
    rec = [a for f, a in chain["w"].sb.rpcs if f == "lavcca_llm_record"][-1]
    assert rec["p_status"] == "failed" and rec["p_cost_usd"] is None
    u = [x for x in _proxy_logs(capsys.readouterr().out) if x.get("code") == "UPSTREAM_ERROR"]
    assert u == [{**u[0], "billing": "unknown", "req": RID, "try": 1}]


def test_signer_cannot_reach_proxy_gives_signer_upstream(chain, capsys):
    """B-1: Proxy 에 못 닿음 → 502 + ErrorInfo SIGNER_UPSTREAM. 엔진은 Proxy 오류로 보고 대체 모델로 안 넘어간다."""
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    dead = f"http://127.0.0.1:{s.getsockname()[1]}"
    s.close()
    sandbox_signer.Handler.cfg = {**sandbox_signer.Handler.cfg, "url": dead}
    with pytest.raises(genai_errors.APIError) as e:
        _tagged(chain["client"], 1)
    assert e.value.code == 502 and _engine_proxy_reason(e.value) == "SIGNER_UPSTREAM"
    assert "lavcca-proxy: SIGNER_UPSTREAM" in str(e.value)                       # 메시지 판별(감싼 예외)도 된다
    assert not chain["w"].gem.generated()
    assert "signer upstream SIGNER_UPSTREAM" in capsys.readouterr().err        # 알람 LlmSignerUpstream 문구


def test_signer_status_write_failure_is_not_counted_as_llm(chain, capsys):
    """상태 기록(PATCH jobs) 실패는 과금과 무관 → 알람 문구(SIGNER_UPSTREAM)를 쓰지 않는다(중복·오탐 방지)."""
    import socket
    import urllib.request
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    sandbox_signer.Handler.cfg = {**sandbox_signer.Handler.cfg, "url": f"http://127.0.0.1:{s.getsockname()[1]}"}
    s.close()
    req = urllib.request.Request(chain["signer"] + "/rest/v1/jobs?id=eq.x", data=b"{}", method="PATCH")
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req, timeout=5)
    err = capsys.readouterr().err
    assert e.value.code == 502 and "signer upstream db" in err and "SIGNER_UPSTREAM" not in err


def test_response_lost_after_provider_charged_is_duplicate_cost_on_retry(chain, monkeypatch, capsys):
    """B-2: Proxy·Gemini 는 끝났는데(실비 기록 done) signer 가 응답을 못 받음 → 엔진에는 SIGNER_UPSTREAM.
    같은 논리 호출을 다시 보내면 공급자 호출이 한 번 더 생긴다 — 1단계는 이것을 막지 못하고 req 로 묶어 보이게만 한다."""
    import functools
    import time as _t
    gem = chain["w"].gem

    def slow(req, timeout=None):
        r = gem(req, timeout)
        if req.full_url.endswith(":generateContent"):
            _t.sleep(1.0)
        return r
    monkeypatch.setattr(llm_proxy, "_open", slow)
    monkeypatch.setattr(sandbox_signer, "forward", functools.partial(sandbox_signer.forward, timeout=0.3))
    with pytest.raises(genai_errors.APIError) as e:
        _tagged(chain["client"], 1)
    assert e.value.code == 502 and _engine_proxy_reason(e.value) == "SIGNER_UPSTREAM"
    _t.sleep(1.2)                                                                # Proxy 쪽이 끝날 때까지
    monkeypatch.setattr(llm_proxy, "_open", gem)
    _tagged(chain["client"], 2)                                                   # 엔진의 재시도 1회(같은 req)
    recs = [a for f, a in chain["w"].sb.rpcs if f == "lavcca_llm_record"]
    assert [r["p_status"] for r in recs] == ["done", "done"] and all(r["p_cost_usd"] > 0 for r in recs)
    assert len(gem.generated()) == 2                                             # 공급자 과금 2번(중복 비용)
    calls = {x["call"] for x in _proxy_logs(capsys.readouterr().out) if x.get("req") == RID and x.get("gate")}
    assert len(calls) == 2                                                       # 원장은 call 2건(이중 정산 아님 — 실제 2번 호출)


def test_two_unknown_attempts_of_one_logical_call_are_both_worst_case(chain, capsys):
    """엔진 상한 2번(1단계 계약): 같은 req 로 2번 다 결과 불명확 → 원장에 call 2건 모두 최악값. 3번째는 엔진이 보내지 않는다(ai 쪽 시험)."""
    chain["w"].gem.raise_on_gen = TimeoutError("t")
    for n in (1, 2):
        with pytest.raises(genai_errors.APIError):
            _tagged(chain["client"], n)
    recs = [a for f, a in chain["w"].sb.rpcs if f == "lavcca_llm_record"]
    assert [r["p_status"] for r in recs] == ["failed", "failed"]
    u = [x for x in _proxy_logs(capsys.readouterr().out) if x.get("code") == "UPSTREAM_ERROR"]
    assert [x["try"] for x in u] == [1, 2] and {x["req"] for x in u} == {RID} and len({x["call"] for x in u}) == 2
