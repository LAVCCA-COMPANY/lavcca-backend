"""PM13000 C-1: 베타에서 고객 저작권 검사를 서버가 막는다. 웹 스위치와 무관하게 API 를 직접 불러도 켤 수 없다."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import api   # noqa: E402
from test_lambdas import FakeS3, FakeSQS, FakeSupa, _ev   # noqa: E402

FILE = {"file_name": "a.mp4", "size_bytes": 10}


@pytest.fixture
def call(monkeypatch):
    for k, v in {"UPLOAD_BUCKET": "up", "OUTPUT_BUCKET": "out", "QUEUE_URL": "q"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("CUSTOMER_COPYRIGHT_ENABLED", raising=False)

    def run(method, path, body=None, jobs=None, files=None):
        run.supa, run.sqs = FakeSupa(jobs=jobs or {}), FakeSQS()
        api._clients = {"supa": run.supa, "s3": FakeS3(files or {}), "sqs": run.sqs}
        r = api.handler(_ev(method, path, body))
        return r["statusCode"], json.loads(r["body"])
    return run


def _job(copyright_on, status="uploading", user="u-1"):
    return {"j1": {"id": "j1", "user_id": user, "status": status, "input_key": "uploads/j1/a.mp4", "input_name": "a.mp4",
                   "include_copyright": copyright_on}}


@pytest.mark.parametrize("switch", [None, "", "false", "1", "TRUE", " true"])   # 정확히 "true" 가 아니면 막힘
def test_turning_it_on_is_refused_and_creates_nothing(call, monkeypatch, switch):
    if switch is not None:
        monkeypatch.setenv("CUSTOMER_COPYRIGHT_ENABLED", switch)
    status, body = call("POST", "/jobs", dict(FILE, include_copyright=True))
    assert (status, body["code"]) == (400, "INVALID_OPTION") and "저작권" in body["error"]
    assert call.supa.inserted == []   # 작업도 하루 한도도 쓰지 않는다


@pytest.mark.parametrize("body", [{}, {"include_copyright": False}])
def test_missing_or_off_creates_a_job_without_it(call, body):
    assert call("POST", "/jobs", dict(FILE, **body))[0] == 201
    assert call.supa.inserted[0][1]["include_copyright"] is False


@pytest.mark.parametrize("extra", [{}, {"include_copyright": False}, {"include_copyright": True}])
def test_a_job_created_with_it_on_cannot_be_submitted(call, extra):
    """막기 전에 켬으로 만들어 둔 작업이 우회로가 되지 않는다. 예산 예약도 대기열 전송도 없다."""
    status, body = call("POST", "/jobs/j1/submit", extra, _job(True), {"uploads/j1/a.mp4": 9})
    assert (status, body["code"]) == (400, "INVALID_OPTION")
    assert not call.sqs.sent and not call.supa.updates and call.supa.jobs["j1"]["status"] == "uploading"


@pytest.mark.parametrize("extra", [{}, {"include_copyright": True}])   # 제출 본문의 값은 무시된다 — 켤 수 없다
def test_a_job_with_it_off_is_submitted_with_it_off(call, extra):
    assert call("POST", "/jobs/j1/submit", extra, _job(False), {"uploads/j1/a.mp4": 9})[0] == 202
    assert [m[0]["include_copyright"] for m in call.sqs.sent] == [False]


def test_someone_elses_job_is_still_404(call):
    assert call("POST", "/jobs/j1/submit", {}, _job(True, user="u-2"))[0] == 404


@pytest.mark.parametrize("status", ["queued", "running", "ok", "partial", "failed"])
def test_jobs_already_past_submit_are_untouched(call, status):
    assert call("POST", "/jobs/j1/submit", {}, _job(True, status))[1]["code"] == "ALREADY_SUBMITTED"
    assert not call.sqs.sent and not call.supa.updates
    if status not in ("ok", "partial"):   # 끝난 결과의 저작권 칸은 test_customer_result.py 가 본다
        assert call("GET", "/jobs/j1", jobs=_job(True, status))[1]["include_copyright"] is True


def test_the_launch_switch_turns_it_back_on(call, monkeypatch):
    monkeypatch.setenv("CUSTOMER_COPYRIGHT_ENABLED", "true")
    assert call("POST", "/jobs", dict(FILE, include_copyright=True))[0] == 201 and call.supa.inserted[0][1]["include_copyright"] is True
    assert call("POST", "/jobs/j1/submit", {}, _job(True), {"uploads/j1/a.mp4": 9})[0] == 202
    assert call.sqs.sent[0][0]["include_copyright"] is True


def test_the_internal_path_keeps_its_own_default():
    assert api._upload_request(dict(FILE)) == ("a.mp4", 10, True)
