"""
P3-3: dispatcher LANE 격리(0012 jobs.lane). 공용 인스턴스는 sandbox 작업을, sandbox 인스턴스는 공용 작업을
잡거나 세거나 바꾸지 않는다. sandbox 만 signer 컨테이너에 작업 토큰을 넣고 lavcca_sandbox_settle 로 정산한다.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import dispatcher  # noqa: E402
import jobtoken  # noqa: E402
from test_lambdas import MSG, FakeECS, FakeSQS, FakeSupa, _sqs_event, _stopped, env  # noqa: F401,E402

KEY = "k" * 40
ATT = "0b7f2a3e-1111-4c1a-9d2e-00000000000a"


class LaneSupa(FakeSupa):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.counts, self.rpcs = [], []

    def count(self, table, params):
        if table == "cost_ledger":
            return 0
        self.counts.append(params)
        return sum(1 for j in self.jobs.values()
                   if j["status"] == "running" and params.get("lane") == f"eq.{j.get('lane', 'public')}")

    def rpc(self, fn, args):
        self.rpcs.append(fn)
        self.last_args = args
        if fn == "lavcca_sandbox_settle":
            return {"ok": True, "code": "SETTLED", "settled_usd": 0.01}
        return super().rpc(fn, args)


ROLE_JIHU = "arn:aws:iam::111122223333:role/LavccaSandboxTaskRole"
ROLE_PM = "arn:aws:iam::111122223333:role/LavccaSandboxTaskRolePm"
SMSG = dict(MSG, input_key="internal/jihu/j1/a.mp4")   # sandbox 입력 = internal/<소유자>/<작업>/


def _world(lane, jobs, monkeypatch, running=0):
    monkeypatch.setenv("LANE", lane)
    if lane == "sandbox":
        monkeypatch.setenv("UPLOAD_PREFIX", "internal/")
        monkeypatch.setenv("OUTPUT_PREFIX", "sandbox-output/")
        monkeypatch.setenv("SANDBOX_TASK_ROLES", f'{{"jihu": "{ROLE_JIHU}", "minkyu": "{ROLE_PM}"}}')
    ecs, sb = FakeECS(running=running), LaneSupa(jobs=jobs)
    dispatcher._clients = {"ecs": ecs, "sqs": FakeSQS(), "supa": sb, "token_key": KEY}
    return ecs, sb


def _job(lane, status="queued", **kw):
    return dict({"id": "j1", "user_id": "u-1", "status": status, "lane": lane, "owner_principal": "jihu"}, **kw)


def test_public_instance_never_claims_sandbox_job(env, monkeypatch):
    ecs, sb = _world("public", {"j1": _job("sandbox")}, monkeypatch)
    dispatcher.dispatch(_sqs_event(MSG))
    assert ecs.runs == [] and sb.jobs["j1"]["status"] == "queued"


def test_sandbox_instance_never_claims_public_job(env, monkeypatch):
    ecs, sb = _world("sandbox", {"j1": _job("public")}, monkeypatch)
    dispatcher.dispatch(_sqs_event(MSG))
    assert ecs.runs == [] and sb.jobs["j1"]["status"] == "queued"


def test_sandbox_token_only_in_signer(env, monkeypatch):
    ecs, sb = _world("sandbox", {"j1": _job("sandbox")}, monkeypatch)
    assert dispatcher.dispatch(_sqs_event(SMSG)) == {"batchItemFailures": []}
    worker, signer = ecs.runs[0]["overrides"]["containerOverrides"]
    assert worker["name"] == "worker" and "environment" not in worker
    assert signer["name"] == "signer" and [e["name"] for e in signer["environment"]] == ["LAVCCA_JOB_TOKEN"]
    c = jobtoken.verify(KEY, signer["environment"][0]["value"])
    assert (c["j"], c["a"], c["p"]) == ("j1", sb.jobs["j1"]["attempt_id"], "jihu")   # 이번 시도에만 묶임


def test_public_run_has_no_signer(env, monkeypatch):
    ecs, _ = _world("public", {"j1": _job("public")}, monkeypatch)
    dispatcher.dispatch(_sqs_event(MSG))
    assert [o["name"] for o in ecs.runs[0]["overrides"]["containerOverrides"]] == ["worker"]


def test_sandbox_refuses_copyright_message(env, monkeypatch):
    ecs, _ = _world("sandbox", {"j1": _job("sandbox")}, monkeypatch)
    r = dispatcher.dispatch(_sqs_event(dict(SMSG, include_copyright=True)))
    assert ecs.runs == [] and r["batchItemFailures"]


def test_running_count_per_lane(env, monkeypatch):
    jobs = {"j1": _job("sandbox"), "j9": _job("public", status="running", id="j9")}
    ecs, sb = _world("sandbox", jobs, monkeypatch)
    monkeypatch.setenv("MAX_RUNNING", "1")
    dispatcher.dispatch(_sqs_event(SMSG))   # 공용 running 1개는 sandbox 한도를 차지하지 않는다
    assert len(ecs.runs) == 1 and all(p["lane"] == "eq.sandbox" for p in sb.counts)


def test_sandbox_settle_path(env, monkeypatch):
    _, sb = _world("sandbox", {"j1": _job("sandbox", status="running", attempt_id=ATT)}, monkeypatch)
    out = dispatcher.task_stopped(_stopped(137))
    assert out["settle"]["code"] == "SETTLED" and "lavcca_sandbox_settle" in sb.rpcs
    assert "lavcca_budget_settle" not in sb.rpcs and sb.jobs["j1"]["status"] == "failed"


def test_public_stop_does_not_touch_sandbox_job(env, monkeypatch):
    _, sb = _world("public", {"j1": _job("sandbox", status="running", attempt_id=ATT)}, monkeypatch)
    assert dispatcher.task_stopped(_stopped(137))["marked_failed"] is False
    assert sb.jobs["j1"]["status"] == "running"


def test_bad_lane_does_nothing(env, monkeypatch):
    ecs, _ = _world("both", {"j1": _job("public")}, monkeypatch)
    with pytest.raises(RuntimeError):
        dispatcher.lane()
    dispatcher.dispatch(_sqs_event(MSG))
    assert ecs.runs == []


@pytest.mark.parametrize("error,attempt,marked", [
    ("LLM_BUDGET_EXCEEDED: 분석 예산 한도로 일부 미판정(단계 risk)", ATT, True),
    ("NATAM 일부 미검사: C축", ATT, False),
    ("LLM_BUDGET_EXCEEDED: x", "0b7f2a3e-1111-4c1a-9d2e-00000000000b", False)])   # 다른 시도의 기록은 믿지 않는다
def test_sandbox_settle_marks_budget_exceeded_in_ledger(env, monkeypatch, error, attempt, marked):
    _, sb = _world("sandbox", {"j1": _job("sandbox", status="partial", attempt_id=attempt, error=error)}, monkeypatch)
    out = dispatcher.task_stopped(_stopped(0))
    assert out["settle"]["code"] == "SETTLED" and sb.jobs["j1"]["status"] == "partial"
    assert (sb.last_args["p_detail"].get("job_error_code") == "LLM_BUDGET_EXCEEDED") is marked
