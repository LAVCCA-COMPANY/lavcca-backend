"""
장애 주입 테스트: SQS(가시성·수신 횟수·DLQ 재구동)·ECS(작업별 startedBy, 중지)·Supabase jobs 를 메모리에서 흉내 내고
중복 전달, 잡은 뒤 RunTask 전 Lambda 중단, RunTask 지속 실패, 워커 비정상 종료, 실행 시간 초과, 동시 실행 상한을 주입한다.
dispatch·reconcile·task_stopped 는 실제 코드를 그대로 부른다. AWS·Supabase 호출 없음.

실행:  cd apps/lambdas && python -m pytest tests -q
"""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import dispatcher   # noqa: E402
from budget_fake import FakeBudget   # noqa: E402
import jobmsg       # noqa: E402

VT, MAX_RECEIVES = 180, 3   # 템플릿 JobsQueue VisibilityTimeout / MaxReceives


class Clock:
    def __init__(self):
        self.t = datetime(2026, 12, 1, tzinfo=timezone.utc)

    def advance(self, sec):
        self.t += timedelta(seconds=sec)


class SimSQS:
    """표준 큐: 받으면 VT 동안 안 보이고, 수신 횟수가 maxReceiveCount 를 넘는 순간 DLQ 로 옮겨진다."""
    def __init__(self, clock):
        self.clock, self.msgs, self.dlq, self.n = clock, [], [], 0

    def send_message(self, QueueUrl, MessageBody, DelaySeconds=0):
        self.n += 1
        self.msgs.append({"id": f"m{self.n}", "body": MessageBody, "visible": self.clock.t + timedelta(seconds=DelaySeconds),
                          "receives": 0})

    def receive(self):
        for m in list(self.msgs):
            if m["visible"] > self.clock.t:
                continue
            if m["receives"] >= MAX_RECEIVES:
                self.msgs.remove(m)
                self.dlq.append(m)
                continue
            m["receives"] += 1
            m["visible"] = self.clock.t + timedelta(seconds=VT)
            return m
        return None

    def delete(self, mid):
        self.msgs = [m for m in self.msgs if m["id"] != mid]


def check_list_filters(kw):
    """ECS ListTasks 문서: startedBy 를 쓰면 그것이 유일한 필터여야 한다(cluster 제외) → 어기면 InvalidParameterException."""
    if kw.get("startedBy") and any(kw.get(k) for k in ("family", "desiredStatus", "serviceName", "containerInstance", "launchType")):
        raise RuntimeError("InvalidParameterException: startedBy must be the only filter")


class SimECS:
    """lag 초: 새 태스크가 ListTasks 에 늦게 보인다(ECS API 최종 일관성). desiredStatus=RUNNING 은 PENDING 도 포함."""
    def __init__(self, fail=False, clock=None, lag=0):
        self.tasks, self.fail, self.started, self.peak = {}, fail, 0, 0
        self.clock, self.lag = clock, lag

    def live(self):
        return [t for t in self.tasks.values() if t["status"] in ("PENDING", "RUNNING")]

    def run_task(self, **kw):
        if self.fail:
            return {"tasks": [], "failures": [{"reason": self.fail if isinstance(self.fail, str) else "MISSING"}]}   # True = 자리 부족이 아닌 거부
        self.started += 1
        arn = f"arn:task/{self.started}"
        cmd = kw["overrides"]["containerOverrides"][0]["command"]
        self.tasks[arn] = {"startedBy": kw["startedBy"], "status": "RUNNING", "job_id": cmd[1], "command": cmd,
                           "created": self.clock.t if self.clock else None}
        self.peak = max(self.peak, len(self.live()))
        return {"tasks": [{"taskArn": arn}], "failures": []}

    def list_tasks(self, **kw):
        check_list_filters(kw)
        assert kw.get("desiredStatus", "RUNNING") == "RUNNING"   # 기본값 RUNNING = PENDING·RUNNING(중지 요청 전)
        lag = timedelta(seconds=self.lag)
        return {"taskArns": [a for a, t in self.tasks.items() if t["status"] in ("PENDING", "RUNNING")
                             and (t["created"] is None or self.clock.t - t["created"] >= lag)
                             and (not kw.get("startedBy") or t["startedBy"] == kw["startedBy"])]}

    def stop_task(self, cluster, task, reason):
        self.tasks[task]["status"] = "STOPPING"
        self.tasks[task]["reason"] = reason

    def stopped_event(self, arn, exit_code):
        """태스크가 끝났을 때 EventBridge 가 task_stopped 에 주는 이벤트."""
        t = self.tasks[arn]
        t["status"] = "STOPPED"
        return {"detail": {"lastStatus": "STOPPED", "stoppedReason": t.get("reason", ""),
                           "overrides": {"containerOverrides": [{"name": "worker", "command": t["command"]}]},
                           "containers": [{"name": "worker", "exitCode": exit_code}]}}


def _match(row, key, cond):
    v = row.get(key, "public" if key == "lane" else None)   # jobs.lane 기본값(0012)
    op, _, arg = cond.partition(".")
    if op == "eq":
        return str(v) == arg
    if op == "in":
        return str(v) in arg.strip("()").split(",")
    if op == "lt":
        return v is not None and datetime.fromisoformat(v) < datetime.fromisoformat(arg)
    if op == "gt":
        return v is not None and datetime.fromisoformat(v) > datetime.fromisoformat(arg)
    if op == "is" and arg == "null":
        return v is None
    if op == "not":
        return not _match(row, key, arg)
    raise AssertionError(cond)


def _or(row, cond):   # PostgREST or=(a.op.x,b.op.y)
    return any(_match(row, c.split(".", 1)[0], c.split(".", 1)[1]) for c in cond.strip("()").split(","))


