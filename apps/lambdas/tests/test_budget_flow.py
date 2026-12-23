"""
P5-2 비용 예약·정산이 Lambda 에서 언제·어떤 순서로 일어나는지(0011 원장 모형: budget_fake.FakeBudget). AWS·Supabase 호출 없음.
PM 요구 검증:
  · 동시 제출에서 진(실패한) 요청은 성공한 요청의 예약을 해제하지 않는다
  · SQS 전송 결과가 불확실하거나 RunTask 응답이 유실돼도 예약을 성급하게 해제하지 않는다
  · 긴급 중단·예산 보류를 dispatcher 가 RunTask 직전에 확인한다
  · 모든 종료에서 정산, 중복 이벤트·재시도·정산 RPC 실패
DB 쪽 의미(잠금·월 경계·금액 범위·권한)는 infra/supabase/tests/0011_test.sql·run_isolated_0011.sh.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import api          # noqa: E402
import dispatcher   # noqa: E402
from supa import SupabaseError   # noqa: E402
from test_lambdas import MSG, FakeECS, FakeS3, FakeSQS, FakeSupa, _ev, _job, _sqs_event, _stopped, env   # noqa: E402,F401
from test_fault_injection import world   # noqa: E402,F401
from budget_fake import LLM_CAP   # noqa: E402

A = "0b7f2a3e-1111-4c1a-9d2e-00000000000a"   # _stopped 의 기본 시도


def _api(sb, sqs=None, objects=None):
    api._clients = {"supa": sb, "s3": FakeS3(objects or {"uploads/j1/a.mp4": 123}), "sqs": sqs or FakeSQS()}
    return api._clients["sqs"]


def _calls(sb, fn):
    return [a for f, a in sb.budget.calls if f == f"lavcca_budget_{fn}"]


# ── API 제출 ────────────────────────────────────────────────────────
def test_submit_reserves_then_enqueues(env):
    sb = FakeSupa(jobs={"j1": _job()})
    sqs = _api(sb)
    assert api.handler(_ev("POST", "/jobs/j1/submit"))["statusCode"] == 202
    assert _calls(sb, "submit") == [{"p_job_id": "j1", "p_principal": None, "p_user_id": "u-1", "p_input_bytes": 123}]
    assert sb.jobs["j1"]["status"] == "queued" and sb.budget.is_open("j1") and len(sqs.sent) == 1


def test_losing_concurrent_submit_does_not_release(env):
    """A 가 이긴 뒤 B 가 같은 작업을 제출 → B 는 409, 해제 호출 없음, A 의 예약·큐 메시지 그대로."""
    sb = FakeSupa(jobs={"j1": _job()})
    sqs = _api(sb)
    assert api.handler(_ev("POST", "/jobs/j1/submit"))["statusCode"] == 202
    sb.jobs["j1"]["status"] = "uploading"   # B 가 API 의 사전 상태 확인을 통과한 시점(경쟁)을 흉내 — DB 는 이미 queued
    real_submit = sb.budget.submit

    def submit_after_a(**kw):   # B 의 RPC 가 도착했을 때 DB 는 A 가 바꾼 queued
        sb.jobs["j1"]["status"] = "queued"
        return real_submit(**kw)
    sb.budget.submit = submit_after_a
    r = api.handler(_ev("POST", "/jobs/j1/submit"))
    assert (r["statusCode"], api.json.loads(r["body"])["code"]) == (409, "ALREADY_SUBMITTED")
    assert _calls(sb, "release") == [] and sb.budget.is_open("j1") and len(sqs.sent) == 1
    assert len(sb.budget.rows("j1", "reserve")) == 1


def test_failed_request_late_release_cannot_free_successor_reservation(env):
    """A: 예약 → SQS 실패 → queued→uploading 되돌림. 그 순간 B 가 재제출(예약 재사용, queued). A 의 해제는 JOB_ACTIVE 로 거부."""
    sb = FakeSupa(jobs={"j1": _job()})
    sqs_a = FakeSQS(fail=True)
    _api(sb, sqs_a)
    orig_update = sb.update

    def update_then_b_resubmits(table, filters, fields):
        out = orig_update(table, filters, fields)
        if fields.get("status") == "uploading" and out:   # A 의 되돌림 직후, A 의 해제 전에 B 가 제출
            assert sb.budget.submit(p_job_id="j1", p_principal=None, p_user_id="u-1", p_input_bytes=123)["reused"] is True
        return out
    sb.update = update_then_b_resubmits
    assert api.handler(_ev("POST", "/jobs/j1/submit"))["statusCode"] == 500   # A 는 SQS 오류 그대로
    assert [c["p_reason"] for c in _calls(sb, "release")] == ["sqs_send_failed"]
    assert sb.budget.release(p_job_id="j1", p_reason="x")["code"] == "JOB_ACTIVE"
    assert sb.jobs["j1"]["status"] == "queued" and sb.budget.is_open("j1")       # B 의 예약은 살아 있다
    assert len(sb.budget.rows("j1", "release")) == 0


def test_sqs_failure_reverts_and_releases_only_when_revert_happened(env):
    sb = FakeSupa(jobs={"j1": _job()})
    _api(sb, FakeSQS(fail=True))
    assert api.handler(_ev("POST", "/jobs/j1/submit"))["statusCode"] == 500
    assert sb.jobs["j1"]["status"] == "uploading" and not sb.budget.is_open("j1")   # 되돌림 + 해제
    # 다시 제출하면 새 예약(seq 2)
    _api(sb)
    assert api.handler(_ev("POST", "/jobs/j1/submit"))["statusCode"] == 202
    assert [r["seq"] for r in sb.budget.rows("j1", "reserve")] == [1, 2]


def test_sqs_ambiguous_and_dispatcher_already_claimed_keeps_reservation(env):
    """SQS 가 예외를 냈지만 메시지는 실제로 갔고 dispatcher 가 먼저 잡았다(running) → 되돌림 0행 → 해제 없음."""
    sb = FakeSupa(jobs={"j1": _job()})

    class SentButRaised(FakeSQS):
        def send_message(self, QueueUrl, MessageBody, DelaySeconds=0):
            super().send_message(QueueUrl, MessageBody, DelaySeconds)
            sb.jobs["j1"].update(status="running", attempt_id=A)   # dispatcher 의 claim 이 응답보다 먼저
            raise TimeoutError("read timeout")
    _api(sb, SentButRaised())
    assert api.handler(_ev("POST", "/jobs/j1/submit"))["statusCode"] == 500
    assert _calls(sb, "release") == [] and sb.budget.is_open("j1") and sb.jobs["j1"]["status"] == "running"


def test_sqs_ambiguous_message_after_revert_does_not_launch(env):
    """SQS 가 예외를 냈지만 메시지는 갔다. API 는 되돌리고 해제 → 늦게 온 메시지는 claim(queued→running) 실패 → RunTask 없음."""
    sb = FakeSupa(jobs={"j1": _job()})

    class SentButRaised(FakeSQS):
        def send_message(self, QueueUrl, MessageBody, DelaySeconds=0):
            super().send_message(QueueUrl, MessageBody, DelaySeconds)
            raise TimeoutError("read timeout")
    sqs = SentButRaised()
    _api(sb, sqs)
    assert api.handler(_ev("POST", "/jobs/j1/submit"))["statusCode"] == 500
    assert sb.jobs["j1"]["status"] == "uploading" and not sb.budget.is_open("j1")
    ecs = FakeECS()
    dispatcher._clients = {"ecs": ecs, "sqs": FakeSQS(), "supa": sb}
    msg = dict(sqs.sent[0][0])
    assert dispatcher.dispatch(_sqs_event(msg)) == {"batchItemFailures": []}
    assert ecs.runs == [] and _calls(sb, "prepare_run") == []


@pytest.mark.parametrize("deny,status,code", [("BUDGET_EXCEEDED", 402, "BUDGET_EXCEEDED"), ("BUDGET_HOLD", 423, "BUDGET_HOLD"),
                                              ("HALTED", 503, "HALTED"), ("BUDGET_UNAVAILABLE", 503, "BUDGET_UNAVAILABLE"),
                                              ("SOMETHING_NEW", 503, "BUDGET_UNAVAILABLE")])
def test_submit_denials_map_to_http_and_touch_nothing(env, deny, status, code):
    sb = FakeSupa(jobs={"j1": _job()})
    sb.budget.submit = lambda **kw: {"ok": False, "code": deny}
    sqs = _api(sb)
    r = api.handler(_ev("POST", "/jobs/j1/submit"))
    assert (r["statusCode"], api.json.loads(r["body"])["code"]) == (status, code)
    assert sb.jobs["j1"]["status"] == "uploading" and sqs.sent == [] and _calls(sb, "release") == []


@pytest.mark.parametrize("bad", [None, True, [], "ok", {"code": "RESERVED"}])
def test_submit_unexpected_rpc_reply_is_503(env, bad):
    sb = FakeSupa(jobs={"j1": _job()})
    sb.budget.submit = lambda **kw: bad
    sqs = _api(sb)
    r = api.handler(_ev("POST", "/jobs/j1/submit"))
    assert r["statusCode"] == 503 and sqs.sent == []


def test_submit_rpc_error_is_503_budget_unavailable(env):
    sb = FakeSupa(jobs={"j1": _job()})
    sb.budget.fail.add("lavcca_budget_submit")
    sqs = _api(sb)
    r = api.handler(_ev("POST", "/jobs/j1/submit"))
    assert (r["statusCode"], api.json.loads(r["body"])["code"]) == (503, "BUDGET_UNAVAILABLE")
    assert sb.jobs["j1"]["status"] == "uploading" and sqs.sent == []


def test_customer_bucket_zero_blocks_submit(env):
    """고객 베타 전 $0(D1): 402, 상태 그대로, 큐 없음."""
    sb = FakeSupa(jobs={"j1": _job()})
    sb.budget.customer_limit = 0
    sqs = _api(sb)
    r = api.handler(_ev("POST", "/jobs/j1/submit"))
    assert (r["statusCode"], api.json.loads(r["body"])["code"]) == (402, "BUDGET_EXCEEDED")
    assert sb.jobs["j1"]["status"] == "uploading" and sqs.sent == [] and sb.budget.ledger == []


# ── dispatcher ─────────────────────────────────────────────────────
def _queued_with_reservation(sb_jobs=None):
    sb = FakeSupa(jobs=sb_jobs or {"j1": dict(_job(), input_key="uploads/j1/a b.mp4")})
    assert sb.budget.submit(p_job_id="j1", p_principal=None, p_user_id="u-1", p_input_bytes=1)["ok"]
    return sb


def test_dispatch_prepares_then_binds(env):
    sb, ecs = _queued_with_reservation(), FakeECS()
    dispatcher._clients = {"ecs": ecs, "sqs": FakeSQS(), "supa": sb}
    assert dispatcher.dispatch(_sqs_event(MSG)) == {"batchItemFailures": []}
    att = sb.jobs["j1"]["attempt_id"]
    order = [f for f, _ in sb.budget.calls if f != "lavcca_budget_submit"]
    assert order == ["lavcca_budget_prepare_run", "lavcca_budget_bind"] and len(ecs.runs) == 1
    assert sb.budget.rows("j1", "bind")[0]["attempt_id"] == att and len(sb.budget.rows("j1", "reserve")) == 1


@pytest.mark.parametrize("flag,code", [("halt", "HALTED"), ("hold", "BUDGET_HOLD")])
def test_dispatch_checks_halt_and_hold_right_before_runtask(env, flag, code):
    """제출 뒤에 켠 중단·보류도 RunTask 직전에 걸린다: RunTask 없음, failed, 예약 해제."""
    sb, ecs = _queued_with_reservation(), FakeECS()
    setattr(sb.budget, flag, True)
    dispatcher._clients = {"ecs": ecs, "sqs": FakeSQS(), "supa": sb}
    assert dispatcher.dispatch(_sqs_event(MSG)) == {"batchItemFailures": []}
    assert ecs.runs == [] and sb.jobs["j1"]["status"] == "failed" and sb.jobs["j1"]["error"].startswith(code)
    assert not sb.budget.is_open("j1") and _calls(sb, "bind") == []


def test_dispatch_budget_rpc_error_retries_without_runtask_or_release(env, monkeypatch):
    monkeypatch.setenv("MAX_RECEIVES", "3")
    sb, ecs = _queued_with_reservation(), FakeECS()
    sb.budget.fail.add("lavcca_budget_prepare_run")
    dispatcher._clients = {"ecs": ecs, "sqs": FakeSQS(), "supa": sb}
    assert dispatcher.dispatch(_sqs_event(MSG, receives=1))["batchItemFailures"]
    assert ecs.runs == [] and sb.jobs["j1"]["status"] == "queued" and sb.budget.is_open("j1") and _calls(sb, "release") == []
    assert dispatcher.dispatch(_sqs_event(MSG, receives=3))["batchItemFailures"]          # 마지막 → failed + 해제
    assert ecs.runs == [] and sb.jobs["j1"]["status"] == "failed" and not sb.budget.is_open("j1")


def test_runtask_definite_failure_keeps_reservation_until_last(env, monkeypatch):
    monkeypatch.setenv("MAX_RECEIVES", "3")
    sb = _queued_with_reservation()
    dispatcher._clients = {"ecs": FakeECS(fail=True), "sqs": FakeSQS(), "supa": sb}
    for n in (1, 2):
        assert dispatcher.dispatch(_sqs_event(MSG, receives=n))["batchItemFailures"]
        assert sb.jobs["j1"]["status"] == "queued" and sb.budget.is_open("j1")
    assert [r["seq"] for r in sb.budget.rows("j1", "reserve")] == [1]     # 재시도는 같은 예약을 쓴다
    assert _calls(sb, "bind") == [] and _calls(sb, "release") == []
    assert dispatcher.dispatch(_sqs_event(MSG, receives=3))["batchItemFailures"]
    assert sb.jobs["j1"]["status"] == "failed" and not sb.budget.is_open("j1") and sb.budget.rows("j1", "settle") == []


def test_runtask_unknown_binds_and_never_releases(env):
    """RunTask 응답 유실: 태스크가 떴을 수 있다 → 묶는다. 이후 해제는 BOUND 로 거부, 정산(또는 sweep 전액)으로만 닫힌다."""
    class Timeout(Exception):
        pass
    ecs = FakeECS()
    ecs.run_task = lambda **kw: (_ for _ in ()).throw(Timeout())
    sb = _queued_with_reservation()
    dispatcher._clients = {"ecs": ecs, "sqs": FakeSQS(), "supa": sb}
    assert dispatcher.dispatch(_sqs_event(MSG)) == {"batchItemFailures": []}
    att = sb.jobs["j1"]["attempt_id"]
    assert sb.jobs["j1"]["status"] == "running" and sb.budget.rows("j1", "bind")[0]["attempt_id"] == att
    sb.jobs["j1"]["status"] = "failed"
    assert sb.budget.release(p_job_id="j1", p_reason="x")["code"] == "BOUND" and sb.budget.is_open("j1")


def test_bind_failure_is_logged_and_settle_binds_late(env):
    sb, ecs = _queued_with_reservation(), FakeECS()
    sb.budget.fail.add("lavcca_budget_bind")
    dispatcher._clients = {"ecs": ecs, "sqs": FakeSQS(), "supa": sb}
    assert dispatcher.dispatch(_sqs_event(MSG)) == {"batchItemFailures": []} and len(ecs.runs) == 1
    att = sb.jobs["j1"]["attempt_id"]
    out = dispatcher.task_stopped(_stopped(0, attempt=att))
    assert out["settle"]["code"] == "SETTLED" and sb.budget.rows("j1", "bind")[0].get("late") is True


# ── task_stopped 정산 ──────────────────────────────────────────────
def _bound(sb, attempt=A):
    sb.jobs["j1"].update(status="running", attempt_id=attempt)
    assert sb.budget.bind(p_job_id="j1", p_attempt_id=attempt)["ok"]


def _stopped_t(exit_code, pull="2026-12-07T01:00:00Z", start=None, stop="2026-12-07T01:10:00.200Z", attempt=A):
    ev = _stopped(exit_code, attempt=attempt)
    ev["detail"].update({k: v for k, v in (("pullStartedAt", pull), ("startedAt", start), ("stoppedAt", stop)) if v})
    return ev


def test_fargate_seconds():
    f = dispatcher.fargate_seconds
    assert f({"pullStartedAt": "2026-12-07T01:00:00Z", "stoppedAt": "2026-12-07T01:10:00.200Z"}) == 601   # 올림
    assert f({"startedAt": "2026-12-07T01:00:00Z", "stoppedAt": "2026-12-07T01:00:05Z"}) == 60           # 최소 60
    assert f({"pullStartedAt": "2026-12-07T01:00:00+00:00", "startedAt": "2026-12-07T01:05:00Z",
              "stoppedAt": "2026-12-07T01:20:00Z"}) == 1200                                               # pull 부터
    assert f({"stoppedAt": "2026-12-07T01:00:05Z"}) == 0                                                  # 시작 기록 없음


@pytest.mark.parametrize("exit_code", [0, 1, 137])
def test_every_exit_is_settled_with_engine_llm(env, exit_code):
    sb = _queued_with_reservation()
    _bound(sb)
    sb.jobs["j1"]["llm_cost_usd"] = 0.31
    dispatcher._clients = {"supa": sb}
    out = dispatcher.task_stopped(_stopped_t(exit_code))
    s = sb.budget.rows("j1", "settle")[0]
    assert out["settle"]["code"] == "SETTLED" and s["fargate_sec"] == 601 and s["llm"] == 0.31
    assert s["detail"]["exit_code"] == exit_code and not sb.budget.is_open("j1")


def test_llm_of_another_attempt_is_not_trusted(env):
    """jobs 행이 이미 다른 시도로 바뀌었으면 그 llm 값은 이 시도의 것이 아니다 → null(DB 가 예약의 LLM 상한 전액)."""
    sb = _queued_with_reservation()
    _bound(sb)
    sb.jobs["j1"].update(attempt_id="0b7f2a3e-2222-4c1a-9d2e-00000000000b", llm_cost_usd=0.01)
    dispatcher._clients = {"supa": sb}
    dispatcher.task_stopped(_stopped_t(1))
    assert sb.budget.rows("j1", "settle")[0]["llm"] is None


def test_duplicate_stop_event_settles_once(env):
    sb = _queued_with_reservation()
    _bound(sb)
    dispatcher._clients = {"supa": sb}
    assert dispatcher.task_stopped(_stopped_t(0))["settle"]["code"] == "SETTLED"
    assert dispatcher.task_stopped(_stopped_t(0, stop="2026-12-07T02:00:00Z"))["settle"]["code"] == "ALREADY_SETTLED"
    assert len(sb.budget.rows("j1", "settle")) == 1


def test_settle_rpc_error_raises_for_async_retry_after_marking_failed(env):
    sb = _queued_with_reservation()
    _bound(sb)
    sb.budget.fail.add("lavcca_budget_settle")
    dispatcher._clients = {"supa": sb}
    with pytest.raises(SupabaseError):
        dispatcher.task_stopped(_stopped_t(137))
    assert sb.jobs["j1"]["status"] == "failed" and sb.budget.is_open("j1")   # 상태는 남고, 예약은 열린 채(한도에 전액 계산)
    sb.budget.fail.clear()
    assert dispatcher.task_stopped(_stopped_t(137))["settle"]["code"] == "SETTLED"   # 재시도


def test_reconcile_calls_sweep_and_survives_its_failure(env, monkeypatch):
    sb = FakeSupa(jobs={})
    sb.select = lambda table, params: []
    dispatcher._clients = {"supa": sb, "ecs": FakeECS(), "sqs": FakeSQS()}
    assert dispatcher.reconcile() == {"requeued": [], "failed": [], "stopped": [], "retried": []}
    assert _calls(sb, "sweep") == [{}]
    sb.budget.fail.add("lavcca_budget_sweep")
    assert dispatcher.reconcile() == {"requeued": [], "failed": [], "stopped": [], "retried": []}


# ── 전체 흐름(장애 주입 세계): 디스패치 → 정산, 재조정 재투입은 이전 시도 전액 정산 ──
def test_world_dispatch_and_settle(world):
    world.submit("j1")
    assert world.poll() == {"batchItemFailures": []}
    att = world.db.jobs["j1"]["attempt_id"]
    b = world.db.budget
    assert b.rows("j1", "bind")[0]["attempt_id"] == att
    assert dispatcher.task_stopped(_stopped_t(0, attempt=att))["settle"]["code"] == "SETTLED"
    assert not b.is_open("j1") and b.used(customer=True) == round(0.27054 * 601 / 3600 + LLM_CAP + 0.10, 6)


def test_world_requeue_after_unknown_launch_fullcharges_previous_attempt(world):
    """RunTask 결과 불명 → 묶임 → 태스크가 없으면 failed(자동 재투입 없음, PM 61차) → 관리자 재처리의 prepare 가 이전 예약을 전액 정산(해제 아님)."""
    class Lost(Exception):
        pass
    orig = world.ecs.run_task
    world.ecs.run_task = lambda **kw: (_ for _ in ()).throw(Lost())
    world.submit("j1")
    assert world.poll() == {"batchItemFailures": []}
    world.ecs.run_task = orig
    world.clock.advance(700)
    assert dispatcher.reconcile()["failed"] == ["j1"] and world.poll() is None   # 큐에 다시 넣지 않았다
    assert world.db.jobs["j1"]["status"] == "failed" and len(world.db.budget.rows("j1", "bind")) == 1
    ask = {"job_ids": ["j1"], "approval": "시험", "dry_run": False}
    assert "allow_unknown_result" in dispatcher.redrive(ask)["jobs"][0]["verdict"]   # 과금 여부 모름 → 따로 허용해야 한다
    assert dispatcher.redrive({**ask, "allow_unknown_result": True})["jobs"][0]["verdict"] == "requeued"
    assert world.poll() == {"batchItemFailures": []}
    b = world.db.budget
    s1 = [r for r in b.rows("j1", "settle") if r["seq"] == 1]
    assert s1 and s1[0]["basis"] == "unsettled_fullcharge" and b.is_open("j1")   # seq 2 는 새 시도에 묶여 열림
    assert [r["seq"] for r in b.rows("j1", "reserve")] == [1, 2]


# ── GET /internal/v1/budget ───────────────────────────────────────
from test_internal_auth import _setup   # noqa: E402,F401  (autouse: 계정 ID·IAM 가짜 — 이 파일의 다른 시험은 _clients 를 스스로 정한다)
from test_internal_jobs import GYUN, JIHU, MINK, call, supa   # noqa: E402,F401


def test_internal_budget_own_bucket(supa):
    code, body = call(iam_budget(JIHU))
    assert code == 200 and "buckets" in body
    assert _calls(supa, "status") == [{"p_principal": "jihu"}]


def test_internal_budget_all_is_admin_only(supa):
    code, body = call(iam_budget(GYUN, all_=True))
    assert (code, body["code"]) == (403, "ADMIN_REQUIRED") and _calls(supa, "status") == []
    code, _ = call(iam_budget(MINK, all_=True))
    assert code == 200 and _calls(supa, "status") == [{"p_principal": None}]


def test_internal_budget_rpc_error_is_503(supa):
    supa.budget.fail.add("lavcca_budget_status")
    code, body = call(iam_budget(JIHU))
    assert (code, body["code"]) == (503, "BUDGET_UNAVAILABLE")


def iam_budget(arn, all_=False):
    from test_internal_auth import iam_ev
    return iam_ev("GET", "/internal/v1/budget", arn, query={"all": "1"} if all_ else None)


# ── RPC 인자 이름 = 0011 함수 서명(PostgREST 는 이름으로 함수를 고른다 — 틀리면 404 → 전부 503) ──
def test_rpc_argument_names_match_0011_signatures(env):
    import re
    sql = (Path(__file__).resolve().parents[3] / "infra/supabase/migrations/0011_cost_ledger.sql").read_text(encoding="utf-8")
    sigs = {m[0]: [a.split()[0] for a in m[1].split(",") if a.strip()]
            for m in re.findall(r"create function public\.(lavcca_budget_\w+)\(([^)]*)\)\s*returns jsonb\s+language plpgsql\s+(?:stable\s+)?security definer", sql)}
    assert set(sigs) == {f"lavcca_budget_{n}" for n in ("submit", "prepare_run", "bind", "settle", "release", "sweep", "status")}
    seen = {}
    sb = FakeSupa(jobs={"j1": dict(_job(), input_key="uploads/j1/a b.mp4"), "j2": _job()})
    _api(sb, FakeSQS(fail=True), {"uploads/j1/a b.mp4": 1, "uploads/j2/a.mp4": 1})
    sb.jobs["j1"]["input_key"] = "uploads/j1/a b.mp4"
    api.handler(_ev("POST", "/jobs/j1/submit"))           # submit + release
    _api(sb, FakeSQS(), {"uploads/j1/a b.mp4": 1})
    api.handler(_ev("POST", "/jobs/j1/submit"))
    dispatcher._clients = {"ecs": FakeECS(), "sqs": FakeSQS(), "supa": sb}
    dispatcher.dispatch(_sqs_event(MSG))                   # prepare_run + bind
    dispatcher.task_stopped(_stopped_t(0, attempt=sb.jobs["j1"]["attempt_id"]))   # settle
    sb.select = lambda table, params: []
    dispatcher.reconcile()                                 # sweep
    for fn, args in sb.budget.calls:
        seen.setdefault(fn, set(args))
    assert set(seen) == set(sigs) - {"lavcca_budget_status"}, seen
    for fn, names in seen.items():
        assert names == set(sigs[fn]), (fn, names, sigs[fn])
    assert sigs["lavcca_budget_status"] == ["p_principal"]   # api.internal_budget 가 보내는 이름(위 internal 시험이 값을 본다)
