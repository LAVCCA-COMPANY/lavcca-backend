"""AI-04 잔여: 사용자 취소(0016), 4d 실패 분류, 4g 제출 단계 길이 확인. AWS·DB 없이 가짜로."""
import io
import json
import struct
import sys
from pathlib import Path

import re

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import api          # noqa: E402
import dispatcher   # noqa: E402
from test_lambdas import FakeS3, FakeSQS, FakeSupa, _ev, _job, env   # noqa: E402,F401
from test_fault_injection import _drain, world   # noqa: E402,F401


def _call(sb, ev, s3=None, sqs=None):
    api._clients = {"supa": sb, "s3": s3 or FakeS3({"uploads/j1/a.mp4": 9}), "sqs": sqs or FakeSQS()}
    r = api.handler(ev)
    return r["statusCode"], json.loads(r["body"])


# ── 취소 ─────────────────────────────────────────────────────────────
def test_customer_retry_later_is_final_and_not_cancelable(env):
    """M2(PM 2026-12-21 4차): 고객에게 실패로 보이는 작업을 취소로 바꾸지 않는다(면제 대상 실패가 차감 대상이 되지 않게). 내부 상태명도 내지 않는다."""
    sb = FakeSupa(jobs={"j1": _job("retry_later")})
    code, body = _call(sb, _ev("POST", "/jobs/j1/cancel"))
    assert code == 409 and body["code"] == "NOT_CANCELABLE" and "retry_later" not in json.dumps(body, ensure_ascii=False)
    assert sb.jobs["j1"]["status"] == "retry_later" and sb.updates == []
    code, body = _call(sb, _ev("GET", "/jobs/j1/files"))
    assert code == 409 and "retry_later" not in json.dumps(body, ensure_ascii=False)
    assert "retry_later" in api.CANCELABLE   # 팀원(내부) lane 은 자동 재투입이 있어 그대로 취소 가능


@pytest.mark.parametrize("status", ["uploading", "queued", "running"])
def test_cancel_allowed_states(env, status):
    sb = FakeSupa(jobs={"j1": _job(status)})
    code, body = _call(sb, _ev("POST", "/jobs/j1/cancel"))
    assert (code, body["status"], body["was"]) == (200, "canceled", status)
    assert sb.jobs["j1"]["status"] == "canceled" and sb.jobs["j1"]["finished_at"]
    filters = sb.updates[-1][1] if sb.updates[-1][2].get("status") == "canceled" else sb.updates[-2][1]
    assert filters["status"] == f"eq.{status}" and filters["user_id"] == "eq.u-1"   # 조건부·본인 조건


@pytest.mark.parametrize("status", ["ok", "partial", "failed", "canceled"])
def test_finished_job_cannot_be_canceled(env, status):
    sb = FakeSupa(jobs={"j1": _job(status)})
    assert _call(sb, _ev("POST", "/jobs/j1/cancel"))[0] == 409 and sb.jobs["j1"]["status"] == status and sb.updates == []


def test_cannot_cancel_someone_elses_job(env):
    sb = FakeSupa(jobs={"j1": _job("queued", user="u-2")})
    assert _call(sb, _ev("POST", "/jobs/j1/cancel")) == (404, {"error": "작업 없음", "code": "JOB_NOT_FOUND"})
    assert sb.jobs["j1"]["status"] == "queued" and sb.updates == []


def test_cancel_queued_releases_reservation_and_dispatcher_skips(env):
    sb, sqs = FakeSupa(jobs={"j1": _job()}), FakeSQS()
    assert _call(sb, _ev("POST", "/jobs/j1/submit", {}), sqs=sqs)[0] == 202
    assert len(sb.budget.rows("j1", "reserve")) == 1
    assert _call(sb, _ev("POST", "/jobs/j1/cancel"))[0] == 200
    assert len(sb.budget.rows("j1", "release")) == 1                       # 미사용 예약 해제
    # 남은 메시지가 와도 실행되지 않는다(claim 은 queued 일 때만)
    from test_lambdas import FakeECS, _sqs_event
    ecs = FakeECS()
    dispatcher._clients = {"ecs": ecs, "sqs": FakeSQS(), "supa": sb}
    dispatcher.dispatch(_sqs_event(json.dumps(sqs.sent[0][0])))
    assert ecs.runs == [] and sb.jobs["j1"]["status"] == "canceled"


