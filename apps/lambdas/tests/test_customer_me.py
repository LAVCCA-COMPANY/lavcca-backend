"""
PM 58차 마이페이지 GET /me: 베타 권한과 오늘 사용량. 세는 기준은 작업 생성(0005·0019)과 같다 — 여기서는 그 규칙을 옮겨 적은 계산을 본다.
"""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import api   # noqa: E402
from test_lambdas import USER, FakeS3, FakeSupa, _ev, env   # noqa: E402,F401

KEYS = {"daily_limit", "used_today", "remaining", "resets_at"}


class MeSupa(FakeSupa):
    """오늘 만든 본인 작업만 준다(PostgREST 의 user_id·created_at 필터 흉내). 보낸 필터는 selects 에 남긴다."""
    def select(self, table, params):
        self.selects = getattr(self, "selects", []) + [dict(params)]
        if params.get("select") != "id,status,error":   # _unconvertible_recent 의 조회
            return [dict(j) for j in self.jobs.values() if j["status"] in ("ok", "partial") and j["user_id"] == params["user_id"][3:]]
        since = params["created_at"][4:]
        return [{k: j.get(k) for k in ("id", "status", "error")} for j in self.jobs.values()
                if j["user_id"] == params["user_id"][3:] and j["created_at"] >= since]


def _jobs(*specs, user="u-1", at=None):
    at = at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {f"j{i}": {"id": f"j{i}", "user_id": user, "status": st, "error": err, "created_at": at, "include_copyright": True,
                      "report_prefix": None} for i, (st, err) in enumerate(specs)}


def _me(jobs=None, user=USER, token="good", query=None):
    sb = MeSupa(user=user, jobs=jobs or {})
    api._clients = {"supa": sb, "s3": FakeS3()}
    r = api.handler(dict(_ev("GET", "/me", token=token), queryStringParameters=query))
    assert not [t for t in ("u-1", "email", "usd", "s3://", "owner_principal") if t in r["body"]], r["body"]
    return r["statusCode"], json.loads(r["body"]), sb


def test_counts_every_job_made_today_like_job_creation(env, monkeypatch):
    monkeypatch.delenv("DAILY_FAULT_EXEMPT_MAX", raising=False)
    jobs = _jobs(("uploading", None), ("canceled", None), ("partial", None), ("failed", "판정 누락: x"), ("retry_later", "Gemini 429"))
    code, body, sb = _me(jobs)
    assert code == 200 and body["beta_allowed"] is True and set(body["usage"]) == KEYS
    assert (body["usage"]["daily_limit"], body["usage"]["used_today"], body["usage"]["remaining"]) == (5, 5, 0)
    kst = datetime.now(timezone(timedelta(hours=9)))
    assert body["usage"]["resets_at"] == (kst + timedelta(days=1)).strftime("%Y-%m-%dT00:00:00+09:00")
    assert sb.selects[0]["user_id"] == "eq.u-1" and not sb.inserted and not sb.updates   # 읽기만


def test_remaining_matches_what_creation_would_decide(env, monkeypatch):
    """남은 횟수 1 이상이면 다음 생성이 되고 0 이면 429 — 같은 가짜 DB 로 생성 판정과 견준다(스위치 꺼짐)."""
    monkeypatch.delenv("DAILY_FAULT_EXEMPT_MAX", raising=False)
    for n in (0, 4, 5, 6):
        code, body, sb = _me(_jobs(*[("ok", None)] * n))
        sb.used = n
        made = api.handler(_ev("POST", "/jobs", {"file_name": "a.mp4", "size_bytes": 10}))["statusCode"]
        assert (body["usage"]["remaining"] > 0) == (made == 201) and body["usage"]["remaining"] == max(0, 5 - n)


def test_yesterdays_and_other_users_jobs_are_not_counted(env):
    old = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    jobs = {**_jobs(("ok", None), at=old), "o1": {"id": "o1", "user_id": "u-2", "status": "ok", "error": None,
                                                  "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}}
    code, body, sb = _me(jobs, query={"user_id": "u-2"})   # 쿼리의 user_id 는 보지 않는다
    assert body["usage"]["used_today"] == 0 and sb.selects[0]["user_id"] == "eq.u-1"


def test_server_fault_failures_are_exempt_only_when_the_switch_is_on(env, monkeypatch):
    jobs = _jobs(("failed", "판정 누락: x"), ("retry_later", "Gemini 429"), ("failed", "NoSpeechError: x"), ("ok", None), ("canceled", None))
    monkeypatch.setenv("DAILY_FAULT_EXEMPT_MAX", "1")
    assert _me(jobs)[1]["usage"]["used_today"] == 4          # 서버 귀책 2건 중 1건만 뺀다
    monkeypatch.setenv("DAILY_FAULT_EXEMPT_MAX", "3")
    assert _me(jobs)[1]["usage"]["used_today"] == 3          # 고객 귀책(NoSpeech)·취소·완료는 센다
    monkeypatch.setenv("DAILY_FAULT_EXEMPT_MAX", "9")       # 잘못된 값 = 면제 없음(생성과 같음)
    assert _me(jobs)[1]["usage"]["used_today"] == 5


def test_repeated_lost_responses_do_not_pass_the_daily_cap(env, monkeypatch):
    """PM 72차: 응답 유실로 전체가 실패해도 면제는 하루 상한까지만. 실행 중 한도 도달로 전체가 실패한 것도 같다(PM12200 2.3절)."""
    monkeypatch.setenv("DAILY_FAULT_EXEMPT_MAX", "3")
    lost, limit = ("failed", "LLM_RESULT_UNKNOWN: LLM 결과 불명확(과금 여부 모름) — x"), ("failed", "LLM_BUDGET_EXCEEDED: x")
    assert [_me(_jobs(*[lost] * n))[1]["usage"]["used_today"] for n in (1, 3, 4, 8)] == [0, 0, 1, 5]
    assert [_me(_jobs(*[limit] * n))[1]["usage"]["used_today"] for n in (2, 4)] == [0, 1]


def test_unconvertible_finished_jobs_are_looked_up_only_at_the_limit(env, monkeypatch):
    monkeypatch.setenv("DAILY_FAULT_EXEMPT_MAX", "2")
    seen = []
    monkeypatch.setattr(api, "_unconvertible_recent", lambda uid: seen.append(uid) or ["j0"])
    assert _me(_jobs(*[("ok", None)] * 4))[1]["usage"]["remaining"] == 1 and not seen      # 한도 전에는 원본을 읽지 않는다
    assert _me(_jobs(*[("ok", None)] * 5))[1]["usage"]["remaining"] == 1 and seen == ["u-1"]   # 변환 불가 1건이 빠진다


def test_user_without_beta_sees_only_that_status(env):
    code, body, sb = _me(user={"id": "u-1", "app_metadata": {}})
    assert (code, body) == (200, {"beta_allowed": False, "usage": None}) and not getattr(sb, "selects", [])
    assert api.handler(_ev("GET", "/jobs"))["statusCode"] == 403   # 다른 경로는 그대로


def test_needs_login_and_fails_loudly_when_the_count_cannot_be_read(env, monkeypatch):
    assert _me(token="bad")[0] == 401
    sb = MeSupa(user=USER)
    monkeypatch.setattr(sb, "select", lambda *a: (_ for _ in ()).throw(api.SupabaseError("select jobs: HTTP 500")))
    api._clients = {"supa": sb, "s3": None}
    r = api.handler(_ev("GET", "/me"))
    assert r["statusCode"] >= 500 and "usage" not in r["body"]