class SimSupa:
    def __init__(self):
        self.jobs = {}
        self.budget = FakeBudget(self.jobs)   # 0011 원장 RPC. 기본 한도는 넉넉하게(큐·ECS 동작 시험), 예산 시험은 따로 줄인다

    def rpc(self, fn, args):
        assert fn.startswith("lavcca_budget_"), fn
        return self.budget.call(fn, args)

    def _rows(self, filters):
        rows = [j for j in self.jobs.values()
                if all(_or(j, c) if k == "or" else _match(j, k, c) for k, c in filters.items() if k not in ("select", "order", "limit"))]
        return sorted(rows, key=lambda j: (j.get("submitted_at") or "", j["id"]))

    def select(self, table, params):
        return [dict(j) for j in self._rows(params)]

    def count(self, table, params):
        if table == "cost_ledger":   # 태스크를 띄운 횟수(bind 행)
            return len([b for b in self.budget.rows(params["job_id"][3:], "bind")
                        if params.get("attempt_id") in (None, f"eq.{b['attempt_id']}")])
        return len(self._rows(params))

    def update(self, table, filters, fields):
        rows = self._rows(filters)
        for j in rows:
            j.update(fields)
        return rows


@pytest.fixture
def world(monkeypatch):
    for k, v in {"UPLOAD_BUCKET": "up", "OUTPUT_BUCKET": "lake", "QUEUE_URL": "q", "CLUSTER": "c",
                 "TASK_DEFINITION": "lavcca-worker", "SUBNETS": "s1", "SECURITY_GROUPS": "g1", "MAX_RUNNING": "2",
                 "MAX_RECEIVES": str(MAX_RECEIVES), "DEFER_SECONDS": "120"}.items():
        monkeypatch.setenv(k, v)
    clock = Clock()
    monkeypatch.setattr(dispatcher, "_utcnow", lambda: clock.t)
    w = type("World", (), {})()
    w.clock, w.sqs, w.ecs, w.db = clock, SimSQS(clock), SimECS(clock=clock), SimSupa()
    dispatcher._clients = {"sqs": w.sqs, "ecs": w.ecs, "supa": w.db}

    def submit(job_id):
        """api.submit 과 같은 결과: jobs=queued + v1 메시지."""
        key = f"uploads/{job_id}/a.mp4"
        w.db.jobs[job_id] = {"id": job_id, "status": "queued", "input_key": key, "include_copyright": True,
                             "error": None, "started_at": None, "created_at": clock.t.isoformat(),
                             "submitted_at": clock.t.isoformat()}   # 0005 트리거가 uploading→queued 에 채운다
        w.sqs.send_message("q", jobmsg.build(job_id, key, True))

    def poll():
        """dispatcher 이벤트 소스 매핑 1회(배치 1, 예약 동시성 1). 성공 항목만 지운다. 예외 = Lambda 실패(지우지 않음)."""
        m = w.sqs.receive()
        if m is None:
            return None
        ev = {"Records": [{"messageId": m["id"], "body": m["body"],
                           "attributes": {"ApproximateReceiveCount": str(m["receives"])}}]}
        r = dispatcher.dispatch(ev)
        if not r["batchItemFailures"]:
            w.sqs.delete(m["id"])
        return r

    w.submit, w.poll = submit, poll
    return w


def _drain(w, rounds=40, step=60):
    for _ in range(rounds):
        w.poll()
        w.clock.advance(step)


# ── 중복 전달 ──────────────────────────────────────────────────────────
def test_duplicate_delivery_runs_one_task(world):
    world.submit("j1")
    world.sqs.send_message("q", jobmsg.build("j1", "uploads/j1/a.mp4", True))   # SQS 최소 1회 전달의 중복
    _drain(world)
    assert world.ecs.started == 1 and world.db.jobs["j1"]["status"] == "running"
    assert world.sqs.msgs == [] and world.sqs.dlq == []


# ── 잡은 뒤 RunTask 전에 Lambda 가 죽음 → 고착 → 재조정 ──────────────────────
def test_crash_after_claim_is_reconciled(world, monkeypatch):
    world.submit("j1")
    real = dispatcher.live_tasks
    monkeypatch.setattr(dispatcher, "live_tasks", lambda job_id: (_ for _ in ()).throw(SystemExit("Lambda 강제 종료")))
    with pytest.raises(SystemExit):
        world.poll()
    assert world.db.jobs["j1"]["status"] == "running" and world.ecs.started == 0   # 잡혔지만 태스크 없음
    monkeypatch.setattr(dispatcher, "live_tasks", real)
    world.clock.advance(VT)
    world.poll()                                       # 재전달: queued 가 아니라 건너뜀 → 아직 고착
    assert world.ecs.started == 0 and world.db.jobs["j1"]["status"] == "running"

    assert dispatcher.reconcile() == {"requeued": [], "failed": [], "stopped": [], "retried": []}   # 유예(10분) 전에는 손대지 않음
    world.clock.advance(600)
    assert dispatcher.reconcile()["requeued"] == ["j1"]
    assert world.db.jobs["j1"]["status"] == "queued" and world.db.jobs["j1"]["error"].startswith(dispatcher.REQUEUE_MARK)
    _drain(world, rounds=3)
    assert world.ecs.started == 1 and world.db.jobs["j1"]["status"] == "running"


def test_crash_during_runtask_is_not_rerun(world, monkeypatch):
    """RunTask 를 부른 뒤 Lambda 가 죽으면 태스크가 떴는지 알 수 없다 → 다시 돌리지 않는다(PM 61차 3절)."""
    world.submit("j1")
    monkeypatch.setattr(dispatcher, "run_worker", lambda msg, attempt_id=None: (_ for _ in ()).throw(SystemExit("Lambda 강제 종료")))
    with pytest.raises(SystemExit):
        world.poll()
    world.clock.advance(601)
    out = dispatcher.reconcile()
    assert (out["requeued"], out["failed"]) == ([], ["j1"]) and "과금 여부 모름" in world.db.jobs["j1"]["error"]
    _drain(world, rounds=3)
    assert world.ecs.started == 0


