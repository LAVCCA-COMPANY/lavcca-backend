"""AI-04 4a(대기 한도 통일)·4b(오래 기다린 작업 먼저)·4c(retry_later 재투입) + AI-05 소유자별 동시 실행 상한. 모의 SQS·ECS·DB(test_fault_injection)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dispatcher   # noqa: E402
from test_fault_injection import _drain, world   # noqa: E402,F401


def _finish(w, job_id, status="ok", exit_code=0):
    """워커가 상태를 쓰고 끝남 → ECS 중지 이벤트 → task_stopped(정산)."""
    arn = next(a for a, t in w.ecs.tasks.items() if t["job_id"] == job_id and t["status"] == "RUNNING")
    w.db.jobs[job_id].update(status=status, finished_at=w.clock.t.isoformat())
    dispatcher.task_stopped(w.ecs.stopped_event(arn, exit_code))


def _started(w):
    return [t["job_id"] for t in sorted(w.ecs.tasks.values(), key=lambda t: t["created"])]


# ── 4a ──────────────────────────────────────────────────────────────────
def test_max_defers_default_is_half_of_queued_max(world, monkeypatch):
    assert dispatcher.max_defers() == 21600 // 2 // 120 == 90          # 약 3시간 뒤 retry_later, 6시간 판정(메시지 유실)보다 먼저
    monkeypatch.setenv("MAX_DEFERS", "180")                            # 180 × 120 = 21600 → 두 한도가 겹침
    with pytest.raises(RuntimeError):
        dispatcher.dispatch({"Records": []})                           # 설정 오류면 배치 전체 거부(아무것도 안 띄움)
    monkeypatch.setenv("MAX_DEFERS", "-1")
    with pytest.raises(RuntimeError):
        dispatcher.max_defers()


# ── 4b ──────────────────────────────────────────────────────────────────
def test_oldest_queued_job_runs_first_even_if_newer_message_arrives_first(world, monkeypatch):
    monkeypatch.setenv("MAX_RUNNING", "1")
    world.submit("a")
    world.poll()                                                        # a 실행
    world.clock.advance(10)
    world.submit("b")
    world.clock.advance(10)
    world.submit("c")
    _drain(world, rounds=3, step=60)                                    # b·c 는 자리가 없어 미룸
    _finish(world, "a")
    for m in world.sqs.msgs:                                            # 표준 큐: 새 작업 c 의 메시지가 먼저 보이는 최악 순서
        m["visible"] = world.clock.t + (dispatcher.timedelta(seconds=900) if '"b"' in m["body"] else dispatcher.timedelta(0))
    world.poll()
    assert _started(world) == ["a", "b"]                                # c 메시지로 깨어났지만 먼저 온 b 를 잡음
    assert world.db.jobs["c"]["status"] == "queued" and any('"c"' in m["body"] for m in world.sqs.msgs)   # c 는 다시 미뤄짐(유실 없음)
    world.clock.advance(1000)
    _drain(world, rounds=5, step=60)                                    # b 의 옛 메시지는 "queued 아님"으로 지워짐
    assert _started(world) == ["a", "b"] and world.sqs.dlq == []
    _finish(world, "b")
    _drain(world, rounds=5, step=120)
    assert _started(world) == ["a", "b", "c"] and world.ecs.started == 3   # 중복 실행 없음


def test_order_fallback_when_row_does_not_pass_message_contract(world, monkeypatch):
    monkeypatch.setenv("MAX_RUNNING", "1")
    world.submit("old")
    world.db.jobs["old"]["input_key"] = "elsewhere/old/a.mp4"          # 행이 계약에 안 맞으면 순서 보장만 포기
    world.sqs.msgs.clear()
    world.clock.advance(5)
    world.submit("new")
    world.poll()
    assert _started(world) == ["new"]


# ── AI-05 소유자별 상한(선택) ───────────────────────────────────────────
def test_owner_cap_lets_another_owner_go_first(world, monkeypatch):
    monkeypatch.setenv("MAX_RUNNING", "2")
    monkeypatch.setenv("MAX_RUNNING_PER_OWNER", "1")
    for jid, user in (("x1", "u1"), ("x2", "u1"), ("y1", "u2")):
        world.submit(jid)
        world.db.jobs[jid]["user_id"] = user
        world.clock.advance(1)
    _drain(world, rounds=6, step=60)
    assert sorted(_started(world)) == ["x1", "y1"] and world.db.jobs["x2"]["status"] == "queued"
    _finish(world, "x1")
    _drain(world, rounds=6, step=120)
    assert sorted(_started(world)) == ["x1", "x2", "y1"]


def test_owner_cap_out_of_range_fails_closed(world, monkeypatch):
    monkeypatch.setenv("MAX_RUNNING_PER_OWNER", "9")
    with pytest.raises(RuntimeError):
        dispatcher.dispatch({"Records": []})


def test_without_owner_cap_order_is_plain_fifo(world, monkeypatch):
    monkeypatch.setenv("MAX_RUNNING", "2")
    for jid, user in (("x1", "u1"), ("x2", "u1"), ("y1", "u2")):
        world.submit(jid)
        world.db.jobs[jid]["user_id"] = user
        world.clock.advance(1)
    _drain(world, rounds=6, step=60)
    assert sorted(_started(world)) == ["x1", "x2"]


# ── 4c ──────────────────────────────────────────────────────────────────
def test_retry_later_is_requeued_once_after_delay_then_left(world, monkeypatch):
    monkeypatch.setenv("RETRY_LATER_SINCE", "2026-11-30T00:00:00Z")   # 배포 시각(세계 시계 12-01 보다 앞)
    monkeypatch.setenv("MAX_RUNNING", "1")
    world.submit("j")
    world.poll()
    _finish(world, "j", status="retry_later", exit_code=75)            # Gemini 일시 장애 등
    assert dispatcher.reconcile()["retried"] == []                      # 10분 지연 전
    world.clock.advance(601)
    assert dispatcher.reconcile()["retried"] == ["j"] and world.db.jobs["j"]["status"] == "queued"
    _drain(world, rounds=3, step=60)
    assert _started(world) == ["j", "j"] and world.db.jobs["j"]["status"] == "running"
    assert len(world.db.budget.rows("j", "bind")) == 2                 # 새 실행 = 새 예약에 묶임
    _finish(world, "j", status="retry_later", exit_code=75)
    world.clock.advance(601)
    assert dispatcher.reconcile()["retried"] == [] and world.db.jobs["j"]["status"] == "retry_later"   # 상한(기본 1회) — 비용 반복 없음
    assert world.ecs.started == 2


def test_retry_later_from_queue_wait_limit_is_requeued(world, monkeypatch):
    monkeypatch.setenv("RETRY_LATER_SINCE", "2026-11-30T00:00:00Z")   # 배포 시각(세계 시계 12-01 보다 앞)
    monkeypatch.setenv("MAX_RUNNING", "1")
    monkeypatch.setenv("MAX_DEFERS", "2")
    world.submit("busy")
    world.poll()
    world.submit("w")
    _drain(world, rounds=12, step=130)
    assert world.db.jobs["w"]["status"] == "retry_later" and world.ecs.started == 1
    _finish(world, "busy")
    assert dispatcher.reconcile()["retried"] == ["w"]                   # 실행된 적 없음(bind 0) → 지연 없이 재투입
    _drain(world, rounds=3, step=60)
    assert _started(world) == ["busy", "w"]


def test_retry_later_requeue_respects_lane(world, monkeypatch):
    monkeypatch.setenv("RETRY_LATER_SINCE", "2026-11-30T00:00:00Z")   # 배포 시각(세계 시계 12-01 보다 앞)
    world.submit("s")
    world.sqs.msgs.clear()
    world.db.jobs["s"].update(status="retry_later", lane="sandbox")
    assert dispatcher.reconcile()["retried"] == [] and world.db.jobs["s"]["status"] == "retry_later"


def test_retry_later_requeue_skips_customer_jobs(world, monkeypatch):
    """M2(PM 2026-12-21): 고객 작업(user_id 있음)은 4c 가 켜져 있어도 다시 넣지 않는다 — 재요청은 고객이 새 작업으로."""
    monkeypatch.setenv("RETRY_LATER_SINCE", "2026-11-30T00:00:00Z")
    for jid, user in (("cust", "u-1"), ("team", None)):
        world.submit(jid)
        world.db.jobs[jid].update(status="retry_later", user_id=user)
    world.sqs.msgs.clear()
    assert dispatcher.reconcile()["retried"] == ["team"] and world.db.jobs["cust"]["status"] == "retry_later"


def test_retry_later_requeue_never_touches_jobs_submitted_before_deploy(world, monkeypatch):
    """배포 전에 제출된 retry_later 는 비승인 유료 재실행이 되므로 대상이 아니다. 설정이 없거나 틀리면 기능 꺼짐."""
    world.submit("old")
    world.sqs.msgs.clear()
    world.db.jobs["old"]["status"] = "retry_later"
    world.clock.advance(3600)
    for since in (None, "", "어제", "2026-12-01T00:30:00Z"):            # 꺼짐·꺼짐·형식 오류·제출(00:00) 뒤 배포
        if since is None:
            monkeypatch.delenv("RETRY_LATER_SINCE", raising=False)
        else:
            monkeypatch.setenv("RETRY_LATER_SINCE", since)
        assert dispatcher.reconcile()["retried"] == [] and world.db.jobs["old"]["status"] == "retry_later"
    assert world.sqs.msgs == [] and world.ecs.started == 0
    world.submit("new")                                                 # 배포 뒤 제출 → 대상
    world.sqs.msgs.clear()
    world.db.jobs["new"]["status"] = "retry_later"
    assert dispatcher.reconcile()["retried"] == ["new"] and world.db.jobs["old"]["status"] == "retry_later"


def test_templates_pass_retry_later_since_off_by_default():
    root = Path(__file__).resolve().parents[3] / "infra/aws/cloudformation"
    for name in ("lavcca-api-dev.yaml", "lavcca-sandbox-dev.yaml"):
        t = (root / name).read_text(encoding="utf-8")
        assert 'RetryLaterSince:\n    Type: String\n    Default: ""' in t and t.count("RETRY_LATER_SINCE: !Ref RetryLaterSince") == 1, name


def test_templates_give_dispatcher_and_reconciler_the_same_queue_limit():
    root = Path(__file__).resolve().parents[3] / "infra/aws/cloudformation"
    for name in ("lavcca-api-dev.yaml", "lavcca-sandbox-dev.yaml"):
        assert (root / name).read_text(encoding="utf-8").count('QUEUED_MAX_SEC: "21600"') == 2, name
