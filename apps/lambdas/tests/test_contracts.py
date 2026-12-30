"""
AWS 노란색 7개 항목의 계약 테스트(docs/AWS_BACKEND_CONTRACTS.md). 가짜 클라이언트만 쓴다 — AWS·Supabase 호출 없음.

실행:  cd apps/lambdas && python -m pytest tests -q
"""
import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import api          # noqa: E402
import dispatcher   # noqa: E402
import jobmsg       # noqa: E402
from supa import Supabase, SupabaseError   # noqa: E402
from test_lambdas import (MSG, FakeECS, FakeHTTP, FakeS3, FakeSQS, FakeSupa, _ev, _job, _queued,   # noqa: F401
                          _sqs_event, env)

ROOT = Path(__file__).resolve().parents[3]
SECRET = "sb_secret_" + "x" * 20

# 문서 §1 의 오류 코드 표 — 응답이 이 밖의 코드를 내면 계약 위반
ERROR_CODES = {400: {"INVALID_JSON", "UNSUPPORTED_FILE", "INVALID_SIZE", "INVALID_OPTION", "INVALID_GENRE", "UPLOAD_MISSING", "UPLOAD_MISMATCH", "VIDEO_TOO_LONG", "INVALID_LIMIT", "INVALID_CURSOR", "INVALID_IDEMPOTENCY_KEY"},
               401: {"UNAUTHENTICATED"}, 403: {"BETA_NOT_ALLOWED", "SUBMIT_DISABLED", "ADMIN_REQUIRED", "SANDBOX_NOT_ALLOWED"},   # 고객 403 은 베타 미승인(P0-02)만
               404: {"JOB_NOT_FOUND", "ROUTE_NOT_FOUND"},
               409: {"ALREADY_SUBMITTED", "RESULT_NOT_READY", "LEGACY_RESULT", "NOT_CANCELABLE", "STATE_CHANGED", "JOB_CANCELED", "IDEMPOTENCY_KEY_REUSED"}, 429: {"DAILY_LIMIT"},
               500: {"INTERNAL"}, 503: {"AUTH_UNAVAILABLE", "UPSTREAM_UNAVAILABLE", "HALTED", "BUDGET_UNAVAILABLE"},
               402: {"BUDGET_EXCEEDED"}, 423: {"BUDGET_HOLD"}}   # 402·423·503 예산 코드는 제출(0011)

# 문서 §5 상태 전이 — 람다가 하는 조건부 갱신(이전 상태 필터 → 새 상태)
ALLOWED = {("uploading", "queued"), ("queued", "uploading"), ("queued", "running"), ("running", "queued"),
           ("running", "failed"), ("queued", "retry_later"), ("retry_later", "queued"),   # reconcile 4c
           ("uploading", "canceled"), ("queued", "canceled"), ("retry_later", "canceled"), ("running", "canceled"),   # 사용자 취소(0016)
           ("failed", "queued")}   # 관리자 재처리(redrive, 승인 기록 필요)


def _body(r):
    return json.loads(r["body"])


def _transitions(sb):
    out = set()
    for _, filters, fields in sb.updates:
        if "status" not in fields:   # 상태를 바꾸지 않는 갱신(예: risk_genre 기록)은 전이가 아니다
            continue
        f = filters.get("status", "")
        out.add((f[4:-1] if f.startswith("in.(") else f[3:], fields.get("status")))
    return out


# ── 1. API 요청·응답·오류 코드 계약 ─────────────────────────────────────
class Boom:
    """get_user 는 통과시키고 다른 호출은 정해진 예외를 낸다."""
    def __init__(self, exc):
        self.exc = exc

    def get_user(self, token):
        return {"id": "u-1", "app_metadata": {"lavcca_beta": True}}

    def __getattr__(self, name):
        def fail(*a, **k):
            raise self.exc
        return fail


class AuthDown(FakeSupa):
    def get_user(self, token):
        raise SupabaseError("auth/v1/user: HTTP 503")


