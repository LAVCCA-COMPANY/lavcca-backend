"""
결과 폴더 = jobs.report_prefix(현재 시도가 최종 기록에서만 쓰는 값)만. 시도별 폴더(ai-output/{id}/attempts/{attempt}/) + 예전 폴더(ai-output/{id}/) 호환.
고객은 파일을 받지 않고(PM A2) 결과(GET /jobs/{id}/result)를 이 폴더의 _internal/ 원본에서 변환해 받는다. 가짜 S3·Supabase.
"""
import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import api   # noqa: E402
from test_lambdas import FakeS3, FakeSupa, _ev, _job, env   # noqa: E402,F401

OLD, NEW = "0b7f2a3e-1111-4c1a-9d2e-00000000000a", "0b7f2a3e-2222-4c1a-9d2e-00000000000b"
_CASE = json.loads((Path(__file__).parent / "fixtures/engine_v238_synthetic.json").read_text(encoding="utf-8"))["cases"]["no_copyright_clean"]


def _internal(folder, version):
    rep = copy.deepcopy(_CASE["report"])
    rep["risk_scoring"]["version"] = version   # 어느 폴더에서 읽었는지 표시
    return {f"{folder}_internal/report.json": json.dumps(rep).encode(),
            f"{folder}_internal/job_result.json": json.dumps(_CASE["job_result"]).encode()}


OBJS = {f"ai-output/j1/attempts/{OLD}/report.pdf": 11, f"ai-output/j1/attempts/{OLD}/report.md": 12,   # 밀려난 시도(늦은 업로드)
        f"ai-output/j1/attempts/{NEW}/report.pdf": 21, f"ai-output/j1/attempts/{NEW}/report.md": 22,
        "ai-output/j1/report.pdf": 31, "ai-output/j1/report.md": 32,                                     # 예전 구조
        **_internal(f"ai-output/j1/attempts/{OLD}/", "risk-labels/v2.3.97"),
        **_internal(f"ai-output/j1/attempts/{NEW}/", "risk-labels/v2.3.98"),
        **_internal("ai-output/j1/", "risk-labels/v2.3.99")}


@pytest.fixture(autouse=True)
def _env(env):
    pass


def _result(report_prefix, status="ok", route="result"):
    api._clients = {"supa": FakeSupa(jobs={"j1": dict(_job(status=status), report_prefix=report_prefix)}), "s3": FakeS3(OBJS)}
    r = api.handler(_ev("GET", f"/jobs/j1/{route}"))
    return r["statusCode"], json.loads(r["body"])


def _status(report_prefix):
    api._clients = {"supa": FakeSupa(jobs={"j1": dict(_job(status="ok"), report_prefix=report_prefix)}), "s3": FakeS3(OBJS)}
    r = api.handler(_ev("GET", "/jobs/j1"))
    return r["statusCode"], json.loads(r["body"])


def test_published_attempt_only():
    code, body = _result(f"s3://lake/ai-output/j1/attempts/{NEW}/")
    assert code == 200 and body["engine"]["risk_model"] == "risk-labels/v2.3.98"   # 이전 시도·예전 폴더가 아님
    assert _result(f"s3://lake/ai-output/j1/attempts/{NEW}/", route="files")[1]["files"] == []


@pytest.mark.parametrize("prefix", ["s3://lake/ai-output/j1/", None])
def test_legacy_layout_still_downloads(prefix):
    """0006·시도별 경로 전에 끝난 작업(report_prefix 가 예전 폴더 또는 없음)."""
    code, body = _result(prefix)
    assert code == 200 and body["engine"]["risk_model"] == "risk-labels/v2.3.99"


@pytest.mark.parametrize("prefix", [
    "s3://lake/ai-output/j2/",                                   # 다른 작업
    f"s3://lake/ai-output/j2/attempts/{NEW}/",
    f"s3://other/ai-output/j1/attempts/{NEW}/",                  # 다른 버킷
    "s3://lake/ai-output/j1/attempts/../../j2/",                 # 경로 탈출
    "s3://lake/ai-output/j1/attempts/not-a-uuid/",
    f"s3://lake/ai-output/j1/attempts/{NEW}/_internal/",
    "s3://lake/",
])
def test_foreign_report_prefix_is_refused(prefix):
    """DB 값이 이 작업의 결과 폴더가 아니면 링크를 만들지 않는다(500, 본문에 경로 없음)."""
    for route in ("result", ""):
        code, body = _result(prefix, route=route) if route else _status(prefix)
        assert code == 500 and body["code"] == "INTERNAL"
    assert "s3://" not in json.dumps(body)


def test_not_ready_unchanged():
    code, body = _result(f"s3://lake/ai-output/j1/attempts/{NEW}/", status="running")
    assert code == 409 and body["code"] == "RESULT_NOT_READY"
