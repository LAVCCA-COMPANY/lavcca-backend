"""infra/aws/tools/deploy_contract_check.py 시험(가짜 aws CLI — AWS 호출 없음)."""
import hashlib
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "infra/aws/tools"))

import deploy_contract_check as dcc   # noqa: E402

ACCOUNT, DIGEST, BODY = "123456789012", "sha256:" + "a" * 64, "Resources: {}  # 한글 주석\n"
SECRET_ARN = f"arn:aws:secretsmanager:ap-northeast-2:{ACCOUNT}:secret:proxy-SECRETVALUE"
STORED = re.sub(r"[^\x00-\x7f]", "?", BODY)   # CloudFormation 이 돌려주는 모양
CONTRACT = {
    "candidate": "beta", "approval": "PM 00차", "commits": {k: c * 40 for k, c in zip(("api", "worker", "engine", "proxy"), "abcd")},
    "environment": {"region": "ap-northeast-2", "account_sha256": hashlib.sha256(ACCOUNT.encode()).hexdigest()},
    "stacks": {"lavcca-worker-dev": {"template_sha256": hashlib.sha256(STORED.encode()).hexdigest(), "may_replace": ["WorkerTaskDefinition"], "unchecked": ["TaskCpu"],
                                     "parameters": {"LlmSingleSend": "true", "PublicLlmProxy": "true", "ImageDigest": DIGEST, "PublicProxySecretArn": "<set>"}}},
    "lambda_env": {"lavcca-worker-dev/ProxyFunction": {"LLM_MAX_OUTPUT_TOKENS": "16384", "RETRY_LATER_SINCE": None}},
    "task_definitions": {"lavcca-worker": {"container": "worker", "image_digest": DIGEST,
                                           "environment": {"LLM_MAX_CONCURRENCY": "2", "GEMINI_API_KEY": "public-proxy-dummy"}}},
    "db": {"18": "function:lavcca_public_llm_gate", "20": "column:jobs.idempotency_key", "25": "function:lavcca_ledger_check"},
}
PARAMS = {"LlmSingleSend": "true", "PublicLlmProxy": "true", "ImageDigest": DIGEST, "PublicProxySecretArn": SECRET_ARN, "TaskCpu": "4096"}


def world(**over):
    """가짜 AWS 의 상태. over 로 한 곳만 바꿔 거부 사례를 만든다."""
    w = {"account": ACCOUNT, "new": dict(PARAMS), "now": dict(PARAMS), "body": STORED, "status": "UPDATE_COMPLETE",
         "changes": [{"Action": "Modify", "LogicalResourceId": "WorkerTaskDefinition", "ResourceType": "AWS::ECS::TaskDefinition", "Replacement": "True"}],
         "lambda": {"LLM_MAX_OUTPUT_TOKENS": "16384", "OTHER_SECRET": "do-not-print"},
         "image": f"repo@{DIGEST}", "worker": {"LLM_MAX_CONCURRENCY": "2", "GEMINI_API_KEY": "public-proxy-dummy"}}
    w.update(over)
    return w


def run_with(w, argv, contract=CONTRACT, tmp=None):
    calls, lines = [], []
    kv = lambda d: [{"ParameterKey": k, "ParameterValue": v} for k, v in d.items()]

    def run(cmd, **_):
        calls.append(cmd[1:3])
        out = {"get-caller-identity": {"Account": w["account"]},
               "describe-change-set": {"ExecutionStatus": "AVAILABLE", "Parameters": kv(w["new"]), "Changes": [{"ResourceChange": c} for c in w["changes"]]},
               "get-template": {"TemplateBody": w["body"]},
               "describe-stacks": {"Stacks": [{"StackStatus": w["status"], "Parameters": kv(w["now"])}]},
               "describe-stack-resource": {"StackResourceDetail": {"PhysicalResourceId": "fn"}},
               "get-function-configuration": {"Environment": {"Variables": w["lambda"]}},
               "describe-task-definition": {"taskDefinition": {"containerDefinitions": [
                   {"name": "worker", "image": w["image"], "environment": [{"name": k, "value": v} for k, v in w["worker"].items()]}]}}}[cmd[2]]
        return SimpleNamespace(returncode=0, stdout=json.dumps(out), stderr="")

    path = tmp / "contract.json"
    path.write_text(json.dumps(contract), encoding="utf-8")
    code = dcc.main([str(path), *argv], run=run, out=lines.append)
    return code, "\n".join(lines), calls