@pytest.mark.parametrize("clients,event,status,code", [
    ({"supa": FakeSupa()}, _ev("POST", "/jobs", token="bad"), 401, "UNAUTHENTICATED"),
    ({"supa": FakeSupa()}, dict(_ev("POST", "/jobs"), body="{x"), 400, "INVALID_JSON"),
    ({"supa": FakeSupa()}, _ev("POST", "/jobs", {"file_name": "a.exe", "size_bytes": 1}), 400, "UNSUPPORTED_FILE"),
    *[({"supa": FakeSupa()}, _ev("POST", "/jobs", {"file_name": "a" + e, "size_bytes": 1}), 400, "UNSUPPORTED_FILE") for e in (".m4a", ".MP3", ".wav")],   # PM 154차: 고객은 소리 파일 단독 접수 불가
    ({"supa": FakeSupa()}, _ev("POST", "/jobs", {"file_name": "a.mp4", "size_bytes": True}), 400, "INVALID_SIZE"),
    ({"supa": FakeSupa(used=5)}, _ev("POST", "/jobs", {"file_name": "a.mp4", "size_bytes": 1}), 429, "DAILY_LIMIT"),
    ({"supa": FakeSupa()}, _ev("POST", "/jobs/nope/submit"), 404, "JOB_NOT_FOUND"),
    ({"supa": FakeSupa()}, _ev("GET", "/jobs/"), 404, "ROUTE_NOT_FOUND"),
    ({"supa": FakeSupa(jobs={"j1": _job(status="queued")})}, _ev("POST", "/jobs/j1/submit"), 409, "ALREADY_SUBMITTED"),
    ({"supa": FakeSupa(jobs={"j1": dict(_job(), input_key="uploads/j1/video.m4a")})}, _ev("POST", "/jobs/j1/submit", {}), 400, "UNSUPPORTED_FILE"),   # 수정 전에 만든 소리 파일 작업
    ({"supa": FakeSupa(jobs={"j1": _job(status="running")})}, _ev("GET", "/jobs/j1/files"), 409, "RESULT_NOT_READY"),
    ({"supa": FakeSupa(jobs={"j1": _job()}), "s3": FakeS3()}, _ev("POST", "/jobs/j1/submit"), 400, "UPLOAD_MISSING"),
    ({"supa": AuthDown()}, _ev("POST", "/jobs", {}), 503, "AUTH_UNAVAILABLE"),
    ({"supa": Boom(SupabaseError("insert jobs: HTTP 500"))}, _ev("POST", "/jobs", {"file_name": "a.mp4", "size_bytes": 1}),
     503, "UPSTREAM_UNAVAILABLE"),
    ({"supa": Boom(KeyError("internal detail"))}, _ev("POST", "/jobs", {"file_name": "a.mp4", "size_bytes": 1}),
     500, "INTERNAL"),
])
def test_error_contract(env, clients, event, status, code):
    api._clients = dict({"s3": FakeS3(), "sqs": FakeSQS()}, **clients)
    r = api.handler(event)
    body = _body(r)
    assert r["statusCode"] == status and body["code"] == code and code in ERROR_CODES[status]
    assert isinstance(body["error"], str) and body["error"]
    assert r["headers"]["Content-Type"].startswith("application/json")
    assert "internal detail" not in r["body"]   # 예외 내용은 응답에 넣지 않는다


def test_auth_outage_is_not_401():
    """Supabase Auth 5xx 는 SupabaseError(→ 503), 틀린 토큰(401·403)은 None(→ 401)."""
    assert Supabase("https://x", SECRET, opener=FakeHTTP(status=401)).get_user("t") is None
    with pytest.raises(SupabaseError, match="503"):
        Supabase("https://x", SECRET, opener=FakeHTTP(status=503)).get_user("t")
    with pytest.raises(SupabaseError):   # 요청 제한은 로그인 실패가 아니다(401 이면 웹이 로그인을 지운다)
        Supabase("https://x", SECRET, opener=FakeHTTP(status=429)).get_user("t")
    assert Supabase("https://x", SECRET, opener=FakeHTTP(status=403)).get_user("t") is None


# ── 2. SQS 메시지 스키마·버전 ────────────────────────────────────────────
def test_message_roundtrip():
    m = jobmsg.parse(jobmsg.build("j1", "uploads/j1/영상.mp4", True), "uploads/")
    assert m == {"v": 1, "job_id": "j1", "input_key": "uploads/j1/영상.mp4", "include_copyright": True, "defers": 0}
    assert json.loads(jobmsg.build("j1", "uploads/j1/a.mp4", False, defers=2))["defers"] == 2


@pytest.mark.parametrize("body", [
    "not json", "[1]", json.dumps(dict(MSG, v=2)), json.dumps({k: v for k, v in MSG.items() if k != "v"}),
    json.dumps(dict(MSG, extra=1)), json.dumps(dict(MSG, job_id="../x")), json.dumps(dict(MSG, input_key="uploads/j2/a.mp4")),
    json.dumps(dict(MSG, input_key="uploads/j1/")), json.dumps(dict(MSG, include_copyright="yes")),
    json.dumps(dict(MSG, defers=-1)), json.dumps(dict(MSG, defers=True)), None,
])
def test_message_rejects(body):
    with pytest.raises(jobmsg.InvalidMessage):
        jobmsg.parse(body, "uploads/")


def test_invalid_message_goes_to_dlq_not_dropped(env):
    ecs = FakeECS()
    dispatcher._clients = {"ecs": ecs, "sqs": FakeSQS(), "supa": _queued("j1")}
    ev = {"Records": [{"messageId": "m0", "body": "{not json"}, {"messageId": "m1", "body": json.dumps(dict(MSG, v=9))}]}
    assert dispatcher.dispatch(ev) == {"batchItemFailures": [{"itemIdentifier": "m0"}, {"itemIdentifier": "m1"}]}
    assert ecs.runs == []


