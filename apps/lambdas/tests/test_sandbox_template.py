"""
P3-3: lavcca-sandbox-dev.yaml 구조 확인(배포 없이). 코드가 읽는 환경변수가 템플릿에 있고 이름이 서로 맞는지,
그리고 네트워크·권한의 약속(IPv6 없음, 443 만, 태스크에 비밀 없음, 태스크 역할 Deny)이 템플릿에 그대로 있는지.
"""
import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")
ROOT = Path(__file__).resolve().parents[3]
SRC = (ROOT / "infra/aws/cloudformation/lavcca-sandbox-dev.yaml").read_text(encoding="utf-8")


class _Loader(yaml.SafeLoader):
    pass


def _tag(loader, suffix, node):   # !Ref·!Sub·!GetAtt… → {"!Ref": 값}
    v = (loader.construct_scalar(node) if isinstance(node, yaml.ScalarNode)
         else loader.construct_sequence(node) if isinstance(node, yaml.SequenceNode) else loader.construct_mapping(node))
    return {f"!{suffix}": v}


_Loader.add_multi_constructor("!", _tag)
T = yaml.load(SRC, Loader=_Loader)["Resources"]


def _vars(name):
    return T[name]["Properties"]["Environment"]["Variables"]


def _required_env(module):
    src = (ROOT / f"apps/lambdas/{module}.py").read_text(encoding="utf-8")
    return set(re.findall(r'_env\("([A-Z_0-9]+)"\)', src)) | set(re.findall(r"_env\('([A-Z_0-9]+)'\)", src))


def test_lane_is_sandbox_everywhere():
    for fn in ("DispatcherFunction", "TaskStoppedFunction", "ReconcilerFunction"):
        assert _vars(fn)["LANE"] == "sandbox"


def test_code_env_present():
    assert _required_env("llm_proxy") <= set(_vars("ProxyFunction"))
    assert {"CLUSTER", "TASK_DEFINITION", "SUBNETS", "SECURITY_GROUPS", "QUEUE_URL", "UPLOAD_BUCKET", "OUTPUT_BUCKET",
            "JOB_TOKEN_SECRET_ARN"} <= set(_vars("DispatcherFunction"))
    assert set(_vars("IpRangesFunction")) >= {"PREFIX_LIST_IDS"}


def test_names_agree():
    p, d = _vars("ProxyFunction"), _vars("DispatcherFunction")
    assert p["SANDBOX_TASK_ROLES"] == d["SANDBOX_TASK_ROLES"]   # Proxy 와 dispatcher 가 같은 principal → 역할 지도
    assert p["SANDBOX_CLUSTER"] == d["CLUSTER"] == T["Cluster"]["Properties"]["ClusterName"]
    assert p["SANDBOX_TASK_FAMILY"] == d["TASK_DEFINITION"] == T["TaskDefinition"]["Properties"]["Family"]
    assert p["SANDBOX_OUTPUT_ROOT"] == d["OUTPUT_PREFIX"]   # Proxy 가 받는 report_prefix 와 워커가 쓰는 폴더가 같다(+ <소유자>/)
    names = [c["Name"] for c in T["TaskDefinition"]["Properties"]["ContainerDefinitions"]]
    assert d["SIGNER_CONTAINER_NAME"] in names and "worker" in names


def test_task_has_no_secrets_and_talks_to_signer():
    for c in T["TaskDefinition"]["Properties"]["ContainerDefinitions"]:
        assert "Secrets" not in c
        env = {e["Name"]: e["Value"] for e in c.get("Environment", [])}
        for k, v in env.items():
            if k.endswith("_KEY"):
                assert v == "sandbox-dummy", k
    worker = next(c for c in T["TaskDefinition"]["Properties"]["ContainerDefinitions"] if c["Name"] == "worker")
    env = {e["Name"]: e["Value"] for e in worker["Environment"]}
    assert env["GOOGLE_GEMINI_BASE_URL"] == env["SUPABASE_URL"] == "http://127.0.0.1:8787"


def test_network_promises():
    assert not any(r["Type"] in ("AWS::EC2::VPCCidrBlock", "AWS::EC2::EgressOnlyInternetGateway") for r in T.values())
    assert not re.search(r"ipv6", str(T), re.I)   # 어떤 속성에도 IPv6 없음
    for sg in ("TaskSecurityGroupA", "TaskSecurityGroupB"):
        props = T[sg]["Properties"]
        assert "SecurityGroupIngress" not in props
        for r in props["SecurityGroupEgress"]:
            assert (r["IpProtocol"], r["FromPort"], r["ToPort"]) == ("tcp", 443, 443) and "CidrIp" not in r
    rules = T["DnsRules"]["Properties"]["FirewallRules"]
    assert [r["Action"] for r in sorted(rules, key=lambda r: r["Priority"])] == ["ALLOW", "BLOCK"]
    assert T["AllDomains"]["Properties"]["Domains"] == ["*"]
    assert not any("*" in str(d) for d in T["AllowedDomains"]["Properties"]["Domains"])   # 허용은 정확한 이름만
    assert T["Subnet"]["Properties"]["MapPublicIpOnLaunch"] is False


