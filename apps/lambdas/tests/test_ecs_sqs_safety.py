"""
ECS·SQS 실행 안전성(2026-12-02) — 중복 실행, 동시 실행 상한, 비용 누출, 메시지 유실, 비정상 상태 전이.
test_fault_injection 의 시뮬레이터(SQS 가시성·DLQ, ECS 조회 지연, jobs)를 쓰고 dispatch·reconcile·task_stopped 는 실제 코드.
AWS·Supabase 호출 없음. ECS 동작 근거는 API 문서(ListTasks 필터 규칙, 최종 일관성) — 실환경 미검증.
"""
import re
import sys
from datetime import timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import dispatcher   # noqa: E402
from test_fault_injection import VT, _drain, world   # noqa: E402,F401

ROOT = Path(__file__).resolve().parents[3]


class ReadTimeout(Exception):
    """botocore ReadTimeoutError 처럼 응답이 없는 실패(HTTP 상태 없음)."""


class Rejected(Exception):
    """botocore ClientError 처럼 4xx 로 거부된 실패."""
    def __init__(self, code=400):
        super().__init__("InvalidParameterException")
        self.response = {"Error": {"Code": "InvalidParameterException"}, "ResponseMetadata": {"HTTPStatusCode": code}}


def _launch_then(world, monkeypatch, exc, times=1):
    """처음 times 번은 ECS 가 태스크를 띄웠지만(또는 안 띄웠지만) 호출은 exc 로 끝난다."""
    real, calls = world.ecs.run_task, []

    def run_task(**kw):
        calls.append(kw)
        if len(calls) <= times:
            if not isinstance(exc, Rejected):
                real(**kw)
            raise exc
        return real(**kw)

    monkeypatch.setattr(world.ecs, "run_task", run_task)
    return calls


# ── D1. 작업별 태스크 조회가 ListTasks 필터 규칙을 지킨다 ───────────────────────
def test_live_tasks_uses_started_by_as_only_filter(world):
    """startedBy 에 desiredStatus 를 더하면 ECS 가 거부 → 모든 작업이 실행 직전에 실패하고 reconcile 도 멈춘다."""
    world.submit("j1")
    _drain(world, rounds=2)
    assert world.ecs.started == 1 and world.db.jobs["j1"]["status"] == "running"
    assert dispatcher.reconcile() == {"requeued": [], "failed": [], "stopped": [], "retried": []}


# ── 1. RUNNING·PENDING 모두 상한에 든다 ─────────────────────────────────
def test_pending_tasks_count_toward_max_running(world):
    for i in (1, 2):
        world.submit(f"p{i}")
    _drain(world, rounds=2)
    for t in world.ecs.tasks.values():
        t["status"] = "PENDING"          # 아직 PROVISIONING/PENDING — 비용·자리 모두 차지
    world.submit("j3")
    _drain(world, rounds=3)
    assert world.ecs.started == 2 and world.db.jobs["j3"]["status"] == "queued"   # 미뤄짐


# ── D3. ECS 조회 지연에도 상한 유지 ────────────────────────────────────────
def test_cap_holds_when_new_tasks_are_listed_late(world):
    """방금 띄운 태스크가 ListTasks 에 몇 초 늦게 보이면, 연달아 온 메시지가 상한을 넘겨 띄운다."""
    world.ecs.lag = 30
    for i in range(6):
        world.submit(f"j{i}")
    for _ in range(12):
        world.poll()
        world.clock.advance(1)           # 예약 동시성 1 이라도 다음 호출은 1초 안에 온다
    assert world.ecs.peak <= 2, world.ecs.peak
    assert len(world.ecs.live()) == 2


# ── D2. RunTask 응답 시간 초과 + ECS 조회 지연이 겹쳐도 한 번만 ───────────────────
def test_runtask_timeout_with_list_lag_runs_once(world, monkeypatch):
    world.ecs.lag = VT + 60              # 재전달 시점에도 앞서 띄운 태스크가 조회에 안 보인다
    _launch_then(world, monkeypatch, ReadTimeout("read timeout"))
    world.submit("j1")
    _drain(world, rounds=10, step=VT + 1)
    assert world.ecs.started == 1, world.ecs.started
    assert world.db.jobs["j1"]["status"] == "running" and world.sqs.dlq == []


def test_runtask_timeout_without_launch_is_failed_not_rerun(world, monkeypatch):
    """결과를 모르는 실패에서 실제로는 안 떴다 → 뜨지 않았음을 입증할 수 없어 reconcile 이 failed 로 끝낸다(PM 61차 3절)."""
    real = world.ecs.run_task
    state = {"n": 0}

    def timeout_without_launch(**kw):
        state["n"] += 1
        if state["n"] == 1:
            raise ReadTimeout("read timeout")
        return real(**kw)

    monkeypatch.setattr(world.ecs, "run_task", timeout_without_launch)
    world.submit("j1")
    _drain(world, rounds=3)
    assert world.ecs.started == 0 and world.db.jobs["j1"]["status"] == "running"
    world.clock.advance(601)
    out = dispatcher.reconcile()
    assert (out["requeued"], out["failed"]) == ([], ["j1"])
    _drain(world, rounds=3)
    assert world.ecs.started == 0 and world.db.jobs["j1"]["status"] == "failed" and "과금 여부 모름" in world.db.jobs["j1"]["error"]


