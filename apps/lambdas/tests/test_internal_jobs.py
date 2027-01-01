"""
Phase 2 내부 팀원 작업 API(/internal/v1/jobs…). AWS·Supabase 는 부르지 않는다(가짜).
지키는 것: 모든 경로 서명 신원 확인 → 소유권(owner_principal = 서명자), 남의 작업·고객 작업 404, 정의 안 된 경로·메서드 404,
          1인 하루 3건(0010), 제출은 QUEUE_MAPPING_ENABLED·INTERNAL_SUBMIT_ENABLED 둘 다 "true" 일 때만(아니면 DB·S3·큐 무접촉).
"""
import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import api   # noqa: E402
from test_internal_auth import PRINCIPALS, TEMPLATE, _setup, FakeIAM, PrincipalSupa, call, iam_ev, sso_arn   # noqa: E402,F401
from test_lambdas import FakeS3, FakeSQS, _ev, env   # noqa: E402,F401

JIHU = sso_arn("AI-Dev", "Leejihu")
GYUN = sso_arn("Data", "KoGyuntak")
MINK = sso_arn("Lavcca-Admin", "ChoiMingyu")


def _ijob(jid, owner, status="uploading", created="2026-12-07T01:00:00Z", **kw):
    return dict({"id": jid, "owner_principal": owner, "user_id": None, "status": status, "input_key": f"uploads/{jid}/a.mp4",
                 "input_name": "a.mp4", "include_copyright": True, "report_prefix": None, "created_at": created,
                 "submitted_at": None, "started_at": None, "finished_at": None, "error": None}, **kw)


def _cjob(jid, user="u-1", status="ok"):
    return dict(_ijob(jid, None, status), user_id=user)


class InternalSupa(PrincipalSupa):
    """jobs 조회는 PostgREST 필터 그대로(eq.·not.is.null 만 허용 — 다른 필터가 오면 테스트 실패), rpc 는 0010 한도 3."""
    def __init__(self, jobs=None, **kw):
        super().__init__(jobs=jobs if jobs is not None else {}, **kw)
        self.job_selects, self.rpcs = [], []

    def rpc(self, fn, args):
        self.rpcs.append((fn, args))
        if fn.startswith("lavcca_budget_"):
            return self.budget.call(fn, args)
        assert fn == "lavcca_create_internal_job"
        if sum(1 for j in self.jobs.values() if j.get("owner_principal") == args["p_principal"]) >= 3:
            return False
        self.jobs[args["p_id"]] = _ijob(args["p_id"], args["p_principal"], input_key=args["p_input_key"],
                                        input_name=args["p_input_name"], include_copyright=args["p_include_copyright"])
        return True

    def select(self, table, params):
        if table != "jobs":
            return super().select(table, params)
        self.job_selects.append(params)
        rows = list(self.jobs.values())
        for k, v in params.items():
            if k in ("select", "order", "limit"):
                continue
            if v == "not.is.null":
                rows = [r for r in rows if r.get(k) is not None]
            elif v.startswith("eq."):
                rows = [r for r in rows if str(r.get(k, "public" if k == "lane" else None)) == v[3:]]   # 0012 기본 lane
            else:
                raise AssertionError(f"예상 밖 필터 {k}={v}")
        assert "user_id" not in params, "내부 경로가 고객 필터를 쓰면 안 됨"
        rows.sort(key=lambda r: r["created_at"], reverse=True)
        return [dict(r) for r in rows[: int(params.get("limit", 1000))]]


@pytest.fixture
def supa():
    s = InternalSupa(jobs={
        "j_jihu": _ijob("j_jihu", "jihu"),
        "j_jihu_ok": _ijob("j_jihu_ok", "jihu", "ok", created="2026-12-07T02:00:00Z"),
        "j_gyun": _ijob("j_gyun", "gyuntak"),
        "c_cust": _cjob("c_cust"),
    })
    api._clients.update(supa=s, sqs=FakeSQS())
    return s


def ok(ev, code=200):
    c, b = call(ev)
    assert c == code, b
    return b


# ── 생성 ────────────────────────────────────────────────────────────
def test_create_uses_signer_as_owner_and_customer_upload_prefix(supa):
    spoof = {"file_name": "영상.MP4", "size_bytes": 10, "owner_principal": "gyuntak", "principal_id": "minkyu", "p_principal": "x"}
    b = ok(iam_ev("POST", "/internal/v1/jobs", JIHU, body=spoof), 201)
    fn, args = supa.rpcs[-1]
    assert args["p_principal"] == "jihu"                                       # 본문의 owner 는 무시
    assert args["p_input_key"] == f"uploads/{b['job_id']}/video.mp4" == b["upload"]["fields"]["key"]
    assert set(args) == {"p_id", "p_principal", "p_input_key", "p_input_name", "p_include_copyright"}   # 한도는 DB 상수(인자로 못 늘림)
    assert b["upload"]["conditions"][0] == ["content-length-range", 1, 500 * 1024 * 1024]


