"""
api.py · dispatcher.py · supa.py 테스트. AWS·Supabase 는 부르지 않는다(가짜 클라이언트).

실행:  cd apps/lambdas && python -m pytest tests -q
"""
import io
import json
import sys
import urllib.error
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import api          # noqa: E402
import dispatcher   # noqa: E402
from supa import Supabase, SupabaseError   # noqa: E402
from budget_fake import FakeBudget   # noqa: E402

USER = {"id": "u-1", "app_metadata": {"lavcca_beta": True}}   # 베타 승인 고객(P0-02)


class FakeSupa:
    def __init__(self, user=USER, jobs=None, used=0):
        self.user, self.jobs, self.used = user, jobs or {}, used
        self.inserted, self.updates = [], []
        self.budget = FakeBudget(lambda: self.jobs, updates=self.updates)   # 0011 원장 RPC(lavcca_budget_*)

    def get_user(self, token):
        return self.user if token == "good" else None

    def count(self, table, params):
        return self.used

    def insert(self, table, row):
        self.inserted.append((table, row))

    def rpc(self, fn, args):   # lavcca_create_job(0005): 한도 안이면 넣고 True
        if fn.startswith("lavcca_budget_"):
            return self.budget.call(fn, args)
        assert fn == "lavcca_create_job"
        if self.used >= args["p_daily_limit"]:
            return False
        self.insert("jobs", {"id": args["p_id"], "user_id": args["p_user_id"], "status": "uploading",
                             "input_key": args["p_input_key"], "input_name": args["p_input_name"],
                             "include_copyright": args["p_include_copyright"]})
        return True

    def select(self, table, params):
        if "id" not in params:   # 목록 조회(dispatcher 순서 보장·reconcile): status·lane 일치, submitted_at 순
            want = {k: v[3:] for k, v in params.items() if k in ("status", "lane")}
            rows = [dict(j) for j in self.jobs.values()
                    if all(str(j.get(k, "public" if k == "lane" else None)) == v for k, v in want.items())]
            return sorted(rows, key=lambda j: (j.get("submitted_at") or "", j["id"]))
        j = self.jobs.get(params["id"][3:])
        if "user_id" not in params:   # 서버 내부 조회(task_stopped 정산의 attempt_id·llm_cost_usd)
            return [dict(j)] if j else []
        return [j] if j and params["user_id"] == f"eq.{j['user_id']}" else []

    def update(self, table, filters, fields):
        self.updates.append((table, filters, fields))
        j = self.jobs.get(filters["id"][3:])
        want = filters.get("status", "")
        others = all(v == f"eq.{j.get(k, 'public' if k == 'lane' else None)}"   # attempt_id·lane(0012 기본 public) 등
                     for k, v in filters.items() if k not in ("id", "status")) if j else False
        if j and others and (want == f"eq.{j['status']}" or (want.startswith("in.(") and j["status"] in want[4:-1].split(","))):
            j.update(fields)
            return [j]
        return []


class FakeS3:
    def __init__(self, objects=None):
        self.objects = objects or {}

    def generate_presigned_post(self, bucket, key, Fields=None, Conditions=None, ExpiresIn=None):
        return {"url": f"https://{bucket}.s3", "fields": dict(Fields or {}, key=key), "conditions": Conditions}

    def head_object(self, Bucket, Key):
        """objects 값: 크기(int, Content-Type 은 확장자대로) 또는 (크기, Content-Type)."""
        if Key not in self.objects:
            raise KeyError(Key)
        v = self.objects[Key]
        size, ctype = v if isinstance(v, tuple) else (v, api.MIME.get(Path(Key).suffix))
        return {"ContentLength": size, "ContentType": ctype}

    def list_objects_v2(self, Bucket, Prefix, Delimiter=None):
        return {"Contents": [{"Key": k, "Size": v} for k, v in self.objects.items() if k.startswith(Prefix)]}

    def generate_presigned_url(self, op, Params, ExpiresIn):
        return f"https://signed/{Params['Key']}"

    def get_object(self, Bucket, Key):
        v = self.objects.get(Key)
        if not isinstance(v, bytes):
            raise KeyError(Key)
        return {"Body": io.BytesIO(v)}


class FakeSQS:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    def send_message(self, QueueUrl, MessageBody, DelaySeconds=0):
        if self.fail:
            raise ConnectionError("sqs down")
        self.sent.append((json.loads(MessageBody), DelaySeconds))


class FakeECS:
    def __init__(self, running=0, fail=False):
        self.running, self.fail, self.runs = running, fail, []

    def list_tasks(self, **kw):
        from test_fault_injection import check_list_filters
        check_list_filters(kw)
        if kw.get("startedBy"):   # 작업별 조회(live_tasks): 이 가짜에는 작업별 태스크가 없다
            return {"taskArns": []}
        return {"taskArns": ["arn"] * self.running}

    def run_task(self, **kw):
        self.runs.append(kw)
        if self.fail:
            return {"tasks": [], "failures": [{"reason": self.fail if isinstance(self.fail, str) else "MISSING"}]}   # True = 자리 부족이 아닌 거부
        return {"tasks": [{"taskArn": "arn:task/1"}], "failures": []}


@pytest.fixture
def env(monkeypatch):
    for k, v in {"UPLOAD_BUCKET": "up", "OUTPUT_BUCKET": "lake", "QUEUE_URL": "q", "CLUSTER": "c", "TASK_DEFINITION": "lavcca-worker:3",
                 "SUBNETS": "s1,s2", "SECURITY_GROUPS": "g1", "MAX_RUNNING": "2"}.items():
        monkeypatch.setenv(k, v)


