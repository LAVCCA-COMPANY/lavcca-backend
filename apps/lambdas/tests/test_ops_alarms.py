"""최소 장애 알람 템플릿(lavcca-ops-alarms-dev.yaml): 로그 지표 문구가 코드의 출력과 맞는지, 무료 범위(알람 10·지표 10) 안인지."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
T = (ROOT / "infra/aws/cloudformation/lavcca-ops-alarms-dev.yaml").read_text(encoding="utf-8")
DISPATCHER = (ROOT / "apps/lambdas/dispatcher.py").read_text(encoding="utf-8")
WORKER = (ROOT / "apps/worker/worker.py").read_text(encoding="utf-8")
PROXY = (ROOT / "apps/lambdas/llm_proxy.py").read_text(encoding="utf-8")
SIGNER = (ROOT / "apps/worker/sandbox_signer.py").read_text(encoding="utf-8")


def test_filter_patterns_match_code_output():
    assert 'print(f"retry_later: {job_id}")' in DISPATCHER and "FilterPattern: '\"retry_later:\"'" in T
    assert 'print(f"미룸({defers}회): {job_id}")' in DISPATCHER and "FilterPattern: !Sub '\"미룸(${LongWaitDefers}회)\"'" in T
    assert "print(f\"🧾 job {args.job_id} → {result['status']}" in WORKER and "FilterPattern: '\"→ retry_later\"'" in T
    # 엔진(ai 저장소) 문구 "⚠️ Gemini 일시 오류(429 …)" 는 여기서 못 본다 — ai 의 로그 문구를 바꾸면 이 패턴도 고친다
    assert "FilterPattern: '\"Gemini 일시 오류(429\"'" in T
    assert 'print(f"예산 거부(RunTask 없음): {job_id} {code}")' in DISPATCHER and T.count("FilterPattern: '\"예산 거부(RunTask 없음)\"'") == 2
    assert '_log(job=ctx["job"], call=call_id, model=model, gate=code' in PROXY and "FilterPattern: '\"LLM_BUDGET_EXCEEDED\"'" in T
    # R-4e 1단계: 결과 불명확 두 곳 → 지표 하나
    assert 'code="UPSTREAM_ERROR", err=type(e).__name__, billing="unknown"' in PROXY and "FilterPattern: '\"UPSTREAM_ERROR\"'" in T
    assert 'sys.stderr.write(f"signer upstream {kind} {type(e).__name__}\\n")' in SIGNER and 'kind = "SIGNER_UPSTREAM" if' in SIGNER
    assert "FilterPattern: '\"signer upstream SIGNER_UPSTREAM\"'" in T


def test_within_free_tier_and_new_resources_only():
    alarms = re.findall(r"Type: AWS::CloudWatch::Alarm", T)
    metrics = set(re.findall(r"MetricNamespace: Lavcca/Ops, MetricName: (\w+)", T))
    assert len(alarms) == 14 and metrics == {"RetryLater", "LongWait", "Gemini429", "BudgetDenied", "LlmUpstreamError", "LlmSignerUpstream"}
    kinds = set(re.findall(r"Type: (AWS::\S+)", T))
    assert kinds == {"AWS::SNS::Topic", "AWS::SNS::TopicPolicy", "AWS::Logs::MetricFilter", "AWS::CloudWatch::Alarm"}
    assert T.count("AlarmActions: [!Ref OpsTopic]") == 14 and "lavcca-security-alerts" not in T


def test_existing_eleven_alarms_preserved():
    names = re.findall(r"AlarmName: (\S+)", T)
    old = {"lavcca-dev-jobs-dlq-not-empty", "lavcca-sandbox-jobs-dlq-not-empty", "lavcca-dev-jobs-oldest-message-30m",
           "lavcca-sandbox-jobs-oldest-message-30m", "lavcca-long-wait", "lavcca-retry-later", "lavcca-budget-denied",
           "lavcca-gemini-429-burst", "lavcca-dev-dispatcher-errors", "lavcca-sandbox-dispatcher-errors",
           "lavcca-dev-llm-proxy-errors-or-throttles"}
    assert old <= set(names) and set(names) - old == {"lavcca-llm-proxy-upstream-error", "lavcca-llm-signer-upstream",
                                                      "lavcca-dev-public-llm-proxy-errors-or-throttles"}
    assert len(names) == len(set(names)) == 14


def test_public_proxy_alarms_off_by_default_and_match_sandbox():
    """공용 Proxy 감시: 기본 꺼짐 = main 과 같은 자원. 켜면 Sandbox 쪽과 같은 문구·지표를 공용 로그 그룹에서 센다."""
    from test_public_proxy_templates import _Cfn, main_text, rendered
    import yaml
    off, on = rendered(T, {"PublicProxyOn": False}), rendered(T, {"PublicProxyOn": True})
    old = main_text("lavcca-ops-alarms-dev.yaml")
    if old is not None:
        assert off == rendered(old, {"PublicProxyOn": False})   # 병합 뒤에는 main 에도 이 조건이 있다
    assert yaml.load(T, Loader=_Cfn)["Parameters"]["PublicLlmProxy"]["Default"] == "false"
    new = {k: on[k]["Properties"] for k in set(on) - set(off)}
    assert set(new) == {"BudgetDeniedPublicProxy", "LlmUpstreamErrorPublicProxy", "LlmSignerUpstreamPublic", "PublicProxyErrorsAlarm"}
    for pub, sb, group in (("BudgetDeniedPublicProxy", "BudgetDeniedProxy", "/aws/lambda/lavcca-dev-public-llm-proxy"),
                           ("LlmUpstreamErrorPublicProxy", "LlmUpstreamErrorProxy", "/aws/lambda/lavcca-dev-public-llm-proxy"),
                           ("LlmSignerUpstreamPublic", "LlmSignerUpstreamSandbox", "/lavcca/dev/worker")):
        assert new[pub] == {**on[sb]["Properties"], "LogGroupName": group}
    worker = (ROOT / "infra/aws/cloudformation/lavcca-worker-dev.yaml").read_text(encoding="utf-8")
    assert "LogGroupName: /aws/lambda/lavcca-dev-public-llm-proxy" in worker and "FunctionName: lavcca-dev-public-llm-proxy" in worker
