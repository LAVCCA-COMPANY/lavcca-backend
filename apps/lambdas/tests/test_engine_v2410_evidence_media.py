"""
DEF-BE-CONV-V248 후보: 엔진 v2.4.10(ai PR #40 head 7140f9e, 미병합)의 화면 히트 근거 위치(evidence_media).
v2.4.2 합성 fixture 의 버전과 evidence_media 만 바꾼 합성 입력이다 — 실제 엔진 출력 검증이 아니고, 엔진 쪽 결과 형식은 미확정이다.
"""
import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import customer_result as cr   # noqa: E402

CASES = json.loads((Path(__file__).parent / "fixtures" / "engine_v242_visual_synthetic.json").read_text(encoding="utf-8"))["cases"]
NEW = "risk-labels/v2.4.10"
JOB = {"id": "e" * 32, "input_name": "a.mp4", "finished_at": "2026-12-21T10:00:00+09:00"}


def _build(name, version=NEW, media=None, drop=False, only_first=False):
    c = copy.deepcopy(CASES[name])
    c["report"]["risk_scoring"]["version"] = version
    frames = [h for h in c["report"]["risk_scoring"]["hits"] if h.get("location") == "frame"]
    for h in frames[:1] if only_first else frames:
        if drop:
            h.pop("evidence_media", None)
        elif media is not None:
            h["evidence_media"] = media
    job = dict(JOB, status=c["job"]["status"], include_copyright=c["job_result"]["copyright_requested"], error=c["job"]["error"])
    return cr.build(job, c["report"], c["job_result"])


def _described(out):
    return [h for h in out["hits"] if any(o["location"] in cr.DESCRIBED for o in h["occurrences"])]


@pytest.mark.parametrize("name", sorted(k for k in CASES if not k.startswith("c11_")))
def test_same_input_converts_the_same_under_the_new_version(name):
    """evidence_media 가 화면("frames")이면 새 판도 v2.4.2 와 같은 고객 결과 — 등급·항목·히트가 달라지지 않는다."""
    assert _build(name) == _build(name, "risk-labels/v2.4.2")


@pytest.mark.parametrize("media", ["frames", "on_screen_text", "external_material"])
def test_what_was_seen_on_screen_stays_a_screen_hit(media):
    hit = _described(_build("c16_no_meta_visual_ok", media=media))[0]
    assert {o["location"] for o in hit["occurrences"]} == {"frame"} and "장면" in hit["suggestion"]["text"]


def test_sound_evidence_is_not_shown_as_a_screen_hit():
    hit = _described(_build("c16_no_meta_visual_ok", media="audio"))[0]
    assert {o["location"] for o in hit["occurrences"]} == {"audio"}
    assert not any(w in hit["suggestion"]["text"] for w in ("장면", "화면", "발언")) and hit["hit_level"] == "DANGER"


@pytest.mark.parametrize("kw", [{"drop": True}, {"media": "smell"}, {"media": 7}, {"media": ["audio"]}, {"media": ""}])
def test_missing_or_unknown_evidence_type_is_not_guessed(kw):
    hit = _described(_build("c16_no_meta_visual_ok", **kw))[0]
    assert {o["location"] for o in hit["occurrences"]} == {"unspecified"}
    assert not any(w in hit["suggestion"]["text"] for w in ("장면", "화면", "발언"))


def test_a_label_seen_and_heard_keeps_both_places():
    hit = _described(_build("c02_visual_hits_with_subtitle", media="audio", only_first=True))[0]
    assert {o["location"] for o in hit["occurrences"]} == {"frame", "audio"}


def test_evidence_type_only_changes_where_not_the_verdict():
    base, heard = _build("c16_no_meta_visual_ok"), _build("c16_no_meta_visual_ok", media="audio")
    for k in ("status", "axes", "items", "coverage", "reference_c", "copyright"):
        assert base[k] == heard[k]
    assert [(h["item_id"], h["hit_level"]) for h in base["hits"]] == [(h["item_id"], h["hit_level"]) for h in heard["hits"]]


def test_model_written_sound_description_is_checked_like_a_scene_description():
    c = copy.deepcopy(CASES["c16_no_meta_visual_ok"])
    c["report"]["risk_scoring"]["version"] = NEW
    h = next(h for h in c["report"]["risk_scoring"]["hits"] if h.get("location") == "frame")
    h.update(evidence_media="audio", evidence="위험도 0.82 로 본 소리")
    job = dict(JOB, status="ok", include_copyright=c["job_result"]["copyright_requested"], error=None)
    out = cr.build(job, c["report"], c["job_result"])
    assert _described(out)[0]["evidence"]["quote"] == cr.REASON_HIDDEN_MSG


def test_old_engine_frame_hits_are_untouched():
    """v2.4.2 는 화면 히트의 evidence_media 가 늘 화면이다 — 값이 무엇이든 전처럼 "frame"."""
    assert _build("c16_no_meta_visual_ok", "risk-labels/v2.4.2", media="audio") == _build("c16_no_meta_visual_ok", "risk-labels/v2.4.2")


@pytest.mark.parametrize("version", ["risk-labels/v2.4.3", "risk-labels/v2.4.7", "risk-labels/v2.4.8", "risk-labels/v2.4.9", "risk-labels/v2.4.11"])
def test_versions_not_on_the_list_are_still_refused(version):
    with pytest.raises(cr.ConversionError):
        _build("c16_no_meta_visual_ok", version)


@pytest.mark.parametrize("name", ["c04_visual_failed_no_meta", "c05_visual_budget_exceeded", "c08_no_frames"])
def test_unchecked_screen_is_still_not_safe_under_the_new_version(name):
    out = _build(name)
    assert any(i["check_reason"] == "visual_incomplete" for i in out["items"]) or out["coverage"]["status"] != "full"


def _skipped(value):
    c = copy.deepcopy(CASES["c03_visual_ok_no_hit"])
    c["report"]["risk_scoring"]["version"] = NEW
    c["report"]["risk_scoring"]["visual"]["audio_skipped"] = value
    job = dict(JOB, status=c["job"]["status"], include_copyright=c["job_result"]["copyright_requested"], error=c["job"]["error"])
    return cr.build(job, c["report"], c["job_result"])


@pytest.mark.parametrize("why", ["too_large", "empty", "extract_failed: CalledProcessError"])
def test_sound_that_was_not_heard_is_not_reported_as_checked(why):
    """소리를 붙이지 못한 결과는 완전 분석·SAFE 로 보이지 않는다. 확인된 위험 등급은 그대로."""
    base, out = _build("c03_visual_ok_no_hit"), _skipped(why)
    assert any(i["level"] == "SAFE" for i in base["items"]) and not any(i["level"] == "SAFE" for i in out["items"])
    assert out["status"] == "partial" and why not in json.dumps(out, ensure_ascii=False)
    assert [h["hit_level"] for h in out["hits"]] == [h["hit_level"] for h in base["hits"]]


def test_malformed_skip_record_is_refused():
    with pytest.raises(cr.ConversionError):
        _skipped(3)