def _ev(method, path, body=None, token="good"):
    return {"requestContext": {"http": {"method": method}}, "rawPath": path,
            "headers": {"authorization": f"Bearer {token}"}, "body": json.dumps(body) if body else None}


# ── api ──────────────────────────────────────────────────────────────
def test_safe_file_name():
    assert api.safe_file_name("../../[ZZZ] 영상.MP4") == "[ZZZ] 영상.mp4"
    assert api.safe_file_name("a\x00b/c.mkv") == "abc.mkv"
    assert api.safe_file_name("x.exe") is None
    assert api.safe_file_name(".mp4") is None
    assert api.safe_file_name(None) is None


def test_api_requires_login(env):
    api._clients = {"supa": FakeSupa()}
    assert api.handler(_ev("POST", "/jobs", {}, token="bad"))["statusCode"] == 401


def test_create_job(env):
    sb, s3 = FakeSupa(), FakeS3()
    api._clients = {"supa": sb, "s3": s3}
    r = api.handler(_ev("POST", "/jobs", {"file_name": "영상.mp4", "size_bytes": 1000}))
    assert r["statusCode"] == 201
    body = json.loads(r["body"])
    table, row = sb.inserted[0]
    assert table == "jobs" and row["status"] == "uploading" and row["user_id"] == "u-1"
    assert row["input_key"] == f"uploads/{body['job_id']}/video.mp4" and row["input_name"] == "영상.mp4"
    assert body["upload"]["conditions"][0][0] == "content-length-range"
    assert body["upload"]["url"] == "https://up.s3"   # 고객 업로드 버킷


@pytest.mark.parametrize("body,code", [
    ({"file_name": "a.txt", "size_bytes": 10}, 400),
    ({"file_name": "a.mp4", "size_bytes": 0}, 400),
    ({"file_name": "a.mp4", "size_bytes": 10**12}, 400),
    ({"file_name": "a.mp4", "size_bytes": "10"}, 400),
])
def test_create_job_rejects(env, body, code):
    api._clients = {"supa": FakeSupa(), "s3": FakeS3()}
    assert api.handler(_ev("POST", "/jobs", body))["statusCode"] == code


def test_create_job_daily_limit(env):
    sb = FakeSupa(used=5)
    api._clients = {"supa": sb, "s3": FakeS3()}
    assert api.handler(_ev("POST", "/jobs", {"file_name": "a.mp4", "size_bytes": 10}))["statusCode"] == 429
    assert sb.inserted == []


def _job(status="uploading", user="u-1"):
    return {"id": "j1", "user_id": user, "status": status, "input_key": "uploads/j1/a.mp4",
            "include_copyright": False}


def test_submit_job_once(env):
    sb, sqs = FakeSupa(jobs={"j1": _job()}), FakeSQS()
    api._clients = {"supa": sb, "s3": FakeS3({"uploads/j1/a.mp4": 123}), "sqs": sqs}
    assert api.handler(_ev("POST", "/jobs/j1/submit"))["statusCode"] == 202
    assert sb.jobs["j1"]["status"] == "queued" and sb.jobs["j1"]["input_bytes"] == 123
    assert sqs.sent == [({"v": 1, "job_id": "j1", "input_key": "uploads/j1/a.mp4", "include_copyright": False}, 0)]
    assert api.handler(_ev("POST", "/jobs/j1/submit"))["statusCode"] == 409    # 두 번째는 거절
    assert len(sqs.sent) == 1


def test_submit_job_checks(env):
    api._clients = {"supa": FakeSupa(jobs={"j1": _job(user="other")}), "s3": FakeS3(), "sqs": FakeSQS()}
    assert api.handler(_ev("POST", "/jobs/j1/submit"))["statusCode"] == 404    # 남의 작업
    api._clients = {"supa": FakeSupa(jobs={"j1": _job()}), "s3": FakeS3(), "sqs": FakeSQS()}
    assert api.handler(_ev("POST", "/jobs/j1/submit"))["statusCode"] == 400    # 업로드 안 됨


def test_job_files(env):
    objs = {"ai-output/j1/report.md": 2, "ai-output/j1/report.pdf": 3,
            "ai-output/j1/_internal/report.json": 1, "ai-output/j1/_internal/job_result.json": 4,
            "ai-output/j1x/report.pdf": 6}
    api._clients = {"supa": FakeSupa(jobs={"j1": _job(status="ok")}), "s3": FakeS3(objs)}
    r = api.handler(_ev("GET", "/jobs/j1/files"))
    assert json.loads(r["body"])["files"] == []   # PM A2: 엔진 원본 리포트·_internal/ 은 고객에게 주지 않는다(결과는 /result)

    api._clients = {"supa": FakeSupa(jobs={"j1": _job(status="running")}), "s3": FakeS3(objs)}
    assert api.handler(_ev("GET", "/jobs/j1/files"))["statusCode"] == 409


def test_unknown_route(env):
    api._clients = {"supa": FakeSupa()}
    assert api.handler(_ev("DELETE", "/jobs/j1"))["statusCode"] == 404
    assert api.handler(_ev("POST", "/jobs/../x/submit"))["statusCode"] == 404


# ── dispatcher ───────────────────────────────────────────────────────
def _sqs_event(*msgs, receives=1):
    return {"Records": [{"messageId": f"m{i}", "body": json.dumps(m),
                         "attributes": {"ApproximateReceiveCount": str(receives)}} for i, m in enumerate(msgs)]}


