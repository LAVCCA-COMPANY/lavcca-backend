"""공용 Proxy 의 Vision 경로(0024)와 signer·워커 연결. Google·AWS·Supabase 호출 없음(전부 가짜). 횟수·예약의 의미는 run_isolated_0024.sh."""
import http.client
import io
import json
import socket
import sys
import threading
import time
import types
import urllib.error
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "worker"))

import llm_proxy  # noqa: E402
import sandbox_signer  # noqa: E402
import worker  # noqa: E402
from test_llm_proxy import CALL, _Resp  # noqa: E402
from test_public_proxy_lane import JOB, PATT, pev, pw  # noqa: F401,E402

LOGO = [{"type": "LOGO_DETECTION", "maxResults": 5}]
WEB = [{"type": "WEB_DETECTION", "maxResults": 10}, {"type": "TEXT_DETECTION", "maxResults": 1}]
IMG = "SU1BR0VCWVRFUw=="


def req(features=LOGO, **kw):
    return {"requests": [{"image": {"content": IMG}, "features": features, **kw}]}


@pytest.fixture
def vw(pw, monkeypatch):  # noqa: F811
    _, db, _ = pw
    monkeypatch.setenv("VISION_PROXY", "true")
    llm_proxy._clients["secret"][1]["vision_api_key"] = "VISION-KEY"
    w = types.SimpleNamespace(db=db, sent=[], reply=(200, {"responses": [{"logoAnnotations": []}]}), exc=None, order=[])
    real = db.call

    def call(fn, *a):
        w.order.append(fn)
        return real(fn, *a)

    def google(r, timeout=None):
        w.order.append("google")
        w.sent.append((r.full_url, {k.lower(): v for k, v in r.header_items()}, json.loads(r.data)))
        if w.exc:
            raise w.exc
        st, b = w.reply
        raw = b if isinstance(b, bytes) else json.dumps(b).encode()
        if st >= 400:
            raise urllib.error.HTTPError(r.full_url, st, "x", {}, io.BytesIO(raw))
        return _Resp(st, raw)
    monkeypatch.setattr(db, "call", call)
    monkeypatch.setattr(llm_proxy, "_open", google)
    return w


def go(body=None, **kw):
    return llm_proxy.handler(pev(path="/v1/images:annotate", body=req() if body is None else body, **kw))


@pytest.mark.parametrize("features,kind", [(LOGO, "logo"), (WEB, "web")])
def test_gate_before_send_then_record(vw, features, kind):
    r = go(req(features))
    assert r["statusCode"] == 200 and json.loads(r["body"]) == {"responses": [{"logoAnnotations": []}]}
    assert vw.order == ["lavcca_public_vision_gate", "google", "lavcca_public_vision_record"]
    assert vw.db.calls == [("lavcca_public_vision_gate", (JOB, PATT, CALL, kind)), ("lavcca_public_vision_record", (CALL, "done", 200))]
    url, h, sent = vw.sent[0]
    assert url == "https://vision.googleapis.com/v1/images:annotate" and h["x-goog-api-key"] == "VISION-KEY" and sent == req(features)


@pytest.mark.parametrize("code,http", [("VISION_BUDGET_EXCEEDED", 403), ("VISION_NOT_RESERVED", 403), ("HALTED", 403), ("DUPLICATE", 409)])
def test_denied_is_never_sent(vw, monkeypatch, code, http):
    monkeypatch.setattr(vw.db, "call", lambda fn, *a: {"ok": False, "code": code})
    assert go()["statusCode"] == http and vw.sent == []


def test_ledger_down_before_send_is_never_sent(vw, monkeypatch):
    monkeypatch.setattr(vw.db, "call", lambda fn, *a: (_ for _ in ()).throw(llm_proxy.Unavailable("db")))
    assert go()["statusCode"] == 503 and vw.sent == []


