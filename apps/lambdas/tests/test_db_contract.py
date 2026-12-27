"""
Supabase·DB 계약 안정화(2026-12-02) — 0005(lavcca_create_job·jobs.submitted_at)를 쓰는 API·dispatcher 쪽.
DB 쪽(동시성·날짜 경계·권한·롤백)은 infra/supabase/tests/run_isolated.sh. 가짜 클라이언트만 쓴다.
"""
import json
import sys
from datetime import timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import api          # noqa: E402
import dispatcher   # noqa: E402
from supa import Supabase, SupabaseError   # noqa: E402
from test_fault_injection import world   # noqa: E402,F401
from test_lambdas import FakeHTTP, FakeS3, FakeSupa, _ev, env   # noqa: E402,F401


def _create(sb, **body):
    api._clients = {"supa": sb, "s3": FakeS3()}
    return api.handler(_ev("POST", "/jobs", dict({"file_name": "a.mp4", "size_bytes": 10}, **body)))


def test_create_job_counts_and_inserts_in_one_db_call(env, monkeypatch):
    calls = []
    sb = FakeSupa()
    monkeypatch.setattr(sb, "count", lambda *a: pytest.fail("count 따로 부르면 경쟁 조건"))
    real = sb.rpc
    monkeypatch.setattr(sb, "rpc", lambda fn, args: calls.append((fn, args)) or real(fn, args))
    r = _create(sb, include_copyright=False)
    assert r["statusCode"] == 201
    job_id = json.loads(r["body"])["job_id"]
    assert calls == [("lavcca_create_job", {"p_id": job_id, "p_user_id": "u-1", "p_input_key": f"uploads/{job_id}/a.mp4",
                                            "p_input_name": "a.mp4", "p_include_copyright": False, "p_daily_limit": 5})]


def test_fault_exempt_switch_calls_the_new_function(env, monkeypatch):
    """S-6(PM 2026-12-21): 스위치가 있을 때만 0019 함수를 부른다. 서버 귀책 목록은 서버가 만든다(요청으로 못 바꾼다)."""
    monkeypatch.setenv("DAILY_FAULT_EXEMPT_MAX", "3")
    calls, sb = [], FakeSupa()
    monkeypatch.setattr(sb, "rpc", lambda fn, args: calls.append((fn, args)) or True)
    assert _create(sb)["statusCode"] == 201
    fn, args = calls[0]
    assert fn == "lavcca_create_job_v2" and args["p_exempt_max"] == 3 and args["p_daily_limit"] == 5
    assert args["p_system_fault"] == list(api.customer_result.SYSTEM_FAULT_PREFIXES) and "p_customer_fault" not in args
    assert args["p_unconvertible"] == []