def test_second_stall_fails_instead_of_looping(world, monkeypatch):
    world.submit("j1")
    real = dispatcher.live_tasks
    dead = (lambda job_id: (_ for _ in ()).throw(SystemExit("죽음")))
    for _ in range(2):   # 두 번 연속 잡은 뒤 죽음
        monkeypatch.setattr(dispatcher, "live_tasks", dead)
        with pytest.raises(SystemExit):
            _drain(world, rounds=1)
        monkeypatch.setattr(dispatcher, "live_tasks", real)
        world.sqs.msgs.clear()
        world.clock.advance(601)
        dispatcher.reconcile()
    assert world.db.jobs["j1"]["status"] == "failed" and "2회" in world.db.jobs["j1"]["error"]
    assert world.ecs.started == 0


# ── RunTask 지속 실패 → 재시도 후 DLQ + failed ──────────────────────────────
def test_runtask_failure_ends_in_dlq_and_failed(world):
    world.ecs.fail = True
    world.submit("j1")
    _drain(world, rounds=20, step=VT)
    assert world.db.jobs["j1"]["status"] == "failed" and "워커 시작 실패" in world.db.jobs["j1"]["error"]
    assert len(world.sqs.dlq) == 1 and world.sqs.msgs == []


def test_poison_message_goes_to_dlq_without_task(world):
    world.sqs.send_message("q", json.dumps({"v": 99, "job_id": "j1"}))
    _drain(world, rounds=20, step=VT)
    assert len(world.sqs.dlq) == 1 and world.ecs.started == 0


# ── 부분 실패: 워커가 상태를 못 남기고 죽음 / 정상 종료 ──────────────────────────
def test_worker_crash_marks_failed_but_success_untouched(world):
    world.submit("j1")
    world.submit("j2")
    _drain(world, rounds=3)
    a1, a2 = list(world.ecs.tasks)
    world.db.jobs["j2"]["status"] = "ok"                                    # 워커 j2 는 정상 종료하며 ok 기록
    dispatcher.task_stopped(world.ecs.stopped_event(a1, 137))               # j1 은 OOM 으로 죽음
    dispatcher.task_stopped(world.ecs.stopped_event(a2, 0))
    assert world.db.jobs["j1"]["status"] == "failed" and "137" in world.db.jobs["j1"]["error"]
    assert world.db.jobs["j2"]["status"] == "ok"


# ── 실행 시간 초과 ─────────────────────────────────────────────────────
def test_hung_task_is_stopped_after_running_max(world):
    world.submit("j1")
    _drain(world, rounds=2)
    world.clock.advance(3600)
    assert dispatcher.reconcile()["stopped"] == []          # 워커 제한(3600+300) 안쪽이면 그대로
    world.clock.advance(7200)
    assert dispatcher.reconcile()["stopped"] == ["j1"]
    arn = next(iter(world.ecs.tasks))
    assert world.ecs.tasks[arn]["status"] == "STOPPING"
    dispatcher.task_stopped(world.ecs.stopped_event(arn, 137))   # SIGTERM 도 처리 못 하고 SIGKILL
    assert world.db.jobs["j1"]["status"] == "failed"


def test_queued_without_message_eventually_fails(world):
    world.submit("j1")
    world.sqs.msgs.clear()          # 메시지 유실(보관 기간 초과 등)
    world.clock.advance(6 * 3600 + 1)
    assert dispatcher.reconcile()["failed"] == ["j1"]
    assert "대기열" in world.db.jobs["j1"]["error"]


def test_reconcile_never_touches_finished_or_fresh_jobs(world):
    for jid, status in (("a", "ok"), ("b", "partial"), ("c", "failed"), ("e", "uploading")):   # retry_later 는 4c 재투입 대상(따로 시험)
        world.db.jobs[jid] = {"id": jid, "status": status, "started_at": "2026-11-01T00:00:00+00:00",
                              "created_at": "2026-11-01T00:00:00+00:00", "error": None}
    before = json.dumps(world.db.jobs, sort_keys=True)
    world.clock.advance(30 * 24 * 3600)
    assert dispatcher.reconcile() == {"requeued": [], "failed": [], "stopped": [], "retried": []}
    assert json.dumps(world.db.jobs, sort_keys=True) == before and world.ecs.tasks == {}


# ── 예약 동시성 1 + ECS 실행 수 상한이 함께 ───────────────────────────────────
def test_concurrency_cap_holds_under_load(world):
    for i in range(6):
        world.submit(f"j{i}")
    finished = 0
    for _ in range(200):
        world.poll()
        world.clock.advance(60)
        if len(world.ecs.live()) == 2 and world.clock.t.minute % 7 == 0:   # 가끔 하나씩 끝난다
            arn = world.ecs.live()[0]["startedBy"]
            a = next(k for k, t in world.ecs.tasks.items() if t["startedBy"] == arn and t["status"] == "RUNNING")
            world.db.jobs[world.ecs.tasks[a]["job_id"]]["status"] = "ok"
            dispatcher.task_stopped(world.ecs.stopped_event(a, 0))
            finished += 1
    assert world.ecs.peak == 2                       # 어느 순간에도 MAX_RUNNING 초과 없음
    assert world.ecs.started == 6 and world.sqs.dlq == []
    assert all(j["status"] in ("ok", "running") for j in world.db.jobs.values())


# ── P3-3: reconcile 은 자기 LANE 작업만 본다(0012) ─────────────────────────────
def test_reconcile_never_touches_other_lane(world, monkeypatch):
    old = "2026-11-01T00:00:00+00:00"
    world.db.jobs["s1"] = {"id": "s1", "status": "running", "lane": "sandbox", "attempt_id": "0b7f2a3e-1111-4c1a-9d2e-00000000000a",
                           "started_at": old, "created_at": old, "submitted_at": old, "error": None}
    world.db.jobs["s2"] = dict(world.db.jobs["s1"], id="s2", status="queued")
    before = json.dumps(world.db.jobs, sort_keys=True)
    world.clock.advance(30 * 24 * 3600)
    r = dispatcher.reconcile()   # 공용 인스턴스(LANE 기본 public): 오래된 sandbox running·queued 를 건드리면 안 된다
    assert (r["requeued"], r["failed"], r["stopped"]) == ([], [], []) and json.dumps(world.db.jobs, sort_keys=True) == before
    monkeypatch.setenv("LANE", "sandbox")
    r = dispatcher.reconcile()   # sandbox 인스턴스는 자기 작업을 처리한다(대조: 필터가 다 막는 것이 아님)
    assert "s2" in r["failed"] and world.db.jobs["s2"]["status"] == "failed"