@pytest.mark.parametrize("reply,exc,http,recorded", [
    ((503, {}), None, 503, 503), ((403, {}), None, 403, 403), ((418, {}), None, 502, 418),
    ((200, {"responses": [{"error": {"code": 14}}]}), None, 200, 200),   # 200 이어도 그림별 오류
    ((200, b"not json"), None, 504, 200), ((200, {"responses": []}), None, 504, 200),
    (None, TimeoutError("t"), 504, None), (None, urllib.error.URLError("reset"), 504, None),
    (None, http.client.IncompleteRead(b"x", 9), 504, None)])
def test_error_or_lost_answer_is_unknown_and_sent_once(vw, reply, exc, http, recorded):
    vw.reply, vw.exc = reply, exc
    assert go()["statusCode"] == http and len(vw.sent) == 1
    assert vw.db.calls[-1] == ("lavcca_public_vision_record", (CALL, "failed", recorded))


def test_record_failure_keeps_answer_and_does_not_resend(vw, monkeypatch):
    real = vw.db.call
    monkeypatch.setattr(vw.db, "call", lambda fn, *a: real(fn, *a) if fn.endswith("gate") else (_ for _ in ()).throw(llm_proxy.Unavailable("db")))
    assert go()["statusCode"] == 200 and len(vw.sent) == 1


@pytest.mark.parametrize("body", [
    req([{"type": "FACE_DETECTION"}]), req(LOGO + WEB), req([]), req([{"type": "WEB_DETECTION"}]), req(imageContext={}),
    {"requests": [req()["requests"][0]] * 2}, {"requests": []}, [], {"requests": [{"image": {"source": {"imageUri": "http://x"}}, "features": LOGO}]},
    {"requests": [{"image": {"content": ""}, "features": LOGO}]}, req([{"type": "LOGO_DETECTION", "maxResults": "x"}])])
def test_other_shapes_are_rejected_before_gate(vw, body):
    assert go(body)["statusCode"] == 400 and vw.order == []


def test_default_off_sandbox_and_missing_key(vw, monkeypatch):
    monkeypatch.setenv("PROXY_LANE", "sandbox")
    assert go()["statusCode"] == 404
    monkeypatch.setenv("PROXY_LANE", "public")
    del llm_proxy._clients["secret"][1]["vision_api_key"]
    assert go()["statusCode"] == 403
    monkeypatch.delenv("VISION_PROXY")
    assert go()["statusCode"] == 404 and vw.order == []


def test_log_has_no_image_or_key(vw, capsys):
    go()
    out = capsys.readouterr().out
    assert '"vision": "logo"' in out and IMG not in out and "VISION-KEY" not in out


def test_signer_passes_vision_two_at_a_time(monkeypatch):
    assert sandbox_signer.route("POST", "/v1/images:annotate?key=x") == "/v1/images:annotate"
    assert sandbox_signer.route("POST", "/v1/files:annotate") is None
    now, peak, lock, hold = [0], [0], threading.Lock(), threading.Event()

    def fwd(*a, **k):
        with lock:
            now[0] += 1
            peak[0] = max(peak[0], now[0])
        hold.wait(0.05)
        with lock:
            now[0] -= 1
        return 200, {}, b"{}"
    monkeypatch.setattr(sandbox_signer, "forward", fwd)
    codes = []

    pairs = [socket.socketpair() for _ in range(8)]

    def one(conn):
        h = sandbox_signer.Handler.__new__(sandbox_signer.Handler)
        h.path, h.headers, h.rfile = "/v1/images:annotate", {"content-length": "2"}, io.BytesIO(b"{}")
        h.connection = conn
        h.cfg = {"url": "u", "token": "t", "region": "r", "session": types.SimpleNamespace(
            get_credentials=lambda: types.SimpleNamespace(get_frozen_credentials=lambda: None))}
        h._reply = lambda code, *_: codes.append(code)
        h._handle("POST")
    ts = [threading.Thread(target=one, args=(a,)) for a, _ in pairs]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert codes == [200] * 8 and peak[0] == 2
    pairs[0][1].close()   # 기다리다 포기한 요청은 보내지 않고 답하지 않는다
    peak[0] = 0
    one(pairs[0][0])
    assert len(codes) == 8 and peak[0] == 0
    [s.close() for p in pairs for s in p]