MSG = {"v": 1, "job_id": "j1", "input_key": "uploads/j1/a b.mp4", "include_copyright": False}


def _queued(*ids):
    return FakeSupa(jobs={j: {"id": j, "user_id": "u-1", "status": "queued"} for j in ids})


def test_dispatch_runs_task(env):
    ecs, sb = FakeECS(running=1), _queued("j1")
    dispatcher._clients = {"ecs": ecs, "sqs": FakeSQS(), "supa": sb}
    assert dispatcher.dispatch(_sqs_event(MSG)) == {"batchItemFailures": []}
    run, attempt = ecs.runs[0], sb.jobs["j1"]["attempt_id"]
    assert run["taskDefinition"] == "lavcca-worker:3"
    assert run["networkConfiguration"]["awsvpcConfiguration"]["subnets"] == ["s1", "s2"]
    assert run["overrides"]["containerOverrides"][0]["command"] == [
        "--job-id", "j1", "--input", "s3://up/uploads/j1/a b.mp4", "--output-dir", "/tmp/out/j1",
        "--output-s3", f"s3://lake/ai-output/j1/attempts/{attempt}/", "--attempt-id", attempt,
        "--no-copyright"]
    assert sb.jobs["j1"]["status"] == "running" and sb.jobs["j1"]["started_at"]   # RunTask 전에 잡았다
    assert dispatcher.ATTEMPT_ID_RE.match(attempt)                                 # 새 uuid 시도


def test_dispatch_capacity_provider(env, monkeypatch):
    ecs = FakeECS()
    dispatcher._clients = {"ecs": ecs, "sqs": FakeSQS(), "supa": _queued("j1")}
    dispatcher.dispatch(_sqs_event(MSG))
    assert ecs.runs[0]["launchType"] == "FARGATE" and "capacityProviderStrategy" not in ecs.runs[0]

    monkeypatch.setenv("CAPACITY_PROVIDER", "FARGATE_SPOT")
    dispatcher._clients["supa"] = _queued("j1")
    dispatcher.dispatch(_sqs_event(MSG))
    assert ecs.runs[1]["capacityProviderStrategy"] == [{"capacityProvider": "FARGATE_SPOT", "weight": 1}]
    assert "launchType" not in ecs.runs[1]

    monkeypatch.setenv("CAPACITY_PROVIDER", "EC2")
    sb = dispatcher._clients["supa"] = _queued("j1")
    assert dispatcher.dispatch(_sqs_event(MSG)) == {"batchItemFailures": [{"itemIdentifier": "m0"}]}
    assert len(ecs.runs) == 2 and sb.jobs["j1"]["status"] == "queued"   # 못 띄웠으면 되돌린다


def test_dispatch_prefix_env(env, monkeypatch):
    monkeypatch.setenv("UPLOAD_PREFIX", "")
    monkeypatch.setenv("OUTPUT_PREFIX", "out/")
    ecs = FakeECS()
    dispatcher._clients = {"ecs": ecs, "sqs": FakeSQS(), "supa": _queued("j1")}
    msg = dict(MSG, input_key="j1/a.mp4")
    assert dispatcher.dispatch(_sqs_event(msg)) == {"batchItemFailures": []}
    cmd = ecs.runs[0]["overrides"]["containerOverrides"][0]["command"]
    assert cmd[3] == "s3://up/j1/a.mp4" and cmd[7] == f"s3://lake/out/j1/attempts/{cmd[9]}/"


def test_dispatch_defers_when_busy(env):
    sqs, sb = FakeSQS(), _queued("j1")
    dispatcher._clients = {"ecs": FakeECS(running=2), "sqs": sqs, "supa": sb}
    assert dispatcher.dispatch(_sqs_event(MSG)) == {"batchItemFailures": []}
    assert sqs.sent == [(dict(MSG, defers=1), 120)]          # 미룬 메시지도 v1 계약
    assert sb.jobs["j1"]["status"] == "queued" and sb.updates == []   # 미룰 때는 잡지 않는다


def test_dispatch_gives_up_after_max_defers(env, monkeypatch):
    monkeypatch.setenv("MAX_DEFERS", "3")
    sb, sqs = _queued("j1"), FakeSQS()
    dispatcher._clients = {"ecs": FakeECS(running=2), "sqs": sqs, "supa": sb}
    dispatcher.dispatch(_sqs_event(dict(MSG, defers=3)))
    assert sqs.sent == [] and sb.jobs["j1"]["status"] == "retry_later"


def test_dispatch_reports_failures(env):
    sb = _queued("j1")
    dispatcher._clients = {"ecs": FakeECS(fail=True), "sqs": FakeSQS(), "supa": sb}
    bad_key = dict(MSG, input_key="uploads/OTHER/a.mp4")
    r = dispatcher.dispatch(_sqs_event(MSG, bad_key))
    assert r == {"batchItemFailures": [{"itemIdentifier": "m0"}, {"itemIdentifier": "m1"}]}
    assert sb.jobs["j1"]["status"] == "queued"


def _stopped(exit_code, job_id="j1", attempt="0b7f2a3e-1111-4c1a-9d2e-00000000000a"):
    return {"detail": {"lastStatus": "STOPPED", "stoppedReason": "OutOfMemoryError",
                       "overrides": {"containerOverrides": [{"name": "worker", "command": ["--job-id", job_id, "--attempt-id", attempt]}]},
                       "containers": [{"name": "worker", "exitCode": exit_code}]}}