def test_reconcile_requeue_keeps_user_genre(world, monkeypatch):
    world.submit("j1")
    world.db.jobs["j1"]["risk_genre"] = "G08"   # api.submit 이 행에 남긴 사용자 선택
    world.sqs.msgs.clear()
    world.sqs.send_message("q", jobmsg.build("j1", "uploads/j1/a.mp4", True, genre="G08"))
    real = dispatcher.live_tasks
    monkeypatch.setattr(dispatcher, "live_tasks", lambda job_id: (_ for _ in ()).throw(SystemExit("죽음")))
    with pytest.raises(SystemExit):
        world.poll()
    monkeypatch.setattr(dispatcher, "live_tasks", real)
    world.clock.advance(601)
    assert dispatcher.reconcile()["requeued"] == ["j1"]
    _drain(world, rounds=3)
    [task] = world.ecs.tasks.values()
    assert task["command"][-2:] == ["--genre", "G08"]


# ── AI-05: 적체 부하에서 상한·순서·공정성(모의, MAX_RUNNING 4 후보값) ─────────────────
def _load_run(world, monkeypatch, cap=None, run_sec=600, ticks=400):
    """A 가 12건을 먼저, 1분 뒤 B 가 3건 제출. 태스크는 run_sec 뒤 끝난다. 반환: 시작 순서·작업별 대기(초)."""
    monkeypatch.setenv("MAX_RUNNING", "4")
    if cap:
        monkeypatch.setenv("MAX_RUNNING_PER_OWNER", str(cap))
    sub, start, order = {}, {}, []
    for owner, n in (("A", 12), ("B", 3)):
        for i in range(n):
            jid = f"{owner}{i:02d}"
            world.submit(jid)
            world.db.jobs[jid]["user_id"] = owner
            sub[jid] = world.clock.t
            world.clock.advance(1)
        world.clock.advance(60)
    for _ in range(ticks):
        world.poll()
        for arn, t in list(world.ecs.tasks.items()):
            if t["status"] == "RUNNING" and t["job_id"] not in start:
                start[t["job_id"]] = world.clock.t
                order.append(t["job_id"])
            elif t["status"] == "RUNNING" and (world.clock.t - start[t["job_id"]]).total_seconds() >= run_sec:
                world.db.jobs[t["job_id"]]["status"] = "ok"
                dispatcher.task_stopped(world.ecs.stopped_event(arn, 0))
        world.clock.advance(30)
    wait = {j: (start[j] - sub[j]).total_seconds() for j in start}
    return order, wait


def test_load_without_owner_cap_is_fifo_and_capped(world, monkeypatch):
    order, wait = _load_run(world, monkeypatch)
    assert world.ecs.peak == 4 and world.ecs.started == 15 and world.sqs.dlq == []   # 상한 초과·중복·DLQ 0
    assert order == sorted(order, key=lambda j: world.db.jobs[j]["submitted_at"])   # 역전 0(4b)
    assert all(j["status"] == "ok" for j in world.db.jobs.values())
    assert min(wait[f"B{i:02d}"] for i in range(3)) >= 1800   # 상한 없으면 B 는 A 의 적체 뒤(공정성 문제의 재현)


def test_load_with_owner_cap_lets_second_owner_in_early(world, monkeypatch):
    order, wait = _load_run(world, monkeypatch, cap=2)
    assert world.ecs.peak == 4 and world.ecs.started == 15 and world.sqs.dlq == []
    assert all(j["status"] == "ok" for j in world.db.jobs.values())
    assert max(wait[f"B{i:02d}"] for i in range(2)) < 900      # B 의 두 건은 A 적체와 무관하게 다음 빈자리에
    a = [j for j in order if j[0] == "A"]
    assert a == sorted(a)                                        # 같은 소유자 안에서는 여전히 먼저 온 순서
    # 대가: 상한은 엄격(빈자리가 있어도 A 는 2개까지) → 이 부하에서 전체 완료가 약 35분 → 55분. 그래서 기본은 꺼짐


# ── PM 77차 C-13: 실행한 적 없는 작업의 예약과 바꿔 잡은 작업의 재시도 ──────────────
@pytest.mark.parametrize("grace", ["600", "4260"])
def test_a_job_that_never_launched_gives_its_reservation_back(world, monkeypatch, grace):
    """잡은 직후 DB 가 끊겨 RunTask 를 부르지 못함. 전에는 sweep 이 예약 전액으로 닫았고, 한 달에 3건이면 전체 접수가 멈췄다."""
    monkeypatch.setenv("CLAIM_GRACE_SEC", grace)
    w = world
    w.submit("j")
    assert w.db.budget._reserve(w.db.jobs["j"])["ok"]
    monkeypatch.setattr(dispatcher, "live_tasks", lambda j: (_ for _ in ()).throw(SystemExit()))
    for _ in range(2):   # 한 번은 재투입되고(600초), 두 번째도 끊기면 실패로 끝난다
        try:
            w.poll()
        except SystemExit:
            pass
        with monkeypatch.context() as m:
            m.setattr(dispatcher, "live_tasks", lambda j: [])
            for _ in range(8):
                w.clock.advance(600)
                if dispatcher.reconcile()["requeued"]:
                    break
    assert (w.db.jobs["j"]["status"], w.ecs.started, w.db.budget.is_open("j")) == ("failed", 0, False)
    assert len(w.db.budget.rows("j", "release")) == 1 and not w.db.budget.rows("j", "settle")


def test_a_job_that_may_have_launched_keeps_its_reservation(world):
    w = world
    w.submit("j")
    w.db.budget._reserve(w.db.jobs["j"])
    w.db.jobs["j"].update(status="running", started_at=w.clock.t.isoformat(), error=dispatcher.LAUNCH_MARK)
    w.clock.advance(601)
    assert dispatcher.reconcile()["failed"] == ["j"] and w.db.budget.is_open("j")