CS = ["beta", "changeset", "lavcca-worker-dev", "cs1"]


def test_matching_change_set_and_deployment_pass(tmp_path):
    for argv in (CS, ["beta", "deployed"]):
        code, text, calls = run_with(world(), argv, tmp=tmp_path)
        assert code == 0 and "FAIL" not in text and "전부 일치" in text
        assert all(c[1].startswith(("describe-", "get-", "list-")) for c in calls)   # 조회만 한다
    (tmp_path / "lavcca-worker-dev.yaml").write_text(BODY, encoding="utf-8")       # 저장소의 원문(한글 포함)도 같은 해시
    assert run_with(world(), ["beta", "template", str(tmp_path)], tmp=tmp_path)[0] == 0


@pytest.mark.parametrize("contract, argv, account", [
    ({**CONTRACT, "approval": ""}, CS, ACCOUNT),            # 승인 기록 없는 계약(예시 파일 그대로)
    (CONTRACT, ["e2e", *CS[1:]], ACCOUNT),                  # 다른 후보의 계약
    (CONTRACT, CS, "999999999999"),                         # 다른 AWS 계정
    (CONTRACT, ["beta", "changeset", "lavcca-api-prod", "cs1"], ACCOUNT),   # 계약에 없는 스택
    ({**CONTRACT, "stacks": {}}, ["beta", "deployed"], ACCOUNT),             # 비교할 것이 없는 계약
    ({k: v for k, v in CONTRACT.items() if k != "task_definitions"}, ["beta", "deployed"], ACCOUNT),
    ({**CONTRACT, "db": {}}, ["beta", "deployed"], ACCOUNT),
    ({**CONTRACT, "commits": {**CONTRACT["commits"], "engine": "69c8a55"}}, CS, ACCOUNT),   # 줄인 커밋
    ({**CONTRACT, "stacks": {"lavcca-worker-dev": {**CONTRACT["stacks"]["lavcca-worker-dev"], "parameters": {"PublicLlmProxy": "true", "ProxyCodeKey": "lambdas/" + "e" * 40 + ".zip"}}}}, CS, ACCOUNT),   # commits 에 없는 커밋의 코드
])
def test_wrong_contract_candidate_account_or_stack_stops_before_checking(tmp_path, contract, argv, account):
    with pytest.raises(SystemExit) as e:
        run_with(world(account=account), argv, contract=contract, tmp=tmp_path)
    assert "중단" in str(e.value) and ACCOUNT not in str(e.value)


@pytest.mark.parametrize("over, failed", [
    ({"new": {**PARAMS, "LlmSingleSend": "false"}}, "LlmSingleSend"),                      # 값 누락(기본값 false 로 들어감)
    ({"new": {k: v for k, v in PARAMS.items() if k != "PublicLlmProxy"}}, "PublicLlmProxy"),   # Proxy 없이
    ({"new": {**PARAMS, "ImageDigest": ""}}, "ImageDigest"),                               # digest 없음
    ({"new": {**PARAMS, "PublicProxySecretArn": ""}}, "PublicProxySecretArn"),
    ({"new": {**PARAMS, "TaskCpu": "8192"}}, "지금 값 그대로"),
    ({"new": {**PARAMS, "NewGuard": "false"}}, "계약에 없는 입력값 이름"),   # 템플릿이 새로 추가한 입력값을 계약이 모른다
    ({"new": PARAMS, "now": {k: v for k, v in PARAMS.items() if k != "TaskCpu"}}, "지금 값 그대로"),
    ({"body": STORED + "# changed\n"}, "템플릿"),
    ({"changes": [{"Action": "Remove", "LogicalResourceId": "JobsQueue", "ResourceType": "AWS::SQS::Queue"}]}, "삭제·교체"),
])
def test_change_set_that_differs_from_the_contract_fails(tmp_path, over, failed):
    code, text, _ = run_with(world(**over), CS, tmp=tmp_path)
    assert code == 1 and [l for l in text.splitlines() if l.startswith("FAIL") and failed in l]
    assert ACCOUNT not in text and "SECRETVALUE" not in text


