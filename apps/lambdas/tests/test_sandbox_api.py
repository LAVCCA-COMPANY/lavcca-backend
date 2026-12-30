"""
P3-3: /internal/v1/sandbox/jobs… (0012 lane=sandbox). 공용 내부 경로와 sandbox 경로는 서로의 작업을 보지도 바꾸지도 못한다.
허용 팀원만 생성(DB 42501 → 403), 저작권 검사 없음, 팀원별 업로드·결과 폴더, 제출은 SANDBOX_SUBMIT_ENABLED 로만.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import api   # noqa: E402
from supa import SupabaseError   # noqa: E402
from test_internal_auth import _setup, call, iam_ev   # noqa: E402,F401
from test_internal_jobs import GYUN, JIHU, InternalSupa, _ijob, ok   # noqa: E402
from test_lambdas import FakeS3, FakeSQS, env   # noqa: E402,F401

ATT = "0b7f2a3e-1111-4c1a-9d2e-00000000000a"
SB = "/internal/v1/sandbox/jobs"


class SandboxSupa(InternalSupa):
    def rpc(self, fn, args):
        if fn != "lavcca_create_sandbox_job":
            return super().rpc(fn, args)
        self.rpcs.append((fn, args))
        if args["p_principal"] != "jihu":   # sandbox_principals 에 없음 → 42501 → PostgREST 403
            e = SupabaseError(f"rpc {fn}: HTTP 403")
            e.status = 403
            raise e
        self.jobs[args["p_id"]] = _ijob(args["p_id"], "jihu", input_key=args["p_input_key"], include_copyright=False, lane="sandbox")
        return True


class QSQS(FakeSQS):
    def send_message(self, QueueUrl, MessageBody, DelaySeconds=0):
        super().send_message(QueueUrl, MessageBody, DelaySeconds)
        self.sent[-1] = self.sent[-1] + (QueueUrl,)


@pytest.fixture
def supa(monkeypatch):
    monkeypatch.setenv("QUEUE_URL", "q-public")
    monkeypatch.setenv("SANDBOX_QUEUE_URL", "q-sandbox")
    s = SandboxSupa(jobs={
        "j_pub": _ijob("j_pub", "jihu"),
        "s_up": _ijob("s_up", "jihu", input_key="internal/jihu/s_up/a.mp4", include_copyright=False, lane="sandbox"),
        "s_ok": _ijob("s_ok", "jihu", "ok", lane="sandbox", report_prefix=f"s3://lake/sandbox-output/jihu/s_ok/attempts/{ATT}/"),
    })
    api._clients.update(supa=s, sqs=QSQS())
    return s


def test_create_allowed_member_own_prefix_no_copyright(supa):
    b = ok(iam_ev("POST", SB, JIHU, body={"file_name": "a.mp4", "size_bytes": 9, "include_copyright": False}), 201)
    fn, args = supa.rpcs[-1]
    assert fn == "lavcca_create_sandbox_job" and set(args) == {"p_id", "p_principal", "p_input_key", "p_input_name"}
    assert args["p_input_key"] == f"internal/jihu/{b['job_id']}/video.mp4" == b["upload"]["fields"]["key"]


def test_create_rejects_copyright_and_non_member(supa):
    assert call(iam_ev("POST", SB, JIHU, body={"file_name": "a.mp4", "size_bytes": 9}))[1]["code"] == "INVALID_OPTION"   # 기본 true
    assert call(iam_ev("POST", SB, GYUN, body={"file_name": "a.mp4", "size_bytes": 9, "include_copyright": False})) == (
        403, {"error": "Sandbox 사용이 허용된 팀원이 아닙니다.", "code": "SANDBOX_NOT_ALLOWED"})


def test_lanes_do_not_see_each_other(supa):
    assert sorted(j["job_id"] for j in ok(iam_ev("GET", SB, JIHU))["jobs"]) == ["s_ok", "s_up"]
    assert [j["job_id"] for j in ok(iam_ev("GET", "/internal/v1/jobs", JIHU))["jobs"]] == ["j_pub"]
    assert call(iam_ev("GET", "/internal/v1/jobs/s_up", JIHU))[1]["code"] == "JOB_NOT_FOUND"
    assert call(iam_ev("GET", f"{SB}/j_pub", JIHU))[1]["code"] == "JOB_NOT_FOUND"
    assert call(iam_ev("GET", "/internal/v1/jobs/s_ok/files", JIHU))[1]["code"] == "JOB_NOT_FOUND"
    assert ok(iam_ev("GET", f"{SB}/s_up", JIHU))["status"] == "uploading"
    assert call(iam_ev("GET", f"{SB}/s_up", GYUN))[1]["code"] == "JOB_NOT_FOUND"   # 다른 팀원


def test_submit_needs_own_switch_and_goes_to_sandbox_queue(supa, monkeypatch):
    api._clients["s3"] = FakeS3({"internal/jihu/s_up/a.mp4": 9, "uploads/j_pub/a.mp4": 9})
    monkeypatch.setenv("QUEUE_MAPPING_ENABLED", "true")
    monkeypatch.setenv("INTERNAL_SUBMIT_ENABLED", "true")   # 공용 스위치로는 sandbox 제출이 안 열린다
    assert call(iam_ev("POST", f"{SB}/s_up/submit", JIHU))[1]["code"] == "SUBMIT_DISABLED"
    assert call(iam_ev("POST", "/internal/v1/jobs/s_up/submit", JIHU))[1]["code"] == "JOB_NOT_FOUND"   # 공용 경로로 sandbox 작업 제출 불가
    monkeypatch.setenv("SANDBOX_SUBMIT_ENABLED", "true")
    assert ok(iam_ev("POST", f"{SB}/s_up/submit", JIHU), 202)["status"] == "queued"
    assert call(iam_ev("POST", f"{SB}/j_pub/submit", JIHU))[1]["code"] == "JOB_NOT_FOUND"
    assert [(m["job_id"], m["include_copyright"], q) for m, _, q in api._clients["sqs"].sent] == [("s_up", False, "q-sandbox")]


def test_files_from_member_sandbox_output_only(supa):
    pre = f"sandbox-output/jihu/s_ok/attempts/{ATT}/"
    api._clients["s3"] = FakeS3({pre + n: 5 for n in ("report.pdf", "_internal/report.json", "_internal/job_result.json")})
    assert sorted(f["name"] for f in ok(iam_ev("GET", f"{SB}/s_ok/files", JIHU))["files"]) == ["_internal/report.json", "report.pdf"]
    supa.jobs["s_ok"]["report_prefix"] = f"s3://lake/ai-output/s_ok/attempts/{ATT}/"   # 공용 폴더를 가리키면 링크를 만들지 않는다
    assert call(iam_ev("GET", f"{SB}/s_ok/files", JIHU))[0] == 500


@pytest.mark.parametrize("method,path", [("GET", SB), ("POST", SB), ("GET", f"{SB}/s_up"), ("POST", f"{SB}/s_up/submit"),
                                         ("GET", f"{SB}/s_up/files"), ("DELETE", f"{SB}/s_up"), ("GET", "/internal/v1/sandbox/budget")])
def test_sandbox_paths_need_signature_first(supa, method, path):
    assert call(iam_ev(method, path))[0] == 401
    assert supa.job_selects == [] and supa.rpcs == []


def test_submit_genre_and_bodyless_on_sandbox_lane(supa, monkeypatch):
    """장르는 sandbox 큐로만, 본문 없는 옛 sandbox submit(P3-6 CLI)도 그대로 202."""
    api._clients["s3"] = FakeS3({"internal/jihu/s_up/a.mp4": 9})
    monkeypatch.setenv("SANDBOX_SUBMIT_ENABLED", "true")
    assert call(iam_ev("POST", f"{SB}/s_up/submit", JIHU, body={"genre": "G99"}))[1]["code"] == "INVALID_GENRE"
    assert ok(iam_ev("POST", f"{SB}/s_up/submit", JIHU, body={"genre": "G03"}), 202)["status"] == "queued"
    assert [(m.get("genre"), q) for m, _, q in api._clients["sqs"].sent] == [("G03", "q-sandbox")]
    assert supa.jobs["s_up"]["risk_genre"] == "G03"
    supa.jobs["s_up"].update(status="uploading")
    ok(iam_ev("POST", f"{SB}/s_up/submit", JIHU), 202)
    assert "genre" not in api._clients["sqs"].sent[-1][0] and supa.jobs["s_up"]["risk_genre"] is None
