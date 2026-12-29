"""
AI-06 배포 템플릿(공용 LLM Proxy). 꺼짐(기본) = 지금 main 템플릿과 자원·속성이 같다(조건을 풀어 비교),
켜짐 = 태스크에 진짜 Gemini·service_role 키가 없고 signer·Proxy 가 Sandbox 와 같은 방식으로 붙는다.
"""
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
CF = ROOT / "infra/aws/cloudformation"


class _Cfn(yaml.SafeLoader):
    pass


def _tag(loader, suffix, node):
    v = (loader.construct_scalar(node) if isinstance(node, yaml.ScalarNode)
         else loader.construct_sequence(node, deep=True) if isinstance(node, yaml.SequenceNode)
         else loader.construct_mapping(node, deep=True))
    return {("Ref" if suffix == "Ref" else f"Fn::{suffix}"): v}


_Cfn.add_multi_constructor("!", _tag)
DROP = object()


def resolve(x, on: dict):
    """Fn::If 를 조건 값으로 풀고 AWS::NoValue 를 지운다(다른 함수는 그대로)."""
    if isinstance(x, dict):
        if set(x) == {"Fn::If"}:
            c, a, b = x["Fn::If"]
            return resolve(a if on[c] else b, on)
        if x == {"Ref": "AWS::NoValue"}:
            return DROP
        out = {k: resolve(v, on) for k, v in x.items()}
        return {k: v for k, v in out.items() if v is not DROP}
    if isinstance(x, list):
        return [v for v in (resolve(i, on) for i in x) if v is not DROP]
    return x


def rendered(text: str, on: dict) -> dict:
    t = yaml.load(text, Loader=_Cfn)
    res = {k: v for k, v in t["Resources"].items() if on.get(v.get("Condition"), True)}
    return {k: resolve({kk: vv for kk, vv in v.items() if kk != "Condition"}, on) for k, v in res.items()}


