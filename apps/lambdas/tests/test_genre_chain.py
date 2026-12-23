"""
V2(장르 전달)의 무비용 구간: 실제 API 처리 → 실제 큐 메시지 → 실제 dispatcher → 실제 워커 인자 해석. 가짜는 AWS·DB 경계뿐.
승격 순서 근거: 공용 장르 스위치가 꺼져 있으면(기본) 새 API·dispatcher 가 만드는 명령을 장르를 모르는 옛 공용 워커도 받는다.
"""
import argparse
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "worker"))

from test_internal_auth import _setup, iam_ev  # noqa: E402,F401
from test_internal_jobs import JIHU, ok  # noqa: E402
from test_lambdas import FakeS3, FakeSupa, _sqs_event, env  # noqa: E402,F401
from test_lambdas import _ev, _job as _customer_job, FakeSQS  # noqa: E402
from test_sandbox_api import SB, supa  # noqa: E402,F401
from test_sandbox_lane import _world  # noqa: E402

import api  # noqa: E402
import dispatcher  # noqa: E402
import worker  # noqa: E402

GENRES = ["auto"] + [f"G{i:02d}" for i in range(1, 21)]


def _command(ecs):
    return ecs.runs[0]["overrides"]["containerOverrides"][0]["command"]


@pytest.mark.parametrize("genre", GENRES + [None])
def test_sandbox_submit_genre_reaches_worker_args(supa, monkeypatch, genre):
    api._clients["s3"] = FakeS3({"internal/jihu/s_up/a.mp4": 9})
    monkeypatch.setenv("SANDBOX_SUBMIT_ENABLED", "true")
    ok(iam_ev("POST", f"{SB}/s_up/submit", JIHU, body={"genre": genre} if genre else {}), 202)
    msg, row = api._clients["sqs"].sent[0][0], dict(supa.jobs["s_up"])
    ecs, _ = _world("sandbox", {"s_up": row}, monkeypatch)   # API 가 남긴 행·메시지를 그대로 넘긴다
    assert dispatcher.dispatch(_sqs_event(msg)) == {"batchItemFailures": []}
    assert worker.parse_args(_command(ecs)).genre == genre


def _old_public_worker_args(cmd):
    """공용 lavcca-worker:7(backend 81aa0b0)의 인자 목록 — --genre·--max-video-sec 를 모른다."""
    p = argparse.ArgumentParser()
    for a in ("--job-id", "--input", "--output-dir", "--output-s3", "--attempt-id", "--timeout-sec"):
        p.add_argument(a)
    p.add_argument("--no-copyright", action="store_true")
    return p.parse_args(cmd)


@pytest.mark.parametrize("switch", [False, True])
def test_public_switch_off_is_compatible_with_old_worker(env, monkeypatch, switch):
    sb, sqs = FakeSupa(jobs={"j1": _customer_job()}), FakeSQS()
    api._clients.update(supa=sb, sqs=sqs, s3=FakeS3({"uploads/j1/a.mp4": 9}))
    if switch:
        monkeypatch.setenv("PUBLIC_GENRE_ENABLED", "true")
    assert api.handler(_ev("POST", "/jobs/j1/submit", {"genre": "G08"}))["statusCode"] == 202
    ecs, _ = _world("public", {"j1": {**sb.jobs["j1"], "lane": "public"}}, monkeypatch)
    dispatcher.dispatch(_sqs_event(sqs.sent[0][0]))
    if switch:   # 켜면 옛 워커는 시작하지 못한다 → 워커 승격 뒤에만 켜고, 워커를 되돌릴 때는 먼저 끈다
        with pytest.raises(SystemExit):
            _old_public_worker_args(_command(ecs))
        assert worker.parse_args(_command(ecs)).genre == "G08"
    else:
        assert "--genre" not in _old_public_worker_args(_command(ecs)).__dict__ and "--max-video-sec" not in _command(ecs)