@pytest.mark.parametrize("n", [1, 2, 4])
def test_refused_launch_of_an_older_job_does_not_copy_the_message(world, n):
    """새 메시지로 더 오래된 작업을 잡았는데 RunTask 가 거부됨 → 메시지가 늘지 않고, 다른 작업의 수신 횟수로 실패시키지 않는다."""
    w = world
    for i in range(n):
        w.submit(f"j{i}")
        w.clock.advance(1)
    w.sqs.msgs.reverse()
    w.ecs.fail = True
    for _ in range(n * 2):
        w.poll()
        w.clock.advance(1)
        bodies = [json.loads(m["body"])["job_id"] for m in w.sqs.msgs]
        assert sorted(bodies) == sorted(set(bodies))
    w.ecs.fail = False
    for _ in range(400):
        w.poll()
        for arn in [a for a, t in w.ecs.tasks.items() if t["status"] == "RUNNING"]:
            w.db.jobs[w.ecs.tasks[arn]["job_id"]].update(status="ok")
            w.ecs.tasks[arn]["status"] = "STOPPED"
        w.clock.advance(20)
    assert {j["status"] for j in w.db.jobs.values()} == {"ok"} and w.ecs.started == n and not w.sqs.dlq


class _Throttled(Exception):
    response = {"Error": {"Code": "ThrottlingException"}, "ResponseMetadata": {"HTTPStatusCode": 400}}


@pytest.mark.parametrize("why", ["RESOURCE:CPU", "Capacity is unavailable at this time. Please try again later", _Throttled])
def test_a_capacity_shortage_delays_jobs_and_fails_none(world, monkeypatch, why):
    """N-047: 20분 동안 자리가 없어도 기다리던 작업이 실패하지 않고, 풀리면 모두 한 번씩 돈다. 예약도 그대로다."""
    w, real = world, world.ecs.run_task
    for i in range(6):
        w.submit(f"j{i}")
        assert w.db.budget._reserve(w.db.jobs[f"j{i}"])["ok"]
        w.clock.advance(1)
    if isinstance(why, str):
        w.ecs.fail = why
    else:
        monkeypatch.setattr(w.ecs, "run_task", lambda **k: (_ for _ in ()).throw(why()))
    for _ in range(120):
        w.poll()
        w.poll()
        w.clock.advance(10)
    assert {j["status"] for j in w.db.jobs.values()} == {"queued"} and not w.sqs.dlq and w.ecs.started == 0
    assert all(w.db.budget.is_open(j) and not w.db.budget.rows(j, "bind") for j in w.db.jobs)
    w.ecs.fail = False
    monkeypatch.setattr(w.ecs, "run_task", real)
    for _ in range(400):
        w.poll()
        for t in w.ecs.tasks.values():
            if t["status"] == "RUNNING":
                w.db.jobs[t["job_id"]].update(status="ok")
                t["status"] = "STOPPED"
        w.clock.advance(20)
    assert {j["status"] for j in w.db.jobs.values()} == {"ok"} and w.ecs.started == 6 and not w.sqs.dlq


@pytest.mark.parametrize("seen,again", [("task", False), ("error", False), ("none", True)])
def test_a_throttled_answer_after_an_inner_retry_is_not_relaunched_if_a_task_may_exist(world, monkeypatch, seen, again):
    """SDK 가 한 호출 안에서 다시 부르다가 제한에 걸렸다. 앞 호출이 띄웠거나 확인할 수 없으면 다시 띄우지 않고, 없음이 보일 때만 미룬다."""
    w, real, listed = world, world.ecs.run_task, world.ecs.list_tasks
    w.submit("j1")
    assert w.db.budget._reserve(w.db.jobs["j1"])["ok"]

    class Retried(Exception):
        response = {"Error": {"Code": "ThrottlingException"}, "ResponseMetadata": {"HTTPStatusCode": 400, "RetryAttempts": 2}}
    called = []

    def run(**kw):
        called.append(1)
        if seen == "task":
            real(**kw)
        raise Retried()

    def tasks(**kw):
        if seen == "error" and called:
            raise ConnectionError()
        return listed(**kw)
    monkeypatch.setattr(w.ecs, "run_task", run)
    monkeypatch.setattr(w.ecs, "list_tasks", tasks)
    w.poll()
    assert w.db.jobs["j1"]["status"] == ("queued" if again else "running") and len(called) == 1
    assert bool(w.db.budget.rows("j1", "bind")) is not again   # 떴을 수 있으면 예약을 묶어 비용을 놓치지 않는다
    if not again:
        assert not w.sqs.msgs


@pytest.mark.parametrize("why", ["MISSING", "ATTRIBUTE", "AGENT", "LOCATION", "RESOURCE", "알 수 없는 새 이유"])
def test_a_refusal_that_is_not_a_shortage_is_not_waited_out(world, why):
    """설정이 틀린 거부는 기다려도 풀리지 않는다 → 전처럼 정해진 횟수 뒤 실패로 끝난다."""
    world.submit("j1")
    assert world.db.budget._reserve(world.db.jobs["j1"])["ok"]
    world.ecs.fail = why
    _drain(world, rounds=6, step=VT)
    assert world.db.jobs["j1"]["status"] == "failed" and not world.db.budget.is_open("j1")


def test_a_capacity_shortage_that_never_ends_still_ends_the_job(world, monkeypatch):
    monkeypatch.setenv("MAX_DEFERS", "2")
    world.submit("j1")
    assert world.db.budget._reserve(world.db.jobs["j1"])["ok"]
    world.ecs.fail = "RESOURCE:CPU"
    _drain(world, rounds=20, step=VT)
    assert world.db.jobs["j1"]["status"] == "retry_later" and not world.db.budget.is_open("j1") and not world.sqs.msgs


def test_a_capacity_shortage_keeps_the_message_when_the_queue_is_down_too(world, monkeypatch):
    world.submit("j1")
    world.ecs.fail = "RESOURCE:CPU"
    monkeypatch.setattr(world.sqs, "send_message", lambda *a, **k: (_ for _ in ()).throw(ConnectionError()))
    assert world.poll()["batchItemFailures"] and world.db.jobs["j1"]["status"] == "queued" and len(world.sqs.msgs) == 1


