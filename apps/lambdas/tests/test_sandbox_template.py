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
    assert p["SANDBOX_TASK_ROLE_NAME"] == T["TaskRole"]["Properties"]["RoleName"]
    assert p["SANDBOX_CLUSTER"] == d["CLUSTER"] == T["Cluster"]["Properties"]["ClusterName"]
    assert p["SANDBOX_TASK_FAMILY"] == d["TASK_DEFINITION"] == T["TaskDefinition"]["Properties"]["Family"]
    assert p["SANDBOX_OUTPUT_PREFIX"] == d["OUTPUT_PREFIX"]   # Proxy 가 받는 report_prefix 와 워커가 쓰는 폴더가 같다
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



def test_worker_waits_for_healthy_signer():
    """P3-6 D5: signer health check(/healthz) + worker dependsOn HEALTHY."""
    c = {x["Name"]: x for x in T["TaskDefinition"]["Properties"]["ContainerDefinitions"]}
    hc = c["signer"]["HealthCheck"]
    assert "http://127.0.0.1:8787/healthz" in " ".join(hc["Command"]) and hc["Command"][0] == "CMD"
    assert c["worker"]["DependsOn"] == [{"ContainerName": "signer", "Condition": "HEALTHY"}]
    assert c["signer"]["Essential"] is False and c["worker"]["Essential"] is True
