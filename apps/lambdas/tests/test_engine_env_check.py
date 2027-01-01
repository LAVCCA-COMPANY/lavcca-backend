"""infra/aws/tools/engine_env_check.py 시험(PM 99차 C39). 파일만 읽는다."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "infra/aws/tools"))

import engine_env_check as ec   # noqa: E402

ENGINE = '''import os
os.getenv("USE_REKOGNITION", "true"); os.environ.get("TRANSCRIBE_FALLBACK", "aws"); os.getenv("GEMINI_RETRIES", "4")
os.getenv("GEN_MODEL", "models/gemini-3.8-flash"); os.getenv("GEN_MODEL_FALLBACK", "models/gemini-3.6-flash"); os.getenv("SERPAPI_KEY", "")
'''


def _check(tmp_path, extra="", lane="worker"):
    (tmp_path / "engine.py").write_text(ENGINE + extra, encoding="utf-8")
    return ec.check(tmp_path, lane)


@pytest.mark.parametrize("lane", list(ec.LANES))
def test_deployed_values_win_over_the_engine_defaults(tmp_path, lane):
    bad, table = _check(tmp_path, lane=lane)
    assert bad == [] and table["USE_REKOGNITION"] == (["true"], "false") and table["TRANSCRIBE_FALLBACK"] == (["aws"], "off")


def test_a_new_switch_that_is_on_by_default_is_reported(tmp_path):
    bad, _ = _check(tmp_path, 'os.getenv("NEW_PAID_SEARCH", "1")\n')
    assert len(bad) == 1 and bad[0].startswith("NEW_PAID_SEARCH")


@pytest.mark.parametrize("code,seen", [
    ('boto3.client("transcribe", region_name="x")', "boto3:transcribe"), ('boto3.Session().client(service)', "boto3:?"),
    ('genai.Client(api_key=k, http_options={"base_url": "https://generativelanguage.googleapis.com"})', "genai.Client(주소·인증을 직접 정함)"),
    ('genai.Client(vertexai=True)', "genai.Client(주소·인증을 직접 정함)"), ('requests.post("https://api.acrcloud.com/v1")', "api.acrcloud.com")])
def test_a_new_way_out_to_a_provider_is_reported(tmp_path, code, seen):
    assert any(b.startswith(seen + ":") for b in _check(tmp_path, code + "\n")[0])
    assert _check(tmp_path, 'genai.Client(api_key=k); boto3.client("s3"); x = "https://youtu.be/abc"\n')[0] == []


@pytest.mark.parametrize("off,name", [("ProxyOn", "GOOGLE_GEMINI_BASE_URL"), ("SingleSend", "GEMINI_RETRIES"), ("VisionProxyOn", "VISION_API_URL")])
def test_a_missing_deploy_switch_is_reported(tmp_path, monkeypatch, off, name):
    file, on = ec.LANES["worker"]
    monkeypatch.setitem(ec.LANES, "worker", (file, on - {off}))
    assert any(b.startswith(name) for b in _check(tmp_path)[0])


@pytest.mark.parametrize("name", ["USE_REKOGNITION", "MUSIC_ENABLED"])
def test_a_paid_switch_left_out_of_the_template_is_reported(tmp_path, monkeypatch, name):
    real = ec.task_env
    monkeypatch.setattr(ec, "task_env", lambda *a: {k: v for k, v in real(*a).items() if k != name})
    assert any(b.startswith(name) for b in _check(tmp_path, f'os.getenv("{name}", "true")\n')[0])


def test_settings_read_through_a_checking_helper_are_still_compared(tmp_path):   # PM12000 L-06: 값을 검사하며 읽어도 대조에서 빠지지 않는다
    (tmp_path / "m.py").write_text('A = _env_switch("WHISPER_FALLBACK", "1")\nB = _env_choice("TRANSCRIBE_ENGINE", "gemini", ("gemini",))\n'
                                   'C = _env_price("PRICE_PER_1K_IN", 0.1)\ndef _env_switch(name, default):\n    return os.getenv(name, default)\n', encoding="utf-8")
    assert ec.engine_defaults(tmp_path) == {"WHISPER_FALLBACK": {"1"}, "TRANSCRIBE_ENGINE": {"gemini"}, "PRICE_PER_1K_IN": {"0.1"}}