def test_cancel_loses_to_worker_finish(env):
    sb = FakeSupa(jobs={"j1": _job("running")})
    api._clients = {"supa": sb}
    job = dict(api._job_by_owner({"user_id": "eq.u-1"}, "j1", "id,status"))   # 취소가 running 을 읽은 직후
    sb.jobs["j1"]["status"] = "ok"                                          # 워커가 먼저 끝냄
    r = api.cancel_job(job, "j1", {"user_id": "eq.u-1"})
    assert r["statusCode"] == 409 and json.loads(r["body"])["code"] == "STATE_CHANGED" and sb.jobs["j1"]["status"] == "ok"


def test_canceled_running_task_is_stopped_and_settled(world, monkeypatch):
    world.submit("c1")
    world.db.jobs["c1"]["user_id"] = "u"
    _drain(world, rounds=2)
    assert world.db.jobs["c1"]["status"] == "running" and len(world.ecs.live()) == 1
    world.db.jobs["c1"].update(status="canceled", finished_at=world.clock.t.isoformat())   # API cancel_job 과 같은 결과
    assert dispatcher.reconcile()["stopped"] == ["c1"]
    arn, task = next(iter(world.ecs.tasks.items()))
    assert task["status"] == "STOPPING" and task["reason"] == "lavcca: 사용자 취소"
    out = dispatcher.task_stopped(world.ecs.stopped_event(arn, 75))
    assert out["marked_failed"] in ([], None, False) and world.db.jobs["c1"]["status"] == "canceled"   # 취소 유지
    assert len(world.db.budget.rows("c1", "settle")) == 1                  # 실제 실행분 정산(비용 삭제 없음)
    world.clock.advance(5000)
    assert dispatcher.reconcile()["stopped"] == []                         # 오래된 취소는 다시 보지 않는다


# ── 4d 실패 분류 ──────────────────────────────────────────────────────
@pytest.mark.parametrize("status,error,code,retry", [
    ("failed", "VIDEO_TOO_LONG: 영상 길이 2000.0초 > 상한 1800초(+허용 1초)", "VIDEO_TOO_LONG", False),
    ("failed", "VIDEO_UNREADABLE: 영상 길이를 읽을 수 없음(ffprobe)", "INVALID_INPUT", False),
    ("failed", "BUDGET_EXCEEDED: 예산 확인에서 실행 거부", "BUDGET", False),
    ("failed", "HALTED: 예산 확인에서 실행 거부", "BUDGET", False),
    ("failed", "워커 시작 실패: ClientError", "INFRA_TRANSIENT", True),
    ("failed", "태스크 중지(exit=137): Essential container exited", "INFRA_TRANSIENT", True),
    ("failed", "태스크 기동 실패: CannotPullContainerError", "INFRA_TRANSIENT", True),
    ("failed", "대기열에서 처리되지 않음(시간 초과)", "INFRA_TRANSIENT", True),
    ("failed", "S3 업로드 실패: EndpointConnectionError: x", "INFRA_TRANSIENT", True),
    ("failed", "NoSpeechError: 말소리를 찾지 못함(전사 0구간) — 분석할 발화 없음", "NO_SPEECH", False),   # ai #27 → 워커 형식
    ("failed", "NoAudioError: 오디오 트랙 없음 — 소리가 없는 영상은 분석할 수 없음", "NO_AUDIO", False),
    ("failed", "RuntimeError: Gemini 전사 실패(서비스 측 API 크레딧·결제 문제, 고객 영상 문제 아님): 402", "SYSTEM_FAILURE", False),
    ("failed", "판정 누락: risk", "SYSTEM_FAILURE", False),
    ("failed", None, "SYSTEM_FAILURE", False),
    ("retry_later", "Gemini 일시 장애로 판정 누락: a", "MODEL_TRANSIENT", True),
    ("retry_later", "대기열 지연 한도 초과", "INFRA_TRANSIENT", True),
    ("retry_later", "태스크 중지 요청(SIGTERM)", "INFRA_TRANSIENT", True),
    ("partial", "NATAM 일부 미검사: C축 판정 실패 — SAFE 로 읽지 말 것", "PARTIAL_JUDGMENT", False),
    ("canceled", "사용자 취소(running)", "CANCELED", False),
    ("partial", "LLM_BUDGET_EXCEEDED: 분석 예산 한도로 일부 미판정(단계 tier2, Tier2 보류 2건) — SAFE 로 읽지 말 것",
     "LLM_BUDGET_EXCEEDED", False),
    ("failed", "LLM_BUDGET_EXCEEDED: 분석 예산 한도로 중단. RuntimeError: 대기열", "LLM_BUDGET_EXCEEDED", False),
    ("failed", "BUDGET_EXCEEDED: 예산 확인에서 실행 거부", "BUDGET", False),   # 실행 전 예산 거부와는 다른 코드
])
def test_failure_classes(status, error, code, retry):
    f = api.classify_failure(status, error)
    assert (f["code"], f["retryable"]) == (code, retry) and f["message"] and f["category"] == api.FAILURE[code][0]