def test_canceled_jobs_that_never_ran_do_not_hide_a_running_one(world, monkeypatch):
    w = world
    w.submit("live")
    w.poll()
    now = w.clock.t.isoformat()
    for i in range(50):
        w.db.jobs[f"c{i:02}"] = {"id": f"c{i:02}", "status": "canceled", "submitted_at": "2026-11-30T00:00:00+00:00", "finished_at": now}
    w.db.jobs["live"].update(status="canceled", finished_at=now)
    real = w.db.select
    w.db.select = lambda t, p: real(t, p)[:int(p.get("limit", 10 ** 9))]
    assert dispatcher.reconcile()["stopped"] == ["live"]


@pytest.mark.parametrize("when", ["예산 확인 전", "띄움 표시 전"])
def test_cancel_just_before_launch_gives_the_reservation_back(world, monkeypatch, when):
    """잡은 뒤 RunTask 를 부르기 전에 고객이 취소하면 뜨지 않은 것이 확실하다 → 예약 해제(전액 정산·월 보류 건수에 넣지 않는다)."""
    world.submit("j1")
    world.db.jobs["j1"].update(status="uploading", user_id="u1")   # 제출 = 예약까지
    world.db.budget.call("lavcca_budget_submit", {"p_job_id": "j1", "p_principal": None, "p_user_id": "u1", "p_input_bytes": 1})
    rpc = world.db.rpc

    def cancel_during(fn, args):
        hit = fn == "lavcca_budget_prepare_run"
        if hit and when == "예산 확인 전":
            world.db.jobs["j1"]["status"] = "canceled"
        r = rpc(fn, args)
        if hit and when != "예산 확인 전":
            world.db.jobs["j1"]["status"] = "canceled"
        return r

    monkeypatch.setattr(world.db, "rpc", cancel_during)
    world.poll()
    assert world.ecs.started == 0 and world.db.jobs["j1"]["status"] == "canceled"
    assert len(world.db.budget.rows("j1", "reserve")) == len(world.db.budget.rows("j1", "release")) == 1
    assert not world.db.budget.rows("j1", "settle")


def _first_run_lost(world, status="failed"):
    """D79-REL-02 의 시작 상태: 태스크는 떴는데 예약 묶기와 종료 이벤트가 모두 유실됐다 → 예약이 묶이지 않은 채 열려 있고 실제 비용이 걸려 있다."""
    world.submit("j1")
    world.db.jobs["j1"].update(status="uploading", owner_principal="p1")
    assert world.db.budget.call("lavcca_budget_submit", {"p_job_id": "j1", "p_principal": "p1", "p_user_id": None, "p_input_bytes": 1})["ok"]
    world.db.budget.fail.add("lavcca_budget_bind")
    world.poll()
    world.db.budget.fail.clear()
    world.ecs.stopped_event("arn:task/1", 137)   # 이벤트는 유실: task_stopped 를 부르지 않는다
    if status == "failed":
        world.clock.advance(1200)
        dispatcher.reconcile()
    else:
        world.db.jobs["j1"].update(status=status, error="Gemini 일시 장애로 판정 누락: a", finished_at=world.clock.t.isoformat())
        world.clock.advance(1200)
    assert world.db.jobs["j1"]["status"] == status and world.ecs.started == 1
    assert not [k for k in ("bind", "settle", "release") if world.db.budget.rows("j1", k)]


REDRIVE = {"job_ids": ["j1"], "approval": "시험", "dry_run": False, "allow_unknown_result": True}


def _requeue(world, monkeypatch, how):
    if how == "관리자 재처리":
        assert dispatcher.redrive(REDRIVE)["jobs"][0]["verdict"] == "requeued"
    else:
        monkeypatch.setenv("RETRY_LATER_SINCE", "2026-01-01T00:00:00Z")
        assert dispatcher.reconcile()["retried"] == ["j1"]


@pytest.mark.parametrize("how", ["관리자 재처리", "자동 재투입"])
@pytest.mark.parametrize("end", ["대기 중 취소", "잡은 직후 취소", "배차 거부", "대기 한도", "대기 시간 초과", "시작 실패"])
def test_rerun_that_never_launches_keeps_the_first_runs_reservation(world, monkeypatch, how, end):
    """다시 돌리려던 실행이 뜨지 않고 끝나도, 앞 실행의 비용이 걸린 예약은 비용 없이 풀리지 않는다."""
    _first_run_lost(world, "failed" if how == "관리자 재처리" else "retry_later")
    if end == "시작 실패":
        monkeypatch.setenv("RETRY_LATER_MAX", "2"), monkeypatch.setenv("REDRIVE_MAX_RUNS", "3")
    _requeue(world, monkeypatch, how)
    job, budget, rpc = world.db.jobs["j1"], world.db.budget, world.db.rpc
    if end == "대기 중 취소":
        import api
        monkeypatch.setattr(api, "supabase", lambda: world.db)
        assert api.cancel_job(dict(job), "j1", {})["statusCode"] == 200
    elif end == "잡은 직후 취소":
        monkeypatch.setattr(world.db, "rpc", lambda fn, a: (job.update(status="canceled") if fn.endswith("prepare_run") else None, rpc(fn, a))[1])
        world.poll()
    elif end == "배차 거부":
        budget.halt = True
        world.poll()
    elif end == "대기 한도":
        monkeypatch.setattr(dispatcher, "max_defers", lambda: 0)
        monkeypatch.setattr(dispatcher, "running_count", lambda: 99)
        world.poll()
    elif end == "대기 시간 초과":
        world.sqs.msgs.clear()
        world.clock.advance(21601)
        dispatcher.reconcile()
    else:   # 새 실행은 새 예약을 받으므로 앞 예약은 그 전에 전액 정산으로 닫힌다. 뜨지 않은 새 예약만 풀린다
        monkeypatch.setattr(dispatcher, "run_worker", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("거부")))
        _drain(world, rounds=12)
    assert world.ecs.started == 1 and world.db.jobs["j1"]["status"] in ("canceled", "failed", "retry_later")
    settled = {x["seq"] for x in budget.rows("j1", "settle")}
    assert not [x for x in budget.rows("j1", "release") if x["seq"] == 1 and 1 not in settled]
    assert [b["seq"] for b in budget.rows("j1", "bind")] == [1]
    if end == "시작 실패":
        assert settled == {1} and {x["seq"] for x in budget.rows("j1", "release")} == {1, 2}   # 미실행분은 전액 정산하지 않는다