def test_create_daily_limit_three_per_person_including_admin(supa):
    for i in range(2):   # jihu 는 이미 2건(픽스처) → 1건 더 되고 4건째 429
        code, body = call(iam_ev("POST", "/internal/v1/jobs", JIHU, body={"file_name": "a.mp4", "size_bytes": 1}))
        assert (code, body.get("code")) == ((201, None) if i == 0 else (429, "DAILY_LIMIT"))
    for i in range(4):
        code, _ = call(iam_ev("POST", "/internal/v1/jobs", MINK, body={"file_name": "a.mp4", "size_bytes": 1}))
        assert code == (201 if i < 3 else 429)


def test_internal_still_takes_audio(supa):   # PM 154차: 고객만 막는다
    assert call(iam_ev("POST", "/internal/v1/jobs", MINK, body={"file_name": "a.m4a", "size_bytes": 1}))[0] == 201
    c, b = call(iam_ev("POST", "/internal/v1/jobs", MINK, body={"file_name": "a.exe", "size_bytes": 1}))
    assert c == 400 and ".m4a" in b["error"] and ".mp4" in b["error"]   # 내부 문장은 8개 그대로


@pytest.mark.parametrize("body,code", [
    ({"file_name": "a.exe", "size_bytes": 1}, "UNSUPPORTED_FILE"),
    ({"file_name": "a.mp4", "size_bytes": 0}, "INVALID_SIZE"),
    ({"file_name": "a.mp4", "size_bytes": 1, "include_copyright": "false"}, "INVALID_OPTION"),
])
def test_create_validates_like_customer(supa, body, code):
    c, b = call(iam_ev("POST", "/internal/v1/jobs", JIHU, body=body))
    assert (c, b["code"]) == (400, code) and supa.rpcs == []


def test_create_invalid_json(supa):
    c, b = call(dict(iam_ev("POST", "/internal/v1/jobs", JIHU), body="{x"))
    assert (c, b["code"]) == (400, "INVALID_JSON") and supa.rpcs == []


# ── 상태·목록 ───────────────────────────────────────────────────────
def test_status_own_job_only(supa):
    b = ok(iam_ev("GET", "/internal/v1/jobs/j_jihu", JIHU))
    assert b["job_id"] == "j_jihu" and b["status"] == "uploading"
    assert set(b) == {"job_id", "status", "input_name", "include_copyright", "created_at", "submitted_at", "started_at", "finished_at", "error", "failure"}
    assert b["failure"] is None                                                # uploading: 실패 아님(4d)
    for jid in ("j_gyun", "c_cust", "nope"):                                   # 남의 작업·고객 작업·없는 작업 = 같은 404
        assert call(iam_ev("GET", f"/internal/v1/jobs/{jid}", JIHU)) == (404, {"error": "작업 없음", "code": "JOB_NOT_FOUND"})
    assert supa.job_selects[-1]["owner_principal"] == "eq.jihu"


def test_admin_cannot_read_others_job_status(supa):
    """관리자도 상태·제출·파일은 본인 작업만 — 전체는 목록(?all=1)에서만."""
    assert call(iam_ev("GET", "/internal/v1/jobs/j_jihu", MINK))[0] == 404


def test_list_own_newest_first(supa):
    b = ok(iam_ev("GET", "/internal/v1/jobs", JIHU))
    assert [j["job_id"] for j in b["jobs"]] == ["j_jihu_ok", "j_jihu"]
    assert all("owner_principal" not in j for j in b["jobs"])
    q = supa.job_selects[-1]
    assert (q["owner_principal"], q["order"], q["limit"]) == ("eq.jihu", "created_at.desc", "50")


def test_list_all_admin_only_and_excludes_customer_jobs(supa):
    for arn in (JIHU, GYUN):
        assert call(iam_ev("GET", "/internal/v1/jobs", arn, query={"all": "1"})) == (
            403, {"error": "관리자만 전체 목록을 볼 수 있습니다.", "code": "ADMIN_REQUIRED"})
    b = ok(iam_ev("GET", "/internal/v1/jobs", MINK, query={"all": "1"}))
    assert {(j["job_id"], j["owner_principal"]) for j in b["jobs"]} == {("j_jihu", "jihu"), ("j_jihu_ok", "jihu"), ("j_gyun", "gyuntak")}
    assert supa.job_selects[-1]["owner_principal"] == "not.is.null"


