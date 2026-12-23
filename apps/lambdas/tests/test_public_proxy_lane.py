"""
AI-06(0018): 공용 lane LLM Proxy·dispatcher. AWS·Supabase·Gemini 호출 없음(전부 가짜). DB 의미는 infra/supabase/tests/0018_test.sql.
lane 은 배포 설정(PROXY_LANE)만 정한다 — 요청 값·토큰 내용으로 바뀌지 않는다. Sandbox 기본 동작은 test_llm_proxy.py 가 그대로 본다.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import dispatcher  # noqa: E402
import jobtoken  # noqa: E402
import llm_proxy  # noqa: E402
from test_lambdas import MSG, _sqs_event, _stopped, env  # noqa: F401,E402
from test_llm_proxy import CALL, KEY, PRICES, TASK, FakeGemini  # noqa: E402
from test_sandbox_lane import ATT, _job, _world  # noqa: E402

JOB, PATT = "pub1", "aaaaaaaa-0000-4000-8000-000000000018"
PUBLIC_ROLE, SANDBOX_ROLE = "LavccaWorkerTaskRole", "LavccaSandboxTaskRole"


class PubECS:
    def __init__(self):
        self.clusters = []
        self.task = {"taskArn": f"arn:aws:ecs:ap-northeast-2:111122223333:task/lavcca-dev/{TASK}", "lastStatus": "RUNNING",
                     "taskDefinitionArn": "arn:aws:ecs:ap-northeast-2:111122223333:task-definition/lavcca-worker:9",
                     "startedBy": f"job-{JOB}",
                     "overrides": {"containerOverrides": [{"name": "worker", "command": ["--job-id", JOB, "--attempt-id", PATT]}]}}

    def describe_tasks(self, cluster, tasks):
        self.clusters.append(cluster)
        ok = cluster == self.task["taskArn"].split("/")[-2]
        return {"tasks": [self.task] if ok and tasks == [TASK] else [], "failures": []}


class AnyDb:
    """부른 함수·인자를 남긴다. 응답은 함수별 고정값."""

    def __init__(self):
        self.calls = []

    def call(self, fn, *args):
        assert fn in llm_proxy.SIGS and len(args) == len(llm_proxy.SIGS[fn]), fn
        self.calls.append((fn, args))
        if fn.endswith("authorize") or fn.endswith("authorize_v2"):
            return {"ok": True, "code": "LIVE"}
        if fn.endswith("gate") or fn.endswith("gate_v2"):
            return {"ok": True, "code": "GRANTED"}
        if fn.endswith("record"):
            return {"ok": True, "code": "RECORDED"}
        return 1

    def fns(self):
        return [f for f, _ in self.calls]


@pytest.fixture
def pw(monkeypatch):
    for k, v in {"PROXY_LANE": "public", "PUBLIC_CLUSTER": "lavcca-dev", "PUBLIC_TASK_FAMILY": "lavcca-worker",
                 "SANDBOX_TASK_ROLES": json.dumps({"jihu": f"arn:aws:iam::111122223333:role/{SANDBOX_ROLE}"}),
                 "SANDBOX_CLUSTER": "lavcca-sandbox", "SANDBOX_TASK_FAMILY": "lavcca-sandbox-worker",
                 "LLM_PRICES_PER_1M": json.dumps(PRICES), "OUTPUT_BUCKET": "lake", "LLM_PROXY_SECRET_ARN": "arn:secret"}.items():
        monkeypatch.setenv(k, v)
    ecs, db, gem = PubECS(), AnyDb(), FakeGemini()
    monkeypatch.setattr(llm_proxy, "_clients", {"ecs": ecs, "db": db, "secret": (float("inf"), {"gemini_api_key": "PROXY-KEY"}),
                                                "token_key": (float("inf"), KEY)})
    monkeypatch.setattr(llm_proxy, "_owner_cache", {})
    monkeypatch.setattr(llm_proxy, "_count_calls", {})
    monkeypatch.setattr(llm_proxy, "_open", gem)
    return ecs, db, gem


def pev(path="/v1beta/models/gemini-3.8-flash:generateContent", body=None, method="POST", query="", role=PUBLIC_ROLE,
        principal="public", headers=None):
    h = {"x-lavcca-job-token": jobtoken.mint(KEY, JOB, PATT, principal, ttl=600), "x-lavcca-call-id": CALL,
         "content-type": "application/json", **(headers or {})}
    raw = json.dumps({"contents": [{"role": "user", "parts": [{"text": "hi"}]}]} if body is None else body)
    return {"requestContext": {"http": {"method": method}, "authorizer": {"iam": {
        "userArn": f"arn:aws:sts::111122223333:assumed-role/{role}/{TASK}"}}},
        "rawPath": path, "rawQueryString": query, "headers": h, "body": raw, "isBase64Encoded": False}


JOBQ = f"id=eq.{JOB}&status=eq.running&attempt_id=eq.{PATT}"


# ── Proxy ──────────────────────────────────────────────────────────
def test_public_generate_uses_only_public_functions(pw):
    ecs, db, gem = pw
    r = llm_proxy.handler(pev(headers={"x-lavcca-stage": "risk"}))
    assert r["statusCode"] == 200, r
    assert db.fns() == ["lavcca_public_authorize", "lavcca_public_llm_gate", "lavcca_public_llm_record"]
    assert db.calls[1][1][:3] == (JOB, PATT, CALL) and db.calls[1][1][5] == "risk"   # 단계 기록
    assert ecs.clusters == ["lavcca-dev"] and len(gem.generated()) == 1


@pytest.mark.parametrize("hdr", [{"x-lavcca-lane": "sandbox"}, {"x-lavcca-stage": "sandbox"}])
def test_request_cannot_choose_lane(pw, hdr):
    _, db, _ = pw
    assert llm_proxy.handler(pev(headers=hdr))["statusCode"] == 200
    assert all(f.startswith("lavcca_public_") for f in db.fns())


def test_sandbox_task_rejected_by_public_proxy(pw):
    _, db, gem = pw
    r = llm_proxy.handler(pev(role=SANDBOX_ROLE, principal="jihu"))
    assert r["statusCode"] == 403 and db.calls == [] and gem.reqs == []


def test_public_token_principal_must_be_public(pw):
    _, db, _ = pw
    assert llm_proxy.handler(pev(principal="jihu"))["statusCode"] == 403 and db.calls == []


def test_public_task_from_other_cluster_rejected(pw):
    ecs, db, _ = pw
    ecs.task["taskArn"] = ecs.task["taskArn"].replace("/lavcca-dev/", "/lavcca-sandbox/")
    assert llm_proxy.handler(pev())["statusCode"] == 403 and db.calls == []


def test_public_role_rejected_by_sandbox_proxy(pw, monkeypatch):
    _, db, _ = pw
    monkeypatch.setenv("PROXY_LANE", "sandbox")
    assert llm_proxy.handler(pev())["statusCode"] == 403 and db.calls == []


@pytest.mark.parametrize("lane", ["", "both", "PUBLIC"])
def test_unknown_lane_denies_everything(pw, monkeypatch, lane):
    _, db, _ = pw
    monkeypatch.setenv("PROXY_LANE", lane)
    assert llm_proxy.handler(pev())["statusCode"] == 403 and db.calls == []


def test_public_role_setting_must_be_worker_role(pw, monkeypatch):
    _, db, _ = pw
    monkeypatch.setenv("PUBLIC_TASK_ROLE", "LavccaAdminRole")
    assert llm_proxy.handler(pev(role="LavccaAdminRole"))["statusCode"] == 403 and db.calls == []


def test_public_job_update_prefix_and_function(pw):
    _, db, _ = pw
    ok = {"status": "ok", "report_prefix": f"s3://lake/ai-output/{JOB}/attempts/{PATT}/"}
    r = llm_proxy.handler(pev(path="/rest/v1/jobs", method="PATCH", query=JOBQ, body=ok))
    assert r["statusCode"] == 204 and db.fns() == ["lavcca_public_job_update"]
    bad = {"report_prefix": f"s3://lake/sandbox-output/public/{JOB}/attempts/{PATT}/"}
    assert llm_proxy.handler(pev(path="/rest/v1/jobs", method="PATCH", query=JOBQ, body=bad))["statusCode"] == 400
    assert len(db.calls) == 1


def test_public_steps_and_video_sec(pw):
    _, db, _ = pw
    r = llm_proxy.handler(pev(path="/rest/v1/job_steps", body=[{"job_id": JOB, "name": "probe", "sec": 1.0}]))
    assert r["statusCode"] == 201 and db.fns() == ["lavcca_public_add_steps"]
    r = llm_proxy.handler(pev(path="/rest/v1/jobs", method="PATCH", query=JOBQ, body={"video_sec": 57}))
    assert r["statusCode"] == 204 and db.fns() == ["lavcca_public_add_steps"]   # 공용은 길이 보고로 DB 를 부르지 않는다


# ── dispatcher ─────────────────────────────────────────────────────
def test_public_proxy_off_by_default_no_signer(env, monkeypatch):
    ecs, _ = _world("public", {"j1": _job("public")}, monkeypatch)
    monkeypatch.delenv("PUBLIC_LLM_PROXY", raising=False)
    dispatcher.dispatch(_sqs_event(MSG))
    assert [o["name"] for o in ecs.runs[0]["overrides"]["containerOverrides"]] == ["worker"]


def test_public_proxy_on_mints_public_token_for_this_attempt(env, monkeypatch):
    ecs, sb = _world("public", {"j1": _job("public")}, monkeypatch)
    monkeypatch.setenv("PUBLIC_LLM_PROXY", "true")
    dispatcher.dispatch(_sqs_event(MSG))
    ov = ecs.runs[0]["overrides"]
    worker, signer = ov["containerOverrides"]
    assert "taskRoleArn" not in ov and "environment" not in worker and signer["name"] == "signer"
    c = jobtoken.verify(KEY, signer["environment"][0]["value"])
    assert (c["j"], c["a"], c["p"]) == ("j1", sb.jobs["j1"]["attempt_id"], "public")


def test_sandbox_dispatch_unaffected_by_public_switch(env, monkeypatch):
    from test_sandbox_lane import SMSG
    ecs, sb = _world("sandbox", {"j1": _job("sandbox")}, monkeypatch)
    monkeypatch.setenv("PUBLIC_LLM_PROXY", "true")
    dispatcher.dispatch(_sqs_event(SMSG))
    c = jobtoken.verify(KEY, ecs.runs[0]["overrides"]["containerOverrides"][1]["environment"][0]["value"])
    assert c["p"] == "jihu"


class SettleSupa:
    def __init__(self, base):
        self.base, self.rpcs = base, []

    def __getattr__(self, n):
        return getattr(self.base, n)

    def rpc(self, fn, args):
        self.rpcs.append(fn)
        if fn in ("lavcca_public_settle", "lavcca_budget_settle"):
            return {"ok": True, "code": "SETTLED", "settled_usd": 0.01}
        return self.base.rpc(fn, args)


@pytest.mark.parametrize("signer,fn", [(True, "lavcca_public_settle"), (False, "lavcca_budget_settle")])
def test_public_settle_follows_how_attempt_was_launched(env, monkeypatch, signer, fn):
    _, sb = _world("public", {"j1": _job("public", status="running", attempt_id=ATT)}, monkeypatch)
    s = SettleSupa(sb)
    dispatcher._clients["supa"] = s
    monkeypatch.setenv("PUBLIC_LLM_PROXY", "false" if signer else "true")   # 스위치가 아니라 그 시도가 뜬 방식으로 정한다
    ev = _stopped(0)
    if signer:
        ev["detail"]["overrides"]["containerOverrides"].append({"name": "signer", "environment": []})
    assert dispatcher.task_stopped(ev)["settle"]["code"] == "SETTLED"
    assert fn in s.rpcs and ({"lavcca_public_settle", "lavcca_budget_settle"} - {fn}).isdisjoint(s.rpcs)