@pytest.mark.parametrize("exit_code, extra, exempt", [
    (None, {"stopCode": "TaskFailedToStart", "stoppedReason": "CannotPullContainerError: x"}, True),   # 증명됨
    (None, {"stopCode": "TaskFailedToStart", "startedAt": "2026-12-22T01:00:00Z"}, False),   # 실행 시작 기록 있음
    (None, {"stopCode": "EssentialContainerExited"}, False),   # exit=None 만으로는 단정하지 않는다
    (None, {}, False),
    (137, {"stopCode": "TaskFailedToStart"}, False),   # 종료 코드가 있다 = 컨테이너가 돌았다
])
def test_task_start_failure_is_server_fault_only_when_proven(env, exit_code, extra, exempt):
    """PM 7차: 분석 전 서버 귀책 기동 실패가 ECS 기록으로 증명될 때만 L-1 면제 앞머리. 나머지는 태스크 중지(L-2 차감)."""
    import customer_result
    sb = FakeSupa(jobs={"j1": {"id": "j1", "status": "running", "attempt_id": "0b7f2a3e-1111-4c1a-9d2e-00000000000a"}})
    dispatcher._clients = {"supa": sb}
    ev = _stopped(exit_code)
    ev["detail"].update(extra)
    dispatcher.task_stopped(ev)
    err = sb.jobs["j1"]["error"]
    assert sb.jobs["j1"]["status"] == "failed" and err.startswith(customer_result.SYSTEM_FAULT_PREFIXES) is exempt, err
    assert err.startswith("태스크 기동 실패" if exempt else "태스크 중지(")


def test_task_stopped_marks_failed(env):
    sb = FakeSupa(jobs={"j1": {"id": "j1", "status": "running", "attempt_id": "0b7f2a3e-1111-4c1a-9d2e-00000000000a"}})
    dispatcher._clients = {"supa": sb}
    out = dispatcher.task_stopped(_stopped(137))
    assert out["job_id"] == "j1" and out["marked_failed"] is True
    assert out["settle"]["code"] == "NO_RESERVATION"   # 예약 없는 작업(0011 전 작업 등)은 정산할 것이 없다 — 예외 아님
    assert sb.jobs["j1"]["status"] == "failed" and "137" in sb.jobs["j1"]["error"]
    assert sb.jobs["j1"]["finished_at"]   # P3-6: 워커가 못 쓰고 끝난 실패도 끝난 시각을 남긴다


def test_every_failed_write_sets_finished_at():
    """dispatcher·task-stopped·reconcile 의 실패 갱신은 모두 _failed() 를 거친다(finished_at 포함)."""
    import inspect, re
    src = inspect.getsource(dispatcher)
    assert not re.search(r'\{"status": "failed"', src.replace('return {"status": "failed", "error": error, "finished_at"', ""))
    f = dispatcher._failed("x")
    assert f["status"] == "failed" and f["error"] == "x" and dispatcher.datetime.fromisoformat(f["finished_at"]).tzinfo


def test_task_stopped_keeps_worker_status(env):
    sb = FakeSupa(jobs={"j1": {"id": "j1", "status": "partial", "attempt_id": "0b7f2a3e-1111-4c1a-9d2e-00000000000a"}})
    dispatcher._clients = {"supa": sb}
    assert dispatcher.task_stopped(_stopped(1))["marked_failed"] is False      # 워커가 남긴 상태 유지
    out = dispatcher.task_stopped(_stopped(0))
    assert out["job_id"] == "j1" and out["ok"] is True and "marked_failed" not in out
    assert dispatcher.task_stopped(_stopped(1, job_id="../x")) == {"skipped": "no job_id"}


# ── supa ─────────────────────────────────────────────────────────────
class FakeHTTP:
    def __init__(self, status=200, body=b"", headers=None):
        self.status, self.body, self.headers = status, body, headers or {}
        self.reqs = []

    def __call__(self, req, timeout=None):
        self.reqs.append(req)
        if self.status >= 400:
            raise urllib.error.HTTPError(req.full_url, self.status, "err", self.headers, io.BytesIO())
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self.body


def test_supa_get_user_uses_user_token():
    http = FakeHTTP(body=b'{"id": "u-1"}')
    sb = Supabase("https://x.supabase.co/", "service", "anon", opener=http)
    assert sb.get_user("tok") == {"id": "u-1"}
    req = http.reqs[0]
    assert req.full_url == "https://x.supabase.co/auth/v1/user"
    assert req.get_header("Authorization") == "Bearer tok" and req.get_header("Apikey") == "anon"
    assert Supabase("https://x", "s", "a", opener=FakeHTTP(status=401)).get_user("tok") is None
    assert sb.get_user("") is None


def test_supa_count_and_errors():
    sb = Supabase("https://x", "s", opener=FakeHTTP(status=206, headers={"Content-Range": "0-0/7"}))
    assert sb.count("jobs", {"user_id": "eq.u"}) == 7
    sb = Supabase("https://x", "s", opener=FakeHTTP(status=200, headers={"content-range": "*/0"}))
    assert sb.count("jobs", {}) == 0
    with pytest.raises(SupabaseError):
        Supabase("https://x", "s", opener=FakeHTTP(status=500)).insert("jobs", {})


