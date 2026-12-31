"""
API·SQS 실행 계약 안정화(2026-12-02) — 입력 경계·메시지 스키마·재시도 멱등성·비정상 상태 거부.
가짜 클라이언트만 쓴다(AWS·Supabase 호출 없음). 계약 문서: docs/AWS_BACKEND_CONTRACTS.md.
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
from test_contracts import ERROR_CODES   # noqa: E402
from test_fault_injection import world   # noqa: E402,F401
from test_lambdas import MSG, FakeECS, FakeS3, FakeSQS, FakeSupa, _ev, _job, env   # noqa: E402,F401

NOT_UPLOADING = ["queued", "running", "ok", "partial", "failed", "retry_later"]
TERMINAL = ["ok", "partial", "failed", "retry_later"]


def _body(r):
    return json.loads(r["body"])


# ── 오류 코드 표: 코드(api.py) = 테스트 표 = 문서 §1 ──────────────────────────
def test_error_codes_match_code_tests_and_doc():
    root = Path(__file__).resolve().parents[3]
    src = (root / "apps/lambdas/api.py").read_text(encoding="utf-8")
    in_code = {(int(s), c) for s, c in re.findall(r'_err\((\d{3}), "([A-Z_]+)"', src)}
    in_code |= {(s, c) for c, (s, _) in api.BUDGET_DENY.items()}   # 예산 RPC 거부 코드 → HTTP 표
    in_table = {(s, c) for s, codes in ERROR_CODES.items() for c in codes}
    assert in_code == in_table, in_code ^ in_table
    doc = (root / "docs/AWS_BACKEND_CONTRACTS.md").read_text(encoding="utf-8").split("## 2.")[0]
    assert [c for _, c in sorted(in_table) if f"`{c}`" not in doc] == []


# ── 입력 경계: 끝 줄바꿈은 $ 를 통과한다 ─────────────────────────────────
@pytest.mark.parametrize("job_id", ["j1\n", "j1\r", ""])
def test_job_id_rejects_trailing_newline_and_empty(job_id):
    assert not jobmsg.JOB_ID_RE.match(job_id)
    with pytest.raises(jobmsg.InvalidMessage):
        jobmsg.parse(json.dumps(dict(MSG, job_id=job_id, input_key=f"uploads/{job_id}/a.mp4")), "uploads/")


def test_api_path_with_trailing_newline_is_not_routed(env):
    api._clients = {"supa": FakeSupa(jobs={"j1": _job()}), "s3": FakeS3({"uploads/j1/a.mp4": 9}), "sqs": FakeSQS()}
    r = api.handler(_ev("POST", "/jobs/j1/submit\n"))
    assert r["statusCode"] == 404 and _body(r)["code"] == "ROUTE_NOT_FOUND"
    assert api._clients["sqs"].sent == []


# ── SQS 스키마: 버전은 정수 1 만(True == 1, 1.0 == 1 을 막는다) ──────────────
@pytest.mark.parametrize("v", [True, 1.0, "1"])
def test_message_version_must_be_int_1(v):
    with pytest.raises(jobmsg.InvalidMessage):
        jobmsg.parse(json.dumps(dict(MSG, v=v)), "uploads/")


def test_v1_without_optional_defers_still_parses():
    """v1 호환: 선택 필드 defers 가 없는 예전 생산자의 메시지도 읽는다."""
    body = json.dumps({"v": 1, "job_id": "j1", "input_key": "uploads/j1/a.mp4", "include_copyright": False})
    assert jobmsg.parse(body, "uploads/")["defers"] == 0


# ── API 요청: include_copyright 는 bool 만 ──────────────────────────────
@pytest.mark.parametrize("value", ["false", "true", 0, 1, None, []])
def test_create_job_rejects_non_bool_copyright_flag(env, value):
    sb = FakeSupa()
    api._clients = {"supa": sb, "s3": FakeS3()}
    r = api.handler(_ev("POST", "/jobs", {"file_name": "a.mp4", "size_bytes": 10, "include_copyright": value}))
    assert r["statusCode"] == 400 and _body(r)["code"] == "INVALID_OPTION"
    assert sb.inserted == []   # 작업 행을 만들지 않는다


@pytest.mark.parametrize("body,expected", [({}, False), ({"include_copyright": False}, False),   # PM13000: 값이 없으면 끔
                                           ({"include_copyright": True}, True)])
def test_create_job_copyright_flag_default_and_values(env, monkeypatch, body, expected):
    monkeypatch.setenv("CUSTOMER_COPYRIGHT_ENABLED", "true")   # 정식 때 켠 상태. 꺼진 상태는 test_beta_copyright_block.py
    sb = FakeSupa()
    api._clients = {"supa": sb, "s3": FakeS3()}
    r = api.handler(_ev("POST", "/jobs", dict(body, file_name="a.mp4", size_bytes=10)))
    assert r["statusCode"] == 201
    assert sb.inserted[0][1]["include_copyright"] is expected


# ── 비정상 상태 거부 ─────────────────────────────────────────────────────
@pytest.mark.parametrize("status", NOT_UPLOADING)
def test_submit_rejected_unless_uploading(env, status):
    sb, sqs = FakeSupa(jobs={"j1": _job(status=status)}), FakeSQS()
    api._clients = {"supa": sb, "s3": FakeS3({"uploads/j1/a.mp4": 9}), "sqs": sqs}
    r = api.handler(_ev("POST", "/jobs/j1/submit"))
    assert r["statusCode"] == 409 and _body(r)["code"] == "ALREADY_SUBMITTED"
    assert sqs.sent == [] and sb.jobs["j1"]["status"] == status and sb.updates == []


@pytest.mark.parametrize("status", ["uploading", "queued", "running", "failed", "retry_later"])
def test_files_rejected_unless_ok_or_partial(env, status):
    api._clients = {"supa": FakeSupa(jobs={"j1": _job(status=status)}), "s3": FakeS3({"ai-output/j1/report.pdf": 3})}
    r = api.handler(_ev("GET", "/jobs/j1/files"))
    assert r["statusCode"] == 409 and _body(r)["code"] == "RESULT_NOT_READY"


@pytest.mark.parametrize("status", ["uploading"] + TERMINAL)
def test_task_stopped_never_overrides_other_states(env, status):
    sb = FakeSupa(jobs={"j1": {"id": "j1", "status": status}})
    dispatcher._clients = {"supa": sb}
    dispatcher.task_stopped({"detail": {"lastStatus": "STOPPED", "overrides": {"containerOverrides": [
        {"name": "worker", "command": ["--job-id", "j1"]}]}, "containers": [{"name": "worker", "exitCode": 137}]}})
    assert sb.jobs["j1"]["status"] == status


def test_task_stopped_ignores_malformed_job_id(env):
    sb = FakeSupa(jobs={"j1\n": {"id": "j1\n", "status": "running"}})
    dispatcher._clients = {"supa": sb}
    r = dispatcher.task_stopped({"detail": {"lastStatus": "STOPPED", "overrides": {"containerOverrides": [
        {"name": "worker", "command": ["--job-id", "j1\n"]}]}, "containers": [{"name": "worker", "exitCode": 1}]}})
    assert r == {"skipped": "no job_id"} and sb.updates == []


# ── 재시도 멱등성: RunTask 는 실패를 돌려줬지만 태스크는 이미 떴다 ─────────────
def test_runtask_error_after_launch_does_not_start_a_second_task(world, monkeypatch):
    """응답 시간 초과 등으로 RunTask 가 예외를 냈지만 ECS 는 태스크를 띄운 경우 — 재시도가 두 번째 워커를 띄우면 안 된다."""
    real, calls = world.ecs.run_task, []

    def launched_then_timeout(**kw):
        calls.append(kw)
        real(**kw)
        if len(calls) == 1:
            raise TimeoutError("read timeout")
        return {"tasks": [{"taskArn": "arn:dup"}], "failures": []}

    monkeypatch.setattr(world.ecs, "run_task", launched_then_timeout)
    world.submit("j1")
    for _ in range(10):
        world.poll()
        world.clock.advance(200)   # 가시성 제한 시간(180초) 뒤 재전달
    assert world.ecs.started == 1 and len(world.ecs.live()) == 1
    assert world.db.jobs["j1"]["status"] == "running"
    assert world.sqs.msgs == [] and world.sqs.dlq == []
