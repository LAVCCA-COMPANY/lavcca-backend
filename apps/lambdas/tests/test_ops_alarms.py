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
    assert len(alarms) == 27 and metrics == {"RetryLater", "LongWait", "Gemini429", "BudgetDenied", "LlmUpstreamError", "LlmSignerUpstream",
                                              "DbUnavailable", "JobAbnormalEnd", "SettleFault", "LedgerMismatch", "LedgerCheckFailed",
                                              "JobFailed", "SubmitBlocked", "Api5xx", "CustomerBudgetExceeded"}
    kinds = set(re.findall(r"Type: (AWS::\S+)", T))
    assert kinds == {"AWS::SNS::Topic", "AWS::SNS::TopicPolicy", "AWS::Logs::MetricFilter", "AWS::CloudWatch::Alarm"}
    assert T.count("AlarmActions: [!Ref OpsTopic]") == 27 and "lavcca-security-alerts" not in T


def test_existing_eleven_alarms_preserved():
    names = re.findall(r"AlarmName: (\S+)", T)
    old = {"lavcca-dev-jobs-dlq-not-empty", "lavcca-sandbox-jobs-dlq-not-empty", "lavcca-dev-jobs-oldest-message-30m",
           "lavcca-sandbox-jobs-oldest-message-30m", "lavcca-long-wait", "lavcca-retry-later", "lavcca-budget-denied",
           "lavcca-gemini-429-burst", "lavcca-dev-dispatcher-errors", "lavcca-sandbox-dispatcher-errors",
           "lavcca-dev-llm-proxy-errors-or-throttles"}
    assert old <= set(names) and set(names) - old == {"lavcca-llm-proxy-upstream-error", "lavcca-llm-signer-upstream", "lavcca-llm-proxy-db-unavailable",
                                                      "lavcca-dev-public-llm-proxy-errors-or-throttles",
                                                      "lavcca-job-abnormal-end", "lavcca-settle-fault", "lavcca-settle-lambda-errors",
                                                      "lavcca-dev-reconciler-silent", "lavcca-sandbox-reconciler-silent", "lavcca-ledger-mismatch", "lavcca-ledger-check-failed",
                                                      "lavcca-job-failed", "lavcca-submit-blocked", "lavcca-dev-api-5xx", "lavcca-sandbox-ip-ranges-errors",
                                                      "lavcca-customer-budget-exceeded"}
    assert len(names) == len(set(names)) == 27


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
    assert set(new) == {"BudgetDeniedPublicProxy", "LlmUpstreamErrorPublicProxy", "DbUnavailablePublicProxy", "LlmSignerUpstreamPublic", "PublicProxyErrorsAlarm"}
    for pub, sb, group in (("BudgetDeniedPublicProxy", "BudgetDeniedProxy", "/aws/lambda/lavcca-dev-public-llm-proxy"),
                           ("LlmUpstreamErrorPublicProxy", "LlmUpstreamErrorProxy", "/aws/lambda/lavcca-dev-public-llm-proxy"),
                           ("DbUnavailablePublicProxy", "DbUnavailableProxy", "/aws/lambda/lavcca-dev-public-llm-proxy"),
                           ("LlmSignerUpstreamPublic", "LlmSignerUpstreamSandbox", "/lavcca/dev/worker")):
        assert new[pub] == {**on[sb]["Properties"], "LogGroupName": group}
    worker = (ROOT / "infra/aws/cloudformation/lavcca-worker-dev.yaml").read_text(encoding="utf-8")
    assert "LogGroupName: /aws/lambda/lavcca-dev-public-llm-proxy" in worker and "FunctionName: lavcca-dev-public-llm-proxy" in worker


def test_a_lasting_mismatch_sends_one_notice_not_one_every_run():
    """점검은 10분마다 돈다: 알람 기간이 그보다 길어야 불일치가 이어지는 동안 켜진 채로 있다."""
    assert int(re.search(r"  LedgerMismatchAlarm:.*?Period: (\d+)", T, re.S)[1]) >= 2 * 600


def _terms_hit(resource: str, line: str) -> bool:
    """'"넣을 말" -"뺄 말"' 문법만 흉내 낸다(따옴표 안의 \\" 포함). CloudWatch 실물은 2026-12-24 test-metric-filter 로 확인했다."""
    pattern = re.search(rf"  {resource}:.*?FilterPattern: '(.+?)'\n", T, re.S)[1]
    terms = [(neg, s.replace('\\"', '"')) for neg, s in re.findall(r'(-?)"((?:[^"\\]|\\.)*)"', pattern)]
    return all((s in line) != bool(neg) for neg, s in terms)