def test_supa_update_filters_in_url():
    http = FakeHTTP(body=b"[]")
    Supabase("https://x", "s", opener=http).update(
        "jobs", {"id": "eq.j1", "status": "in.(queued,running)"}, {"status": "failed"})
    assert http.reqs[0].full_url == "https://x/rest/v1/jobs?id=eq.j1&status=in.(queued,running)"
    assert http.reqs[0].get_method() == "PATCH"


# 키 형식별 인증 헤더 — 가짜 키 문자열만 쓴다
SECRET, PUBLISHABLE, LEGACY = "sb_secret_TEST", "sb_publishable_TEST", "eyJ.legacy.test"


def _calls(sb):
    sb.insert("jobs", {"id": "j1"})
    sb.update("jobs", {"id": "eq.j1"}, {"status": "ok"})
    sb.select("jobs", {"id": "eq.j1"})


def test_supa_secret_key_goes_in_apikey_only():
    http = FakeHTTP(status=200, body=b"[]", headers={"content-range": "*/0"})
    sb = Supabase("https://x", SECRET, PUBLISHABLE, opener=http)
    _calls(sb)
    sb.count("jobs", {})
    assert len(http.reqs) == 4
    for req in http.reqs:
        assert req.get_header("Apikey") == SECRET
        assert req.get_header("Authorization") is None


def test_supa_legacy_jwt_key_also_bearer():
    http = FakeHTTP(status=200, body=b"[]")
    _calls(Supabase("https://x", LEGACY, opener=http))
    for req in http.reqs:
        assert req.get_header("Apikey") == LEGACY
        assert req.get_header("Authorization") == f"Bearer {LEGACY}"


def test_supa_get_user_keeps_user_jwt_with_new_keys():
    http = FakeHTTP(body=b'{"id": "u-1"}')
    sb = Supabase("https://x", SECRET, PUBLISHABLE, opener=http)
    assert sb.get_user("user.jwt") == {"id": "u-1"}
    req = http.reqs[0]
    assert req.get_header("Apikey") == PUBLISHABLE                  # 서버 secret 키가 아니라 publishable
    assert req.get_header("Authorization") == "Bearer user.jwt"


def test_supa_rejects_publishable_as_server_key():
    with pytest.raises(SupabaseError, match="publishable"):
        Supabase("https://x", PUBLISHABLE)


@pytest.mark.parametrize("status", [401, 403])
def test_supa_auth_errors_raise_without_key(status):
    sb = Supabase("https://x", SECRET, opener=FakeHTTP(status=status))
    for call in (lambda: sb.insert("jobs", {}), lambda: sb.update("jobs", {"id": "eq.j"}, {}),
                 lambda: sb.select("jobs", {}), lambda: sb.count("jobs", {})):
        with pytest.raises(SupabaseError) as e:
            call()
        assert str(status) in str(e.value) and SECRET not in str(e.value)


# ── 사용자 장르 선택(genre) ────────────────────────────────────────────
def test_jobmsg_genre_optional_and_checked():
    import jobmsg
    assert "genre" not in json.loads(jobmsg.build("j1", "uploads/j1/a.mp4", True))   # 안 고르면 필드 없음(옛 메시지와 같음)
    m = jobmsg.parse(jobmsg.build("j1", "uploads/j1/a.mp4", True, genre="G08"), "uploads/")
    assert m["genre"] == "G08"
    for bad in ("G00", "G21", "g08", "off", "G08\n", 8, None):
        body = json.dumps({**MSG, "input_key": "uploads/j1/a.mp4", "genre": bad})
        with pytest.raises(jobmsg.InvalidMessage):
            jobmsg.parse(body, "uploads/")


def test_submit_job_with_genre(env, monkeypatch):
    monkeypatch.setenv("PUBLIC_GENRE_ENABLED", "true")
    sb, sqs = FakeSupa(jobs={"j1": _job()}), FakeSQS()
    api._clients = {"supa": sb, "s3": FakeS3({"uploads/j1/a.mp4": 123}), "sqs": sqs}
    assert api.handler(_ev("POST", "/jobs/j1/submit", {"genre": "G08"}))["statusCode"] == 202
    assert sqs.sent[0][0]["genre"] == "G08" and sb.jobs["j1"]["risk_genre"] == "G08"   # 재투입용으로 행에도


def test_submit_public_genre_off_by_default(env):
    """공용 장르 스위치 꺼짐(기본): 고른 장르는 버리고 엔진 기본값으로 — 행·메시지에 장르 없음(옛 공용 워커 호환)."""
    sb, sqs = FakeSupa(jobs={"j1": _job()}), FakeSQS()
    api._clients = {"supa": sb, "s3": FakeS3({"uploads/j1/a.mp4": 123}), "sqs": sqs}
    assert api.handler(_ev("POST", "/jobs/j1/submit", {"genre": "G08"}))["statusCode"] == 202
    assert "genre" not in sqs.sent[0][0] and sb.jobs["j1"]["risk_genre"] is None


def test_submit_job_rejects_bad_genre(env):
    sb, sqs = FakeSupa(jobs={"j1": _job()}), FakeSQS()
    api._clients = {"supa": sb, "s3": FakeS3({"uploads/j1/a.mp4": 123}), "sqs": sqs}
    for bad in ("G99", "예능", 8, ["G08"]):
        r = api.handler(_ev("POST", "/jobs/j1/submit", {"genre": bad}))
        assert r["statusCode"] == 400 and json.loads(r["body"])["code"] == "INVALID_GENRE"
    assert sb.jobs["j1"]["status"] == "uploading" and sqs.sent == []   # 아무것도 바꾸지 않음