@pytest.mark.parametrize("how", ["관리자 재처리", "자동 재투입"])
def test_rerun_waits_when_the_first_run_cannot_be_bound(world, monkeypatch, how):
    _first_run_lost(world, "failed" if how == "관리자 재처리" else "retry_later")
    world.db.budget.fail.add("lavcca_budget_bind")
    monkeypatch.setenv("RETRY_LATER_SINCE", "2026-01-01T00:00:00Z")
    if how == "관리자 재처리":
        assert dispatcher.redrive(REDRIVE)["jobs"][0]["verdict"].startswith("skip: 앞 실행의 예약을 묶지 못함")
    else:
        assert dispatcher.reconcile()["retried"] == []
    assert world.db.jobs["j1"]["status"] in ("failed", "retry_later") and world.sqs.msgs == []


def test_late_stop_event_after_redrive_settles_the_first_run_only(world):
    """앞 실행의 종료 이벤트가 재처리 뒤에 와도 앞 예약을 실제 비용으로 정산하고, 새 실행은 자기 예약을 쓴다."""
    _first_run_lost(world)
    assert dispatcher.redrive(REDRIVE)["jobs"][0]["runs"] == 1   # 유실됐던 실행도 횟수에 든다
    assert dispatcher.task_stopped(world.ecs.stopped_event("arn:task/1", 137))["settle"]["code"] == "SETTLED"
    world.poll()
    b = world.db.budget
    assert world.ecs.started == 2 and [x["seq"] for x in b.rows("j1", "reserve")] == [1, 2]
    assert [x["seq"] for x in b.rows("j1", "settle")] == [1] and [x["seq"] for x in b.rows("j1", "bind")] == [1, 2]


def test_canceling_a_finished_retry_later_job_keeps_its_reservation(world, monkeypatch):
    """retry_later 는 이미 한 번 돈 작업이다. 묶기·종료 이벤트가 유실된 채 취소해도 예약을 비용 없이 풀지 않는다."""
    import api
    _first_run_lost(world, "retry_later")
    monkeypatch.setattr(api, "supabase", lambda: world.db)
    assert api.cancel_job(dict(world.db.jobs["j1"]), "j1", {})["statusCode"] == 200
    assert not world.db.budget.rows("j1", "release")


def test_reconcile_trusts_the_ledger_when_the_launch_mark_is_gone(world):
    """띄움 문구가 없거나 바뀌어도 원장에 이 시도의 묶음이 있으면 뜬 것이다 → 자동으로 다시 돌리지 않는다."""
    world.submit("j1")
    world.poll()
    world.db.jobs["j1"]["error"] = None
    world.ecs.stopped_event("arn:task/1", 137)
    world.clock.advance(1200)
    out = dispatcher.reconcile()
    assert out["failed"] == ["j1"] and out["requeued"] == [] and world.ecs.started == 1


@pytest.mark.parametrize("answer,ends", [("STOPPED", True), ("RUNNING", False), ("MISSING", False), ("OTHER_JOB", False), ("DENIED", False)])
def test_lost_stop_event_is_replayed_only_when_ecs_says_stopped(world, monkeypatch, answer, ends):
    """PM 82차 6절 연구: 종료 이벤트를 잃어도 AWS 가 STOPPED 라고 답하면 유예(4260초) 전에 이벤트와 같은 길로 끝낸다.
    ListTasks 가 빈 답을 줘도 멈췄다는 답이 아니면 살아 있는 작업을 실패로 바꾸지 않는다."""
    monkeypatch.setenv("CLAIM_GRACE_SEC", "4260")
    task, real = "a" * 32, world.ecs.run_task
    monkeypatch.setattr(world.ecs, "run_task", lambda **kw: real(**kw) and {"tasks": [{"taskArn": f"arn:aws:ecs:x:1:task/c/{task}"}]})
    world.submit("j1")
    world.poll()
    assert world.db.jobs["j1"]["error"] == f"{dispatcher.LAUNCH_MARK} {task}"
    t0 = world.clock.t
    detail = {**world.ecs.stopped_event("arn:task/1", 137)["detail"], "taskArn": f"arn:aws:ecs:x:1:task/c/{task}", "startedBy": "job-j1",
              "startedAt": t0, "stoppedAt": t0 + timedelta(seconds=300)}   # boto3 는 datetime 으로 준다. ListTasks 에는 이제 안 보인다

    def describe_tasks(cluster, tasks):
        assert tasks == [task]
        if answer == "DENIED":
            raise RuntimeError("AccessDenied")
        return {"tasks": [] if answer == "MISSING" else [{**detail, **({"lastStatus": "RUNNING"} if answer == "RUNNING" else {}),
                                                            **({"startedBy": "job-j2"} if answer == "OTHER_JOB" else {})}]}
    world.ecs.describe_tasks = describe_tasks
    seen = []
    monkeypatch.setattr(dispatcher, "_settle", lambda j, a, d, code: seen.append((j, dispatcher.fargate_seconds(d), code)))
    world.clock.advance(599)
    dispatcher.reconcile()
    assert world.db.jobs["j1"]["status"] == "running" and seen == []
    world.clock.advance(10)
    dispatcher.reconcile()
    assert (world.db.jobs["j1"]["status"], seen) == (("failed", [("j1", 300, 137)]) if ends else ("running", []))
    dispatcher.reconcile()
    assert len(seen) == ends and world.ecs.started == 1