def test_rejected_runtask_is_retried_then_failed(world, monkeypatch):
    """4xx 거부(권한·파라미터·스로틀)는 안 뜬 것이 확실 → 기존처럼 되돌려 재시도, 마지막 수신이면 failed + DLQ."""
    _launch_then(world, monkeypatch, Rejected(), times=99)
    world.submit("j1")
    _drain(world, rounds=20, step=VT)
    assert world.ecs.started == 0 and world.db.jobs["j1"]["status"] == "failed"
    assert len(world.sqs.dlq) == 1


# ── D4. 실행 시간 상한으로 멈춘 작업은 다시 돌리지 않는다 ─────────────────────────
def test_overdue_job_is_not_requeued_when_stop_event_is_lost(world):
    world.submit("j1")
    _drain(world, rounds=2)
    world.clock.advance(7201)
    assert dispatcher.reconcile()["stopped"] == ["j1"]
    arn = next(iter(world.ecs.tasks))
    world.ecs.tasks[arn]["status"] = "STOPPED"   # 태스크는 끝났지만 task_stopped 이벤트가 유실
    world.clock.advance(601)
    out = dispatcher.reconcile()
    assert out["requeued"] == [] and out["failed"] == ["j1"], out
    _drain(world, rounds=3)
    assert world.ecs.started == 1 and world.db.jobs["j1"]["status"] == "failed"


# ── D5. 출시 값 CLAIM_GRACE_SEC=600 에서 오래 도는 정상 작업을 다시 띄우지 않는다(PM 145차) ─────────────
@pytest.mark.parametrize("marked", [True, False])   # False = 띄움 문구가 없던 옛 dispatcher 가 띄운 작업(원장의 묶음만 있음)
def test_grace_600_never_touches_a_healthy_long_job(world, monkeypatch, marked):
    monkeypatch.setenv("CLAIM_GRACE_SEC", "600"), monkeypatch.setenv("RUNNING_MAX_SEC", "4200")
    world.submit("j1")
    _drain(world, rounds=2)
    if not marked:
        world.db.jobs["j1"]["error"] = None
    before = dict(world.db.jobs["j1"])
    start = world.clock.t
    while (world.clock.t - start).total_seconds() < 3900:   # 워커 제한 3600 + 유예 300 까지, 10분마다 도는 점검을 더 자주
        world.clock.advance(150)
        assert dispatcher.reconcile() == {"requeued": [], "failed": [], "stopped": [], "retried": []}
        world.poll()
    assert world.db.jobs["j1"] == before and world.ecs.started == 1


@pytest.mark.parametrize("marked", [True, False])
def test_grace_600_wrongly_empty_task_list_never_starts_a_second_task(world, monkeypatch, marked):
    """ECS 가 살아 있는 태스크를 못 보여 줘도(빈 답) 잃는 것은 그 작업의 결과뿐이고 두 번째 유료 실행은 없다."""
    monkeypatch.setenv("CLAIM_GRACE_SEC", "600")
    world.submit("j1")
    _drain(world, rounds=2)
    if not marked:
        world.db.jobs["j1"]["error"] = None
    monkeypatch.setattr(world.ecs, "list_tasks", lambda **kw: {"taskArns": []})
    world.clock.advance(1200)
    out = dispatcher.reconcile()
    assert out["requeued"] == [] and out["failed"] == ["j1"]
    _drain(world, rounds=5)
    assert world.ecs.started == 1 and world.db.jobs["j1"]["status"] == "failed"


# ── 3. SQS 지연·지연 한도·전송 실패·DLQ·상태 기록 ─────────────────────────────
def test_max_defers_ends_in_retry_later_without_task(world, monkeypatch):
    monkeypatch.setenv("MAX_DEFERS", "3")
    monkeypatch.setattr(dispatcher, "running_count", lambda: 2)   # 자리가 계속 없음
    world.submit("j1")
    _drain(world, rounds=20, step=121)
    assert world.db.jobs["j1"]["status"] == "retry_later"
    assert world.ecs.started == 0 and world.sqs.msgs == [] and world.sqs.dlq == []


def test_defer_send_failure_goes_to_dlq_and_job_fails_later(world, monkeypatch):
    """미루기 재전송이 계속 실패하면 원본은 DLQ 로(유실 아님), 작업은 제출 후 6시간에 reconcile 이 failed."""
    monkeypatch.setattr(dispatcher, "running_count", lambda: 2)
    world.submit("j1")
    monkeypatch.setattr(world.sqs, "send_message", lambda **kw: (_ for _ in ()).throw(RuntimeError("sqs down")))
    _drain(world, rounds=20, step=VT)
    assert len(world.sqs.dlq) == 1 and world.db.jobs["j1"]["status"] == "queued"
    world.clock.advance(6 * 3600)
    assert dispatcher.reconcile()["failed"] == ["j1"]