# ── C-11·C-12(PM 2026-12-18) ─────────────────────────────────────────
@pytest.mark.parametrize("status,error,code,retry", [
    ("failed", "LLM_RESULT_UNKNOWN: LLM 결과 불명확(과금 여부 모름) 재시도 상한 소진 — 자동 재실행 안 함. RuntimeError: x",
     "LLM_RESULT_UNKNOWN", False),
    ("partial", "LLM_RESULT_UNKNOWN: LLM 결과 불명확으로 일부 미판정(단계 natam) — 자동 재실행 안 함, SAFE 로 읽지 말 것",
     "PARTIAL_JUDGMENT", False),
    ("partial", "PARTIAL_RECORD_ONLY: 기록용 항목 일부 판정 불가(C01) — 최종 등급 축은 완전, 판정 불가 항목은 SAFE 로 읽지 말 것",
     "PARTIAL_RECORD_ONLY", False),
    ("partial", "LLM_BUDGET_EXCEEDED: 분석 예산 한도로 일부 미판정(단계 natam) — SAFE 로 읽지 말 것", "LLM_BUDGET_EXCEEDED", False),
    ("failed", "RuntimeError: lavcca-proxy: UPSTREAM_ERROR", "SYSTEM_FAILURE", False),   # 앞머리 없으면 기존 분류 그대로
    ("retry_later", "Gemini 일시 장애로 판정 누락: a", "MODEL_TRANSIENT", True),
])
def test_c11_c12_classes(status, error, code, retry):
    f = api.classify_failure(status, error)
    assert (f["code"], f["retryable"], f["category"]) == (code, retry, api.FAILURE[code][0])
    unknown_partial = status == "partial" and error.startswith("LLM_RESULT_UNKNOWN")
    assert ("AI 응답을 확인하지 못해" in f["message"]) is unknown_partial
    assert status != "partial" or "안전으로 보지 마세요" in f["message"]


def test_c11_c12_never_change_status_or_retry():
    # 분류는 읽기 전용 — 새 코드는 모두 자동 재시도 대상이 아니고 partial 은 partial 분류로만 간다
    assert api.FAILURE["PARTIAL_RECORD_ONLY"][0] == api.FAILURE["PARTIAL_JUDGMENT"][0] == "partial"
    assert api.FAILURE["LLM_RESULT_UNKNOWN"][1] is False and api.FAILURE["PARTIAL_RECORD_ONLY"][1] is False


def test_success_and_in_progress_have_no_failure():
    assert [api.classify_failure(s, None) for s in ("ok", "uploading", "queued", "running")] == [None] * 4


def test_dispatcher_budget_denial_text_is_classified_as_budget():
    src = (Path(api.__file__).parent / "dispatcher.py").read_text(encoding="utf-8")
    assert '_failed(f"{code}: 예산 확인에서 실행 거부"' in src   # code = BUDGET_* / HALTED — 문구를 바꾸면 분류도 고친다