def _lost_stop(world, monkeypatch, status="STOPPED"):
    """j1 을 띄우고 종료 이벤트를 잃은 상태. 돌려주는 것 = AWS 가 아는 태스크(실제 배포의 taskArn 모양)."""
    monkeypatch.setenv("CLAIM_GRACE_SEC", "4260")
    task, real = "a" * 32, world.ecs.run_task
    monkeypatch.setattr(world.ecs, "run_task", lambda **kw: real(**kw) and {"tasks": [{"taskArn": f"arn:aws:ecs:x:1:task/c/{task}"}]})
    world.submit("j1")
    world.poll()
    t0 = world.clock.t
    d = {**world.ecs.stopped_event("arn:task/1", 137)["detail"], "lastStatus": status, "taskArn": f"arn:aws:ecs:x:1:task/c/{task}",
         "startedBy": "job-j1", "startedAt": t0, "stoppedAt": t0 + timedelta(seconds=300)}
    world.ecs.asked = 0

    def describe_tasks(cluster, tasks):
        world.ecs.asked += 1
        return {"tasks": [d]}
    world.ecs.describe_tasks = describe_tasks
    world.clock.advance(700)
    return d


def test_lost_stop_settles_once_even_when_the_event_arrives_late_and_twice(world, monkeypatch):
    d = _lost_stop(world, monkeypatch)
    dispatcher.reconcile()
    dispatcher.reconcile()
    late = json.loads(json.dumps(d, default=lambda t: t.isoformat()))
    for _ in range(2):
        dispatcher.task_stopped({"detail": late})
    b = world.db.budget
    assert world.db.jobs["j1"]["status"] == "failed" and len(b.rows("j1", "settle")) == 1 and world.ecs.started == 1
    assert world.ecs.asked == 1   # 끝난 작업은 다시 묻지 않는다


def test_two_reconcilers_at_once_settle_once(world, monkeypatch):
    """조회하는 사이 다른 정리 작업이 먼저 끝냈다."""
    _lost_stop(world, monkeypatch)
    real, inside = world.ecs.describe_tasks, []

    def describe_tasks(**kw):
        if not inside:
            inside.append(1)
            dispatcher.reconcile()
        return real(**kw)
    world.ecs.describe_tasks = describe_tasks
    dispatcher.reconcile()
    assert world.db.jobs["j1"]["status"] == "failed" and len(world.db.budget.rows("j1", "settle")) == 1


def test_a_previous_attempts_task_never_ends_the_current_attempt(world, monkeypatch):
    """새 시도가 잡았는데 번호 칸에 앞 시도의 태스크가 남아 있다."""
    _lost_stop(world, monkeypatch)
    world.db.jobs["j1"]["attempt_id"] = "0b7f2a3e-2222-4c1a-9d2e-00000000000b"
    dispatcher.reconcile()
    assert world.db.jobs["j1"]["status"] == "running" and not world.db.budget.rows("j1", "settle")


def test_task_number_write_failure_keeps_the_old_rule(world, monkeypatch):
    """번호를 못 남기면 묻지 않는다 — 실행은 그대로고 유예 뒤에만 정리한다."""
    real = dispatcher._jobs

    def _jobs(job_id, cond, fields, *a):
        if str(fields.get("error", "")).startswith(dispatcher.LAUNCH_MARK + " "):
            raise RuntimeError("503")
        return real(job_id, cond, fields, *a)
    monkeypatch.setattr(dispatcher, "_jobs", _jobs)
    _lost_stop(world, monkeypatch)
    dispatcher.reconcile()
    assert world.db.jobs["j1"]["status"] == "running" and world.ecs.asked == 0
    world.clock.advance(3600)
    assert dispatcher.reconcile()["failed"] == ["j1"] and world.ecs.started == 1


@pytest.mark.parametrize("refused_first", [False, True])
def test_a_refused_launch_leaves_no_launch_mark(world, monkeypatch, refused_first):
    """RunTask 가 거부된 뒤 다음 배차가 RunTask 전에 죽어도, 뜬 적 없는 작업은 한 번 재투입된다(예약을 전액으로 닫지 않는다)."""
    world.submit("j")
    if refused_first:
        world.ecs.fail = True
        world.poll()
        world.ecs.fail = False
        assert (world.db.jobs["j"]["status"], world.db.jobs["j"].get("error")) == ("queued", None)
        world.clock.advance(181)
    with monkeypatch.context() as m:
        def dead(job_id):
            raise SystemExit("Lambda 강제 종료")
        m.setattr(dispatcher, "live_tasks", dead)
        with pytest.raises(SystemExit):
            world.poll()
    world.clock.advance(601)
    out = dispatcher.reconcile()
    assert (out["requeued"], out["failed"], world.ecs.started) == (["j"], [], 0)


def test_a_refused_launch_keeps_the_requeue_mark(world):
    """재투입은 한 번뿐이라는 표시(REQUEUE_MARK)까지 지우면 끝없이 다시 들어간다."""
    world.submit("j")
    world.db.jobs["j"]["error"] = dispatcher.REQUEUE_MARK
    world.ecs.fail = True
    world.poll()
    assert (world.db.jobs["j"]["status"], world.db.jobs["j"]["error"]) == ("queued", dispatcher.REQUEUE_MARK)


@pytest.mark.parametrize("fails,binds", [(1, 1), (2, 0)])
def test_bind_is_tried_once_more(world, monkeypatch, fails, binds):
    """묶이지 않으면 Proxy 가 워커를 모두 거부한다. 두 번 다 실패해도 배차는 전처럼 끝난다."""
    world.submit("j")
    world.db.budget._reserve(world.db.jobs["j"])
    monkeypatch.setattr(dispatcher.time, "sleep", lambda s: None)
    rpc, seen = world.db.rpc, []

    def flaky(fn, args):
        if fn == "lavcca_budget_bind":
            seen.append(fn)
            if len(seen) <= fails:
                raise TimeoutError()
        return rpc(fn, args)
    monkeypatch.setattr(world.db, "rpc", flaky)
    world.poll()
    assert (len(seen), len(world.db.budget.rows("j", "bind")), world.ecs.started) == (2, binds, 1)