def test_unconvertible_finished_jobs_are_sent_as_exemption_candidates(env, monkeypatch):
    """S-6(PM 2026-12-21 5차): 고객 결과로 변환할 수 없는 끝난 작업은 고객에게 실패다 — 면제 후보로 넘긴다(DB 상태는 그대로).
    이전 결과 형식(끝난 분석)과 결과 원본을 못 읽은 작업은 넘기지 않는다."""
    import json as _json
    from pathlib import Path
    case = _json.loads((Path(__file__).parent / "fixtures/engine_v239_synthetic.json").read_text(encoding="utf-8"))["cases"]["no_copyright_clean"]
    def objs(jid, mutate):
        rep = _json.loads(_json.dumps(case["report"])); mutate(rep)
        return {f"ai-output/{jid}/_internal/report.json": _json.dumps(rep).encode(),
                f"ai-output/{jid}/_internal/job_result.json": _json.dumps(case["job_result"]).encode()}
    files = {**objs("good", lambda r: None), **objs("newer", lambda r: r["risk_scoring"].update(version="risk-labels/v2.4.0")),
             **objs("broken", lambda r: r["risk_scoring"].update(items={})), **objs("legacy", lambda r: r["risk_scoring"].update(version="risk-labels/v2.3.8"))}
    rows = [{"id": j, "status": "ok", "include_copyright": False, "input_name": "a.mp4", "error": None, "report_prefix": None}
            for j in ("good", "newer", "broken", "legacy", "missing")]
    monkeypatch.setenv("DAILY_FAULT_EXEMPT_MAX", "3")
    calls, seen, sb = [], [], FakeSupa()
    monkeypatch.setattr(sb, "rpc", lambda fn, args: calls.append((fn, args)) or bool(args["p_unconvertible"]))   # 목록 없이는 한도
    monkeypatch.setattr(sb, "select", lambda table, params: seen.append(params) or rows)
    from botocore.exceptions import ClientError, ReadTimeoutError, UnknownEndpointError
    files["ai-output/corrupt/_internal/report.json"] = b"{not json"
    files["ai-output/corrupt/_internal/job_result.json"] = b"{}"
    late = _json.loads(_json.dumps(case))   # PM 70차 3절: 저작권 검사만 제한 시간에 걸린 부분 분석. 보통의 부분 분석(limit)은 넘기지 않는다
    late["report"]["risk_scoring"]["items"]["B03"].update(status="NOT_CHECKED", status_reason="copyright_failed", level=None)
    for jid, why in (("late", "timeout"), ("capped", "limit")):
        files[f"ai-output/{jid}/_internal/report.json"] = _json.dumps(late["report"]).encode()
        files[f"ai-output/{jid}/_internal/job_result.json"] = _json.dumps(
            {**late["job_result"], "copyright_requested": True, "copyright_ok": False, "copyright_fail_reason": why}).encode()
        rows.append(dict(rows[0], id=jid, status="partial", include_copyright=True))
    held = _json.loads(_json.dumps(case))   # PM 83·86차: 한도 도달로 유효한 A·B 판정이 하나도 없는 부분 분석은 면제 후보
    for c, v in held["report"]["risk_scoring"]["items"].items():
        if c[0] != "C" and c != "B03":
            v.update(status="NOT_CHECKED", status_reason="budget_exceeded", level=None)
    files["ai-output/held/_internal/report.json"] = _json.dumps(held["report"]).encode()
    files["ai-output/held/_internal/job_result.json"] = _json.dumps(held["job_result"]).encode()
    rows.append(dict(rows[0], id="held", status="partial", error="LLM_BUDGET_EXCEEDED: x(단계 risk)"))
    rows += [dict(rows[0], id=j) for j in ("gone", "denied", "slow", "badcfg", "corrupt")]
    s3 = FakeS3(files)
    real_get = s3.get_object
    def get_object(Bucket, Key):   # L-5(PM 6차): 영구 누락(NoSuchKey)·깨진 원본은 면제, 일시 조회 실패는 아니다
        if "/gone/" in Key:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        if "/denied/" in Key:
            raise ClientError({"Error": {"Code": "AccessDenied"}}, "GetObject")
        if "/slow/" in Key:   # response=None 인 시간 초과 — 500 이 아니라 일시 장애로
            raise ReadTimeoutError(endpoint_url="x")
        if "/badcfg/" in Key:   # botocore 설정 오류(ValueError 하위) — 깨진 원본이 아니다
            raise UnknownEndpointError(service_name="s3", region_name="x")
        return real_get(Bucket, Key)
    s3.get_object = get_object
    api._clients = {"supa": sb, "s3": s3}
    r = api.handler(_ev("POST", "/jobs", {"file_name": "a.mp4", "size_bytes": 10, "include_copyright": False}))
    assert r["statusCode"] == 201 and [c[1]["p_unconvertible"] for c in calls] == [[], ["newer", "broken", "late", "held", "gone", "corrupt"]]   # 한도에 걸린 뒤에만 찾는다
    assert seen[0]["user_id"] == "eq.u-1" and seen[0]["status"] == "in.(ok,partial)" and seen[0]["limit"] == "10"
    assert sb.updates == []
    calls.clear(); seen.clear(); rows.clear()   # 변환 불가 작업이 없으면 다시 부르지 않고 429
    r = api.handler(_ev("POST", "/jobs", {"file_name": "a.mp4", "size_bytes": 10, "include_copyright": False}))
    assert r["statusCode"] == 429 and len(calls) == 1 and len(seen) == 1