def test_list_all_needs_admin_role_and_admin_session(supa):
    """DB role admin 이어도 Lavcca-Admin 세션이 아니면, Lavcca-Admin 세션이어도 role member 면 403."""
    p = {k: dict(v) for k, v in PRINCIPALS.items()}
    p["ChoiMingyu"]["permission_sets"] = ["Lavcca-Admin", "AI-Dev"]
    p["KoGyuntak"]["permission_sets"] = ["Data", "Lavcca-Admin"]
    s = InternalSupa(principals=p, jobs=dict(supa.jobs))
    api._clients["supa"] = s
    assert call(iam_ev("GET", "/internal/v1/jobs", sso_arn("AI-Dev", "ChoiMingyu"), query={"all": "1"}))[0] == 403
    assert call(iam_ev("GET", "/internal/v1/jobs", sso_arn("Lavcca-Admin", "KoGyuntak"), query={"all": "1"}))[0] == 403


# ── 제출 차단 스위치 ───────────────────────────────────────────────
@pytest.mark.parametrize("mapping,switch", [(None, None), ("true", None), (None, "true"), ("true", "false"),
                                            ("false", "true"), ("TRUE", "TRUE"), ("true ", "true"), ("1", "1")])
def test_submit_blocked_unless_both_switches_exactly_true(supa, monkeypatch, mapping, switch):
    for k, v in (("QUEUE_MAPPING_ENABLED", mapping), ("INTERNAL_SUBMIT_ENABLED", switch)):
        monkeypatch.delenv(k, raising=False) if v is None else monkeypatch.setenv(k, v)
    api._clients["s3"] = FakeS3({"uploads/j_jihu/a.mp4": 9})
    for jid in ("j_jihu", "j_gyun", "nope"):
        assert call(iam_ev("POST", f"/internal/v1/jobs/{jid}/submit", JIHU))[1]["code"] == "SUBMIT_DISABLED"
    assert supa.job_selects == [] and supa.updates == [] and api._clients["sqs"].sent == []   # DB·큐 무접촉
    assert supa.jobs["j_jihu"]["status"] == "uploading"


def test_submit_when_enabled_queues_own_job_once(supa, monkeypatch):
    monkeypatch.setenv("QUEUE_MAPPING_ENABLED", "true")
    monkeypatch.setenv("INTERNAL_SUBMIT_ENABLED", "true")
    api._clients["s3"] = FakeS3({"uploads/j_jihu/a.mp4": 9, "uploads/j_gyun/a.mp4": 9})
    assert ok(iam_ev("POST", "/internal/v1/jobs/j_jihu/submit", JIHU), 202) == {"job_id": "j_jihu", "status": "queued"}
    assert [m["job_id"] for m, _ in api._clients["sqs"].sent] == ["j_jihu"]
    assert call(iam_ev("POST", "/internal/v1/jobs/j_jihu/submit", JIHU))[1]["code"] == "ALREADY_SUBMITTED"
    assert call(iam_ev("POST", "/internal/v1/jobs/j_gyun/submit", JIHU))[1]["code"] == "JOB_NOT_FOUND"   # 남의 작업
    assert call(iam_ev("POST", "/internal/v1/jobs/c_cust/submit", MINK))[1]["code"] == "JOB_NOT_FOUND"   # 고객 작업
    assert len(api._clients["sqs"].sent) == 1


def test_submit_enabled_still_checks_upload(supa, monkeypatch):
    monkeypatch.setenv("QUEUE_MAPPING_ENABLED", "true")
    monkeypatch.setenv("INTERNAL_SUBMIT_ENABLED", "true")
    api._clients["s3"] = FakeS3()
    assert call(iam_ev("POST", "/internal/v1/jobs/j_jihu/submit", JIHU))[1]["code"] == "UPLOAD_MISSING"
    assert api._clients["sqs"].sent == []


# ── 결과 파일 ──────────────────────────────────────────────────────
def test_files_own_ok_job_includes_json_report_only(supa):
    api._clients["s3"] = FakeS3({f"ai-output/j_jihu_ok/{n}": 5 for n in (
        "report.pdf", "report.md", "_internal/report.json", "_internal/job_result.json", "_internal/transcripts/a.txt", "other.txt")})
    b = ok(iam_ev("GET", "/internal/v1/jobs/j_jihu_ok/files", JIHU))
    assert sorted(f["name"] for f in b["files"]) == ["_internal/report.json", "report.md", "report.pdf"]
    assert call(iam_ev("GET", "/internal/v1/jobs/j_jihu/files", JIHU))[1]["code"] == "RESULT_NOT_READY"
    assert call(iam_ev("GET", "/internal/v1/jobs/j_jihu_ok/files", GYUN))[1]["code"] == "JOB_NOT_FOUND"
    assert call(iam_ev("GET", "/internal/v1/jobs/c_cust/files", MINK))[1]["code"] == "JOB_NOT_FOUND"


