"""
POST /jobs 요청 키(Idempotency-Key) 멱등 처리(PM 2026-12-22, 0020). 가짜 DB 는 0020 함수와 같은 규칙:
사용자 잠금 아래 (user_id, 키) 조회 → 있으면 replay·mismatch(한도 안 셈) → 없으면 한도 확인 후 생성.
DB 쪽(실제 잠금·고유 색인·롤백)은 infra/supabase/tests/run_isolated_0020.sh.
"""
import json
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import api   # noqa: E402
from test_lambdas import FakeS3, FakeSupa, _ev, env   # noqa: E402,F401

USER2 = {"id": "u-2", "app_metadata": {"lavcca_beta": True}}


class KeyedSupa(FakeSupa):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.lock, self.calls = threading.Lock(), []

    def rpc(self, fn, args):
        if fn.startswith("lavcca_budget_"):
            return self.budget.call(fn, args)
        self.calls.append(fn)
        if fn != "lavcca_create_job_keyed":
            return super().rpc(fn, args)
        with self.lock:   # pg_advisory_xact_lock
            mine = [j for j in self.jobs.values() if j["user_id"] == args["p_user_id"]]
            old = next((j for j in mine if j.get("idempotency_key") == args["p_idempotency_key"]), None)
            if old:
                if old["request_hash"] != args["p_request_hash"]:
                    return {"result": "mismatch"}
                return {"result": "replay", "job_id": old["id"], "status": old["status"],
                        "input_key": old["input_key"], "input_name": old["input_name"]}
            if self.used + len(mine) >= args["p_daily_limit"]:
                return {"result": "limit"}
            self.jobs[args["p_id"]] = {"id": args["p_id"], "user_id": args["p_user_id"], "status": "uploading",
                                       "input_key": args["p_input_key"], "input_name": args["p_input_name"],
                                       "include_copyright": args["p_include_copyright"],
                                       "idempotency_key": args["p_idempotency_key"], "request_hash": args["p_request_hash"]}
            return {"result": "created"}


@pytest.fixture
def on(env, monkeypatch):
    monkeypatch.setenv("CREATE_IDEMPOTENCY_ENABLED", "true")


def _post(sb, key="key-0001-abcd", body=None, user=None):
    if user:
        sb.user = user
    api._clients = {"supa": sb, "s3": FakeS3()}
    ev = _ev("POST", "/jobs", body or {"file_name": "a.mp4", "size_bytes": 10})
    if key is not None:
        ev["headers"]["idempotency-key"] = key
    r = api.handler(ev)
    return r["statusCode"], json.loads(r["body"])


def test_replay_returns_same_job_without_second_row(on):
    sb = KeyedSupa()
    s1, b1 = _post(sb)
    s2, b2 = _post(sb)
    assert (s1, s2) == (201, 200) and b1["job_id"] == b2["job_id"] and len(sb.jobs) == 1
    assert b2["replayed"] is True and "replayed" not in b1
    assert b2["upload"]["fields"]["key"] == b1["upload"]["fields"]["key"] == f"uploads/{b1['job_id']}/video.mp4"   # 같은 입력 키


def test_response_loss_retry_does_not_consume_limit_twice(on, monkeypatch):
    """첫 요청은 서버에서 성공(응답만 유실)해 한도에 닿았다 — 같은 키 재시도는 429 가 아니라 같은 작업."""
    monkeypatch.setenv("DAILY_JOB_LIMIT", "1")
    sb = KeyedSupa()
    first, _ = _post(sb)   # 클라이언트는 이 응답을 못 받았다고 본다
    status, body = _post(sb)
    assert (first, status) == (201, 200) and len(sb.jobs) == 1
    assert _post(sb, key="key-0002-abcd")[0] == 429   # 새 키는 한도에 걸린다 — 한도는 1건만 썼다


def test_same_key_different_body_is_409(on, monkeypatch):
    monkeypatch.setenv("CUSTOMER_COPYRIGHT_ENABLED", "true")
    sb = KeyedSupa()
    _post(sb)
    for body in ({"file_name": "b.mp4", "size_bytes": 10}, {"file_name": "a.mp4", "size_bytes": 11},
                 {"file_name": "a.mp4", "size_bytes": 10, "include_copyright": True}):
        status, b = _post(sb, body=body)
        assert status == 409 and b == {"code": "IDEMPOTENCY_KEY_REUSED",
                                       "error": "이전 요청과 내용이 달라 접수할 수 없습니다. 이전 요청의 상태를 확인해 주세요."}
    assert len(sb.jobs) == 1


def test_fingerprint_uses_normalized_input(on):
    """기본값·파일명 정규화 뒤 같은 요청이면 같은 내용(include_copyright 생략 = false, PM13000)."""
    sb = KeyedSupa()
    _post(sb, body={"file_name": "A.MP4", "size_bytes": 10})
    assert _post(sb, body={"file_name": "A.mp4", "size_bytes": 10, "include_copyright": False})[0] == 200


