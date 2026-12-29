"""같은 분석 요청은 공급자에 한 번만(PM 88차). signer 의 실제 처리 함수를 쓰고 Proxy 는 가짜다 — 외부 연결·과금 없음."""
import http.client
import io
import json
import sys
import threading
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "worker"))
import sandbox_signer as sg  # noqa: E402

GEN = "/v1beta/models/gemini-3.8-flash:generateContent"


def refusal(reason, code=403):
    return code, {}, json.dumps({"error": {"code": code, "details": [{"@type": "x", "domain": "lavcca-proxy", "reason": reason}]}}).encode()


GOOGLE = {st: (st, {}, json.dumps({"error": {"code": st, "status": "X", "message": "m"}}).encode()) for st in (400, 429, 500, 503)}


@pytest.fixture
def signer(monkeypatch):
    monkeypatch.setattr(sg, "caller_gone", lambda conn: signer.gone)
    monkeypatch.setattr(sg, "LINE", sg.Line())
    cfg = {"url": "u", "token": "t", "region": "r", "session": types.SimpleNamespace(
        get_credentials=lambda: types.SimpleNamespace(get_frozen_credentials=lambda: None))}
    sent = []

    def ask(answer, body=None, path=GEN):
        def fwd(*a, **k):
            sent.append(1)
            if isinstance(answer, Exception):
                raise answer
            return answer() if callable(answer) else answer
        monkeypatch.setattr(sg, "forward", fwd)
        raw = json.dumps({"contents": ["q"]} if body is None else body).encode()
        h, got = sg.Handler.__new__(sg.Handler), []
        h.path, h.headers, h.rfile, h.connection, h.cfg = path, {"content-length": str(len(raw))}, io.BytesIO(raw), None, cfg
        h._reply = lambda code, _h, data: got.append((code, data))
        h._handle("POST")
        return got[0] if got else None
    signer.gone, ask.sent = False, sent
    return ask


OK = (200, {}, b'{"candidates":[]}')


@pytest.mark.parametrize("first", [OK, GOOGLE[400], GOOGLE[429], GOOGLE[500], GOOGLE[503], refusal("UPSTREAM_ERROR", 504), (502, {}, b"Internal Server Error"),
                                   (200, {}, b""), TimeoutError("t"), ConnectionResetError(), http.client.IncompleteRead(b"x", 9)], ids=str)
def test_a_request_that_may_have_reached_the_provider_is_never_sent_again(signer, first):
    signer(first)
    code, body = signer(OK)
    assert len(signer.sent) == 1 and code == 409
    info = json.loads(body)["error"]
    assert info["code"] == 409 and info["details"][0]["reason"] == "DUPLICATE" and info["details"][0]["domain"] == "lavcca-proxy"


@pytest.mark.parametrize("reason,code", [("LLM_BUDGET_BUSY", 429), ("TOO_MANY_INFLIGHT", 429), ("LLM_BUDGET_EXCEEDED", 403), ("HALTED", 403), ("UNAVAILABLE", 503)])
def test_a_request_refused_before_sending_can_be_asked_again(signer, reason, code):
    signer(refusal(reason, code))
    assert signer(OK)[0] == 200 and signer(OK)[0] == 409 and len(signer.sent) == 2


def test_seed_or_model_change_is_the_same_request_but_other_content_is_not(signer):
    body = {"contents": ["q"], "generationConfig": {"temperature": 0, "seed": 7}}
    assert signer(OK, body)[0] == 200
    assert signer(OK, {**body, "generationConfig": {"seed": 8, "temperature": 0}})[0] == 409
    assert signer(OK, body, GEN.replace("3.8", "3.6"))[0] == 409          # 다른 유료 모델로 넘기는 것도 막는다
    assert signer(OK, {**body, "contents": ["q", "다시"]})[0] == 200
    assert signer(OK, {**body, "generationConfig": {"temperature": 1}})[0] == 200


def test_two_at_once_send_one(signer):
    hold, codes = threading.Event(), []
    slow = threading.Thread(target=lambda: codes.append(signer(lambda: hold.wait(5) and OK)[0]))
    slow.start()
    while not signer.sent:
        pass
    codes.append(signer(OK)[0])
    hold.set(), slow.join()
    assert sorted(codes) == [200, 409] and len(signer.sent) == 1