def test_dispatch_passes_genre_to_worker(env):
    ecs, sb = FakeECS(running=1), _queued("j1")
    dispatcher._clients = {"ecs": ecs, "sqs": FakeSQS(), "supa": sb}
    dispatcher.dispatch(_sqs_event({**MSG, "genre": "G08"}))
    assert ecs.runs[0]["overrides"]["containerOverrides"][0]["command"][-2:] == ["--genre", "G08"]
    assert "--genre" not in dispatcher.worker_command("j1", "uploads/j1/a.mp4", True, "x")


@pytest.mark.parametrize("user,switch,want", [("u-1", "true", True), ("u-1", None, False), (None, "true", False)])
def test_dispatch_passes_customer_video_limit_to_worker(env, monkeypatch, user, switch, want):
    """S-7: 고객 작업(user_id 있음)만, 스위치가 켜졌을 때만 워커에 900초를 넘긴다. 내부 작업·옛 워커 이미지는 그대로."""
    if switch:
        monkeypatch.setenv("CUSTOMER_WORKER_LIMIT_ENABLED", switch)
    ecs, sb = FakeECS(running=1), _queued("j1")
    sb.jobs["j1"]["user_id"] = user
    dispatcher._clients = {"ecs": ecs, "sqs": FakeSQS(), "supa": sb}
    dispatcher.dispatch(_sqs_event(MSG))
    cmd = ecs.runs[0]["overrides"]["containerOverrides"][0]["command"]
    assert (cmd[-2:] == ["--max-video-sec", "900"]) is want and ("--max-video-sec" in cmd) is want


def test_every_dispatcher_switch_is_in_the_template():
    """dispatcher 가 "true" 로 켜는 스위치가 템플릿에 없으면 배포에서 켤 수 없다(고객 900초가 그랬다)."""
    import pathlib, re
    root = pathlib.Path(dispatcher.__file__).resolve().parents[2]
    switches = set(re.findall(r'getenv\("([A-Z_]+)"\) [!=]= "true"', pathlib.Path(dispatcher.__file__).read_text(encoding="utf-8")))
    template = (root / "infra/aws/cloudformation/lavcca-api-dev.yaml").read_text(encoding="utf-8")
    env_block = template.split("  DispatcherFunction:", 1)[1].split("  DispatcherQueueMapping:", 1)[0]
    assert "CUSTOMER_WORKER_LIMIT_ENABLED" in switches
    assert not {s for s in switches if not re.search(rf"^\s+{s}:", env_block, re.M)}
    assert re.search(r'CustomerWorkerLimitEnabled:\n    Type: String\n    Default: "false"', template)   # 켜는 것은 PM 승인


@pytest.mark.parametrize("bad", ["0", "1801", "abc"])
def test_bad_customer_video_limit_rejects_batch_before_claim(env, monkeypatch, bad):
    """독립 검수 B-3: 값이 틀리면 작업을 running 으로 잡기 전에 배치 전체를 거부한다(태스크 없는 running 을 만들지 않는다)."""
    monkeypatch.setenv("CUSTOMER_WORKER_LIMIT_ENABLED", "true")
    monkeypatch.setenv("CUSTOMER_MAX_VIDEO_SEC", bad)
    ecs, sb = FakeECS(running=1), _queued("j1")
    dispatcher._clients = {"ecs": ecs, "sqs": FakeSQS(), "supa": sb}
    with pytest.raises((RuntimeError, ValueError)):
        dispatcher.dispatch(_sqs_event(MSG))
    assert sb.jobs["j1"]["status"] == "queued" and ecs.runs == []


def test_submit_job_with_ai_genre_choice(env, monkeypatch):
    monkeypatch.setenv("PUBLIC_GENRE_ENABLED", "true")
    """사용자가 'AI 자동 선택'을 고르면 auto 가 그대로 워커까지 — env 기본값이 바뀌어도 AI 분류로 돈다."""
    sb, sqs = FakeSupa(jobs={"j1": _job()}), FakeSQS()
    api._clients = {"supa": sb, "s3": FakeS3({"uploads/j1/a.mp4": 123}), "sqs": sqs}
    assert api.handler(_ev("POST", "/jobs/j1/submit", {"genre": "auto"}))["statusCode"] == 202
    assert sqs.sent[0][0]["genre"] == "auto" and sb.jobs["j1"]["risk_genre"] == "auto"
    assert dispatcher.worker_command("j1", "uploads/j1/a.mp4", True, "x", "auto")[-2:] == ["--genre", "auto"]


# ── 장르 기록의 원자성(동시 제출·실패 요청) ─────────────────────────────
def _genre_writes(sb):
    return [f for _, _, f in sb.updates if "risk_genre" in f]


