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


def _sound(report, heard):
    """v2.4.10 엔진이 남기는 모양: 들었으면 audio_bytes 가 있고 소리 라벨이 unchecked_labels 에 없다. 못 들었으면 그 반대."""
    scoring = report["risk_scoring"]
    for v in scoring["items"].values():
        rest = [x for x in v.get("unchecked_labels") or [] if x not in cr.AUDIO_LABELS]
        v["unchecked_labels"] = rest if heard else rest + [x for x in v.get("unchecked_labels") or [] if x in cr.AUDIO_LABELS]
    if heard and scoring.get("visual"):
        scoring["visual"]["audio_bytes"] = 1000


def _build(name, version=NEW, media=None, drop=False, only_first=False, heard=True):
    c = copy.deepcopy(CASES[name])
    if version == NEW:
        _sound(c["report"], heard)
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


HEARD = sorted(k for k, c in CASES.items() if not k.startswith("c11_") and (c["report"]["risk_scoring"].get("visual") or {}).get("status") == "ok")
UNHEARD = sorted(k for k in CASES if not k.startswith("c11_") and k not in HEARD)
AUDIO_ITEMS = {cr.ITEM_ID[c] for c in ("A04", "A05", "A06", "A07", "B04", "C02")}


@pytest.mark.parametrize("name", HEARD)
def test_same_input_converts_the_same_under_the_new_version(name):
    """화면·소리 분석이 끝났고 evidence_media 가 화면("frames")이면 새 판도 등급·항목·히트가 v2.4.2 와 같다.
    v2.4.2 는 소리 라벨을 늘 못 보므로 '일부 매체 미지원' 표시만 다를 수 있다."""
    new, old = _build(name), _build(name, "risk-labels/v2.4.2")
    pick = lambda o: ([(i["item_id"], i["level"], i["hit_count"]) for i in o["items"]], o["hits"], o["axes"], o["status"])  # noqa: E731
    assert pick(new) == pick(old)


@pytest.mark.parametrize("name", UNHEARD)
def test_when_the_screen_call_did_not_finish_sound_is_not_safe_either(name):
    """소리는 화면 호출에 붙는다 — 화면 분석이 꺼졌거나 실패했으면 소리도 못 들은 것이다."""
    out, old = _build(name, heard=False), _build(name, "risk-labels/v2.4.2")
    assert not [i for i in out["items"] if i["item_id"] in AUDIO_ITEMS and i["level"] == "SAFE"] and out["status"] == "partial"
    assert out["hits"] == old["hits"]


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


def test_model_written_sound_description_is_never_shown():
    c = copy.deepcopy(CASES["c16_no_meta_visual_ok"])
    c["report"]["risk_scoring"]["version"] = NEW
    h = next(h for h in c["report"]["risk_scoring"]["hits"] if h.get("location") == "frame")
    h.update(evidence_media="audio", evidence="박수 소리가 이어집니다")   # 내용과 무관하게(PM 54차 §4)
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


def _skipped(value, name="c03_visual_ok_no_hit"):
    c = copy.deepcopy(CASES[name])
    c["report"]["risk_scoring"]["version"] = NEW
    _sound(c["report"], heard=False)
    if value is not None:
        c["report"]["risk_scoring"]["visual"]["audio_skipped"] = value
    job = dict(JOB, status=c["job"]["status"], include_copyright=c["job_result"]["copyright_requested"], error=c["job"]["error"])
    return cr.build(job, c["report"], c["job_result"])


@pytest.mark.parametrize("name", HEARD)
@pytest.mark.parametrize("why", ["too_large", "empty", "extract_failed: CalledProcessError", None])
def test_sound_that_was_not_heard_is_not_reported_as_checked(why, name):
    """소리를 못 들었으면(None = 소리 끔, 엔진 기록 없음) 소리 라벨이 있는 항목만 미완료다. 다른 항목과 확인된 위험은 그대로."""
    base, out = _build(name), _skipped(why, name)
    assert out["status"] == "partial" and (why or "audio_skipped") not in json.dumps(out, ensure_ascii=False)
    assert out["hits"] == base["hits"]
    for b, o in zip(base["items"], out["items"]):
        if b["item_id"] not in AUDIO_ITEMS:
            assert o == b
        else:
            assert o["level"] != "SAFE" and o["check_status"] != "checked" and o["check_reason"] != "media_not_supported"
            assert o["level"] == b["level"] or b["level"] == "SAFE"
    assert all(out["axes"][a]["check_status"] == "incomplete" and out["axes"][a]["level"] != "SAFE" for a in "AB")


def test_unheard_sound_without_item_record_hides_every_safe():
    """못 들었는데 어느 항목인지 기록이 없으면 추정하지 않는다."""
    c = copy.deepcopy(CASES["c03_visual_ok_no_hit"])
    c["report"]["risk_scoring"]["version"] = NEW
    _sound(c["report"], heard=True)
    for bad in ({"audio_bytes": None}, {"audio_skipped": "empty"}, {"audio_bytes": 0}, {"audio_bytes": True}):
        r = copy.deepcopy(c["report"])
        r["risk_scoring"]["visual"].update(bad)
        out = cr.build(dict(JOB, status="ok", include_copyright=c["job_result"]["copyright_requested"], error=None), r, c["job_result"])
        assert out["status"] == "partial"
        assert not [i for i in out["items"] if i["level"] == "SAFE" and i["item_id"] != cr.ITEM_ID["B03"]]


def test_video_without_a_sound_track_is_a_failure_not_a_partial():
    """소리 트랙이 없는 영상은 엔진이 NoAudioError 로 끝낸다 → 소리 분석 실패와 다른 고객 사유."""
    assert dict(cr.FAILURE_CODE)["NoAudioError"] == "NO_AUDIO"


def test_malformed_skip_record_is_refused():
    with pytest.raises(cr.ConversionError):
        _skipped(3)