@pytest.mark.parametrize("bad", ["abc", "3.0", " ", "true", "-1", "0", "4", "10", "11", "9" * 20, "٣", "0011", "00199999", "010"])
def test_bad_fault_exempt_setting_falls_back_to_the_plain_limit(env, monkeypatch, bad):
    """독립 재검수: 설정이 틀려도 작업 생성을 막지 않는다 — 면제 없이 기존 함수로."""
    monkeypatch.setenv("DAILY_FAULT_EXEMPT_MAX", bad)
    calls, sb = [], FakeSupa()
    monkeypatch.setattr(sb, "rpc", lambda fn, args: calls.append((fn, set(args))) or True)
    assert _create(sb)["statusCode"] == 201
    assert calls[0][0] == "lavcca_create_job" and "p_exempt_max" not in calls[0][1]


def test_daily_limit_comes_from_env(env, monkeypatch):
    monkeypatch.setenv("DAILY_JOB_LIMIT", "2")
    assert _create(FakeSupa(used=1))["statusCode"] == 201
    r = _create(FakeSupa(used=2))
    assert r["statusCode"] == 429 and json.loads(r["body"]) == {"code": "DAILY_LIMIT", "error": "오늘 분석 한도(2건)를 다 썼습니다."}   # PD-04 20번: 실제 적용 값


@pytest.mark.parametrize("reply", [None, [], {"x": 1}, "true", 1])
def test_unexpected_rpc_reply_is_503_not_429(env, monkeypatch, reply):
    """함수가 없거나(마이그레이션 전) 응답이 이상하면 한도 초과로 둘러대지 않는다."""
    sb = FakeSupa()
    monkeypatch.setattr(sb, "rpc", lambda fn, args: reply)
    r = _create(sb)
    assert r["statusCode"] == 503 and json.loads(r["body"])["code"] == "UPSTREAM_UNAVAILABLE"


def test_supa_rpc_posts_args_and_hides_key_on_error():
    http = FakeHTTP(status=200, body=b"true")
    assert Supabase("https://x", "sb_secret_TEST", opener=http).rpc("lavcca_create_job", {"p_id": "j1"}) is True
    req = http.reqs[0]
    assert req.full_url == "https://x/rest/v1/rpc/lavcca_create_job" and req.get_method() == "POST"
    assert json.loads(req.data) == {"p_id": "j1"} and req.get_header("Authorization") is None
    for status in (404, 500):   # 404 = 함수 없음(0005 미적용)
        with pytest.raises(SupabaseError) as e:
            Supabase("https://x", "sb_secret_TEST", opener=FakeHTTP(status=status)).rpc("lavcca_create_job", {})
        assert str(status) in str(e.value) and "sb_secret_TEST" not in str(e.value)


# ── 대기열 시간 초과는 제출 시각 기준 ───────────────────────────────────────
def test_late_submit_after_creation_is_not_timed_out(world):
    """7시간 전에 만들고 방금 제출한 작업 — created_at 기준이면 곧바로 failed 였다."""
    world.submit("j1")
    world.db.jobs["j1"]["created_at"] = (world.clock.t - timedelta(hours=7)).isoformat()
    world.sqs.msgs.clear()   # dispatcher 가 아직 못 가져간 상태
    assert dispatcher.reconcile()["failed"] == []
    assert world.db.jobs["j1"]["status"] == "queued"


def test_queue_wait_timeout_counts_from_submit(world):
    world.submit("j1")
    world.sqs.msgs.clear()
    world.clock.advance(6 * 3600 - 60)
    assert dispatcher.reconcile()["failed"] == []            # 제출 후 6시간 안쪽은 정상 대기
    world.clock.advance(120)
    assert dispatcher.reconcile()["failed"] == ["j1"]