def test_api_enqueues_v1_message(env):
    sqs = FakeSQS()
    api._clients = {"supa": FakeSupa(jobs={"j1": _job()}), "s3": FakeS3({"uploads/j1/a.mp4": 9}), "sqs": sqs}
    assert api.handler(_ev("POST", "/jobs/j1/submit"))["statusCode"] == 202
    assert jobmsg.parse(json.dumps(sqs.sent[0][0]), "uploads/")["job_id"] == "j1"


# ── 3. 중복 실행 방지·멱등성 ────────────────────────────────────────────
def test_duplicate_messages_run_once(env):
    ecs, sb = FakeECS(), _queued("j1")
    dispatcher._clients = {"ecs": ecs, "sqs": FakeSQS(), "supa": sb}
    assert dispatcher.dispatch(_sqs_event(MSG, MSG)) == {"batchItemFailures": []}   # 같은 배치의 중복
    assert dispatcher.dispatch(_sqs_event(MSG)) == {"batchItemFailures": []}        # 나중에 다시 온 중복
    assert len(ecs.runs) == 1


@pytest.mark.parametrize("status", ["uploading", "running", "ok", "partial", "failed", "retry_later"])
def test_not_queued_is_not_run(env, status):
    ecs = FakeECS()
    sb = FakeSupa(jobs={"j1": {"id": "j1", "status": status}})
    dispatcher._clients = {"ecs": ecs, "sqs": FakeSQS(), "supa": sb}
    assert dispatcher.dispatch(_sqs_event(MSG)) == {"batchItemFailures": []}   # 메시지는 지우고
    assert ecs.runs == [] and sb.jobs["j1"]["status"] == status               # 상태는 그대로


def test_submit_twice_and_enqueue_failure(env):
    sb, sqs = FakeSupa(jobs={"j1": _job()}), FakeSQS(fail=True)
    api._clients = {"supa": sb, "s3": FakeS3({"uploads/j1/a.mp4": 9}), "sqs": sqs}
    r = api.handler(_ev("POST", "/jobs/j1/submit"))
    assert r["statusCode"] == 500 and sb.jobs["j1"]["status"] == "uploading"   # 큐 실패면 되돌려 다시 제출 가능
    api._clients["sqs"] = FakeSQS()
    assert api.handler(_ev("POST", "/jobs/j1/submit"))["statusCode"] == 202
    assert api.handler(_ev("POST", "/jobs/j1/submit"))["statusCode"] == 409
    assert len(api._clients["sqs"].sent) == 1


# ── 4. ECS 동시 실행 상한·자원 상한 ─────────────────────────────────────
@pytest.mark.parametrize("value", ["0", "5", "-1"])
def test_max_running_out_of_range_fails_closed(env, monkeypatch, value):
    monkeypatch.setenv("MAX_RUNNING", value)
    ecs = FakeECS()
    dispatcher._clients = {"ecs": ecs, "sqs": FakeSQS(), "supa": _queued("j1")}
    with pytest.raises(RuntimeError, match="MAX_RUNNING"):
        dispatcher.dispatch(_sqs_event(MSG))
    assert ecs.runs == []


def test_never_exceeds_max_running(env, monkeypatch):
    monkeypatch.setenv("MAX_RUNNING", "2")
    ecs, sqs = FakeECS(running=0), FakeSQS()
    ids = [f"j{i}" for i in range(5)]
    dispatcher._clients = {"ecs": ecs, "sqs": sqs, "supa": _queued(*ids)}
    orig = ecs.run_task

    def run_and_count(**kw):   # 띄울 때마다 실행 중 수가 늘어난다
        ecs.running += 1
        return orig(**kw)
    ecs.run_task = run_and_count
    for j in ids:   # 예약 동시성 1 → 메시지는 한 번에 하나씩
        dispatcher.dispatch(_sqs_event(dict(MSG, job_id=j, input_key=f"uploads/{j}/a.mp4")))
    assert len(ecs.runs) == 2 and len(sqs.sent) == 3


def test_worker_task_resource_caps():
    """배포 템플릿의 태스크 자원(비용 상한 계산의 근거)과 dispatcher 상한."""
    t = (ROOT / "infra/aws/cloudformation/lavcca-worker-dev.yaml").read_text(encoding="utf-8")
    cpu = re.search(r"TaskCpu:\s*\n(?:\s+.*\n)*?\s+Default:\s*\"?(\d+)", t)
    mem = re.search(r"TaskMemory:\s*\n(?:\s+.*\n)*?\s+Default:\s*\"?(\d+)", t)
    assert cpu and mem and int(cpu.group(1)) <= 4096 and int(mem.group(1)) <= 16384
    assert dispatcher.MAX_RUNNING_CAP == 4


