"""회귀: 실행 시도(attempt_id) 소유권 — 오래된 ECS 종료 이벤트·밀려난 시도는 새 시도를 바꾸지 못한다."""
import dispatcher
from test_fault_injection import _drain, world   # noqa: F401
from test_lambdas import FakeSupa

OLD, NEW = "0b7f2a3e-1111-4c1a-9d2e-00000000000a", "0b7f2a3e-2222-4c1a-9d2e-00000000000b"


def _event(attempt, exit_code=137, job_id="job1"):
    cmd = ["--job-id", job_id]
    if attempt is not None:
        cmd += ["--attempt-id", attempt]
    return {"detail": {"lastStatus": "STOPPED", "stoppedReason": "OOM",
                       "overrides": {"containerOverrides": [{"name": "worker", "command": cmd}]},
                       "containers": [{"name": "worker", "exitCode": exit_code}]}}


def test_stale_event_cannot_fail_newer_attempt():
    sb = FakeSupa(jobs={"job1": {"id": "job1", "status": "running", "attempt_id": NEW}})
    dispatcher._clients = {"supa": sb}
    assert dispatcher.task_stopped(_event(OLD))["marked_failed"] is False
    assert sb.jobs["job1"]["status"] == "running"
    assert dispatcher.task_stopped(_event(NEW))["marked_failed"] is True
    assert sb.jobs["job1"]["status"] == "failed"


def test_missing_or_malformed_attempt_fails_closed():
    sb = FakeSupa(jobs={"job1": {"id": "job1", "status": "running", "attempt_id": NEW}})
    dispatcher._clients = {"supa": sb}
    for bad in (None, "", "2026-12-02T12:00:02+00:00", NEW.upper(), NEW + "\n"):
        assert dispatcher.task_stopped(_event(bad)) == {"skipped": "missing attempt"}, bad
    assert sb.jobs["job1"]["status"] == "running" and sb.updates == []


def test_finished_job_does_not_reopen_on_event():
    for status in ("ok", "partial", "failed", "retry_later"):
        sb = FakeSupa(jobs={"job1": {"id": "job1", "status": status, "attempt_id": NEW}})
        dispatcher._clients = {"supa": sb}
        assert dispatcher.task_stopped(_event(NEW))["marked_failed"] is False
        assert dispatcher.task_stopped(_event(NEW))["marked_failed"] is False   # 중복 이벤트
        assert sb.jobs["job1"]["status"] == status


# ── 장애 주입: 이전 시도의 STOPPED 가 재투입·새 시도 시작 뒤에 도착 ───────────────────
def test_delayed_stop_event_of_previous_attempt_after_requeue(world):
    world.submit("j1")
    _drain(world, rounds=2)
    first = world.db.jobs["j1"]["attempt_id"]
    arn1 = next(iter(world.ecs.tasks))
    world.ecs.tasks[arn1]["status"] = "STOPPED"            # 태스크는 죽었는데 이벤트는 아직(지연)
    world.clock.advance(601)
    assert dispatcher.reconcile()["failed"] == ["j1"]     # 태스크가 돌았다 → 자동 재투입 없음(PM 61차). 관리자 재처리로 새 시도를 만든다
    dispatcher.redrive({"job_ids": ["j1"], "approval": "시험", "dry_run": False, "allow_unknown_result": True})
    _drain(world, rounds=3)
    second = world.db.jobs["j1"]["attempt_id"]
    assert second != first and world.db.jobs["j1"]["status"] == "running" and world.ecs.started == 2
    event = world.ecs.stopped_event(arn1, 137)                # 이제서야 첫 시도의 STOPPED 도착
    assert dispatcher.task_stopped(event)["marked_failed"] is False
    assert world.db.jobs["j1"]["status"] == "running" and world.db.jobs["j1"]["attempt_id"] == second
    arn2 = [a for a in world.ecs.tasks if a != arn1][0]
    assert dispatcher.task_stopped(world.ecs.stopped_event(arn2, 137))["marked_failed"] is True   # 현재 시도의 것은 반영


def test_runtask_revert_only_touches_own_attempt(world, monkeypatch):
    """확실한 RunTask 실패의 되돌림(running→queued)은 그 호출이 잡은 시도일 때만."""
    world.ecs.fail = True
    world.submit("j1")
    real = dispatcher.run_worker

    def someone_else_claimed(msg, attempt_id):
        world.db.jobs["j1"]["attempt_id"] = NEW           # (가정) 그 사이 다른 시도가 소유
        return real(msg, attempt_id)
    monkeypatch.setattr(dispatcher, "run_worker", someone_else_claimed)
    world.poll()
    assert world.db.jobs["j1"]["status"] == "running" and world.db.jobs["j1"]["attempt_id"] == NEW
