"""PM12900 둘째 묶음: N-076(시작 직전 중지 신호) · L-08(.dockerignore 줄 끝 주석)."""
import signal
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import worker   # noqa: E402
from test_attempt_isolation import A, lab   # noqa: E402,F401


@pytest.mark.skipif(not hasattr(signal, "SIGALRM"), reason="POSIX 신호")
@pytest.mark.parametrize("db_down", [False, True])
def test_stop_signal_during_the_start_write_is_retry_later(lab, monkeypatch, db_down):
    real, sent = lab.db.request, []

    def request(method, url, **kw):
        body = kw.get("json") or {}
        if method == "PATCH" and not sent:
            sent.append(body)
            signal.raise_signal(signal.SIGTERM)
        sent.append(body)
        if db_down:
            raise ConnectionError()
        return real(method, url, **kw)
    monkeypatch.setattr(lab.db, "request", request)
    assert lab.run(A, b"A") == worker.EXIT_RETRY_LATER
    assert len(sent) == 2 and sent[1]["status"] == "retry_later" and sent[1]["llm_cost_usd"] == 0.0 and sent[1]["error"].startswith("태스크 중지 요청")
    assert lab.db.job["status"] == ("running" if db_down else "retry_later") and not lab.s3.objects


def test_dockerignore_has_no_trailing_comments():
    lines = (Path(__file__).resolve().parents[1] / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert not [x for x in lines if "#" in x and not x.startswith("#")]   # Docker 는 줄 끝 주석을 경로의 일부로 읽는다
    assert {"casedb/", "templates/", "copyright_detector/font_legacy/"} <= set(lines)