def test_vision_yield_counts_from_arrival_not_from_the_slot(monkeypatch):
    """엔진은 6건을 함께 보내는데 signer 자리는 2개다. 자리를 기다린 시간을 빼고 재면 뒤의 것은 양보를 두세 번 한다."""
    slots, seen, start = threading.BoundedSemaphore(2), [], time.monotonic()
    monkeypatch.setattr(sandbox_signer, "VISION_SLOTS", slots)
    monkeypatch.setattr(sandbox_signer, "forward", lambda *a, **k: (200, {}, b"{}"))
    monkeypatch.setattr(sandbox_signer, "LINE", types.SimpleNamespace(my_turn=lambda me: seen.append(me[0]) or True, refused=None, leave=lambda me: None))
    slots.acquire(), slots.acquire()
    a, b = socket.socketpair()
    h = sandbox_signer.Handler.__new__(sandbox_signer.Handler)
    h.path, h.headers, h.rfile, h.connection, h._reply = "/v1/images:annotate", {"content-length": "2"}, io.BytesIO(b"{}"), a, lambda *_: None
    h.cfg = {"url": "u", "token": "t", "region": "r", "session": types.SimpleNamespace(get_credentials=lambda: types.SimpleNamespace(get_frozen_credentials=lambda: None))}
    t = threading.Thread(target=h._handle, args=("POST",))
    t.start(), time.sleep(0.6), slots.release(), t.join(5), a.close(), b.close()
    assert seen and seen[0] - start < sandbox_signer.VISION_YIELD_SEC + 0.5


def test_worker_stops_when_engine_cannot_use_proxy(monkeypatch, tmp_path):
    f = tmp_path / "copyright_detector/utils/google_vision_searcher.py"
    f.parent.mkdir(parents=True)
    f.write_text('VISION_API_URL = "https://vision.googleapis.com/v1/images:annotate"')
    monkeypatch.delenv("VISION_API_URL", raising=False)
    worker.check_vision_route(tmp_path)   # 기본(꺼짐)은 검사하지 않는다
    monkeypatch.setenv("VISION_API_URL", "http://127.0.0.1:8787/v1/images:annotate")
    with pytest.raises(RuntimeError):
        worker.check_vision_route(tmp_path)
    f.write_text('VISION_API_URL = os.getenv("VISION_API_URL", "https://vision.googleapis.com/v1/images:annotate")')
    worker.check_vision_route(tmp_path)


FULL = json.dumps({"Reason": "ReservedFunctionConcurrentInvocationLimitExceeded", "Type": "User", "message": "Rate Exceeded."}).encode()
VISION, LLM = "/v1/images:annotate", "/v1beta/models/gemini-2.5-flash:generateContent"


def _through_signer(monkeypatch, answers, path=VISION, on_sleep=lambda n: None):
    """signer 에 요청 하나를 보낸다 → (보낸 횟수, 엔진이 받은 코드 목록)."""
    a, b = socket.socketpair()
    sent, codes, naps = [], [], []
    monkeypatch.setattr(sandbox_signer, "forward", lambda *_, **__: sent.append(1) or answers[min(len(sent), len(answers)) - 1])
    monkeypatch.setattr(sandbox_signer, "time", types.SimpleNamespace(sleep=lambda s: naps.append(s) or on_sleep(b), monotonic=lambda: 1 + sum(naps)))
    monkeypatch.setattr(sandbox_signer, "LINE", sandbox_signer.Line())
    h = sandbox_signer.Handler.__new__(sandbox_signer.Handler)
    h.path, h.headers, h.rfile, h.connection = path, {"content-length": "2"}, io.BytesIO(b"{}"), a
    h.cfg = {"url": "u", "token": "t", "region": "r", "session": types.SimpleNamespace(
        get_credentials=lambda: types.SimpleNamespace(get_frozen_credentials=lambda: None))}
    h._reply = lambda code, *_: codes.append(code)
    h._handle("POST")
    a.close(), b.close()
    refused = len(sent) - len(codes)
    assert not sandbox_signer.LINE.waiting and (sum(naps) >= 0.3 * refused if codes else naps == [0.1])   # 거절 뒤에는 쉬었다 묻고, 줄에 남지 않는다
    assert refused or not naps                   # 거절이 없으면 기다리지 않는다
    return len(sent), codes


