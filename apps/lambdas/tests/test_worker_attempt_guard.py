"""회귀: 오래된 ECS 종료 이벤트는 새 실행을 실패 처리할 수 없다."""
import dispatcher
from test_lambdas import FakeSupa


def _event(attempt, exit_code=137):
    cmd = ["--job-id", "job1"]
    if attempt is not None:
        cmd += ["--claim-started-at", attempt]
    return {"detail": {"lastStatus": "STOPPED", "stoppedReason": "OOM",
                       "overrides": {"containerOverrides": [{"name": "worker", "command": cmd}]},
                       "containers": [{"name": "worker", "exitCode": exit_code}]}}


def test_stale_event_cannot_fail_newer_attempt():
    sb = FakeSupa(jobs={"job1": {"id": "job1", "status": "running", "started_at": "2026-12-02T12:00:02+00:00"}})
    dispatcher._clients = {"supa": sb}
    assert dispatcher.task_stopped(_event("2026-12-02T12:00:01+00:00"))["marked_failed"] is False
    assert sb.jobs["job1"]["status"] == "running"
    assert dispatcher.task_stopped(_event("2026-12-02T12:00:02+00:00"))["marked_failed"] is True
    assert sb.jobs["job1"]["status"] == "failed"


def test_missing_claim_event_fails_closed():
    sb = FakeSupa(jobs={"job1": {"id": "job1", "status": "running", "started_at": "2026-12-02T12:00:02+00:00"}})
    dispatcher._clients = {"supa": sb}
    assert dispatcher.task_stopped(_event(None)) == {"skipped": "missing attempt"}
    assert sb.jobs["job1"]["status"] == "running"


def test_finished_job_does_not_reopen_on_event():
    sb = FakeSupa(jobs={"job1": {"id": "job1", "status": "ok", "started_at": "2026-12-02T12:00:02+00:00"}})
    dispatcher._clients = {"supa": sb}
    assert dispatcher.task_stopped(_event("2026-12-02T12:00:02+00:00"))["marked_failed"] is False
    assert sb.jobs["job1"]["status"] == "ok"