def test_settle_and_sweep_faults_alarm_but_normal_runs_do_not(monkeypatch, capsys):
    """실제 dispatcher 함수가 찍는 줄로 본다: 정상 정산·빈 sweep·빈 reconcile 은 조용하고, 이상한 것만 센다."""
    monkeypatch.syspath_prepend(str(ROOT / "apps/lambdas"))
    import dispatcher

    class Db:
        settle, sweep = {"code": "SETTLED", "settled_usd": 0.1}, {"released": 1, "fullcharged": 0, "program_hold_set": False}
        ledger = {"open_too_long": 0, "ran_not_settled": 0}
        def select(self, *a, **k): return []
        def count(self, *a, **k): return 0
        def update(self, *a, **k): return [1]
        def rpc(self, fn, args):
            r = self.sweep if fn.endswith("sweep") else self.ledger if fn == "lavcca_ledger_check" else self.settle
            if isinstance(r, Exception):
                raise r
            return r
    db = Db()
    monkeypatch.setattr(dispatcher, "supabase", lambda: db)

    def stop(code, signer=False, lane="public"):
        monkeypatch.setenv("LANE", lane)
        extra = [{"name": "signer"}] if signer else []
        dispatcher.task_stopped({"detail": {"lastStatus": "STOPPED", "taskArn": "t", "startedAt": "2026-12-24T00:00:00Z", "stoppedAt": "2026-12-24T00:02:00Z",
            "containers": [{"name": "worker", "exitCode": code}], "overrides": {"containerOverrides": [
                {"name": "worker", "command": ["--job-id", "j1", "--attempt-id", "aaaaaaaa-0000-4000-8000-000000000001"]}, *extra]}}})
        return capsys.readouterr().out.splitlines()
    n = lambda res, lines: sum(_terms_hit(res, x) for x in lines)  # noqa: E731
    for signer, lane in ((False, "public"), (True, "public"), (False, "sandbox")):
        for ok in ("SETTLED", "ALREADY_SETTLED"):
            db.settle = {"code": ok}
            lines = stop(0, signer, lane)
            assert n("SettleOddDev", lines) == n("AbnormalEndDev", lines) == 0, lines
        for bad in ({"code": "NO_RESERVATION"}, {"code": "NO_OPEN_RESERVATION"}, None):
            db.settle = bad
            assert n("SettleOddDev", stop(0, signer, lane)) == 1
    db.settle = {"code": "SETTLED"}
    assert n("AbnormalEndDev", stop(137)) == 1
    monkeypatch.setattr(db, "update", lambda *a, **k: [], raising=False)
    assert n("AbnormalEndDev", stop(1)) == 0          # 워커가 이미 끝을 적었다
    for sweep, want in ((db.sweep, 0), ({"released": 0, "fullcharged": 1, "program_hold_set": False}, 1),
                        ({"released": 0, "fullcharged": 10, "program_hold_set": True}, 1), (OSError("x"), 1)):
        db.sweep = sweep
        dispatcher.reconcile()
        lines = capsys.readouterr().out.splitlines()
        assert (n("SweepFaultDev", lines), n("ReconcileFailedDev", lines)) == (want, 0), lines
    db.sweep = {"released": 0, "fullcharged": 0, "program_hold_set": False}
    missing = OSError("rpc lavcca_ledger_check: HTTP 404")
    missing.status = 404   # 0025 적용 전 — 고장이 아니다
    for ledger, want, broken in ((db.ledger, 0, 0), ({"open_too_long": 0, "ran_not_settled": 2}, 1, 0), (missing, 0, 0),
                                 (OSError("장애"), 0, 1), (None, 0, 1)):
        db.ledger = ledger
        out = dispatcher.reconcile()                  # 점검이 실패해도 정리 결과는 그대로
        lines = capsys.readouterr().out.splitlines()
        assert (n("LedgerCheckDev", lines), n("LedgerCheckFailedDev", lines), n("SweepFaultDev", lines), out["failed"]) == (want, broken, 0, []), lines
    db.sweep = OSError("장애")                        # 정리가 실패한 회차: 알림은 정리 실패 한 줄뿐
    dispatcher.reconcile()
    lines = capsys.readouterr().out.splitlines()
    assert (n("SweepFaultDev", lines), n("LedgerCheckDev", lines), n("LedgerCheckFailedDev", lines)) == (1, 0, 0), lines
    assert _terms_hit("ReconcileFailedDev", 'reconcile: {"requeued": 0, "failed": 2, "stopped": 0, "retried": 0}')
    assert 'f"제한 시간 {self.timeout_sec}초 초과"' in WORKER and 'print(f"⛔ {e.reason} → {result[\'status\']}")' in WORKER
    for res in ("AbnormalEnd", "TimeLimit", "ReconcileFailed", "SettleOdd", "SweepFault", "LedgerCheck", "LedgerCheckFailed"):   # 두 lane 이 같은 문구를 본다
        a, b = (re.search(rf"  {res}{x}:.*?FilterPattern: (.+?)\n", T, re.S)[1] for x in ("Dev", "Sandbox"))
        assert a == b