@pytest.mark.parametrize("over, failed", [
    ({"worker": {"GEMINI_API_KEY": "public-proxy-dummy"}}, "LLM_MAX_CONCURRENCY"),
    ({"image": "repo@sha256:" + "b" * 64}, "이미지 digest"),
    ({"lambda": {"LLM_MAX_OUTPUT_TOKENS": "65536"}}, "LLM_MAX_OUTPUT_TOKENS"),
    ({"lambda": {"LLM_MAX_OUTPUT_TOKENS": "16384", "RETRY_LATER_SINCE": "2026-12-01"}}, "RETRY_LATER_SINCE"),   # 없어야 하는 값
    ({"now": {**PARAMS, "LlmSingleSend": "false"}}, "LlmSingleSend"),
    ({"status": "UPDATE_ROLLBACK_COMPLETE"}, "상태"),
    ({"now": {**PARAMS, "NewGuard": "false"}}, "계약에 없는 입력값 이름"),
])
def test_deployment_that_differs_from_the_contract_fails_without_printing_other_values(tmp_path, over, failed):
    code, text, _ = run_with(world(**over), ["beta", "deployed"], tmp=tmp_path)
    assert code == 1 and [l for l in text.splitlines() if l.startswith("FAIL") and failed in l]
    assert "do-not-print" not in text and ACCOUNT not in text


@pytest.mark.parametrize("value", [None, "false", "", "True"])
@pytest.mark.parametrize("argv", [CS, ["beta", "deployed"]])
def test_a_worker_contract_without_the_proxy_stops_before_any_aws_read(tmp_path, value, argv):
    """새 워커는 Proxy 없이는 분석 전에 멈춘다 — 그런 배포를 계약 단계에서 거부한다(PM 100차 C36)."""
    stack = CONTRACT["stacks"]["lavcca-worker-dev"]
    params = {k: v for k, v in stack["parameters"].items() if k != "PublicLlmProxy"} | ({} if value is None else {"PublicLlmProxy": value})
    path = tmp_path / "c.json"
    path.write_text(json.dumps({**CONTRACT, "stacks": {"lavcca-worker-dev": {**stack, "parameters": params}}}), encoding="utf-8")
    with pytest.raises(SystemExit, match="PublicLlmProxy=true"):
        dcc.main([str(path), *argv], run=lambda *a, **k: pytest.fail("called"), out=lambda _: None)


def test_refuses_any_command_that_is_not_a_read(tmp_path):
    with pytest.raises(SystemExit, match="읽기 전용"):
        dcc.Check(CONTRACT, run=lambda *a, **k: pytest.fail("called")).aws("cloudformation", "execute-change-set")


def test_db_sql_lists_one_probe_per_migration_and_rejects_bad_names(tmp_path):
    code, text, _ = run_with(world(), ["beta", "db-sql"], tmp=tmp_path)
    assert code == 0 and text.count("as present") == 3 and "'0025' as migration" in text and "idempotency_key" in text
    assert not re.search(r"\b(insert|update|delete|alter|drop|create)\b", text, re.I)
    with pytest.raises(SystemExit, match="형식 오류"):
        run_with(world(), ["beta", "db-sql"], contract={**CONTRACT, "db": {"18": "function:x'; drop table jobs; --"}}, tmp=tmp_path)


def test_example_contract_is_valid_json_and_is_refused_as_it_is():
    example = ROOT / "infra/aws/tools/deploy_contract.example.json"
    with pytest.raises(SystemExit, match="승인 기록"):
        dcc.main([str(example), "example", "deployed"], run=lambda *a, **k: pytest.fail("called"))


