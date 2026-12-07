"""워커 테스트 공통: 길이 확인(ffprobe)은 가짜로 — CI 러너에는 ffmpeg 가 없고, 기존 run_job 시험의 가짜 영상은 진짜 영상이 아니다.
길이 확인 자체는 test_duration_check.py 가 본다(probe 주입·ffprobe 출력 흉내)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import worker  # noqa: E402


@pytest.fixture(autouse=True)
def _short_video(monkeypatch):
    monkeypatch.setattr(worker, "probe_duration", lambda path, run=None: 60.0)