def test_task_role_denies_everything_else():
    st = {s["Sid"]: s for s in T["TaskRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]}
    assert st["DenyEverythingElse"]["Effect"] == "Deny" and st["DenyEverythingElse"]["Resource"] == "*"
    allowed = {a for s in st.values() if s["Effect"] == "Allow" for a in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])}
    assert allowed == set(st["DenyEverythingElse"]["NotAction"])
    assert "ProxyUrl" not in str(T.get("ProxyInvokePermission", ""))   # 리소스 정책 없음(동일 계정 신원 정책만)



def test_proxy_url_resource_policy_task_role_only():
    """P3-6 재시험 403: Function URL 호출 권한을 리소스 정책으로도 준다 — TaskRole·Proxy 함수·URL(AWS_IAM) 경유만.
    익명(*)·계정 전체·다른 함수·직접 호출(InvokedViaFunctionUrl 없음) 허용은 실패해야 한다."""
    perms = {k: v["Properties"] for k, v in T.items() if v["Type"] == "AWS::Lambda::Permission"
             and "Proxy" in str(v["Properties"].get("FunctionName"))}   # Proxy 함수에 붙는 권한은 이 둘뿐
    # 태스크 역할마다 두 문장(P3-6 2안: TaskRole + 조건부 PmTaskRole). 그 밖 Principal 은 없다
    assert sorted((p["Action"], p["Principal"]["!GetAtt"]) for p in perms.values()) == [
        ("lambda:InvokeFunction", "PmTaskRole.Arn"), ("lambda:InvokeFunction", "TaskRole.Arn"),
        ("lambda:InvokeFunctionUrl", "PmTaskRole.Arn"), ("lambda:InvokeFunctionUrl", "TaskRole.Arn")], perms
    for k, p in perms.items():
        assert p["FunctionName"] == {"!GetAtt": "ProxyFunction.Arn"}
        assert (T[k].get("Condition") == "HasPm") == (p["Principal"] == {"!GetAtt": "PmTaskRole.Arn"})
        assert not ({"SourceAccount", "SourceArn", "PrincipalOrgID", "EventSourceToken"} & set(p))
    by = {p["Action"]: p for p in perms.values() if p["Principal"] == {"!GetAtt": "TaskRole.Arn"}}
    for p in perms.values():
        assert (p.get("FunctionUrlAuthType") == "AWS_IAM") if p["Action"] == "lambda:InvokeFunctionUrl" else p.get("InvokedViaFunctionUrl") is True
    assert by["lambda:InvokeFunctionUrl"].get("FunctionUrlAuthType") == "AWS_IAM"
    assert by["lambda:InvokeFunction"].get("InvokedViaFunctionUrl") is True
    assert T["ProxyUrl"]["Properties"]["AuthType"] == "AWS_IAM"


def test_task_role_identity_policy_unchanged_and_still_scoped():
    """리소스 정책을 더해도 태스크 역할 정책은 그대로 — Proxy 함수만, URL 키 조건 유지, 다른 함수 명시 거부."""
    st = {s["Sid"]: s for s in T["TaskRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]}
    assert st["CallProxyOnlyViaUrl"]["Condition"] == {"Bool": {"lambda:InvokedViaFunctionUrl": "true"}}
    assert st["CallProxyUrl"]["Condition"] == {"StringEquals": {"lambda:FunctionUrlAuthType": "AWS_IAM"}}
    proxy = [{"!GetAtt": "ProxyFunction.Arn"}, {"!Sub": "${ProxyFunction.Arn}:$LATEST"}]   # 비한정 ARN + $LATEST 만(R13 탐침, PM 4단계)
    assert st["DenyOtherFunctions"]["Effect"] == "Deny" and st["DenyOtherFunctions"]["NotResource"] == proxy
    assert st["CallProxyUrl"]["Resource"] == proxy and st["CallProxyOnlyViaUrl"]["Resource"] == proxy
    assert st["DenyEverythingElse"]["Resource"] == "*"   # 다른 함수·서비스 거부는 그대로


def test_worker_max_video_sec_15min():
    """P3-6 D: Sandbox 워커는 15분(900초)까지만 분석한다. 워커 상한(1800) 안의 정수여야 하고 signer 에는 없다."""
    cdefs = {c["Name"]: c for c in T["TaskDefinition"]["Properties"]["ContainerDefinitions"]}
    env = {e["Name"]: e["Value"] for e in cdefs["worker"]["Environment"]}
    assert env["MAX_VIDEO_SEC"] == "900" and 1 <= int(env["MAX_VIDEO_SEC"]) <= 1800
    assert "MAX_VIDEO_SEC" not in {e["Name"] for e in cdefs["signer"]["Environment"]}