# ── 4. dispatcher·reconcile 경쟁: 원래 메시지와 재투입 메시지가 함께 있어도 한 번 ─────────
def test_requeue_plus_original_redelivery_runs_once(world, monkeypatch):
    world.submit("j1")
    real = dispatcher.live_tasks
    monkeypatch.setattr(dispatcher, "live_tasks", lambda job_id: (_ for _ in ()).throw(SystemExit("Lambda 강제 종료")))
    with pytest.raises(SystemExit):
        world.poll()                     # 잡은 뒤 죽음: 원래 메시지는 지워지지 않음
    monkeypatch.setattr(dispatcher, "live_tasks", real)
    world.clock.advance(601)
    assert dispatcher.reconcile()["requeued"] == ["j1"]   # 재투입 메시지 + 원래 메시지(재전달) 두 개
    assert len(world.sqs.msgs) == 2
    _drain(world, rounds=6, step=VT)
    assert world.ecs.started == 1 and world.sqs.msgs == [] and world.sqs.dlq == []


# ── 6. 템플릿 환경변수만으로 각 Lambda 가 설정 오류 없이 돈다 ────────────────────
def _function_env(name):
    t = (ROOT / "infra/aws/cloudformation/lavcca-api-dev.yaml").read_text(encoding="utf-8")
    block = re.search(rf"\n  {name}:\n([\s\S]*?)(?=\n  [A-Za-z]+:\n)", t).group(1)
    return re.findall(r"^\s{10}([A-Z_]+):", block.split("Variables:")[1], re.M)


@pytest.mark.parametrize("function,handler", [("DispatcherFunction", "dispatch"), ("ReconcilerFunction", "reconcile"),
                                              ("TaskStoppedFunction", "task_stopped"), ("RedriveFunction", "redrive")])
def test_template_env_is_enough_for_each_handler(world, monkeypatch, function, handler):
    import os
    names = _function_env(function)
    for k in list(os.environ):
        if k in {"UPLOAD_BUCKET", "OUTPUT_BUCKET", "QUEUE_URL", "CLUSTER", "TASK_DEFINITION", "SUBNETS", "SECURITY_GROUPS",
                 "MAX_RUNNING", "MAX_RECEIVES", "DEFER_SECONDS", "UPLOAD_PREFIX", "OUTPUT_PREFIX", "MAX_DEFERS"}:
            monkeypatch.delenv(k)
    for k in names:
        monkeypatch.setenv(k, {"MAX_RUNNING": "2", "MAX_RECEIVES": "3", "SUBNETS": "s1", "TASK_DEFINITION": "lavcca-worker",
                               "CLAIM_GRACE_SEC": "600", "REDRIVE_MAX_RUNS": "2", "RUNNING_MAX_SEC": "7200", "QUEUED_MAX_SEC": "21600"}.get(k, "x"))
    world.submit("j1")
    if handler == "dispatch":
        assert world.poll() == {"batchItemFailures": []} and world.ecs.started == 1
    elif handler == "reconcile":   # 재투입·실행 시간 초과·대기열 시간 초과 분기가 모두 도는 행
        world.clock.advance(22000)     # j1: 제출 후 6시간 넘게 queued
        ago = lambda sec: (world.clock.t - timedelta(seconds=sec)).isoformat()   # noqa: E731
        world.db.jobs.update({"r1": dict(world.db.jobs["j1"], id="r1", status="running", started_at=ago(1000), submitted_at=ago(1000)),   # 태스크 없음
                              "r2": dict(world.db.jobs["j1"], id="r2", status="running", started_at=ago(8000))})  # 시간 초과
        world.ecs.run_task(startedBy="job-r2", overrides={"containerOverrides": [{"command": ["--job-id", "r2"]}]})
        assert dispatcher.reconcile() == {"requeued": ["r1"], "failed": ["j1"], "stopped": ["r2"], "retried": []}
    elif handler == "redrive":     # 템플릿 환경변수만으로 실제 재처리(조건부 갱신 + 큐 전송)까지
        world.db.jobs["j1"].update(status="failed", error="워커 시작 실패: X")
        world.sqs.msgs.clear()
        out = dispatcher.redrive({"job_ids": ["j1"], "dry_run": False, "approval": "PM-x"})
        assert out["jobs"][0]["verdict"] == "requeued" and len(world.sqs.msgs) == 1
    else:
        world.db.jobs["j1"].update(status="running", attempt_id="0b7f2a3e-1111-4c1a-9d2e-00000000000a")
        assert dispatcher.task_stopped({"detail": {"lastStatus": "STOPPED", "overrides": {"containerOverrides": [
            {"name": "worker", "command": ["--job-id", "j1", "--attempt-id", "0b7f2a3e-1111-4c1a-9d2e-00000000000a"]}]}, "containers": [{"name": "worker", "exitCode": 1}]}})["marked_failed"]
