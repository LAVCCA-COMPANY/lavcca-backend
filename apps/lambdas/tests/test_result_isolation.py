"""
고객 다운로드(GET /jobs/{id}/files)는 jobs.report_prefix(현재 시도가 최종 기록에서만 쓰는 값)의 폴더만 준다.
시도별 폴더(ai-output/{id}/attempts/{attempt}/) + 예전 폴더(ai-output/{id}/) 호환. 가짜 S3·Supabase.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import api   # noqa: E402
from test_lambdas import FakeS3, FakeSupa, _ev, _job, env   # noqa: E402,F401

OLD, NEW = "0b7f2a3e-1111-4c1a-9d2e-00000000000a", "0b7f2a3e-2222-4c1a-9d2e-00000000000b"
OBJS = {f"ai-output/j1/attempts/{OLD}/report.pdf": 11, f"ai-output/j1/attempts/{OLD}/report.md": 12,   # 밀려난 시도(늦은 업로드)
        f"ai-output/j1/attempts/{NEW}/report.pdf": 21, f"ai-output/j1/attempts/{NEW}/report.md": 22,
        f"ai-output/j1/attempts/{NEW}/_internal/job_result.json": 23,
        "ai-output/j1/report.pdf": 31, "ai-output/j1/report.md": 32}                                     # 예전 구조


@pytest.fixture(autouse=True)
def _env(env):
    pass


def _files(report_prefix, status="ok"):
    api._clients = {"supa": FakeSupa(jobs={"j1": dict(_job(status=status), report_prefix=report_prefix)}), "s3": FakeS3(OBJS)}
    r = api.handler(_ev("GET", "/jobs/j1/files"))
    body = json.loads(r["body"])
    return r["statusCode"], body, {f["name"]: f["bytes"] for f in body.get("files", [])}


def test_published_attempt_only():
    code, body, files = _files(f"s3://lake/ai-output/j1/attempts/{NEW}/")
    assert code == 200 and files == {"report.pdf": 21, "report.md": 22}   # 이전 시도·_internal·예전 폴더 제외
    assert all(f"/attempts/{NEW}/" in f["url"] for f in body["files"])


@pytest.mark.parametrize("prefix", ["s3://lake/ai-output/j1/", None])
def test_legacy_layout_still_downloads(prefix):
    """0006·시도별 경로 전에 끝난 작업(report_prefix 가 예전 폴더 또는 없음)."""
    code, _, files = _files(prefix)
    assert code == 200 and files == {"report.pdf": 31, "report.md": 32}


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
    code, body, files = _files(prefix)
    assert code == 500 and body["code"] == "INTERNAL" and files == {}
    assert "s3://" not in json.dumps(body)


def test_not_ready_unchanged():
    code, body, _ = _files(f"s3://lake/ai-output/j1/attempts/{NEW}/", status="running")
    assert code == 409 and body["code"] == "RESULT_NOT_READY"
