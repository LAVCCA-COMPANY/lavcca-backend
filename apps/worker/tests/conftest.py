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


@pytest.fixture(autouse=True)
def _worker_home(tmp_path, monkeypatch):
    """run_job 은 쓰지 않는 casedb/ 를 옆으로 옮긴다 — 시험이 개발자의 실제 apps/worker/casedb 를 건드리지 않게 임시 폴더로."""
    monkeypatch.setattr(worker, "__file__", str(tmp_path / "worker_home" / "worker.py"))


@pytest.fixture(autouse=True)
def _proxy_route(monkeypatch):
    """관리형 실행 시험은 배포 템플릿처럼 signer 주소를 받은 태스크로 본다. 이 검사 자체는 test_worker.py 가 본다."""
    monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", "http://127.0.0.1:8787")
