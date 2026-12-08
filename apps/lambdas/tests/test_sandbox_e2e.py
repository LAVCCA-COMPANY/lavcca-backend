"""
Sandbox LLM 경로 계약 시험(로컬, 네트워크·AWS·DB 없음):
  google-genai 1.72(엔진과 같은 SDK, base_url=signer) / worker.JobStatus(SUPABASE_URL=signer)
    → sandbox_signer(진짜 HTTP 서버, SigV4 서명) → 가짜 함수 URL(서명 형식 확인 후 이벤트로 바꿈) → llm_proxy.handler → 가짜 Gemini
엔진 쪽 재시도 규칙(ai ca30843: {429,500,502,503,504} 재시도)과 맞물리는지를 SDK 의 실제 예외 코드로 본다.
"""
import http.server
import json
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "worker"))

import llm_proxy        # noqa: E402
import sandbox_signer   # noqa: E402
import worker           # noqa: E402
from test_llm_proxy import ATT, JOB, KEY, ROLE, TASK, FakeECS, FakeGemini, FakeSupa, tok, w   # noqa: E402,F401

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
                                                      "authorization": {"iam": {"userArn": f"arn:aws:sts::111122223333:assumed-role/{ROLE}/{TASK}"}}},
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
    for method, path in (("POST", "/v1beta/models/gemini-3.8-flash:batchEmbedContents"), ("POST", "/upload/v1beta/files"),
                         ("GET", "/v1beta/models"), ("POST", "/rest/v1/rpc/lavcca_budget_settle")):
        req = urllib.request.Request(chain["signer"] + path, data=b"{}" if method == "POST" else None, method=method)
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)
        assert e.value.code == 404
    assert not chain["seen"]                                                     # Proxy 까지 가지 않았다


def test_worker_status_writer_through_signer(chain):
    w = chain["w"]
    st = worker.JobStatus(url=chain["signer"], key="sandbox-dummy")
    assert st.update(JOB, attempt_id=ATT, status="running") is True
    assert st.update(JOB, attempt_id="aaaaaaaa-0000-4000-8000-000000000002", status="running") is not True   # 다른 시도
    st.add_steps(JOB, [{"name": "analyze", "sec": 1.0, "maxrss_mb": None}])
    assert w.sb.updates[0][1]["lane"] == "eq.sandbox" and w.sb.inserts[0][1][0]["job_id"] == JOB
    assert all("apikey" not in h for h in chain["seen"])
    w.sb.running = False
    assert st.update(JOB, attempt_id=ATT, status="ok") is False                  # 0행 = 소유권 잃음
