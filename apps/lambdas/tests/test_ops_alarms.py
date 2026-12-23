"""최소 장애 알람 템플릿(lavcca-ops-alarms-dev.yaml): 로그 지표 문구가 코드의 출력과 맞는지, 무료 범위(알람 10·지표 10) 안인지."""
import json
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


def _hit(pattern: str, line: str) -> bool:
    """{ $.proxy.칸 = "앞머리*" } 문법만 흉내 낸다."""
    field, head = re.fullmatch(r'\{ \$\.proxy\.(\w+) = "([^"*]+)\*" \}', pattern).groups()
    return line.startswith("{") and str(json.loads(line)["proxy"].get(field) or "").startswith(head)


def test_db_outage_is_counted_but_refusals_and_other_outages_are_not(capsys, monkeypatch):
    """실제 Db.call·handler 가 찍는 줄로 본다: 연결 실패·자리 부족·끊김은 DbUnavailable, 정상 거절과 다른 장애는 아니다. 비밀값은 로그에 없다."""
    monkeypatch.syspath_prepend(str(ROOT / "apps/lambdas"))
    import llm_proxy
    import pg8000.exceptions as pgx
    pattern = re.search(r"DbUnavailableProxy:.*?FilterPattern: '(.+?)'", T, re.S)[1]

    def line(exc):
        d = llm_proxy.Db({"db_user": "u-HIDE", "db_password": "p-HIDE", "db_host": "h-HIDE"})

        def down():
            raise exc
        d._connect = down
        monkeypatch.setattr(llm_proxy, "authorize", lambda *a: d.call("lavcca_sandbox_job_update", "j", "a", {}))
        out = llm_proxy.handler({"requestContext": {"http": {"method": "PATCH"}}, "rawPath": "/rest/v1/jobs"})
        log = capsys.readouterr().out.strip()
        assert "HIDE" not in log and log.count("\n") == 0
        return out["statusCode"], _hit(pattern, log)
    pg = lambda code: pgx.DatabaseError({"C": code, "M": "p-HIDE"})  # noqa: E731
    for exc in (pg("53300"), pg("57014"), pg("28P01"), pgx.InterfaceError("h-HIDE"), ConnectionRefusedError("h-HIDE"), TimeoutError()):
        assert line(exc) == (503, True), exc
    assert line(pg("22023")) == (400, False) and line(pg("42501")) == (403, False)      # DB 가 살아서 거절한 것
    assert line(llm_proxy.Unavailable("secret x: ClientError")) == (503, False)
    llm_proxy._log(job="j", call="c", record="FAILED", err="db InterfaceError")        # 모델 응답 뒤 기록 실패도 센다
    assert _hit(pattern, capsys.readouterr().out.strip())


def test_within_free_tier_and_new_resources_only():
    alarms = re.findall(r"Type: AWS::CloudWatch::Alarm", T)
    metrics = set(re.findall(r"MetricNamespace: Lavcca/Ops, MetricName: (\w+)", T))
    assert len(alarms) == 15 and metrics == {"RetryLater", "LongWait", "Gemini429", "BudgetDenied", "LlmUpstreamError", "LlmSignerUpstream",
                                              "DbUnavailable"}
    kinds = set(re.findall(r"Type: (AWS::\S+)", T))
    assert kinds == {"AWS::SNS::Topic", "AWS::SNS::TopicPolicy", "AWS::Logs::MetricFilter", "AWS::CloudWatch::Alarm"}
    assert T.count("AlarmActions: [!Ref OpsTopic]") == 15 and "lavcca-security-alerts" not in T


def test_existing_eleven_alarms_preserved():
    names = re.findall(r"AlarmName: (\S+)", T)
    old = {"lavcca-dev-jobs-dlq-not-empty", "lavcca-sandbox-jobs-dlq-not-empty", "lavcca-dev-jobs-oldest-message-30m",
           "lavcca-sandbox-jobs-oldest-message-30m", "lavcca-long-wait", "lavcca-retry-later", "lavcca-budget-denied",
           "lavcca-gemini-429-burst", "lavcca-dev-dispatcher-errors", "lavcca-sandbox-dispatcher-errors",
           "lavcca-dev-llm-proxy-errors-or-throttles"}
    assert old <= set(names) and set(names) - old == {"lavcca-llm-proxy-upstream-error", "lavcca-llm-signer-upstream", "lavcca-llm-proxy-db-unavailable",
                                                      "lavcca-dev-public-llm-proxy-errors-or-throttles"}
    assert len(names) == len(set(names)) == 15


def test_public_proxy_alarms_off_by_default_and_match_sandbox():
    """공용 Proxy 감시: 기본 꺼짐 = main 과 같은 자원. 켜면 Sandbox 쪽과 같은 문구·지표를 공용 로그 그룹에서 센다."""
    from test_public_proxy_templates import _Cfn, main_text, rendered
    import yaml
    off, on = rendered(T, {"PublicProxyOn": False}), rendered(T, {"PublicProxyOn": True})
    old = main_text("lavcca-ops-alarms-dev.yaml")
    if old is not None:
        # 이 PR 처럼 알람을 더하는 변경도 있다 → main 에 있던 자원이 그대로인지 본다. 더한 것은 위의 이름·개수 시험이 잡는다
        before = rendered(old, {"PublicProxyOn": False})
        assert {k: off.get(k) for k in before} == before
    assert yaml.load(T, Loader=_Cfn)["Parameters"]["PublicLlmProxy"]["Default"] == "false"
    new = {k: on[k]["Properties"] for k in set(on) - set(off)}
    assert set(new) == {"BudgetDeniedPublicProxy", "LlmUpstreamErrorPublicProxy", "LlmSignerUpstreamPublic", "PublicProxyErrorsAlarm"}
    for pub, sb, group in (("BudgetDeniedPublicProxy", "BudgetDeniedProxy", "/aws/lambda/lavcca-dev-public-llm-proxy"),
                           ("LlmUpstreamErrorPublicProxy", "LlmUpstreamErrorProxy", "/aws/lambda/lavcca-dev-public-llm-proxy"),
                           ("LlmSignerUpstreamPublic", "LlmSignerUpstreamSandbox", "/lavcca/dev/worker")):
        assert new[pub] == {**on[sb]["Properties"], "LogGroupName": group}
    worker = (ROOT / "infra/aws/cloudformation/lavcca-worker-dev.yaml").read_text(encoding="utf-8")
    assert "LogGroupName: /aws/lambda/lavcca-dev-public-llm-proxy" in worker and "FunctionName: lavcca-dev-public-llm-proxy" in worker