def test_caller_that_gave_up_before_sending_leaves_no_mark(signer):
    globals()["signer"].gone = True
    assert signer(OK) is None and not signer.sent
    globals()["signer"].gone = False
    assert signer(OK)[0] == 200


@pytest.mark.parametrize("path", ["/v1/images:annotate", "/rest/v1/job_steps", "/v1beta/models/e:batchEmbedContents"])
def test_other_paths_are_not_touched(signer, path):   # 상태 기록은 같은 내용을 다시 보낼 수 있고, Vision·임베딩은 DB 가 횟수를 센다
    assert [signer(OK, path=path)[0] for _ in range(2)] == [200, 200]


VISION, EMBED = "/v1/images:annotate", "/v1beta/models/e:batchEmbedContents"
CLEAR = {"x-lavcca-billing": "none"}


def refused_reason(got):
    return got[0], json.loads(got[1])["error"]["details"][0]["reason"]


@pytest.mark.parametrize("path", [GEN, EMBED, VISION])
@pytest.mark.parametrize("bad", [GOOGLE[429], GOOGLE[500], GOOGLE[503], refusal("UPSTREAM_ERROR", 504), (502, {}, b"Internal Server Error"), TimeoutError("t"),
                                 http.client.IncompleteRead(b"x", 9)], ids=str)
def test_unclear_billing_stops_every_new_paid_request_of_the_job(signer, path, bad):
    """PM 95차 C44: LLM·임베딩에서 나면 유료 요청을 모두, Vision 에서 나면 Vision 만 멈춘다. 상태 기록은 계속 나간다."""
    signer(bad, path=path)
    for i, other in enumerate((GEN, EMBED, VISION)):
        got = signer(OK, {"contents": [i]}, other)
        if path == VISION and other != VISION:
            assert got[0] == 200
        else:
            assert refused_reason(got) == (403, "BILLING_UNCLEAR")
            assert json.loads(got[1])["error"]["details"][0]["metadata"] == {"scope": "copyright" if path == VISION else "job"}
    assert len(signer.sent) == (3 if path == VISION else 1)
    assert signer(OK, path="/rest/v1/job_steps")[0] == 200


@pytest.mark.parametrize("answer", [OK, (400, CLEAR, GOOGLE[400][2]), (429, CLEAR, GOOGLE[429][2]), refusal("LLM_BUDGET_EXCEEDED"), refusal("UNAVAILABLE", 503)], ids=str)
def test_clear_answers_do_not_stop_the_job(signer, answer):
    signer(answer)
    assert signer(OK, {"contents": ["다음"]})[0] == 200


@pytest.mark.parametrize("http", [400, 429, 500])
def test_vision_provider_error_through_the_proxy_stops_only_vision(signer, http):
    """실제 Proxy 가 Vision 의 HTTP 오류에 붙이는 표시. 공급자에 닿은 요청이라 '보내기 전 거절'이 아니다."""
    signer(refusal("VISION_HTTP_ERROR", http), path=VISION)
    assert refused_reason(signer(OK, {"contents": ["다음 그림"]}, VISION)) == (403, "BILLING_UNCLEAR") and signer(OK)[0] == 200


def test_llm_loss_after_vision_loss_widens_the_stop(signer):
    signer(GOOGLE[503], path=VISION)
    signer(GOOGLE[503])
    for path in (EMBED, VISION):
        got = signer(OK, {"contents": ["다음"]}, path)
        assert refused_reason(got) == (403, "BILLING_UNCLEAR") and b'"scope":"job"' in got[1]


def test_state_write_failure_does_not_stop_paid_requests(signer):
    assert signer(TimeoutError("t"), path="/rest/v1/job_steps")[0] == 502
    assert signer(OK)[0] == 200


def test_requests_already_sent_finish_after_the_stop(signer):
    hold, codes = threading.Event(), []
    slow = threading.Thread(target=lambda: codes.append(signer(lambda: hold.wait(5) and OK)[0]))
    slow.start()
    while not signer.sent:
        pass
    signer(GOOGLE[503], {"contents": ["둘째"]})
    hold.set(), slow.join()
    assert codes == [200] and refused_reason(signer(OK, {"contents": ["셋째"]})) == (403, "BILLING_UNCLEAR")
