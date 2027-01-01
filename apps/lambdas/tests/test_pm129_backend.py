"""PM12900: N-043(제출 때 S3 장애를 파일 없음으로 답함) · N-070(README 배포 명령)."""
import re
import sys
from pathlib import Path

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError, ReadTimeoutError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import api   # noqa: E402
from test_lambdas import FakeS3, FakeSupa, FakeSQS, _ev   # noqa: E402

CF = Path(__file__).resolve().parents[3] / "infra/aws/cloudformation"


def _client_error(http, code):
    return ClientError({"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": http}}, "HeadObject")


@pytest.mark.parametrize("exc,status,code", [
    (_client_error(503, "503"), 503, "UPSTREAM_UNAVAILABLE"), (_client_error(500, "500"), 503, "UPSTREAM_UNAVAILABLE"),
    (_client_error(429, "429"), 503, "UPSTREAM_UNAVAILABLE"), (EndpointConnectionError(endpoint_url="https://x"), 503, "UPSTREAM_UNAVAILABLE"),
    (ReadTimeoutError(endpoint_url="https://x"), 503, "UPSTREAM_UNAVAILABLE"), (ConnectionError("x"), 503, "UPSTREAM_UNAVAILABLE"),
    (_client_error(404, "404"), 400, "UPLOAD_MISSING"),
    (_client_error(403, "403"), 400, "UPLOAD_MISSING")])   # 목록 권한이 없어 없는 파일도 403
def test_submit_tells_s3_outage_from_missing_upload(monkeypatch, exc, status, code):
    job = {"id": "j1", "user_id": "u-1", "status": "uploading", "input_key": "uploads/j1/a.mp4", "input_name": "a.mp4", "include_copyright": False}
    supa, s3, sqs = FakeSupa(jobs={"j1": job}), FakeS3(), FakeSQS()

    def head(**kw):
        raise exc
    s3.head_object = head
    for k, v in {"UPLOAD_BUCKET": "up", "OUTPUT_BUCKET": "out", "QUEUE_URL": "q"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(api, "supabase", lambda: supa)
    monkeypatch.setattr(api, "s3", lambda: s3)
    monkeypatch.setattr(api, "sqs", lambda: sqs)
    r = api.handler(_ev("POST", "/jobs/j1/submit"), None)
    assert (r["statusCode"], re.search(r'"code": ?"(\w+)"', r["body"])[1]) == (status, code)
    assert supa.jobs["j1"]["status"] == "uploading" and not sqs.sent and not supa.updates   # 다시 제출할 수 있다


def test_readme_image_change_set_passes_every_template_parameter():
    t = (CF / "lavcca-worker-dev.yaml").read_text(encoding="utf-8")
    want = set(re.findall(r"^  (\w+):$", re.search(r"^Parameters:\n(.*?)^\w", t, re.S | re.M)[1], re.M))
    step = re.search(r"^### 5\..*?describe-change-set", (CF.parents[1] / "README.md").read_text(encoding="utf-8"), re.S | re.M)[0]
    assert set(re.findall(r"ParameterKey=(\w+)", step)) == want