# ── 4g 제출 단계 길이 ────────────────────────────────────────────────────
def _box(kind, payload):
    return struct.pack(">I", 8 + len(payload)) + kind + payload


def mp4(seconds, ts=1000, v1=False, moov_last=True):
    if v1:
        mvhd = _box(b"mvhd", b"\x01\0\0\0" + b"\0" * 16 + struct.pack(">IQ", ts, int(seconds * ts)) + b"\0" * 80)
    else:
        mvhd = _box(b"mvhd", b"\0\0\0\0" + b"\0" * 8 + struct.pack(">II", ts, int(seconds * ts)) + b"\0" * 80)
    moov, parts = _box(b"moov", mvhd), [_box(b"ftyp", b"isom\0\0\0\0"), _box(b"mdat", b"\0" * 5000)]
    return b"".join(parts + [moov] if moov_last else [parts[0], moov, parts[1]])


class RangeS3(FakeS3):
    def __init__(self, key, data, ctype="video/mp4"):
        super().__init__({key: (len(data), ctype)})
        self.data, self.gets = data, 0

    def get_object(self, Bucket, Key, Range):
        self.gets += 1
        a, b = map(int, Range[6:].split("-"))
        return {"Body": io.BytesIO(self.data[a:b + 1])}


@pytest.mark.parametrize("kw", [{}, {"v1": True}, {"moov_last": False}])
def test_probe_reads_real_duration(env, kw):
    s3 = RangeS3("uploads/j1/a.mp4", mp4(1234.5, **kw))
    api._clients = {"s3": s3}
    assert api.probe_duration("uploads/j1/a.mp4", len(s3.data)) == pytest.approx(1234.5) and s3.gets <= 4


@pytest.mark.parametrize("data", [b"\0" * 64, b"garbage!" * 8, mp4(10)[:40]])
def test_probe_gives_up_on_unknown_or_truncated(env, data):
    api._clients = {"s3": RangeS3("uploads/j1/a.mp4", data)}
    assert api.probe_duration("uploads/j1/a.mp4", len(data)) is None


@pytest.mark.parametrize("lane_env,limit,seconds,code", [
    ("public", "1800", 1801.0, 202), ("public", "1800", 1802.5, 400), ("sandbox", "900", 901.5, 400), ("sandbox", "900", 899, 202)])
def test_submit_blocks_too_long_before_reservation(env, monkeypatch, lane_env, limit, seconds, code):
    monkeypatch.setenv("MAX_VIDEO_SEC", "1800")
    monkeypatch.setenv("SANDBOX_MAX_VIDEO_SEC", "900")
    monkeypatch.setenv("SANDBOX_QUEUE_URL", "sq")
    sb, sqs, s3 = FakeSupa(jobs={"j1": _job()}), FakeSQS(), RangeS3("uploads/j1/a.mp4", mp4(seconds))
    api._clients = {"supa": sb, "s3": s3, "sqs": sqs}
    r = api._submit(sb.jobs["j1"], "j1", {"p_principal": None, "p_user_id": "u-1"},
                    "SANDBOX_QUEUE_URL" if lane_env == "sandbox" else "QUEUE_URL", {})
    assert r["statusCode"] == code
    if code == 400:
        assert json.loads(r["body"])["code"] == "VIDEO_TOO_LONG"
        assert sb.jobs["j1"]["status"] == "uploading" and sb.budget.rows("j1") == [] and sqs.sent == []   # 예약·큐 0 = 비용 0


@pytest.mark.parametrize("seconds,code", [(899, 202), (901.5, 400)])
def test_customer_submit_limit_is_900_seconds(env, monkeypatch, seconds, code):
    """S-7(PM 2026-12-21): 고객 경로만 900초. 공용 lane 의 내부 제출 상한(1800, 위 시험)은 그대로."""
    monkeypatch.setenv("MAX_VIDEO_SEC", "1800")
    sb, s3 = FakeSupa(jobs={"j1": _job()}), RangeS3("uploads/j1/a.mp4", mp4(seconds))
    status, body = _call(sb, _ev("POST", "/jobs/j1/submit", {}), s3=s3)[:2]
    assert status == code and (code == 202 or body["code"] == "VIDEO_TOO_LONG")
    assert code == 202 or (sb.jobs["j1"]["status"] == "uploading" and sb.budget.rows("j1") == [])