# ── 5. 상태 전이·재시도·DLQ ─────────────────────────────────────────────
def test_runtask_failure_retries_then_marks_failed(env, monkeypatch):
    monkeypatch.setenv("MAX_RECEIVES", "3")
    sb = _queued("j1")
    dispatcher._clients = {"ecs": FakeECS(fail=True), "sqs": FakeSQS(), "supa": sb}
    for n in (1, 2):
        assert dispatcher.dispatch(_sqs_event(MSG, receives=n))["batchItemFailures"]
        assert sb.jobs["j1"]["status"] == "queued"                                 # 재시도 가능하게 되돌림
    assert dispatcher.dispatch(_sqs_event(MSG, receives=3))["batchItemFailures"]   # → DLQ
    assert sb.jobs["j1"]["status"] == "failed" and "워커 시작 실패" in sb.jobs["j1"]["error"]


def test_all_transitions_are_in_contract(env, monkeypatch):
    seen = set()
    # api: 제출, 큐 실패 되돌림
    for sqs in (FakeSQS(), FakeSQS(fail=True)):
        sb = FakeSupa(jobs={"j1": _job()})
        api._clients = {"supa": sb, "s3": FakeS3({"uploads/j1/a.mp4": 9}), "sqs": sqs}
        api.handler(_ev("POST", "/jobs/j1/submit"))
        seen |= _transitions(sb)
    # dispatcher: 실행, 실패 되돌림, 마지막 실패, 지연 한도
    for ecs, receives, running in ((FakeECS(), 1, 0), (FakeECS(fail=True), 1, 0), (FakeECS(fail=True), 3, 0)):
        sb = _queued("j1")
        dispatcher._clients = {"ecs": ecs, "sqs": FakeSQS(), "supa": sb}
        dispatcher.dispatch(_sqs_event(MSG, receives=receives))
        seen |= _transitions(sb)
    monkeypatch.setenv("MAX_DEFERS", "0")
    sb = _queued("j1")
    dispatcher._clients = {"ecs": FakeECS(running=2), "sqs": FakeSQS(), "supa": sb}
    dispatcher.dispatch(_sqs_event(MSG))
    seen |= _transitions(sb)
    # task_stopped
    stamp = "0b7f2a3e-1111-4c1a-9d2e-00000000000a"
    sb = FakeSupa(jobs={"j1": {"id": "j1", "status": "running", "attempt_id": stamp}})
    dispatcher._clients = {"supa": sb}
    dispatcher.task_stopped({"detail": {"lastStatus": "STOPPED", "overrides": {"containerOverrides": [
        {"name": "worker", "command": ["--job-id", "j1", "--attempt-id", stamp]}]}, "containers": [{"name": "worker", "exitCode": 137}]}})
    seen |= _transitions(sb)
    # 사용자 취소(0016)
    for st in ("uploading", "queued", "retry_later", "running"):
        sb = FakeSupa(jobs={"j1": _job(st)})
        api._clients = {"supa": sb, "s3": FakeS3(), "sqs": FakeSQS()}
        if st == "retry_later":   # 고객 경로는 retry_later 를 취소하지 않는다(M2: 최종 실패). 팀원(내부) 경로만
            api.cancel_job(dict(sb.jobs["j1"]), "j1", {})
        else:
            api.handler(_ev("POST", "/jobs/j1/cancel"))
        seen |= _transitions(sb)
    # 관리자 재처리
    sb = FakeSupa(jobs={"j8": {"id": "j8", "status": "failed", "input_key": "uploads/j8/a.mp4", "include_copyright": True}})
    dispatcher._clients = {"ecs": FakeECS(), "sqs": FakeSQS(), "supa": sb}
    dispatcher.redrive({"job_ids": ["j8"], "dry_run": False, "approval": "PM-test"})
    seen |= _transitions(sb)
    # reconcile: retry_later 재투입(4c)
    monkeypatch.setenv("RETRY_LATER_SINCE", "2026-01-01T00:00:00Z")
    sb = FakeSupa(jobs={"j9": {"id": "j9", "status": "retry_later", "input_key": "uploads/j9/a.mp4", "include_copyright": True}})
    dispatcher._clients = {"ecs": FakeECS(), "sqs": FakeSQS(), "supa": sb}
    dispatcher.reconcile()
    seen |= _transitions(sb)
    assert seen <= ALLOWED, seen - ALLOWED
    assert seen == ALLOWED   # 표의 전이는 전부 실제로 일어난다(죽은 규칙 없음)


# ── 6. S3 업로드 경로·소유권·접근 규칙 ──────────────────────────────────
def test_upload_key_and_presigned_conditions(env):
    sb = FakeSupa()
    api._clients = {"supa": sb, "s3": FakeS3()}
    r = _body(api.handler(_ev("POST", "/jobs", {"file_name": "../../x/내 영상.MOV", "size_bytes": 10})))
    key = r["upload"]["fields"]["key"]
    # 원래 이름은 경로에 넣지 않는다(PM 148차): 로그·결과 경로·감사 기록에 남지 않게. 화면용 이름은 input_name
    assert re.fullmatch(r"uploads/[0-9a-f]{32}/video\.mov", key) and key == sb.inserted[0][1]["input_key"]
    assert sb.inserted[0][1]["input_name"] == "x내 영상.mov"
    assert r["upload"]["fields"]["Content-Type"] == "video/quicktime"
    conds = r["upload"]["conditions"]
    assert ["content-length-range", 1, 500 * 1024 * 1024] in conds and {"Content-Type": "video/quicktime"} in conds