def test_failed_jobs_and_blocked_submits_alarm_but_input_problems_do_not():
    """N-066: 워커·API 가 실제로 찍는 문구를 센다. 고객 입력 문제·정상 종료는 세지 않는다. 고객 예산 소진은 다음 시험이 본다."""
    assert "{' (입력 문제)' if by_input else ''}" in WORKER
    api = (ROOT / "apps/lambdas/api.py").read_text(encoding="utf-8")
    assert 'print(f"제출 거부: {job_id} {code} ' in api
    for res in ("JobFailedDev", "JobFailedSandbox"):
        assert _terms_hit(res, "🧾 job j1 → failed  (/tmp/out/_internal/job_result.json)")
        for line in ("🧾 job j1 → failed (입력 문제)  (/tmp/x)", "🧾 job j1 → ok  (/tmp/x)", "🧾 job j1 → partial  (/tmp/x)"):
            assert not _terms_hit(res, line)
    for code, want in (("BUDGET_HOLD", True), ("HALTED", True), ("BUDGET_UNAVAILABLE", True), ("BUDGET_EXCEEDED", False), ("ALREADY_SUBMITTED", False)):
        assert _terms_hit("SubmitBlockedApi", f"제출 거부: j1 {code} 고객") is want
    infra = "".join((ROOT / "infra/aws/cloudformation" / f).read_text(encoding="utf-8") for f in ("lavcca-api-dev.yaml", "lavcca-sandbox-dev.yaml"))
    for name in ("LogGroupName: /aws/apigateway/lavcca-dev-api", "LogGroupName: /aws/lambda/lavcca-dev-api", "FunctionName: lavcca-sandbox-ip-ranges"):
        assert name in infra
    assert '"status":"$context.status"' in infra and "FilterPattern: '{ $.status = \"5*\" }'" in T


def _mails(alarm: str, minutes: list) -> int:
    """거절이 난 분(分) 목록 → 메일 수. CloudWatch 규칙만 흉내 낸다: 최근 N 칸 가운데 M 칸이 넘으면 ALARM, 메일은 ALARM 으로 바뀔 때만."""
    p = rendered_alarm(alarm)
    span, on, mails = p["Period"] // 60, False, 0
    hit = {m // span for m in minutes}
    for t in range(max(hit) + p["EvaluationPeriods"] + 2):
        now = len(hit & set(range(t - p["EvaluationPeriods"] + 1, t + 1))) >= p.get("DatapointsToAlarm", p["EvaluationPeriods"])
        mails += now and not on
        on = now
    return mails


def rendered_alarm(name: str) -> dict:
    from test_public_proxy_templates import rendered
    return next(r["Properties"] for r in rendered(T, {"PublicProxyOn": False}).values() if r["Properties"].get("AlarmName") == name)


def test_a_refused_customer_is_mailed_once_without_who_it_was(monkeypatch, capsys):
    """PM13100 C-4: 고객이 예산 부족으로 거절되면 메일 한 통. 같은 원인이 이어지면 더 보내지 않는다. 실제 API 가 찍는 줄로 본다."""
    monkeypatch.syspath_prepend(str(ROOT / "apps/lambdas"))
    import api
    monkeypatch.setenv("UPLOAD_BUCKET", "up")

    class Db:
        code = "BUDGET_EXCEEDED"
        def rpc(self, fn, args): return {"ok": False, "code": self.code}
    db = Db()
    monkeypatch.setattr(api, "supabase", lambda: db)
    monkeypatch.setattr(api, "s3", lambda: type("S3", (), {"head_object": lambda s, **k: {"ContentLength": 10, "ContentType": "video/mp4"}})())
    monkeypatch.setattr(api, "probe_duration", lambda *a: 60)
    job = {"id": "j1", "status": "uploading", "input_key": "uploads/j1/비밀 이름.mp4", "include_copyright": False}

    def refuse(owner, code):
        db.code = code
        r = api._submit(job, "j1", owner, body={})
        out = capsys.readouterr().out
        assert "비밀" not in out and "user-HIDE" not in out and "team-HIDE" not in out   # 로그에도 고객 식별값과 파일 이름이 없다
        return r["statusCode"], [any(_terms_hit(f, x) for x in out.splitlines()) for f in ("CustomerBudgetExceededApi", "SubmitBlockedApi")]
    customer, team = {"p_principal": None, "p_user_id": "user-HIDE"}, {"p_principal": "team-HIDE", "p_user_id": None}
    assert refuse(customer, "BUDGET_EXCEEDED") == (402, [True, False])
    assert refuse(team, "BUDGET_EXCEEDED") == (402, [False, False])        # 팀원 자기 예산: 메일 없음, 고객 알람을 가리지도 않는다
    for code, status in (("BUDGET_HOLD", 423), ("HALTED", 503), ("BUDGET_UNAVAILABLE", 503)):
        assert refuse(customer, code) == (status, [False, True])           # 한 거절은 두 알람 중 하나에만 걸린다
    assert refuse(customer, "ALREADY_SUBMITTED") == (409, [False, False])

    day = 24 * 60
    for name, quiet in (("lavcca-customer-budget-exceeded", day), ("lavcca-submit-blocked", 60)):
        assert _mails(name, [3]) == 1
        assert _mails(name, list(range(0, 3 * day, 7))) == 1               # 사흘 내내 7분마다 거절
        assert _mails(name, [0, quiet + 10]) == 2                          # 조용해진 뒤의 새 거절은 다시 알린다
        p = rendered_alarm(name)
        assert p["Period"] * p["EvaluationPeriods"] <= 86400 and p["TreatMissingData"] == "notBreaching"
        assert "{" not in p["AlarmDescription"]