def test_concurrent_submits_with_different_genres_row_equals_message(env, monkeypatch):
    monkeypatch.setenv("PUBLIC_GENRE_ENABLED", "true")
    """A·B 가 같은 작업을 다른 장르로 동시에 제출: 둘 다 uploading 을 본 뒤 A 가 예약에서 이긴다.
    행의 장르 = 보낸 메시지의 장르 = 이긴 A 의 값, 진 B 는 행을 바꾸지 않는다.
    (예약 전에 장르를 쓰던 처음 패치는 여기서 행 G02 · 메시지 G01 로 갈라졌다.)"""
    import threading
    sb, sqs = FakeSupa(jobs={"j1": _job()}), FakeSQS()
    api._clients = {"supa": sb, "s3": FakeS3({"uploads/j1/a.mp4": 123}), "sqs": sqs}
    a_at, b_at, a_done = threading.Event(), threading.Event(), threading.Event()
    real = sb.rpc

    def rpc(fn, args):   # 예약 직전에서 두 요청을 맞물리게 한다
        if fn == "lavcca_budget_submit":
            if threading.current_thread().name == "A":
                a_at.set()
                assert b_at.wait(5)
            else:
                b_at.set()
                assert a_done.wait(5)
        return real(fn, args)
    sb.rpc = rpc
    out = {}

    def run(name, genre):
        out[name] = api.handler(_ev("POST", "/jobs/j1/submit", {"genre": genre}))
        if name == "A":
            a_done.set()
    ta = threading.Thread(target=run, args=("A", "G01"), name="A")
    ta.start()
    assert a_at.wait(5)
    tb = threading.Thread(target=run, args=("B", "G02"), name="B")
    tb.start()
    ta.join(5), tb.join(5)
    assert out["A"]["statusCode"] == 202 and out["B"]["statusCode"] == 409
    assert [m["genre"] for m, _ in sqs.sent] == ["G01"]
    assert sb.jobs["j1"]["risk_genre"] == "G01" and _genre_writes(sb) == [{"risk_genre": "G01"}]
    assert len(sb.budget.rows("j1", "reserve")) == 1


@pytest.mark.parametrize("setup, code", [
    (lambda sb: setattr(sb.budget, "submit", lambda **k: {"ok": False, "code": "ALREADY_SUBMITTED"}), 409),   # 예약에서 진 요청
    (lambda sb: setattr(sb.budget, "customer_limit", 0.0), 402),
    (lambda sb: sb.budget.fail.add("lavcca_budget_submit"), 503),
])
def test_rejected_submit_never_writes_genre(env, setup, code):
    """진 요청·예산 거부·예산 RPC 오류는 장르를 쓰지 않는다(이전 값 그대로)."""
    sb, sqs = FakeSupa(jobs={"j1": {**_job(), "risk_genre": "G05"}}), FakeSQS()
    setup(sb)
    api._clients = {"supa": sb, "s3": FakeS3({"uploads/j1/a.mp4": 123}), "sqs": sqs}
    assert api.handler(_ev("POST", "/jobs/j1/submit", {"genre": "G08"}))["statusCode"] == code
    assert sb.jobs["j1"]["risk_genre"] == "G05" and _genre_writes(sb) == [] and sqs.sent == []


def test_genre_write_failure_rolls_back_without_message(env):
    """예약·queued 뒤 장르 쓰기가 실패하면 메시지를 보내지 않고 uploading 으로 되돌리고 예약을 푼다(다시 제출 가능)."""
    sb, sqs = FakeSupa(jobs={"j1": _job()}), FakeSQS()
    real = sb.update

    def update(table, filters, fields):
        if "risk_genre" in fields:
            raise ConnectionError("db down")
        return real(table, filters, fields)
    sb.update = update
    api._clients = {"supa": sb, "s3": FakeS3({"uploads/j1/a.mp4": 123}), "sqs": sqs}
    assert api.handler(_ev("POST", "/jobs/j1/submit", {"genre": "G08"}))["statusCode"] == 500
    assert sb.jobs["j1"]["status"] == "uploading" and sqs.sent == []
    assert sb.budget._open("j1") == (None, None)   # 예약 해제됨


def test_submit_without_body_or_genre_is_unchanged(env):
    """본문 없는 옛 submit(웹·CLI): 202, 메시지에 genre 없음(옛 dispatcher 와 같은 모양), 행은 null 로 맞춘다."""
    sb, sqs = FakeSupa(jobs={"j1": {**_job(), "risk_genre": "G05"}}), FakeSQS()
    api._clients = {"supa": sb, "s3": FakeS3({"uploads/j1/a.mp4": 123}), "sqs": sqs}
    assert api.handler(_ev("POST", "/jobs/j1/submit"))["statusCode"] == 202
    assert "genre" not in sqs.sent[0][0] and sb.jobs["j1"]["risk_genre"] is None


def test_dispatch_uses_row_genre_over_stale_message(env):
    """늦게 온 옛 메시지(G01)라도 claim 한 행의 값(G08)으로 워커를 띄운다 — reconcile 재투입과 같은 값.
    행에 컬럼이 없으면(0013 전) 메시지 값을 쓴다."""
    ecs, sb = FakeECS(running=1), _queued("j1")
    sb.jobs["j1"]["risk_genre"] = "G08"
    dispatcher._clients = {"ecs": ecs, "sqs": FakeSQS(), "supa": sb}
    dispatcher.dispatch(_sqs_event({**MSG, "genre": "G01"}))
    assert ecs.runs[0]["overrides"]["containerOverrides"][0]["command"][-2:] == ["--genre", "G08"]
    ecs2, sb2 = FakeECS(running=1), _queued("j1")
    sb2.jobs["j1"]["risk_genre"] = None   # 행이 "안 고름" 이면 메시지에 있어도 넘기지 않는다
    dispatcher._clients = {"ecs": ecs2, "sqs": FakeSQS(), "supa": sb2}
    dispatcher.dispatch(_sqs_event({**MSG, "genre": "G01"}))
    assert "--genre" not in ecs2.runs[0]["overrides"]["containerOverrides"][0]["command"]