@pytest.mark.parametrize("obj", [(9, "text/html"), (9, None), (0, "video/mp4"), (501 * 1024 * 1024, "video/mp4")])
def test_submit_rejects_mismatched_upload(env, obj):
    sb, sqs = FakeSupa(jobs={"j1": _job()}), FakeSQS()
    api._clients = {"supa": sb, "s3": FakeS3({"uploads/j1/a.mp4": obj}), "sqs": sqs}
    r = api.handler(_ev("POST", "/jobs/j1/submit"))
    assert r["statusCode"] == 400 and _body(r)["code"] == "UPLOAD_MISMATCH"
    assert sqs.sent == [] and sb.jobs["j1"]["status"] == "uploading"


def test_other_users_job_is_invisible(env):
    api._clients = {"supa": FakeSupa(jobs={"j1": _job(status="ok", user="other")}),
                    "s3": FakeS3({"ai-output/j1/report.pdf": 1, "uploads/j1/a.mp4": 9}), "sqs": FakeSQS()}
    for ev in (_ev("POST", "/jobs/j1/submit"), _ev("GET", "/jobs/j1/files")):
        r = api.handler(ev)
        assert r["statusCode"] == 404 and _body(r)["code"] == "JOB_NOT_FOUND"   # 있다는 것도 알리지 않는다