def test_submit_unreadable_or_other_format_falls_back_to_worker(env, monkeypatch):
    monkeypatch.setenv("MAX_VIDEO_SEC", "1800")
    sb, s3 = FakeSupa(jobs={"j1": _job()}), RangeS3("uploads/j1/a.mp4", b"\0" * 100)
    assert _call(sb, _ev("POST", "/jobs/j1/submit", {}), s3=s3)[0] == 202
    job = dict(_job(), input_key="uploads/j1/a.mkv")
    sb2 = FakeSupa(jobs={"j1": job})
    s3b = FakeS3({"uploads/j1/a.mkv": 9})
    assert _call(sb2, _ev("POST", "/jobs/j1/submit", {}), s3=s3b)[0] == 202   # get_object 없음 = 읽지 않는다


# ── DLQ·실패 작업 관리자 재처리 ─────────────────────────────────────────────
def _failed_after_dlq(world):
    """RunTask 가 계속 실패 → 마지막 수신에 failed + DLQ (기존 경로)."""
    world.ecs.fail = True
    world.submit("d1")
    _drain(world, rounds=20, step=200)
    world.ecs.fail = False
    assert world.db.jobs["d1"]["status"] == "failed" and len(world.sqs.dlq) == 1


def test_redrive_is_dry_run_by_default_and_needs_approval(world):
    _failed_after_dlq(world)
    out = dispatcher.redrive({"job_ids": ["d1"]})
    assert out["dry_run"] and out["jobs"][0]["verdict"] == "would_requeue" and world.db.jobs["d1"]["status"] == "failed"
    with pytest.raises(ValueError):
        dispatcher.redrive({"job_ids": ["d1"], "dry_run": False})          # 승인 기록 없음
    for bad in ([], ["a"] * 6, ["../x"], "d1"):
        with pytest.raises(ValueError):
            dispatcher.redrive({"job_ids": bad})
    assert world.sqs.msgs == [] and world.ecs.started == 0


def test_redrive_runs_once_with_new_reservation_then_hits_run_cap(world, monkeypatch):
    _failed_after_dlq(world)
    old_error = world.db.jobs["d1"]["error"]
    out = dispatcher.redrive({"job_ids": ["d1", "d1"], "dry_run": False, "approval": "PM-20261215-1"})
    assert [j["verdict"] for j in out["jobs"]] == ["requeued", "skip: failed 아님"]   # 같은 id 두 번 = 한 번만
    assert world.db.jobs["d1"]["status"] == "queued" and old_error in world.db.jobs["d1"]["error"]   # 이력 보존
    _drain(world, rounds=3, step=60)
    assert world.ecs.started == 1 and world.db.jobs["d1"]["status"] == "running"
    assert len(world.db.budget.rows("d1", "bind")) == 1                    # 새 예약에 묶임(예산 경로 그대로)
    world.db.jobs["d1"].update(status="failed", error="워커 시작 실패: X")
    monkeypatch.setenv("REDRIVE_MAX_RUNS", "1")
    out = dispatcher.redrive({"job_ids": ["d1"], "dry_run": False, "approval": "PM-20261215-2"})
    assert out["jobs"][0]["verdict"].startswith("skip: 실행 1회") and world.db.jobs["d1"]["status"] == "failed"


def test_redrive_never_touches_other_states_or_lanes(world):
    for jid, st in (("o", "ok"), ("r", "running"), ("c", "canceled")):
        world.submit(jid)
        world.db.jobs[jid]["status"] = st
    world.submit("s")
    world.db.jobs["s"].update(status="failed", lane="sandbox")
    world.sqs.msgs.clear()
    out = dispatcher.redrive({"job_ids": ["o", "r", "c", "s"], "dry_run": False, "approval": "PM-x"})
    assert all(j["verdict"].startswith("skip") for j in out["jobs"]) and world.sqs.msgs == []
    assert [world.db.jobs[j]["status"] for j in ("o", "r", "c", "s")] == ["ok", "running", "canceled", "failed"]