def test_safe_file_name_nfc():
    """INCIDENT 10-21: macOS NFD 한글 → NFC(ECS command override 는 NFC 만 받는다). 경로·제어문자 방지는 그대로."""
    import unicodedata
    nfc = "문신하고 인기 많아진 찐따.mp4"
    nfd = unicodedata.normalize("NFD", nfc)
    assert nfd != nfc and len(nfd) == 35
    for raw in (nfd, nfc):
        out = api.safe_file_name(raw)
        assert out == nfc and unicodedata.is_normalized("NFC", out)
    assert api.safe_file_name("clip_01 final (v2) #A&B!.MOV") == "clip_01 final (v2) #A&B!.mov"
    assert api.safe_file_name("plain.mp4") == "plain.mp4"
    assert api.safe_file_name(unicodedata.normalize("NFD", "../../가/나\x00.mp4")) == "가나.mp4"
    assert api.safe_file_name(unicodedata.normalize("NFD", "./.숨김.mp4")) == "숨김.mp4"
    assert api.safe_file_name(unicodedata.normalize("NFD", "한글.exe")) is None


class NfcECS(FakeECS):
    """실제 ECS 처럼 NFC 아닌 command override 를 거부(INCIDENT 10-21 의 InvalidParameterException 재현)."""
    def run_task(self, **kw):
        import unicodedata
        for c in kw["overrides"]["containerOverrides"]:
            if not all(unicodedata.is_normalized("NFC", a) for a in c.get("command") or []):
                self.runs.append(kw)
                e = Exception("Override argument must be normalized according to Unicode Normalization Form C")
                e.response = {"ResponseMetadata": {"HTTPStatusCode": 400}}
                raise e
        return super().run_task(**kw)


@pytest.mark.parametrize("raw", ["문신하고 인기 많아진 찐따.mp4", "clip 01 (final)#&.mp4", "plain.mp4"])
def test_nfd_name_presign_key_db_worker_args_agree(env, raw):
    """macOS NFD·NFC 한글·영문·공백/특수문자: presigned POST 키 = DB input_key = 워커 --input(원래 이름 없음), input_name 은 NFC, RunTask 통과."""
    import unicodedata
    sb, s3 = FakeSupa(), FakeS3()
    api._clients = {"supa": sb, "s3": s3}
    for name in {unicodedata.normalize("NFD", raw), raw}:
        r = api.handler(_ev("POST", "/jobs", {"file_name": name, "size_bytes": 1000}))
        assert r["statusCode"] == 201
        body = json.loads(r["body"])
        _, row = sb.inserted[-1]
        key = body["upload"]["fields"]["key"]
        assert key == row["input_key"] == f"uploads/{body['job_id']}/video.mp4"
        assert unicodedata.is_normalized("NFC", key) and row["input_name"] == unicodedata.normalize("NFC", raw)
        jid = body["job_id"]
        ecs, q = NfcECS(), _queued(jid)
        dispatcher._clients = {"ecs": ecs, "sqs": FakeSQS(), "supa": q}
        msg = {"v": 1, "job_id": jid, "input_key": row["input_key"], "include_copyright": False}
        assert dispatcher.dispatch(_sqs_event(msg)) == {"batchItemFailures": []}
        cmd = ecs.runs[0]["overrides"]["containerOverrides"][0]["command"]
        assert cmd[cmd.index("--input") + 1] == f"s3://up/{key}"


def test_nfd_key_rejected_last_receive_failed_with_finished_at(env):
    """핫픽스 전 상태(NFD 키 그대로)는 ECS 가 거부 — 마지막 수신에서 failed + finished_at(217c6c2), 태스크 0."""
    import unicodedata
    key = "uploads/j1/" + unicodedata.normalize("NFD", "문신.mp4")
    ecs, sb = NfcECS(), _queued("j1")
    dispatcher._clients = {"ecs": ecs, "sqs": FakeSQS(), "supa": sb}
    out = dispatcher.dispatch(_sqs_event({"v": 1, "job_id": "j1", "input_key": key, "include_copyright": False}, receives=3))
    assert out == {"batchItemFailures": [{"itemIdentifier": "m0"}]}
    j = sb.jobs["j1"]
    assert j["status"] == "failed" and j["error"].startswith("워커 시작 실패") and j["finished_at"]


# ── P0-02 베타 접근 통제 ───────────────────────────────────────────────────
import pytest as _pytest   # noqa: E402


@_pytest.mark.parametrize("meta", [
    {}, {"app_metadata": {}}, {"app_metadata": None}, {"app_metadata": {"lavcca_beta": False}},
    {"app_metadata": {"lavcca_beta": "true"}}, {"app_metadata": {"lavcca_beta": 1}},
    {"user_metadata": {"lavcca_beta": True}},   # 사용자가 스스로 고칠 수 있는 칸은 무시
])
def test_beta_gate_rejects_non_beta_users(monkeypatch, meta):
    class Sb:
        def get_user(self, token):
            return dict({"id": "u-1"}, **meta)
    monkeypatch.setattr(api, "supabase", lambda: Sb())
    for method, path in [("POST", "/jobs"), ("POST", "/jobs/j1/submit"), ("GET", "/jobs/j1/files")]:
        r = api.handler({"requestContext": {"http": {"method": method}}, "rawPath": path,
                         "headers": {"authorization": "Bearer t"}, "body": "{}"}, None)
        assert r["statusCode"] == 403 and json.loads(r["body"])["code"] == "BETA_NOT_ALLOWED"
