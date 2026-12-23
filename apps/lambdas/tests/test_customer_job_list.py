"""
S-8(PM 2026-12-21) 고객 작업 목록 GET /jobs: 본인 작업만·키셋 커서·끝난 작업은 중립 표시. S3 는 partial 행의 미판정 확인에만 읽는다(PM 55차).
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import copy   # noqa: E402

import api   # noqa: E402
from test_customer_api import FIX, _lost, _lost_copyright_ok   # noqa: E402
from test_lambdas import FakeSupa, _ev, env   # noqa: E402,F401
from test_fault_injection import _match   # noqa: E402

ITEM_KEYS = {"job_id", "display_status", "input_name", "include_copyright", "created_at", "submitted_at", "finished_at", "size_bytes"}


class ListSupa(FakeSupa):
    """PostgREST 목록 조회 흉내: eq·or(키셋)·order created_at.desc,id.desc·limit. 보낸 필터는 selects 에 남긴다."""
    def select(self, table, params):
        self.selects = getattr(self, "selects", []) + [dict(params)]
        assert table == "jobs" and params["order"] == "created_at.desc,id.desc"
        rows = [j for j in self.jobs.values() if _match(j, "user_id", params["user_id"])]
        if "or" in params:
            at, jid = params["or"].split('"')[1], params["or"].rsplit("id.lt.", 1)[1].rstrip(")")
            assert params["or"] == f'(created_at.lt."{at}",and(created_at.eq."{at}",id.lt.{jid}))'
            rows = [j for j in rows if (j["created_at"], j["id"]) < (at, jid)]
        rows.sort(key=lambda j: (j["created_at"], j["id"]), reverse=True)
        return [dict(j) for j in rows[:int(params["limit"])]]


class NoS3:
    def __getattr__(self, name):
        raise AssertionError(f"목록이 S3 를 읽음: {name}")


def _world(n=0, **extra):
    jobs = {f"j{i:02d}": {"id": f"j{i:02d}", "user_id": "u-1", "status": "ok", "input_name": f"{i}.mp4", "include_copyright": True,
                          "created_at": f"2026-12-20T01:00:{i // 2:02d}+00:00",   # 두 건씩 같은 시각(동률은 id 로 가른다)
                          "submitted_at": None, "finished_at": None, "input_bytes": 1000 + i,
                          "error": "RuntimeError: secret at s3://lake/x", "input_key": "uploads/x/a.mp4",
                          "report_prefix": "s3://lake/ai-output/x/", "llm_cost_usd": 0.3} for i in range(n)}
    jobs.update(extra)
    sb = ListSupa(jobs=jobs)
    api._clients = {"supa": sb, "s3": NoS3()}
    return sb


def _get(query=None):
    r = api.handler(dict(_ev("GET", "/jobs"), queryStringParameters=query))
    assert not [t for t in ("s3://", "secret", "uploads/", "usd", "u-1", "u-2") if t in r["body"]], r["body"]
    return r["statusCode"], json.loads(r["body"])


def test_lists_only_own_jobs_newest_first_without_s3(env):
    other = {"id": "zz", "user_id": "u-2", "status": "ok", "created_at": "2026-12-21T00:00:00+00:00", "input_name": "남의것.mp4"}
    sb = _world(3, zz=other)
    code, body = _get()
    assert code == 200 and [j["job_id"] for j in body["jobs"]] == ["j02", "j01", "j00"] and body["next_cursor"] is None
    assert all(set(j) == ITEM_KEYS for j in body["jobs"]) and body["jobs"][0]["size_bytes"] == 1002
    sent = sb.selects[-1]
    assert sent["user_id"] == "eq.u-1" and sent["limit"] == "21"   # 소유자 필터는 서버가 붙인다, 기본 20(+1 = 다음 쪽 확인)
    assert not {"error", "user_id", "input_key", "llm_cost_usd"} & set(sent["select"].split(","))


def test_query_cannot_widen_owner(env):
    sb = _world(2, zz={"id": "zz", "user_id": "u-2", "status": "ok", "created_at": "2026-12-21T00:00:00+00:00"})
    code, body = _get({"user_id": "u-2", "all": "1", "owner": "u-2"})
    assert code == 200 and "zz" not in [j["job_id"] for j in body["jobs"]] and sb.selects[-1]["user_id"] == "eq.u-1"


def test_cursor_pages_are_stable_when_new_jobs_arrive(env):
    sb = _world(7)
    seen, cursor, pages = [], None, 0
    while True:
        code, body = _get({"limit": "3", **({"cursor": cursor} if cursor else {})})
        assert code == 200 and len(body["jobs"]) <= 3
        seen += [j["job_id"] for j in body["jobs"]]
        pages += 1
        if pages == 1:   # 첫 쪽을 본 뒤 새 작업이 생긴다 — 다음 쪽이 밀리거나 겹치지 않아야 한다
            sb.jobs["new"] = dict(sb.jobs["j00"], id="new", created_at="2026-12-21T09:00:00+00:00")
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert seen == [f"j{i:02d}" for i in range(6, -1, -1)] and pages == 3


@pytest.mark.parametrize("status,display", [("uploading", "waiting_upload"), ("queued", "queued"), ("running", "analyzing"),
                                            ("ok", "finished"), ("partial", "finished"), ("failed", "failed"),
                                            ("retry_later", "failed"), ("canceled", "canceled")])
def test_finished_jobs_are_shown_neutrally(env, status, display):
    """결과 상태를 모르는 목록은 done·done_partial 을 쓰지 않는다 — 완료·부분은 GET /jobs/{id} 가 답한다."""
    _world(0, a={"id": "a", "user_id": "u-1", "status": status, "created_at": "2026-12-20T01:00:00+00:00"})
    job = _get()[1]["jobs"][0]
    assert job["display_status"] == display and job["size_bytes"] is None and "duration_sec" not in job and "status" not in job


@pytest.mark.parametrize("query,code", [
    ({"limit": "0"}, "INVALID_LIMIT"), ({"limit": "51"}, "INVALID_LIMIT"), ({"limit": "abc"}, "INVALID_LIMIT"),
    ({"limit": "-1"}, "INVALID_LIMIT"), ({"limit": "٣"}, "INVALID_LIMIT"), ({"limit": "9" * 5000}, "INVALID_LIMIT"),
    ({"cursor": "not-base64!"}, "INVALID_CURSOR"), ({"cursor": ""}, "INVALID_CURSOR"),
    ({"cursor": "WyIyMDI2LTEyLTIwVDAxOjAwOjAwKzAwOjAwIiwgImEpLHVzZXJfaWQuZXEudS0yIl0"}, "INVALID_CURSOR"),   # id 에 필터 문법
    ({"cursor": "WyIyMDI2IiwgImoxIl0"}, "INVALID_CURSOR"),                                                     # 시각 형식 아님
])
def test_bad_limit_and_cursor_are_rejected(env, query, code):
    sb = _world(2)
    status, body = _get(query)
    assert status == 400 and body["code"] == code and not getattr(sb, "selects", [])   # DB 조회 전 거부


def test_limit_max_and_auth(env):
    _world(60)
    code, body = _get({"limit": "50"})
    assert code == 200 and len(body["jobs"]) == 50 and body["next_cursor"]
    r = api.handler(dict(_ev("GET", "/jobs"), headers={}))
    assert r["statusCode"] == 401


# ── PM 55차: 과거 partial 중 필수 분석 전부 미판정 작업은 목록에서도 실패 ─────────────────────────
class CountS3:
    def __init__(self, objects):
        self.objects, self.reads = objects, []

    def get_object(self, Bucket, Key):
        self.reads.append(Key)
        return {"Body": __import__("io").BytesIO(self.objects[Key])}


def _stored(jid, case, mutate=None):
    c = copy.deepcopy(FIX[case])
    if mutate:
        mutate(c["report"], c["job_result"])
        c["job_result"]["job_id"] = jid
    return {f"ai-output/{jid}/_internal/{n}.json": json.dumps(c[n]).encode() for n in ("report", "job_result")}


def _row(jid, status, at):
    return {"id": jid, "user_id": "u-1", "status": status, "include_copyright": True, "report_prefix": None,
            "created_at": f"2026-12-20T01:00:0{at}+00:00"}


def test_past_partial_without_required_judgment_is_failed_in_the_list_too(env):
    sb = _world(0, a=_row("a", "partial", 1), b=_row("b", "partial", 2), c=_row("c", "partial", 3), d=_row("d", "partial", 4),
                e=_row("e", "ok", 5))
    s3 = CountS3({**_stored("a", "ok_copyright_care", _lost), **_stored("b", "ok_copyright_care", _lost_copyright_ok),
                  **_stored("c", "partial_b_failed")})   # d 는 원본이 없다 → 단정하지 않는다
    api._clients["s3"] = s3
    code, body = _get()
    assert code == 200 and {j["job_id"]: j["display_status"] for j in body["jobs"]} == {
        "a": "failed", "b": "failed", "c": "finished", "d": "finished", "e": "finished"}
    assert all(set(j) == ITEM_KEYS for j in body["jobs"]) and not [k for k in s3.reads if "/e/" in k]   # ok 행은 읽지 않는다
    assert all(sb.jobs[k]["status"] == "partial" for k in "abcd")   # 저장된 상태는 그대로


def test_a_stuck_read_does_not_hold_the_list(env, monkeypatch):
    """QA(PM 55차): 원본 읽기 하나가 멈춰도 목록은 상한 안에 답하고, 확인 못 한 행은 전처럼 분석 종료다."""
    import threading
    import time
    gate = threading.Event()

    class Stuck(CountS3):
        def get_object(self, Bucket, Key):
            if "/b/" in Key:
                gate.wait(30)
            return super().get_object(Bucket, Key)

    _world(0, a=_row("a", "partial", 1), b=_row("b", "partial", 2))
    api._clients["s3"] = Stuck({**_stored("a", "ok_copyright_care", _lost), **_stored("b", "ok_copyright_care", _lost)})
    monkeypatch.setattr(api, "LIST_CHECK_SEC", 0.5)
    t = time.monotonic()
    try:
        code, body = _get()
    finally:
        took = time.monotonic() - t
        gate.set()
    assert code == 200 and took < 5 and {j["job_id"]: j["display_status"] for j in body["jobs"]} == {"a": "failed", "b": "finished"}