@pytest.mark.parametrize("path", [VISION, LLM, "/rest/v1/job_steps"])
def test_request_waits_for_a_proxy_seat(monkeypatch, path):
    """PM 70차 4절: Lambda 자리가 없어 거절된 요청을 버리지 않고 기다렸다 보낸다. Proxy 가 돌지 않았으므로 과금·예약·기록은 없다."""
    assert _through_signer(monkeypatch, [(429, {}, FULL), (429, {}, FULL), (200, {}, b"{}")], path=path) == (3, [200])
    assert _through_signer(monkeypatch, [(429, {}, FULL)], path=path, on_sleep=lambda s: s.close()) == (1, [])   # 부른 쪽이 포기하면 보내지 않는다


@pytest.mark.parametrize("code,body", [
    (429, json.dumps(llm_proxy._err(429, "VISION_HTTP_ERROR")).encode()), (429, llm_proxy._err(429, "VISION_HTTP_ERROR")["body"].encode()),
    (429, b'{"error":{"code":429,"status":"RESOURCE_EXHAUSTED"},"Reason":"XLimitExceeded"}'), (429, b""), (429, b"<html>"), (429, b"[]"),
    (429, b'{"Reason":null}'), (403, FULL), (500, FULL), (502, sandbox_signer.UPSTREAM_502), (504, b"{}")])
@pytest.mark.parametrize("path", [VISION, LLM])
def test_request_is_not_resent_unless_the_proxy_never_ran(monkeypatch, code, body, path):
    """보냈을 수 있는 요청은 다시 보내지 않는다(이중 과금 방지)."""
    assert _through_signer(monkeypatch, [(code, {}, body)], path=path) == (1, [code])


def test_waiting_line_puts_required_calls_first_then_oldest(monkeypatch):
    """PM 71차 7절: 빈자리를 방금 온 요청이 가로채지 않는다. 필수 판정이 Vision 보다(120초까지만), 같은 종류는 온 순서대로."""
    now = [100.0]
    monkeypatch.setattr(sandbox_signer, "time", types.SimpleNamespace(monotonic=lambda: now[0]))
    line = sandbox_signer.Line()
    at = lambda sec, n, vision=False: (100 + sec + (sandbox_signer.VISION_YIELD_SEC if vision else 0), n)
    old_vision, llm, new_vision, late_llm = at(0, 1, True), at(1, 2), at(2, 3, True), at(3, 4)
    assert line.my_turn(old_vision) and line.my_turn(new_vision)   # 거절이 없으면 줄이 없다
    line.refused(old_vision), line.refused(llm)
    assert not line.my_turn(late_llm) and not line.my_turn(new_vision)   # 묻는 간격 안에는 아무도 묻지 않고, 새 요청은 줄 뒤에 선다
    order = []
    while line.waiting:
        now[0] += 1.1
        order += [next(m for m in (new_vision, late_llm, old_vision, llm) if m in line.waiting and line.my_turn(m))]
        assert not any(line.my_turn(m) for m in list(line.waiting))      # 한 번에 하나만 묻는다
    assert order == [llm, late_llm, old_vision, new_vision]
    assert at(119, 6) < at(0, 5, True) < at(121, 7)                       # 필수 판정이 계속 들어와도 Vision 은 끝내 보내진다(PM 72차)
    line.refused(llm)
    line.leave(llm)                                                       # 부른 쪽이 포기한 요청이 줄을 막지 않는다
    now[0] += 1.1
    assert line.my_turn(new_vision)