def test_customer_files_unchanged_no_internal_json(env):
    """고객 경로는 파일을 주지 않는다(PM A2) — 내부 경로만 pdf·md·_internal/report.json."""
    from test_lambdas import FakeSupa
    api._clients = {"supa": FakeSupa(jobs={"j1": dict(_cjob("j1"), user_id="u-1")}),
                    "s3": FakeS3({f"ai-output/j1/{n}": 5 for n in ("report.pdf", "report.md", "_internal/report.json")})}
    r = api.handler(_ev("GET", "/jobs/j1/files"))
    assert json.loads(r["body"])["files"] == []


# ── 기본 거부: 인증 먼저, 정의 안 된 경로·메서드 404 ─────────────────
ALL_ROUTES = [("GET", "/internal/v1/me"), ("POST", "/internal/v1/jobs"), ("GET", "/internal/v1/jobs"),
              ("GET", "/internal/v1/jobs/j_jihu"), ("POST", "/internal/v1/jobs/j_jihu/submit"), ("GET", "/internal/v1/jobs/j_jihu/files")]
UNDEFINED = [("DELETE", "/internal/v1/jobs/j_jihu"), ("PUT", "/internal/v1/jobs"), ("PATCH", "/internal/v1/jobs/j_jihu"),
             ("GET", "/internal/v1/jobs/j_jihu/submit"), ("POST", "/internal/v1/jobs/j_jihu/files"), ("POST", "/internal/v1/jobs/j_jihu"),
             ("GET", "/internal/v1/admin/halt"), ("GET", "/internal/v1/jobs/j_jihu/../j_gyun"), ("GET", "/internal/v1/jobs/j_gyun\n"),
             ("GET", "/internal/v1/jobs/"), ("GET", "/internal/v2/jobs"), ("OPTIONS", "/internal/v1/jobs"), ("HEAD", "/internal/v1/jobs")]


@pytest.mark.parametrize("method,path", ALL_ROUTES + UNDEFINED)
def test_every_internal_path_needs_signature_first(supa, method, path):
    assert call(iam_ev(method, path))[0] == 401                                   # AWS_IAM 문맥 없음
    assert call(_ev(method, path, {"file_name": "a.mp4", "size_bytes": 1}))[0] == 401   # 고객 토큰은 내부 경로 신원이 아님
    assert call(iam_ev(method, path, sso_arn("AI-Dev", "Stranger")))[1]["code"] == "PRINCIPAL_NOT_ALLOWED"
    assert supa.job_selects == [] and supa.rpcs == [] and supa.updates == []


@pytest.mark.parametrize("method,path", UNDEFINED)
def test_undefined_paths_and_methods_denied_after_auth(supa, method, path):
    assert call(iam_ev(method, path, MINK)) == (404, {"error": "없는 경로", "code": "ROUTE_NOT_FOUND"})
    assert supa.job_selects == [] and supa.rpcs == [] and supa.updates == []


def test_inactive_member_denied_everywhere(supa):
    p = {k: dict(v) for k, v in PRINCIPALS.items()}
    p["Leejihu"]["active"] = False
    api._clients["supa"] = InternalSupa(principals=p, jobs=dict(supa.jobs))
    for method, path in ALL_ROUTES:
        assert call(iam_ev(method, path, JIHU))[1]["code"] == "PRINCIPAL_NOT_ALLOWED"


# ── 배포 정의 ──────────────────────────────────────────────────────
def test_template_proxy_route_is_aws_iam_and_submit_switch_defaults_off():
    assert re.search(r'RouteKey: "ANY /internal/v1/\{proxy\+\}", AuthorizationType: AWS_IAM', TEMPLATE)
    assert re.search(r'InternalSubmitEnabled:\s*\n\s*Type: String\s*\n\s*Default: "false"\s*\n\s*AllowedValues: \["true", "false"\]', TEMPLATE)
    assert "QUEUE_MAPPING_ENABLED: !Ref QueueMappingEnabled" in TEMPLATE
    assert "INTERNAL_SUBMIT_ENABLED: !Ref InternalSubmitEnabled" in TEMPLATE