def test_other_users_same_key_is_independent(on):
    sb = KeyedSupa()
    _, b1 = _post(sb)
    s2, b2 = _post(sb, user=USER2)
    assert s2 == 201 and b1["job_id"] != b2["job_id"] and len(sb.jobs) == 2


def test_no_key_or_switch_off_keeps_current_behaviour(env, monkeypatch):
    sb = KeyedSupa()
    assert _post(sb)[0] == 201 and sb.calls == ["lavcca_create_job"]   # 스위치 꺼짐: 키를 보지 않는다(0020 전 배포 안전)
    monkeypatch.setenv("CREATE_IDEMPOTENCY_ENABLED", "true")
    assert _post(sb, key=None)[0] == 201 and sb.calls[-1] == "lavcca_create_job"
    assert len(sb.inserted) == 2 and sb.jobs == {}   # 기존 함수 경로(FakeSupa 는 inserted 에 적는다)


@pytest.mark.parametrize("bad", ["", "short", "key with space"])
def test_bad_key_with_switch_off_is_ignored(env, bad):
    sb = KeyedSupa()   # 스위치 꺼짐: 형식이 틀린 키도 보지 않는다(헤더를 먼저 보내는 클라이언트가 깨지지 않음)
    assert _post(sb, key=bad)[0] == 201 and sb.calls == ["lavcca_create_job"]


@pytest.mark.parametrize("bad", ["", "short", "x" * 65, "key with space", "키-0001-abcd", "key-0001\n", "a/b-cdefgh"])
def test_bad_key_is_400_and_no_db_call(on, bad):
    sb = KeyedSupa()
    status, b = _post(sb, key=bad)
    assert status == 400 and b == {"code": "INVALID_IDEMPOTENCY_KEY", "error": "요청을 확인할 수 없습니다. 접수 상태를 확인해 주세요."} and sb.calls == []


def test_after_submit_replay_gives_no_upload_form(on):
    sb = KeyedSupa()
    _, b1 = _post(sb)
    for st, shown in (("queued", "queued"), ("running", "analyzing"), ("ok", "done"), ("canceled", "canceled")):
        sb.jobs[b1["job_id"]]["status"] = st
        status, b = _post(sb)
        assert status == 200 and b == {"job_id": b1["job_id"], "display_status": shown, "replayed": True}


def test_concurrent_same_key_creates_one_job(on):
    sb = KeyedSupa()
    gate, out = threading.Barrier(8), []
    real = sb.rpc
    sb.rpc = lambda fn, args: (gate.wait(), real(fn, args))[1]   # 8개가 동시에 DB 에 닿게
    api._clients = {"supa": sb, "s3": FakeS3()}

    def go():
        ev = _ev("POST", "/jobs", {"file_name": "a.mp4", "size_bytes": 10})
        ev["headers"]["idempotency-key"] = "key-race-0001"
        out.append(api.handler(ev))
    ts = [threading.Thread(target=go) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    codes = sorted(r["statusCode"] for r in out)
    assert codes == [200] * 7 + [201] and len(sb.jobs) == 1
    assert len({json.loads(r["body"])["job_id"] for r in out}) == 1


def test_fault_exempt_path_uses_keyed_function_with_exempt_args(on, monkeypatch):
    """0019 스위치와 함께: 같은 함수(0020)에 면제 인자를 넘기고, 한도면 변환 불가 목록으로 한 번 더."""
    monkeypatch.setenv("DAILY_FAULT_EXEMPT_MAX", "3")
    calls, sb = [], KeyedSupa()
    replies = iter([{"result": "limit"}, {"result": "created"}])
    monkeypatch.setattr(sb, "rpc", lambda fn, args: calls.append((fn, args)) or next(replies))
    monkeypatch.setattr(api, "_unconvertible_recent", lambda uid: ["j-x"])
    assert _post(sb)[0] == 201
    assert [c[0] for c in calls] == ["lavcca_create_job_keyed"] * 2
    assert calls[0][1]["p_exempt_max"] == 3 and calls[1][1]["p_unconvertible"] == ["j-x"]
    assert calls[0][1]["p_idempotency_key"] == "key-0001-abcd" and len(calls[0][1]["p_request_hash"]) == 64


@pytest.mark.parametrize("reply", [None, True, {"result": "x"}, []])
def test_unexpected_keyed_reply_is_503(on, monkeypatch, reply):
    sb = KeyedSupa()
    monkeypatch.setattr(sb, "rpc", lambda fn, args: reply)
    status, b = _post(sb)
    assert status == 503 and b["code"] == "UPSTREAM_UNAVAILABLE"