def test_example_contract_expects_hand_set_switches_to_be_absent():
    # 템플릿에 없는 스위치는 콘솔에서 손으로만 켤 수 있다. null = "배포된 함수에 없어야 한다" → 켜져 있으면 deployed 방식이 FAIL
    test_api = (ROOT / "apps/lambdas/tests/test_customer_api.py").read_text(encoding="utf-8")
    by_hand = set(re.findall(r'"([A-Z_]+)"', re.search(r"by_hand = \{(.*?)\}", test_api).group(1)))
    want = json.loads((ROOT / "infra/aws/tools/deploy_contract.example.json").read_text(encoding="utf-8"))["lambda_env"]["lavcca-api-dev/ApiFunction"]
    assert len(by_hand) >= 2 and want == dict.fromkeys(by_hand)


def _web(tmp_path, manifest, params, frontend="e" * 40):
    c = json.loads(json.dumps(CONTRACT)); c["commits"]["frontend"] = frontend
    files = {"c.json": c, "build.json": manifest, "p.json": [{"ParameterKey": k, "ParameterValue": v} for k, v in params.items()]}
    for name, body in files.items():
        (tmp_path / name).write_text(json.dumps(body), encoding="utf-8")
    lines = []
    def run(cmd, **k):   # 계정 확인 한 번만 부른다. 그 밖의 AWS 조회는 없어야 한다
        assert cmd[1:3] == ["sts", "get-caller-identity"], cmd
        return SimpleNamespace(returncode=0, stdout=json.dumps({"Account": ACCOUNT}), stderr="")
    code = dcc.main([str(tmp_path / "c.json"), "beta", "web", str(tmp_path / "build.json"), str(tmp_path / "p.json")], run, lines.append)
    return code, lines


WEB = {"api_origin": "https://api.example", "auth_origin": "https://auth.example", "upload_origin": "https://up.example", "dirty": False, "commit": "e" * 40}
WEB_PARAMS = {"ApiOrigin": "https://api.example", "AuthOrigin": "https://auth.example", "UploadOrigin": "https://up.example", "Stage": "beta"}


def test_web_build_and_hosting_inputs_match(tmp_path):
    code, lines = _web(tmp_path, WEB, WEB_PARAMS)
    assert code == 0 and "전부 일치" in lines[-1]


@pytest.mark.parametrize("manifest, params", [
    (WEB, dict(WEB_PARAMS, ApiOrigin="https://other.example")),        # 다른 환경의 API 주소
    (WEB, {k: v for k, v in WEB_PARAMS.items() if k != "UploadOrigin"}),   # 입력값 누락
    ({k: v for k, v in WEB.items() if k != "auth_origin"}, WEB_PARAMS),    # 빌드에 주소 없음
    (dict(WEB, dirty=True), WEB_PARAMS),                                # 커밋되지 않은 변경이 든 빌드
    (dict(WEB, commit="f" * 40), WEB_PARAMS),                           # 승인한 커밋이 아닌 빌드
])
def test_web_mismatch_stops(tmp_path, manifest, params):
    code, lines = _web(tmp_path, manifest, params)
    assert code == 1 and lines[-1].startswith("중단")


def test_web_needs_a_frontend_commit_in_the_contract(tmp_path):
    code, lines = _web(tmp_path, WEB, WEB_PARAMS, frontend=None)
    assert code == 1


def test_web_app_origin_must_be_the_custom_domain(tmp_path):
    params = dict(WEB_PARAMS, DomainName="app.example.com")
    assert _web(tmp_path, dict(WEB, app_origin="https://app.example.com"), params)[0] == 0
    assert _web(tmp_path, dict(WEB, app_origin="https://dev.example.com"), params)[0] == 1   # 다른 환경의 화면 주소로 만든 빌드
    assert _web(tmp_path, WEB, params)[0] == 1                                               # 빌드에 화면 주소 없음
    code, lines = _web(tmp_path, WEB, WEB_PARAMS)
    assert code == 0 and any("사람이 확인: 빌드 app_origin" in x for x in lines)