# ── R-D4(PM 2026-12-18): 결과 불명확 실패는 따로 허용해야만 재처리 ──────────────
def test_redrive_skips_result_unknown_unless_explicitly_allowed(world):
    _failed_after_dlq(world)
    world.db.jobs["d1"]["error"] = "LLM_RESULT_UNKNOWN: LLM 결과 불명확(과금 여부 모름) 재시도 상한 소진 — 자동 재실행 안 함. x"
    world.sqs.msgs.clear()
    for ev in ({}, {"dry_run": False, "approval": "PM-x"}, {"dry_run": False, "approval": "PM-x", "allow_unknown_result": "true"}):
        out = dispatcher.redrive(dict({"job_ids": ["d1"]}, **ev))
        assert out["jobs"][0]["verdict"].startswith("skip: 결과 불명확") and world.db.jobs["d1"]["status"] == "failed"
    assert world.sqs.msgs == []                                             # 문자열 "true" 는 허용 아님(불리언 true 만)
    out = dispatcher.redrive({"job_ids": ["d1"], "allow_unknown_result": True})
    assert out["jobs"][0]["verdict"] == "would_requeue" and world.db.jobs["d1"]["status"] == "failed"   # dry_run 기본
    out = dispatcher.redrive({"job_ids": ["d1"], "dry_run": False, "approval": "PM-y", "allow_unknown_result": True})
    assert out["jobs"][0]["verdict"] == "requeued" and world.db.jobs["d1"]["status"] == "queued"


def test_redrive_lambda_is_admin_invoke_only_with_minimal_role():
    t = (Path(__file__).resolve().parents[3] / "infra/aws/cloudformation/lavcca-api-dev.yaml").read_text(encoding="utf-8")
    block = lambda name: re.search(rf"\n  {name}:[^\n]*\n([\s\S]*?)(?=\n  [A-Za-z]+:\n|\n  # )", t).group(1)   # noqa: E731
    fn, role = block("RedriveFunction"), block("RedriveRole")
    assert "Handler: dispatcher.redrive" in fn and "Role: !GetAtt RedriveRole.Arn" in fn
    # 기본은 셋 다 만들지 않는다(IAM 역할 신설은 별도 PM 승인) — RedriveEnabled="true" 일 때만
    assert re.search(r'RedriveEnabled:\n    Type: String\n    Default: "false"', t) and 'RedriveOn: !Equals [!Ref RedriveEnabled, "true"]' in t
    assert all("Condition: RedriveOn" in block(n) for n in ("RedriveFunction", "RedriveRole", "RedriveLogGroup"))
    assert "!GetAtt RedriveFunction.Arn" not in t and "FunctionName: !Ref RedriveFunction" not in t   # 트리거·호출 허용 없음
    assert "ReservedConcurrentExecutions" not in fn                     # 계정 동시 실행 할당량을 더 묶지 않는다
    assert sorted(a.strip() for a in re.findall(r"Action: \[?([a-z:A-Z, ]+)\]?", role)) == sorted(
        ["sts:AssumeRole", "sqs:SendMessage", "secretsmanager:GetSecretValue", "logs:CreateLogStream, logs:PutLogEvents"])
    assert re.findall(r"^\s{10}([A-Z_]+):", fn.split("Variables:")[1], re.M) == ["QUEUE_URL", "REDRIVE_MAX_RUNS", "SUPABASE_SECRET_ARN"]


def test_submit_length_limits_match_worker_limits():
    root = Path(__file__).resolve().parents[3] / "infra/aws/cloudformation"
    api_t = (root / "lavcca-api-dev.yaml").read_text(encoding="utf-8")
    sbx_t = (root / "lavcca-sandbox-dev.yaml").read_text(encoding="utf-8")
    assert 'MAX_VIDEO_SEC: "1800"' in api_t and 'SANDBOX_MAX_VIDEO_SEC: "900"' in api_t
    assert '{ Name: MAX_VIDEO_SEC, Value: "900" }' in sbx_t   # 공용 워커는 기본·상한 1800(worker.MAX_VIDEO_SEC_CAP)
