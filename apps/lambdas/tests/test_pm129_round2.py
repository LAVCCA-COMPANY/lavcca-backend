"""PM12900 둘째 묶음: N-044(DB 연결 실패가 500) · N-061(앞 시도 비용으로 정산) · N-062(작업 한 건 오류가 정리 전체를 멈춤)."""
import http.client
import json
import sys
import urllib.error
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import api   # noqa: E402
import dispatcher   # noqa: E402
import supa   # noqa: E402
from test_fault_injection import world   # noqa: E402,F401
from test_lambdas import _ev   # noqa: E402


@pytest.mark.parametrize("where,code", [("/auth/", "AUTH_UNAVAILABLE"), ("/rest/", "UPSTREAM_UNAVAILABLE")])
@pytest.mark.parametrize("exc", [urllib.error.URLError("no route"), TimeoutError(), ConnectionResetError(), http.client.IncompleteRead(b"")])
def test_db_connection_failure_answers_503_like_http_5xx(monkeypatch, capsys, exc, where, code):
    class Ok:
        status, headers = 200, {}
        def read(self): return json.dumps({"id": "u-1", "app_metadata": {"lavcca_beta": True}}).encode()
        def __enter__(self): return self
        def __exit__(self, *a): pass

    def opener(req, timeout):
        if where in req.full_url:
            raise exc
        return Ok()
    db = supa.Supabase("https://x", "sb_secret_HIDE", "sb_publishable_x", opener=opener)
    monkeypatch.setattr(api, "supabase", lambda: db)
    r = api.handler(_ev("GET", "/jobs"))
    assert (r["statusCode"], json.loads(r["body"])["code"]) == (503, code)
    assert "HIDE" not in capsys.readouterr().out


def test_second_attempt_never_settles_with_the_first_attempts_cost(world):
    world.submit("j1")
    world.poll()
    first = next(iter(world.ecs.tasks))
    world.db.jobs["j1"].update(llm_cost_usd=0.03, status="failed")
    dispatcher.task_stopped(world.ecs.stopped_event(first, 1))
    world.clock.advance(60)
    dispatcher.redrive({"job_ids": ["j1"], "approval": "PM", "dry_run": False})
    world.poll()
    second = next(a for a in world.ecs.tasks if a != first)
    dispatcher.task_stopped(world.ecs.stopped_event(second, 137))   # 비용을 적지 못하고 강제 종료
    assert [r["llm"] for r in world.db.budget.rows("j1", "settle")] == [0.03, None]   # None = DB 가 예약의 LLM 상한으로


def test_one_broken_job_does_not_stop_the_rest_and_still_fails_loudly(world, monkeypatch):
    world.submit("j1")
    world.poll()
    world.clock.advance(4300)
    world.submit("j2")
    world.db.jobs["j2"]["submitted_at"] = "2026-11-01T00:00:00+00:00"

    def stop(**k):
        raise RuntimeError("InvalidParameterException")
    monkeypatch.setattr(world.ecs, "stop_task", stop)
    world.db.budget.calls.clear()
    with pytest.raises(RuntimeError, match="1건"):   # Lambda 오류 알람은 그대로 울린다
        dispatcher.reconcile()
    assert world.db.jobs["j2"]["status"] == "failed" and world.db.jobs["j1"]["status"] == "running"
    assert "lavcca_budget_sweep" in [f for f, _ in world.db.budget.calls]
