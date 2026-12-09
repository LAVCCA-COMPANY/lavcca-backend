"""
P3-6 D8: Proxy 예약 대기 — 진행 중 예약 때문인 일시 부족(LLM_BUDGET_BUSY, 0014)은 기다렸다 다시, 실제 소진은 바로 403.
가짜 DB·ECS·Gemini(test_llm_proxy 의 w). DB 쪽 의미(BUSY 판정·동시성·상한)는 infra/supabase/tests/run_isolated_0014.sh.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_llm_proxy import CALL, ev, w  # noqa: E402,F401

import llm_proxy  # noqa: E402

BUSY = {"ok": False, "code": "LLM_BUDGET_BUSY", "cap_usd": 0.89433, "spent_usd": 0.75, "pending_usd": 0.74}
EXCEEDED = {"ok": False, "code": "LLM_BUDGET_EXCEEDED", "cap_usd": 0.89433, "spent_usd": 0.9, "pending_usd": 0}
GRANTED, LIVE = {"ok": True, "code": "GRANTED"}, {"ok": True, "code": "LIVE"}


class Seq:
    """호출마다 다음 응답(마지막은 반복)."""
    def __init__(self, *xs):
        self.xs, self.n = list(xs), 0

    def get(self):
        self.n += 1
        return self.xs.pop(0) if len(self.xs) > 1 else self.xs[0]


@pytest.fixture
def clock(monkeypatch):
    t = [1000.0]
    slept = []
    monkeypatch.setattr(llm_proxy.time, "time", lambda: t[0])
    monkeypatch.setattr(llm_proxy.time, "sleep", lambda s: (slept.append(s), t.__setitem__(0, t[0] + s)))
    return slept


def _seq(w, monkeypatch, auth=(LIVE,), gate=(GRANTED,)):
    a, g = Seq(*auth), Seq(*gate)
    real = w.sb.call

    def call(fn, *args):
        if fn == "lavcca_sandbox_authorize":
            w.sb.auth = a.get()
        if fn == "lavcca_llm_gate":
            w.sb.gate = g.get()
        return real(fn, *args)
    monkeypatch.setattr(w.sb, "call", call)
    return a, g


def test_gate_busy_waits_then_calls_once(w, monkeypatch, clock):
    a, g = _seq(w, monkeypatch, gate=(BUSY, BUSY, GRANTED))
    r = llm_proxy.handler(ev())
    assert r["statusCode"] == 200 and len(w.gem.generated()) == 1     # 기다린 뒤 유료 호출 정확히 1번
    assert g.n == 3 and clock == [1.0, 2.0]                            # 같은 call_id 로 다시 물음(거부된 gate 는 행 없음)
    assert all(x[1]["p_call_id"] == CALL for x in w.sb.rpcs if x[0] == "lavcca_llm_gate")


def test_authorize_busy_waits_before_count_tokens(w, monkeypatch, clock):
    _seq(w, monkeypatch, auth=(BUSY, LIVE))
    r = llm_proxy.handler(ev())
    assert r["statusCode"] == 200 and clock == [1.0]
    assert [m for m, *_ in w.gem.reqs] == ["countTokens", "generateContent"]


def test_real_exhaustion_is_403_without_waiting(w, monkeypatch, clock):
    _seq(w, monkeypatch, gate=(EXCEEDED,))
    r = llm_proxy.handler(ev())
    assert r["statusCode"] == 403 and "LLM_BUDGET_EXCEEDED" in r["body"]
    assert not clock and not w.gem.generated()


def test_wait_is_bounded_then_429_with_retry_delay(w, monkeypatch, clock):
    _seq(w, monkeypatch, gate=(BUSY,))
    r = llm_proxy.handler(ev())
    assert r["statusCode"] == 429 and "LLM_BUDGET_BUSY" in r["body"] and '"retryDelay": "30s"' in r["body"]
    assert sum(clock) <= 20 and not w.gem.generated()             # 서버 대기 기본 20초, 유료 호출 없음
    assert not [x for x in w.sb.rpcs if x[0] == "lavcca_llm_record"]   # 예약 없음 → 기록할 것도 없음


def test_engine_parses_retry_delay(w, monkeypatch, clock):
    """엔진(ai ca30843 _parse_429_error)의 정규식으로 retryDelay 를 읽을 수 있어야 한다."""
    import re
    _seq(w, monkeypatch, gate=(BUSY,))
    body = llm_proxy.handler(ev())["body"]
    m = re.search(r"retryDelay['\"]?\s*[:=]\s*['\"]?(\d+(?:\.\d+)?)s", str(json.loads(body)))
    assert m and float(m.group(1)) == 30


def test_authorize_and_gate_share_one_deadline(w, monkeypatch, clock):
    monkeypatch.setenv("LLM_BUDGET_WAIT_SEC", "10")
    _seq(w, monkeypatch, auth=(BUSY, BUSY, BUSY, LIVE), gate=(BUSY,))   # authorize 에서 7초 쓰고, gate 는 남은 3초만
    r = llm_proxy.handler(ev())
    assert r["statusCode"] == 429 and sum(clock) <= 10


def test_wait_respects_lambda_remaining_time(w, monkeypatch, clock):
    class Ctx:
        def get_remaining_time_in_millis(self):
            return 125_000                                    # 남은 125초 − 120초 → 대기 상한 5초
    _seq(w, monkeypatch, gate=(BUSY,))
    r = llm_proxy.handler(ev(), Ctx())
    assert r["statusCode"] == 429 and sum(clock) <= 5


def test_stopped_task_stops_waiting_and_never_calls(w, monkeypatch, clock):
    _seq(w, monkeypatch, gate=(BUSY, GRANTED))
    real = w.ecs.describe_tasks

    def gone(*a, **k):
        if clock:                                             # 기다린 뒤 다시 보면 태스크가 멈춰 있다
            w.ecs.task = dict(w.ecs.task, lastStatus="STOPPED")
        return real(*a, **k)
    monkeypatch.setattr(w.ecs, "describe_tasks", gone)
    r = llm_proxy.handler(ev())
    assert r["statusCode"] == 403 and "TASK_GONE" in r["body"] and not w.gem.generated()


def test_owner_rechecked_without_cache_while_waiting(w, monkeypatch, clock):
    _seq(w, monkeypatch, gate=(BUSY, BUSY, GRANTED))
    llm_proxy.handler(ev())
    assert w.ecs.calls == 3          # 처음 1 + 기다릴 때마다 1(캐시 무시)


@pytest.mark.parametrize("code", ["TOO_MANY_INFLIGHT", "DUPLICATE", "HALTED", "NOT_LIVE"])
def test_other_codes_unchanged(w, monkeypatch, clock, code):
    _seq(w, monkeypatch, gate=({"ok": False, "code": code},))
    r = llm_proxy.handler(ev())
    assert r["statusCode"] == llm_proxy.GATE_HTTP.get(code, 403) and not clock and not w.gem.generated()