def main_text(name: str) -> str | None:
    r = subprocess.run(["git", "-C", str(ROOT), "show", f"origin/main:infra/aws/cloudformation/{name}"], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else None


def _now(name):
    return (CF / name).read_text(encoding="utf-8")


def test_worker_default_off_equals_main():
    old = main_text("lavcca-worker-dev.yaml")
    if old is None:
        import pytest
        pytest.skip("origin/main 없음")
    off = {"CreateOidc": False, "UseDigest": True, "ProxyOn": False, "HasPrices": False, "VisionProxyOn": False, "SingleSend": False}   # 병합 뒤에는 main 에도 두 조건이 있다
    new, was = rendered(_now("lavcca-worker-dev.yaml"), off), rendered(old, off)
    for r in (new, was):   # PM 89차: 유료 AWS 전사는 항상 꺼짐·권한 없음 — 승인된 차이라 병합 전후 모두 이 비교에서 뺀다
        doc = r["WorkerTaskRole"]["Properties"]["Policies"][0]["PolicyDocument"]
        doc["Statement"] = [s for s in doc["Statement"] if not str(s.get("Sid")).startswith("TranscribeFallback")]
        env = r["WorkerTaskDefinition"]["Properties"]["ContainerDefinitions"][-1]
        env["Environment"] = [e for e in env["Environment"] if e["Name"] not in ("TRANSCRIBE_FALLBACK", "AWS_TRANSCRIBE_S3")]
    assert new == was


def test_paid_aws_transcribe_is_off_and_not_permitted_in_any_setup():
    t = _now("lavcca-worker-dev.yaml")
    assert "transcribe:" not in t and "AWS_TRANSCRIBE_S3" not in t
    for send in (True, False):
        for proxy in (True, False):
            r = rendered(t, {"CreateOidc": False, "UseDigest": True, "ProxyOn": proxy, "HasPrices": False, "VisionProxyOn": False, "SingleSend": send})
            env = {e["Name"]: e["Value"] for e in r["WorkerTaskDefinition"]["Properties"]["ContainerDefinitions"][-1]["Environment"]}
            assert env["TRANSCRIBE_FALLBACK"] == "off"


def test_api_default_off_equals_main():
    old = main_text("lavcca-api-dev.yaml")
    if old is None:
        import pytest
        pytest.skip("origin/main 없음")
    off = {"QueueMappingOn": True, "HasSandbox": True, "HasCors": False, "RedriveOn": False, "PublicProxyOn": False,
           "CustomerCancelOn": False, "CustomerWorkerLimitOn": False, "CreateIdempotencyOn": False, "DailyFaultExemptOn": False}   # 고객 취소 경로는 기본 닫힘 — 꺼진 상태가 main 과 같아야 한다
    new, was = rendered(_now("lavcca-api-dev.yaml"), off), rendered(old, off)
    for r in (new, was):
        r.pop("RouteMe", None)   # 고객 경로 GET /me(PM 58차)는 공용 Proxy 와 무관한 추가 — 병합 전후 모두 이 비교에서 뺀다
    assert new == was


def test_worker_on_has_no_real_llm_or_service_keys():
    r = rendered(_now("lavcca-worker-dev.yaml"), {"CreateOidc": False, "UseDigest": True, "ProxyOn": True, "HasPrices": False,
                                                   "VisionProxyOn": False, "SingleSend": False})
    signer, worker = r["WorkerTaskDefinition"]["Properties"]["ContainerDefinitions"]
    assert signer["Name"] == "signer" and signer["EntryPoint"] == ["python", "sandbox_signer.py"] and "Secrets" not in signer
    assert worker["DependsOn"] == [{"ContainerName": "signer", "Condition": "HEALTHY"}]
    secrets = {s["Name"] for s in worker["Secrets"]}
    assert secrets == {"GOOGLE_API_KEY", "YOUTUBE_API_KEY"}            # Gemini·service_role·SUPABASE_URL 진짜 값 없음
    env = {e["Name"]: e["Value"] for e in worker["Environment"]}
    assert env["GOOGLE_GEMINI_BASE_URL"] == env["SUPABASE_URL"] == "http://127.0.0.1:8787"
    assert env["GEMINI_API_KEY"] == env["SUPABASE_SERVICE_ROLE_KEY"] == "public-proxy-dummy"
    fn = r["PublicProxyFunction"]["Properties"]
    v = fn["Environment"]["Variables"]
    assert v["PROXY_LANE"] == "public" and v["PUBLIC_TASK_FAMILY"] == "lavcca-worker" and "SANDBOX_TASK_ROLES" not in v
    assert v["JOB_TOKEN_SECRET_ARN"] == {"Ref": "PublicJobTokenSecret"} and fn["FunctionName"] == "lavcca-dev-public-llm-proxy"
    stmts = r["PublicProxyRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
    assert {s["Sid"] for s in stmts} == {"OwnSecrets", "CheckCallerTask", "Logs"}
    assert "task/lavcca-dev/" in stmts[1]["Resource"]["Fn::Sub"]
    perms = [r[k]["Properties"] for k in ("PublicProxyUrlPermission", "PublicProxyViaUrlPermission")]
    assert all(p["Principal"] == {"Fn::GetAtt": "WorkerTaskRole.Arn"} for p in perms)
    task_sids = [s["Sid"] for s in r["WorkerTaskRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]]
    assert {"CallPublicProxyUrl", "CallPublicProxyOnlyViaUrl"} <= set(task_sids)


def test_vision_proxy_on_leaves_no_google_key_in_task():
    r = rendered(_now("lavcca-worker-dev.yaml"), {"CreateOidc": False, "UseDigest": True, "ProxyOn": True, "HasPrices": False,
                                                   "VisionProxyOn": True, "SingleSend": False})
    worker = r["WorkerTaskDefinition"]["Properties"]["ContainerDefinitions"][1]
    env = {e["Name"]: e["Value"] for e in worker["Environment"]}
    assert {s["Name"] for s in worker["Secrets"]} == {"YOUTUBE_API_KEY"}
    assert env["GOOGLE_API_KEY"] == "public-proxy-dummy" and env["VISION_API_URL"] == "http://127.0.0.1:8787/v1/images:annotate" and env["VISION_TIMEOUT_SEC"] == "900"
    t = yaml.load(_now("lavcca-worker-dev.yaml"), Loader=_Cfn)
    assert t["Parameters"]["PublicVisionProxy"]["Default"] == "false"
    assert t["Rules"]["VisionNeedsProxy"]["Assertions"][0]["Assert"] == {"Fn::Equals": [{"Ref": "PublicLlmProxy"}, "true"]}


def test_worker_on_requires_inputs_by_rule():
    t = yaml.load(_now("lavcca-worker-dev.yaml"), Loader=_Cfn)
    asserts = t["Rules"]["PublicProxyInputs"]["Assertions"]
    named = {a["Assert"]["Fn::Not"][0]["Fn::Equals"][0]["Ref"] for a in asserts if "Fn::Not" in a["Assert"]}
    assert named == {"ProxyCodeKey", "PublicProxySecretArn", "LlmPricesPer1M", "ImageDigest"}


def test_api_on_dispatcher_gets_token_secret_only():
    base = {"QueueMappingOn": True, "HasSandbox": True, "HasCors": False, "RedriveOn": False, "PublicProxyOn": True, "CustomerWorkerLimitOn": True,
            "CreateIdempotencyOn": True, "DailyFaultExemptOn": True}
    r = rendered(_now("lavcca-api-dev.yaml"), base)
    v = r["DispatcherFunction"]["Properties"]["Environment"]["Variables"]
    assert v["PUBLIC_LLM_PROXY"] == "true" and v["SIGNER_CONTAINER_NAME"] == "signer"
    assert v["CUSTOMER_WORKER_LIMIT_ENABLED"] == "true"
    a = r["ApiFunction"]["Properties"]["Environment"]["Variables"]
    assert (a["CREATE_IDEMPOTENCY_ENABLED"], a["DAILY_FAULT_EXEMPT_MAX"]) == ("true", {"Ref": "DailyFaultExemptMax"})
    p = yaml.load(_now("lavcca-api-dev.yaml"), Loader=_Cfn)["Parameters"]
    assert (p["CreateIdempotencyEnabled"]["Default"], p["DailyFaultExemptMax"]["Default"]) == ("false", "")   # 켜는 것은 PM 승인
    assert v["JOB_TOKEN_SECRET_ARN"] == {"Ref": "PublicJobTokenSecretArn"}
    sids = {s["Sid"]: s for s in r["DispatcherRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]}
    assert sids["PublicJobTokenKey"]["Resource"] == {"Ref": "PublicJobTokenSecretArn"}
    for k in ("TaskStoppedFunction", "ReconcilerFunction"):   # 정산·정리 함수는 토큰 키를 모른다
        assert "JOB_TOKEN_SECRET_ARN" not in r[k]["Properties"]["Environment"]["Variables"]


def _allowed(**given):
    """CloudFormation Rules 를 그대로 계산: 거부 사유 목록(빈 목록 = 변경 세트 통과)."""
    t = yaml.load(_now("lavcca-worker-dev.yaml"), Loader=_Cfn)
    v = {k: str(p.get("Default", "")) for k, p in t["Parameters"].items()} | given

    def ev(x):
        if not isinstance(x, dict):
            return x
        (k, a), = x.items()
        a = [ev(i) for i in a] if isinstance(a, list) else a
        return {"Ref": lambda: v[a], "Fn::Equals": lambda: a[0] == a[1], "Fn::Not": lambda: not a[0], "Fn::And": lambda: all(a),
                "Fn::Or": lambda: any(a), "Fn::Contains": lambda: a[1] in a[0]}[k]()
    return [s["AssertDescription"] for r in t["Rules"].values() if ev(r.get("RuleCondition", True)) for s in r["Assertions"] if not ev(s["Assert"])]


def test_turning_the_proxy_on_without_cost_protection_is_refused():
    """값을 빠뜨리거나 잘못 넣으면 배포 전에(변경 세트에서) 거부된다."""
    good = {"PublicLlmProxy": "true", "LlmSingleSend": "true", "ProxyCodeKey": "k", "LlmPricesPer1M": "{}", "ImageDigest": "sha256:a",
            "PublicProxySecretArn": "arn:aws:secretsmanager:ap-northeast-2:111122223333:secret:x"}
    assert _allowed() == [] and _allowed(**good) == []
    for k in ("LlmSingleSend", "ProxyCodeKey", "LlmPricesPer1M", "ImageDigest", "PublicProxySecretArn"):
        assert len(_allowed(**{x: y for x, y in good.items() if x != k})) == 1, k
    assert len(_allowed(**good, LlmOutputReserveFactor="1")) == len(_allowed(**good, LlmOutputReserveFactor="1.5")) == 1
    p = yaml.load(_now("lavcca-worker-dev.yaml"), Loader=_Cfn)["Parameters"]["LlmMaxOutputTokens"]
    assert p["MaxValue"] == p["Default"] == 16384


def test_single_send_changes_only_three_engine_settings():
    """켜면 같은 요청을 한 번만 보내게 하는 환경값과 동시 요청 2개 제한, 모두 3개만 바뀐다(이미지·권한·다른 설정은 그대로)."""
    on = {"CreateOidc": False, "UseDigest": True, "ProxyOn": False, "HasPrices": False, "VisionProxyOn": False}
    a, b = (rendered(_now("lavcca-worker-dev.yaml"), {**on, "SingleSend": x}) for x in (False, True))
    env = [{e["Name"]: e["Value"] for t in r.values() if t["Type"] == "AWS::ECS::TaskDefinition"
            for e in t["Properties"]["ContainerDefinitions"][-1].pop("Environment")} for r in (a, b)]
    assert a == b
    assert {k: v for k, v in env[1].items() if env[0].get(k) != v} == {
        "GEMINI_RETRIES": "1", "GEN_MODEL_FALLBACK": "models/gemini-3.8-flash",
        "LLM_MAX_CONCURRENCY": "2"}
    assert set(env[0]) <= set(env[1])