# ── 7. Lambda·ECS·Supabase 인증 경계 ───────────────────────────────────
def _policy(name):
    return json.loads((ROOT / f"infra/aws/iam/{name}").read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", ["api-lambda-policy.json", "dispatcher-lambda-policy.json"])
def test_lambda_policies_least_privilege(name):
    for st in _policy(name)["Statement"]:
        actions = st["Action"] if isinstance(st["Action"], list) else [st["Action"]]
        assert st["Effect"] == "Allow" and all("*" not in a for a in actions), st["Sid"]
        resources = st["Resource"] if isinstance(st["Resource"], list) else [st["Resource"]]
        if "*" in resources:   # 리소스 수준 권한이 없는 동작만, 조건으로 묶어서
            assert st.get("Condition"), st["Sid"]


def test_lambda_roles_are_separated():
    api_actions = {a for st in _policy("api-lambda-policy.json")["Statement"]
                   for a in (st["Action"] if isinstance(st["Action"], list) else [st["Action"]])}
    disp = _policy("dispatcher-lambda-policy.json")["Statement"]
    disp_actions = {a for st in disp for a in (st["Action"] if isinstance(st["Action"], list) else [st["Action"]])}
    assert not any(a.startswith("ecs:") for a in api_actions)                  # API 는 태스크를 못 띄운다
    assert {a for a in api_actions if a.startswith("iam:")} <= {"iam:GetRole"}  # PassRole 등 없음 — 읽기 1개만
    getrole = [st for st in _policy("api-lambda-policy.json")["Statement"] if st["Action"] == "iam:GetRole"]
    assert all(st["Resource"].endswith(":role/aws-reserved/sso.amazonaws.com/*") for st in getrole)   # SSO 역할만
    assert not any(a.startswith("s3:") for a in disp_actions)                  # dispatcher 는 고객 파일을 못 읽는다
    passrole = next(st for st in disp if st["Action"] == "iam:PassRole")
    assert passrole["Condition"]["StringEquals"]["iam:PassedToService"] == "ecs-tasks.amazonaws.com"
    assert all(r.endswith(("/LavccaWorkerExecutionRole", "/LavccaWorkerTaskRole")) for r in passrole["Resource"])


def test_worker_secrets_only_via_secrets_manager():
    """태스크 정의 Environment(평문)에 비밀 이름이 없고, 비밀은 Secrets(ValueFrom) 로만."""
    t = (ROOT / "infra/aws/cloudformation/lavcca-worker-dev.yaml").read_text(encoding="utf-8")
    env = re.findall(r"\{\s*Name:\s*([A-Z0-9_]+),\s*Value:\s*([^ },]+)", t)
    # 예외는 공용 Proxy 모드(AI-06)의 고정 더미뿐 — signer 가 버리는 값이라 비밀이 아니다
    assert env and not [n for n, v in env if re.search(r"KEY|SECRET|TOKEN|PASSWORD", n) and v != "public-proxy-dummy"]
    from_secret = set(re.findall(r"\{\s*Name:\s*([A-Z0-9_]+),\s*ValueFrom:", t))
    # 워커가 jobs 를 갱신하려면 Supabase 두 값이 필요하다(없으면 상태 기록을 건너뛴다 — worker.JobStatus)
    assert {"GEMINI_API_KEY", "SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY"} <= from_secret


def test_worker_price_env_is_optional_and_per_1k():
    """H-01: 단가를 안 주면 환경 변수 자체가 없다(엔진 기본값 그대로). 1천 토큰당 값만 받는다(100만 토큰당 0.75·1.50 을 넣는 실수 거부)."""
    t = (ROOT / "infra/aws/cloudformation/lavcca-worker-dev.yaml").read_text(encoding="utf-8")
    import yaml

    class _Cfn(yaml.SafeLoader):
        pass
    _Cfn.add_multi_constructor("!", lambda ld, tag, n: {tag: ld.construct_scalar(n) if isinstance(n, yaml.ScalarNode)
                                                        else ld.construct_sequence(n, deep=True)})
    d = yaml.load(t, Loader=_Cfn)
    boxes = d["Resources"]["WorkerTaskDefinition"]["Properties"]["ContainerDefinitions"]   # 첫 칸은 signer(!If)일 수 있다
    envs = next(c for c in boxes if c.get("Name") == "worker")["Environment"]
    for env_name, param in (("PRICE_PER_1K_IN", "PricePer1kIn"), ("PRICE_PER_1K_OUT", "PricePer1kOut")):
        p = d["Parameters"][param]
        assert p["Default"] == ""
        assert {"If": ["HasPrices", {"Name": env_name, "Value": {"Ref": param}}, {"Ref": "AWS::NoValue"}]} in envs
        assert all(re.match(p["AllowedPattern"], v) for v in ("", "0.00075", "0.0123"))
        assert not any(re.match(p["AllowedPattern"], v) for v in ("0.75", "1.5", "7.50", "0", "0.0", "-0.001", "nan", "0,0015", " "))
    assert "PricesTogether" in d["Rules"]


def test_server_key_never_in_responses_or_messages(env):
    sqs = FakeSQS()
    api._clients = {"supa": FakeSupa(jobs={"j1": _job()}), "s3": FakeS3({"uploads/j1/a.mp4": 9}), "sqs": sqs}
    env_values = [v for k, v in __import__("os").environ.items() if "KEY" in k]
    r = api.handler(_ev("POST", "/jobs/j1/submit"))
    blob = r["body"] + json.dumps(sqs.sent)
    assert not any(v and v in blob for v in env_values)
    assert set(sqs.sent[0][0]) <= {"v", "job_id", "input_key", "include_copyright", "defers"}


def test_supabase_config_from_secret(monkeypatch):
    """배포: SUPABASE_SECRET_ARN 이 있으면 환경변수 값이 아니라 Secrets Manager JSON 을 쓴다."""
    import supa
    monkeypatch.setenv("SUPABASE_URL", "https://env-should-not-win")
    monkeypatch.setenv("SUPABASE_SECRET_ARN", "arn:aws:secretsmanager:ap-northeast-2:000000000000:secret:lavcca/dev/lambda")
    seen = []
    c = supa.config(get_secret=lambda arn: seen.append(arn) or json.dumps(
        {"SUPABASE_URL": "https://ref.supabase.co", "SUPABASE_SERVICE_ROLE_KEY": SECRET, "SUPABASE_ANON_KEY": "sb_publishable_x"}))
    assert seen == ["arn:aws:secretsmanager:ap-northeast-2:000000000000:secret:lavcca/dev/lambda"]
    assert c["SUPABASE_URL"] == "https://ref.supabase.co" and c["SUPABASE_SERVICE_ROLE_KEY"] == SECRET
    monkeypatch.delenv("SUPABASE_SECRET_ARN")
    assert supa.config()["SUPABASE_URL"] == "https://env-should-not-win"   # 로컬·테스트는 환경변수


def test_lambda_refuses_to_start_without_supabase_config(env, monkeypatch):
    for k in ("SUPABASE_SECRET_ARN", "SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_ANON_KEY"):
        monkeypatch.delenv(k, raising=False)
    api._clients = {}
    r = api.handler(_ev("POST", "/jobs", {}))
    assert r["statusCode"] == 503 and json.loads(r["body"])["code"] == "AUTH_UNAVAILABLE"   # 설정 오류도 401 로 숨기지 않는다


# ── API·큐·Lambda 스택 템플릿(lavcca-api-dev.yaml) ↔ 코드 계약 ─────────────────
API_TPL = ROOT / "infra/aws/cloudformation/lavcca-api-dev.yaml"


def _block(text, name, nxt):
    """최상위 리소스 이름 사이의 텍스트(정규식 검사용 — 템플릿 순서에 의존)."""
    return text[text.index(f"\n  {name}:"):text.index(f"\n  {nxt}:")]


def _actions(text):
    """Action: 줄의 동작만(조건 키 s3:prefix 등과 신뢰 정책의 sts:AssumeRole 제외)."""
    found = set()
    for line in re.findall(r"Action:\s*\[?([^\]\n}]+)", text):
        found |= {a.strip() for a in line.split(",")
                  if re.fullmatch(r"(s3|sqs|ecs|iam|logs|secretsmanager):[A-Za-z]+", a.strip())}
    return found


def test_api_stack_queue_and_dispatcher_settings():
    t = API_TPL.read_text(encoding="utf-8")
    disp = _block(t, "DispatcherFunction", "DispatcherQueueMapping")
    timeout = int(re.search(r"Timeout:\s*(\d+)", disp).group(1))
    visibility = int(re.search(r"VisibilityTimeout:\s*(\d+)", _block(t, "JobsQueue", "ApiLogGroup")).group(1))
    assert visibility == 6 * timeout                                   # AWS 권장: 처리 중 메시지가 다시 보이지 않게
    assert "maxReceiveCount: !Ref MaxReceives" in t and "MAX_RECEIVES: !Ref MaxReceives" in disp   # DLQ 판정과 failed 표시가 같은 수
    assert "ReservedConcurrentExecutions: 1" in disp
    mapping = _block(t, "DispatcherQueueMapping", "TaskStoppedFunction")
    assert "BatchSize: 1" in mapping and "ReportBatchItemFailures" in mapping
    # 매핑은 꺼진 채 만들어지고, 켜는 것은 파라미터를 바꾸는 별도 change set 뿐
    assert "Enabled: !If [QueueMappingOn, true, false]" in mapping
    assert re.search(r'QueueMappingEnabled:\s*\n\s*Type: String\s*\n\s*Default: "false"\s*\n\s*AllowedValues: \["true", "false"\]', t)
    assert 'QueueMappingOn: !Equals [!Ref QueueMappingEnabled, "true"]' in t
    assert re.search(r"MaxRunning:\s*\n\s*Type: Number\s*\n\s*Default: 1\n", t)
    allowed = re.search(r"MaxRunning:[\s\S]*?AllowedValues:\s*\[([^\]]*)\]", t).group(1)
    assert [int(x) for x in allowed.split(",")] == list(range(1, dispatcher.MAX_RUNNING_CAP + 1))
    assert "TASK_DEFINITION: !Ref TaskDefinitionFamily" in disp        # revision 이 아니라 family(digest 교체에 안 깨짐)


def test_sandbox_max_running_is_parameter_default_1():
    """Sandbox 동시 실행 수 = 파라미터(기본 1, 코드 상한과 같은 1~4). 올리는 것은 PM 승인 change set 뿐(AI-05 5b)."""
    t = (Path(__file__).resolve().parents[3] / "infra/aws/cloudformation/lavcca-sandbox-dev.yaml").read_text(encoding="utf-8")
    assert re.search(r"\n  MaxRunning:\s*\n\s*Type: Number\s*\n\s*Default: 1\n", t)
    allowed = re.search(r"\n  MaxRunning:[\s\S]*?AllowedValues:\s*\[([^\]]*)\]", t).group(1)
    assert [int(x) for x in allowed.split(",")] == list(range(1, dispatcher.MAX_RUNNING_CAP + 1))
    assert t.count("MAX_RUNNING: !Ref MaxRunning") == 1 and 'MAX_RUNNING: "' not in t


def test_api_stack_handlers_exist_and_no_cors():
    t = API_TPL.read_text(encoding="utf-8")
    for handler in re.findall(r"Handler:\s*(\S+)", t):
        mod, fn = handler.split(".")
        assert callable(getattr({"api": api, "dispatcher": dispatcher}[mod], fn)), handler
    cors = t[t.index("CorsConfiguration:"):t.index("\n  ApiIntegration:")]   # P0-04: 파라미터가 비면(기본) CORS 없음
    assert "!If\n        - HasCors" in cors and "- !Ref AWS::NoValue" in cors and t.count("CorsConfiguration") == 1
    assert "AllowCredentials: false" in cors and "*" not in cors and "AllowMethods: [GET, POST]" in cors
    assert "AllowHeaders: [authorization, content-type, idempotency-key]" in cors
    routes = set(re.findall(r'RouteKey:\s*"?([A-Z]+ /[^",]+)', t))
    assert routes == {"POST /jobs", "POST /jobs/{id}/submit", "GET /jobs/{id}/files",   # api.py 가 처리하는 것만
                      "GET /jobs/{id}", "GET /jobs/{id}/result",                          # P0-03(계약 r3.4 §2)
                      "POST /jobs/{id}/cancel",                                           # 고객 취소 — 기본 닫힘(아래 시험)
                      "GET /me",                                                          # 마이페이지(PM 58차)
                      "GET /jobs",                                                        # 고객 목록(S-8 승인, PM 9차 경로 추가)
                      "GET /internal/v1/me", "ANY /internal/v1/{proxy+}"}             # 내부 팀원(AWS_IAM, test_internal_auth·jobs)
    assert "ThrottlingRateLimit" in t
    # S-12: 고객 취소 경로는 별도 승인 전 열지 않는다 — 템플릿에는 있지만 기본 닫힌 조건(CustomerCancelOn) 뒤에만 있다
    assert re.search(r'RouteCancelJob:.*\n    Type: AWS::ApiGatewayV2::Route\n    Condition: CustomerCancelOn\n', t)
    assert re.search(r'CustomerCancelEnabled:\n    Type: String\n    Default: "false"', t)


def test_api_stack_roles_least_privilege():
    t = API_TPL.read_text(encoding="utf-8")
    api_role = _actions(_block(t, "ApiRole", "DispatcherRole"))
    disp_role = _actions(_block(t, "DispatcherRole", "TaskStoppedRole"))
    stopped_role = _actions(_block(t, "TaskStoppedRole", "ReconcilerRole"))
    reconciler_role = _actions(_block(t, "ReconcilerRole", "ApiFunction"))
    json_actions = lambda n: {a for st in _policy(n)["Statement"]   # noqa: E731
                              for a in (st["Action"] if isinstance(st["Action"], list) else [st["Action"]])}
    # 정책 파일과 같은 권한 + 비밀 읽기만(로그 그룹은 템플릿이 만들므로 CreateLogGroup 없음)
    assert api_role == json_actions("api-lambda-policy.json") - {"logs:CreateLogGroup"} | {"secretsmanager:GetSecretValue"}
    assert disp_role == json_actions("dispatcher-lambda-policy.json") - {"logs:CreateLogGroup"} | {"secretsmanager:GetSecretValue"}
    assert stopped_role == {"secretsmanager:GetSecretValue", "logs:CreateLogStream", "logs:PutLogEvents"}
    assert reconciler_role == {"ecs:ListTasks", "ecs:StopTask", "sqs:SendMessage", "secretsmanager:GetSecretValue",
                               "logs:CreateLogStream", "logs:PutLogEvents"}   # S3·RunTask·PassRole 없음
    assert t.count('Resource: "*"') == 3                                 # TagResource·ListTasks×2 만(모두 조건 있음)
    assert t.count("ecs:cluster") == 3                                   # RunTask·ListTasks×2 는 클러스터 조건
    assert "task/${ClusterName}/*" in t                                  # StopTask 는 리소스 ARN 으로 이 클러스터만


def test_api_stack_has_no_plaintext_supabase_keys():
    t = API_TPL.read_text(encoding="utf-8")
    assert not re.search(r"SUPABASE_(URL|SERVICE_ROLE_KEY|ANON_KEY)\s*:", t)
    assert t.count("SUPABASE_SECRET_ARN: !Ref LambdaSecret") == 5   # api·dispatcher·task-stopped·reconciler·redrive


def test_cors_origin_pattern_and_s3_cors_file():
    """P0-04: 정확한 origin 만(와일드카드·경로·자격 증명 없음). S3 는 presigned POST 업로드만."""
    tpl = API_TPL.read_text(encoding="utf-8")
    import yaml   # requirements-dev. 실제 YAML 로 읽는다 — 큰따옴표 안 \. 같은 잘못된 이스케이프는 여기서 실패(2차 검수 B1)

    class _Cfn(yaml.SafeLoader):
        pass
    _Cfn.add_multi_constructor("!", lambda loader, suffix, node: None)   # !Ref·!Sub 등 태그는 값 검사 대상 아님
    pat = yaml.load(tpl, Loader=_Cfn)["Parameters"]["CorsAllowOrigins"]["AllowedPattern"]
    ok = ["", "http://localhost:5173", "http://127.0.0.1:5173", "http://localhost", "https://app.lavcca.com", "https://localhost:8443",
          "http://localhost:5173,https://app.lavcca.com"]
    bad = ["*", "https://*.lavcca.com", "http://localhost:5173/", "https://a.com/path", "null", "http://localhost:5173, https://b.com",
           # M5: 외부 도메인은 https 만 — localhost 를 흉내 낸 호스트도 거부
           "http://app.lavcca.com", "http://evil.com:5173", "http://localhost.evil.com", "http://127.0.0.1.evil.com",
           "http://10.0.0.5:5173", "http://localhost:5173,http://app.lavcca.com", "ftp://localhost"]
    assert all(re.match(pat, o) for o in ok) and not any(re.match(pat, o) for o in bad)
    rules = json.loads((ROOT / "infra/aws/s3/customer-uploads-cors.json").read_text(encoding="utf-8"))["CORSRules"]
    assert len(rules) == 1 and rules[0]["AllowedMethods"] == ["POST"] and rules[0]["AllowedOrigins"] == ["http://localhost:5173"]
    assert all("*" not in v for r in rules for k in ("AllowedOrigins", "AllowedHeaders") for v in r[k])


def test_unsupported_message_lists_what_each_path_takes(env):   # PM 155차: 고객 문장에는 영상 5개만
    api._clients = {"supa": FakeSupa()}
    for name in ("a.exe", "a.mp3"):
        r = api.handler(_ev("POST", "/jobs", {"file_name": name, "size_bytes": 1}))
        assert r["statusCode"] == 400 and json.loads(r["body"])["error"].endswith("허용: ['.avi', '.mkv', '.mov', '.mp4', '.webm']")
