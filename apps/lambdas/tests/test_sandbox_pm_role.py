"""
P3-6 2안: PM 전용 태스크 역할. 사용자 간 격리 회귀 시험.
- dispatcher: 역할은 DB 작업 소유자(owner_principal)로만 고른다. 입력 키는 소유자 접두어여야 한다. 등록 안 된 principal 은 거부.
- Proxy: 호출 역할의 principal = 토큰 principal. 결과 경로는 소유자 접두어.
- 템플릿: PmTaskRole = TaskRole 과 같은 문장(Deny·$LATEST 포함), 자기 접두어만. PassRole·URL 권한·S3 엔드포인트는 HasPm 조건부.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dispatcher  # noqa: E402
import jobtoken  # noqa: E402
import llm_proxy  # noqa: E402
from test_lambdas import MSG, _sqs_event, env  # noqa: F401,E402
from test_sandbox_lane import KEY, ROLE_JIHU, ROLE_PM, _job, _world  # noqa: E402
import test_llm_proxy as tp  # noqa: E402
from test_llm_proxy import ev, err, w  # noqa: E402,F401


def _msg(owner_prefix):
    return dict(MSG, input_key=f"internal/{owner_prefix}/j1/a.mp4")


# ── dispatcher ───────────────────────────────────────────────────
@pytest.mark.parametrize("owner,role", [("minkyu", ROLE_PM), ("jihu", ROLE_JIHU)])
def test_role_output_token_follow_db_owner(env, monkeypatch, owner, role):
    ecs, sb = _world("sandbox", {"j1": _job("sandbox", owner_principal=owner)}, monkeypatch)
    assert dispatcher.dispatch(_sqs_event(_msg(owner))) == {"batchItemFailures": []}
    o = ecs.runs[0]["overrides"]
    assert o["taskRoleArn"] == role
    cmd = o["containerOverrides"][0]["command"]
    assert cmd[cmd.index("--output-s3") + 1].startswith(f"s3://out-bucket/sandbox-output/{owner}/j1/attempts/") or \
        f"/sandbox-output/{owner}/j1/attempts/" in cmd[cmd.index("--output-s3") + 1]
    assert cmd[cmd.index("--input") + 1].endswith(f"/internal/{owner}/j1/a.mp4")
    assert jobtoken.verify(KEY, o["containerOverrides"][1]["environment"][0]["value"])["p"] == owner


@pytest.mark.parametrize("owner,key_owner", [("minkyu", "jihu"), ("jihu", "minkyu")])
def test_input_under_other_users_prefix_is_refused(env, monkeypatch, owner, key_owner):
    ecs, _ = _world("sandbox", {"j1": _job("sandbox", owner_principal=owner)}, monkeypatch)
    r = dispatcher.dispatch(_sqs_event(_msg(key_owner)))
    assert ecs.runs == [] and r["batchItemFailures"]


def test_unregistered_principal_is_refused(env, monkeypatch):
    ecs, _ = _world("sandbox", {"j1": _job("sandbox", owner_principal="gyuntak")}, monkeypatch)
    assert dispatcher.dispatch(_sqs_event(_msg("gyuntak")))["batchItemFailures"] and ecs.runs == []
    ecs, _ = _world("sandbox", {"j1": _job("sandbox", owner_principal="gyuntak")}, monkeypatch)
    assert dispatcher.dispatch(_sqs_event(_msg("jihu")))["batchItemFailures"] and ecs.runs == []


def test_message_cannot_choose_role_or_principal(env, monkeypatch):
    ecs, _ = _world("sandbox", {"j1": _job("sandbox", owner_principal="jihu")}, monkeypatch)
    m = dict(_msg("jihu"), task_role_arn=ROLE_PM, principal="minkyu", owner_principal="minkyu")
    dispatcher.dispatch(_sqs_event(m))
    for run in ecs.runs:   # 계약 위반(추가 필드)으로 거부되거나, 실행돼도 DB 소유자 역할
        assert run["overrides"]["taskRoleArn"] == ROLE_JIHU


@pytest.mark.parametrize("roles", ["", "not json", "[]", json.dumps({"jihu": "arn:aws:iam::111122223333:role/Admin"}),
                                   json.dumps({"jihu": "arn:aws:iam::111122223333:role/LavccaSandboxTaskRole/x"}),
                                   json.dumps({"Jihu": ROLE_JIHU})])
def test_bad_role_map_runs_nothing(env, monkeypatch, roles):
    ecs, _ = _world("sandbox", {"j1": _job("sandbox", owner_principal="jihu")}, monkeypatch)
    monkeypatch.setenv("SANDBOX_TASK_ROLES", roles)
    assert dispatcher.dispatch(_sqs_event(_msg("jihu")))["batchItemFailures"] and ecs.runs == []


def test_public_lane_unchanged(env, monkeypatch):
    ecs, _ = _world("public", {"j1": _job("public")}, monkeypatch)
    dispatcher.dispatch(_sqs_event(MSG))
    assert "taskRoleArn" not in ecs.runs[0]["overrides"]


# ── Proxy ────────────────────────────────────────────────────────
PM_ROLE_NAME = "LavccaSandboxTaskRolePm"


@pytest.fixture
def two(w, monkeypatch):
    monkeypatch.setenv("SANDBOX_TASK_ROLES", json.dumps({"jihu": f"arn:aws:iam::111122223333:role/{tp.ROLE}",
                                                         "minkyu": f"arn:aws:iam::111122223333:role/{PM_ROLE_NAME}"}))
    return w


def _pm_arn(role=PM_ROLE_NAME):
    return f"arn:aws:sts::111122223333:assumed-role/{role}/{tp.TASK}"


def test_pm_role_with_pm_token_ok(two):
    assert llm_proxy.handler(ev(arn=_pm_arn(), token=jobtoken.mint(tp.KEY, tp.JOB, tp.ATT, "minkyu")))["statusCode"] == 200


@pytest.mark.parametrize("arn,p", [(_pm_arn(), "jihu"), (f"arn:aws:sts::111122223333:assumed-role/{tp.ROLE}/{tp.TASK}", "minkyu")])
def test_token_of_other_user_refused(two, arn, p):
    r = llm_proxy.handler(ev(arn=arn, token=jobtoken.mint(tp.KEY, tp.JOB, tp.ATT, p)))
    assert r["statusCode"] == 403 and err(r) == "OWNERSHIP" and not two.sb.rpcs and not two.gem.reqs


@pytest.mark.parametrize("role", ["LavccaSandboxTaskRoleX", "LavccaSandboxTaskRolepm", "Admin"])
def test_unregistered_role_refused(two, role):
    r = llm_proxy.handler(ev(arn=_pm_arn(role), token=jobtoken.mint(tp.KEY, tp.JOB, tp.ATT, "minkyu")))
    assert r["statusCode"] == 403 and two.ecs.calls == 0


@pytest.mark.parametrize("roles", ["", "{bad", json.dumps({"minkyu": "arn:aws:iam::111122223333:role/Admin"})])
def test_bad_role_map_denies_everyone(w, monkeypatch, roles):
    monkeypatch.setenv("SANDBOX_TASK_ROLES", roles)
    assert llm_proxy.handler(ev())["statusCode"] == 403 and w.ecs.calls == 0


def test_pm_report_prefix_is_pm_folder_only(two):
    tok = jobtoken.mint(tp.KEY, tp.JOB, tp.ATT, "minkyu")
    body = {"status": "ok", "finished_at": "2026-12-08T00:00:00Z", "error": None, "llm_cost_usd": 0.01}
    bad = llm_proxy.handler(ev("/rest/v1/jobs", method="PATCH", query=tp.Q, arn=_pm_arn(), token=tok,
                               body=dict(body, report_prefix=tp.PREFIX)))          # 이지후 폴더
    assert bad["statusCode"] == 400 and not two.sb.updates
    ok = llm_proxy.handler(ev("/rest/v1/jobs", method="PATCH", query=tp.Q, arn=_pm_arn(), token=tok,
                              body=dict(body, report_prefix=tp.PREFIX.replace("/jihu/", "/minkyu/"))))
    assert ok["statusCode"] == 204


# ── 템플릿 ───────────────────────────────────────────────────────
yaml = pytest.importorskip("yaml")
from test_sandbox_template import T  # noqa: E402


def _stmts(role):
    return T[role]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]


def test_pm_role_same_statements_own_prefixes_only():
    assert T["PmTaskRole"]["Condition"] == "HasPm"
    assert T["PmTaskRole"]["Properties"]["RoleName"] == "LavccaSandboxTaskRolePm"
    j, p = json.dumps(_stmts("TaskRole")), json.dumps(_stmts("PmTaskRole"))
    assert p == j.replace("${Principal}", "${PmPrincipal}")       # Deny·$LATEST·URL 조건 그대로, 접두어만 다르다
    assert "${Principal}" not in p and "${PmPrincipal}" not in j
    assert T["PmTaskRole"]["Properties"]["AssumeRolePolicyDocument"] == T["TaskRole"]["Properties"]["AssumeRolePolicyDocument"]


def test_passrole_only_sandbox_roles_to_ecs_tasks():
    s = next(x for x in T["DispatcherRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"] if x.get("Sid") == "PassSandboxRoles")
    assert s["Resource"] == [{"!GetAtt": "ExecutionRole.Arn"}, {"!GetAtt": "TaskRole.Arn"},
                             {"!If": ["HasPm", {"!GetAtt": "PmTaskRole.Arn"}, {"!Ref": "AWS::NoValue"}]}]
    assert s["Condition"] == {"StringEquals": {"iam:PassedToService": "ecs-tasks.amazonaws.com"}}


def test_s3_endpoint_adds_only_pm_prefixes():
    ep = next(v for v in T.values() if v["Type"] == "AWS::EC2::VPCEndpoint")
    res = next(x for x in ep["Properties"]["PolicyDocument"]["Statement"] if x["Sid"] == "OwnBucketsOnly")["Resource"]
    extra = [r for r in res if "!If" in r]
    assert len(res) == 4 and len(extra) == 2 and all(r["!If"][0] == "HasPm" and "${PmPrincipal}" in r["!If"][1]["!Sub"] for r in extra)


def test_pm_principal_default_empty_means_no_new_resources():
    src = (Path(__file__).resolve().parents[3] / "infra/aws/cloudformation/lavcca-sandbox-dev.yaml").read_text()
    raw = yaml.load(src, Loader=__import__("test_sandbox_template")._Loader)
    assert raw["Parameters"]["PmPrincipal"]["Default"] == ""
    assert {k for k, v in T.items() if v.get("Condition") == "HasPm"} == {"PmTaskRole", "ProxyUrlPermissionPm", "ProxyViaUrlPermissionPm"}


def test_non_sandbox_role_in_map_is_ignored(w, monkeypatch):
    """지도에 sandbox 태스크 역할이 아닌 역할(Admin 등)이 들어와도 그 역할의 세션은 거부."""
    monkeypatch.setenv("SANDBOX_TASK_ROLES", json.dumps({"minkyu": "arn:aws:iam::111122223333:role/Admin"}))
    r = llm_proxy.handler(ev(arn=_pm_arn("Admin"), token=jobtoken.mint(tp.KEY, tp.JOB, tp.ATT, "minkyu")))
    assert r["statusCode"] == 403 and w.ecs.calls == 0


def test_role_map_has_no_getatt_cycle():
    """TaskRole·PmTaskRole 정책이 ProxyFunction.Arn 을 참조한다 → Proxy 환경변수에서 역할 GetAtt 를 쓰면 순환(변경 세트 거부, 2026-12-09)."""
    for fn in ("ProxyFunction", "DispatcherFunction"):
        cond, with_pm, without_pm = T[fn]["Properties"]["Environment"]["Variables"]["SANDBOX_TASK_ROLES"]["!If"]
        assert cond == "HasPm"
        for sub in (with_pm["!Sub"], without_pm["!Sub"]):
            assert ".Arn}" not in sub and 'role/LavccaSandboxTaskRole"' in sub
        assert 'role/LavccaSandboxTaskRolePm"' in with_pm["!Sub"]
    assert T["TaskRole"]["Properties"]["RoleName"] == "LavccaSandboxTaskRole"
    assert T["PmTaskRole"]["Properties"]["RoleName"] == "LavccaSandboxTaskRolePm"
