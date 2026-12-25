"""
엔진 v2.4.2(ai PR #37 병합 8798c8a — 트리는 후보 49b56a9 와 같다) 화면 분석 합성 fixture 16종 — tests/fixtures/gen_engine_v242_visual_synthetic.py.
(a) 근거가 부족하거나 기록이 어긋난 화면 결과는 변환 거부(PM 7차).
(b) PM 6차 E-1~E-5 수용 시험: 7차 구현, 8차(PM 2026-12-22)에 #37 병합 SHA 로 fixture 를 다시 만들어 확인(합성 입력 — 실제 엔진 출력 검증은 아니다).
    E-6(화면 근거 = 화면 묘사임을 계약에 명시)은 계약 문서 항목이라 build 시험이 없다.
"""
import copy
import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import customer_result as cr   # noqa: E402

FX = Path(__file__).parent / "fixtures"
V242 = json.loads((FX / "engine_v242_visual_synthetic.json").read_text(encoding="utf-8"))
V239 = json.loads((FX / "engine_v239_synthetic.json").read_text(encoding="utf-8"))
CASES = V242["cases"]
def _v242_supported() -> bool:
    try:
        cr._check_version({"risk_scoring": {"version": "risk-labels/v2.4.2", "hits": []}})
    except cr.ConversionError:
        return False
    return True


# 변환기가 v2.4.2 를 받기 전에만 xfail — 받는 순간 아래 수용 시험 전부가 필수가 된다(버전만 올린 구현을 막는다, 독립 검수 M-2)
PENDING = pytest.mark.xfail(not _v242_supported(), strict=True, reason="변환기가 v2.4.2 를 받기 전 — PM 6차")
# c11(화면 히트 score_note=None)은 변환 규칙 미정 — 공통 수용 시험에서 뺀다
COMMON = sorted(k for k in CASES if not k.startswith("c11_"))
VISUAL_FAILED = ("c04_", "c05_", "c06_", "c07_", "c08_no_frames")
INTERNAL = {"score_note", "scan_scope", "evidence_id", "public_title", "visual_unchecked", "merged_from", "checked_labels",
            "visual", "frame_idx", "frame_end_idx"}
_QUOTED = re.compile(r"""'[^']*'|"[^"]*"|‘[^’]*’|“[^”]*”|「[^」]*」|『[^』]*』""")   # risk_labels._QUOTED 와 같다
_NUM = re.compile(r"\[\s*\d+\s*\]")


def _build(c, version=None):
    c = copy.deepcopy(c)
    if version:
        c["report"]["risk_scoring"]["version"] = version
    job = {"id": "e" * 32, "status": c["job"]["status"], "include_copyright": c["job_result"]["copyright_requested"],
           "input_name": "a.mp4", "finished_at": "2026-12-21T10:00:00+09:00", "error": c["job"]["error"]}
    return cr.build_internal(job, c["report"], c["job_result"])


def _keys(o):
    if isinstance(o, dict):
        for k, v in o.items():
            yield k
            yield from _keys(v)
    elif isinstance(o, list):
        for v in o:
            yield from _keys(v)


def _strings(o):
    if isinstance(o, str):
        yield o
    elif isinstance(o, dict):
        for v in o.values():
            yield from _strings(v)
    elif isinstance(o, list):
        for v in o:
            yield from _strings(v)


def _affected(c):   # 화면 라벨이 판정 실패·프레임 준비 실패로 미검사가 된 항목
    return sorted(i for i, v in c["report"]["risk_scoring"]["items"].items() if v.get("visual_unchecked"))


def _frame_hits(out):
    return [h for h in out["hits"] if any(o["location"] == "frame" for o in h["occurrences"])]


# ── fixture 자체 ────────────────────────────────────────────────
def test_fixture_is_from_pr37_and_covers_16_groups():
    assert V242["version"] == "risk-labels/v2.4.2"
    assert V242["engine_ref"] == "8798c8a4bf9bedc4b187f5d6007f7a482f7e22cc"   # ai main, #37 병합
    assert sorted({c["group"] for c in CASES.values()}) == list(range(1, 17))
    assert {k[4:] for k in CASES if k.startswith("c01_")} == set(V239["cases"])
    vis = {k: (c["report"]["risk_scoring"].get("visual") or {}).get("status") for k, c in CASES.items()}
    assert vis["c04_visual_failed_no_meta"] == vis["c07_visual_result_unknown"] == "failed"
    assert vis["c05_visual_budget_exceeded"] == vis["c06_visual_and_b_budget_exceeded"] == "budget_exceeded"
    assert (vis["c08_no_frames"], vis["c08_no_labels"], vis["c08_visual_off"]) == ("no_frames", "no_labels", None)
    reasons = {k: {v["reason"] for v in (c["report"]["risk_scoring"]["items"][i]["visual_unchecked"] for i in _affected(c))}
               for k, c in CASES.items()}
    assert reasons["c04_visual_failed_no_meta"] == reasons["c07_visual_result_unknown"] == {"evaluation_failed"}
    assert reasons["c05_visual_budget_exceeded"] == reasons["c06_visual_and_b_budget_exceeded"] == {"budget_exceeded"}
    assert reasons["c08_no_frames"] == {"no_frames"}   # 23c735b
    assert all(not reasons[k] for k in CASES if not k.startswith(VISUAL_FAILED))
    assert CASES["c05_visual_budget_exceeded"]["job"]["status"] == "partial"
    assert CASES["c07_visual_result_unknown"]["job"] == {"status": "ok", "error": None}


def test_fixture_engine_already_strips_frame_refs_and_identity_guess():
    hits = {k: [h for h in c["report"]["risk_scoring"]["hits"] if h.get("location") == "frame"] for k, c in CASES.items()}
    (h10,) = hits["c10_frame_refs_stripped"]
    assert "'[3] 번 출구'" in h10["evidence"] and not _NUM.search(_QUOTED.sub("", h10["evidence"] + h10["reason"]))
    (h9,) = hits["c09_identity_guess"]
    assert "identity_guess" in h9["flags"] and h9["manual_review"] and "홍길동" not in h9["evidence"] + h9["reason"]
    assert hits["c11_visual_score_note_none"][0]["score_note"] is None
    assert not [h for h in hits["c12_visual_hold_safe_uncounted"] if h["counted"] and h["level"] in cr.RISKY]


# ── (a) 근거가 부족한 화면 결과는 변환 거부(PM 7차) ──────────────────────────
def test_visual_hit_without_score_note_keeps_the_result():
    """c11(J-06, PM 65차): 화면 히트의 score_note 가 비었다 — 이유 문장만 버리고 결과는 남긴다. 그 이유에 칸 번호가 있어도 같다."""
    c = copy.deepcopy(CASES["c11_visual_score_note_none"])
    blank = [h for h in c["report"]["risk_scoring"]["hits"] if h.get("location") == "frame" and not h["score_note"]]
    for h in blank:
        h["reason"] = "[3] S 0.8 내부 근거"
    out = _build(c)
    assert blank and "내부 근거" not in json.dumps(out, ensure_ascii=False)
    items = {h["item"] for h in blank if h["status"] == "hit" and h["counted"]}
    assert items and all(i["needs_review"] and i["level"] in cr.RISKY for i in out["items"] if i["code"] in items)


@pytest.mark.parametrize("mutate", ["frame_on_v239", "frame_without_time", "frame_number_left", "unchecked_but_visual_ok",
                                    "unchecked_reason_mismatch", "unknown_visual_status", "frame_hit_but_visual_failed"])
def test_inconsistent_visual_records_are_refused(mutate):
    c = copy.deepcopy(CASES["c02_visual_hits_with_subtitle"])
    s = c["report"]["risk_scoring"]
    fh = next(h for h in s["hits"] if h.get("location") == "frame")
    if mutate == "frame_on_v239":
        s.pop("visual")
        s["version"] = "risk-labels/v2.3.9"
    elif mutate == "frame_without_time":
        fh["start_sec"] = None
    elif mutate == "frame_number_left":
        fh["evidence"] = "[3] 칸에 손가락 욕 장면"
    elif mutate == "unchecked_but_visual_ok":
        s["items"]["A01"]["visual_unchecked"] = {"reason": "evaluation_failed", "labels": ["A01L08"]}
    elif mutate == "unchecked_reason_mismatch":
        c = copy.deepcopy(CASES["c04_visual_failed_no_meta"])
        c["report"]["risk_scoring"]["items"]["A01"]["visual_unchecked"]["reason"] = "budget_exceeded"
    elif mutate == "unknown_visual_status":
        s["visual"]["status"] = "partial"
    elif mutate == "frame_hit_but_visual_failed":
        s["visual"]["status"] = "failed"
    with pytest.raises(cr.ConversionError):
        _build(c)


# ── E-1 지원 버전 = 목록에 적은 판만(연속 범위 아님). v2.4.10 은 #170 의 별도 후보 ─────────────────
@pytest.mark.parametrize("version", ["risk-labels/v2.4.0", "risk-labels/v2.4.1", "risk-labels/v2.4.3", "risk-labels/v2.5.0",
                                     "risk-labels/v2.4.9", "risk-labels/v2.4.10", "risk-labels/v2.4.12", "risk-labels/v2.4.011", "risk-labels/v2.4.11-rc1"])
@pytest.mark.parametrize("name", ["c02_visual_hits_with_subtitle", "c03_visual_ok_no_hit", "c01_ok_copyright_care"])
def test_e1_other_versions_are_refused(name, version):
    with pytest.raises(cr.ConversionError):
        _build(CASES[name], version)


@pytest.mark.parametrize("name", sorted(CASES))
def test_v2411_converts_exactly_like_v242(name):   # PM 82차: 결과 형식이 같은 판 — 판 이름 말고는 한 글자도 다르지 않다
    def result(version):
        try:
            out = _build(CASES[name], version)
        except (cr.ConversionError, cr.LegacyResult) as e:
            return type(e).__name__
        assert out["engine"].pop("risk_model") == version
        return {k: v for k, v in out.items() if k != "generated_at"}
    assert result("risk-labels/v2.4.11") == result("risk-labels/v2.4.2")


@PENDING
@pytest.mark.parametrize("name", sorted(k for k in CASES if k.startswith("c01_")))
def test_e1_v242_regen_of_v239_cases_keeps_grades_and_hits(name):
    """같은 입력 → 상태·오류·등급·히트가 v2.3.9 와 같다. check_status 는 v2.4.x 썸네일 미검사(일부 검사)로 달라질 수 있어 비교하지 않는다."""
    new = _build(CASES[name])
    old_c = V239["cases"][name[4:]]
    old = _build({**old_c, "job": CASES[name]["job"]})
    assert new["engine"]["risk_model"] == "risk-labels/v2.4.2"
    for k in ("status", "hits", "copyright", "genre"):
        assert new[k] == old[k], k
    assert (new["error"] or {}).get("code") == (old["error"] or {}).get("code")
    assert {a: v["level"] for a, v in new["axes"].items()} == {a: v["level"] for a, v in old["axes"].items()}
    assert [i["level"] for i in new["items"]] == [i["level"] for i in old["items"]]


# ── 공통: 내부 필드 없음, items 15개 ──────────────────────────────────
@PENDING
@pytest.mark.parametrize("name", COMMON)
def test_common_converts_without_internal_fields(name):
    out = _build(CASES[name])
    assert out["status"] in ("ok", "partial") and len(out["items"]) == 15
    keys = set(_keys(out))
    assert not keys & INTERNAL
    text = json.dumps(out, ensure_ascii=False)
    assert "내부 판정 근거" not in text and "sheet" not in text.lower() and "시트" not in text


# ── E-2 화면 히트 = location frame + 시간. 칸·시트 번호 없음 ─────────────────
@PENDING
@pytest.mark.parametrize("name", ["c02_visual_hits_with_subtitle", "c09_identity_guess", "c10_frame_refs_stripped",
                                  "c16_no_meta_visual_ok"])
def test_e2_frame_hits_are_location_frame_with_seconds(name):
    out = _build(CASES[name])
    eng = [h for h in CASES[name]["report"]["risk_scoring"]["hits"]
           if h.get("location") == "frame" and h["counted"] and h["level"] in cr.RISKY]
    occ = [o for h in _frame_hits(out) for o in h["occurrences"] if o["location"] == "frame"]
    assert sorted((o["start_sec"], o["end_sec"]) for o in occ) == sorted((h["start_sec"], h["end_sec"]) for h in eng)
    assert all(isinstance(o["start_sec"], (int, float)) and o["end_sec"] >= o["start_sec"] for o in occ)
    for s in _strings(out):   # 인용부호 안은 화면 글자(예: '[3] 번 출구')라 남는다
        assert not _NUM.search(_QUOTED.sub("", s)), s


@PENDING
def test_e2_frame_and_subtitle_hits_of_one_item():
    out = _build(CASES["c02_visual_hits_with_subtitle"])
    (fh,) = _frame_hits(out)
    assert fh["item_code"] == "A06" and len(fh["occurrences"]) == 2   # 단일 프레임 + 프레임 범위
    assert [o["start_sec"] == o["end_sec"] for o in fh["occurrences"]] == [True, False]
    assert any(h["item_code"] == "A06" and h not in (fh,) for h in out["hits"])   # 같은 항목의 자막 히트
    assert next(i for i in out["items"] if i["code"] == "A06")["hit_count"] == 2


@PENDING
def test_e2_quoted_screen_text_survives():
    (fh,) = _frame_hits(_build(CASES["c10_frame_refs_stripped"]))
    assert "'[3] 번 출구'" in fh["evidence"]["quote"]


# ── E-3 화면 판정 실패 ≠ 미지원 매체 ─────────────────────────────────────
@PENDING
@pytest.mark.parametrize("name", sorted(k for k in CASES if k.startswith(VISUAL_FAILED)))
def test_e3_visual_failure_is_not_media_not_supported(name):
    out = _build(CASES[name])
    items = {i["code"]: i for i in out["items"]}
    affected = _affected(CASES[name])
    assert affected
    for code in affected:   # 새 사유 값 이름은 엔진 출력 대조 뒤 정한다 — 값은 단정하지 않는다
        assert items[code]["check_reason"] != "media_not_supported", code


# ── E-4 영향 항목 SAFE 금지, 영향 범위 모르면 보수 정책 ───────────────────────
@PENDING
@pytest.mark.parametrize("name", sorted(k for k in CASES if k.startswith(VISUAL_FAILED)))
def test_e4_affected_items_are_not_safe(name):
    out = _build(CASES[name])
    items = {i["code"]: i for i in out["items"]}
    assert all(items[c]["level"] != "SAFE" for c in _affected(CASES[name]))


@PENDING
@pytest.mark.parametrize("name", sorted(k for k in CASES if k.startswith(VISUAL_FAILED)))
def test_e4_unknown_scope_shows_no_safe(name):
    """화면 판정이 실패했다는 기록(visual.status)은 있는데 어느 항목이 영향받았는지(visual_unchecked)가 없으면 SAFE 를 내지 않는다.
    B03 은 저작권 탐지기 결과라 그대로(기존 보수 정책과 같다)."""
    c = copy.deepcopy(CASES[name])
    for v in c["report"]["risk_scoring"]["items"].values():
        v.pop("visual_unchecked", None)
    out = _build(c)
    assert out["status"] == "partial"
    assert all(i["level"] != "SAFE" for i in out["items"] if i["code"] != "B03")
    assert all(a["level"] != "SAFE" for a in out["axes"].values())


# ── E-5 화면 히트 제안 문구 ────────────────────────────────────────
@PENDING
@pytest.mark.parametrize("name", ["c02_visual_hits_with_subtitle", "c09_identity_guess", "c10_frame_refs_stripped",
                                  "c16_no_meta_visual_ok"])
def test_e5_frame_hit_suggestion_does_not_say_speech(name):
    fhs = _frame_hits(_build(CASES[name]))
    assert fhs
    assert all("발언" not in h["suggestion"]["text"] for h in fhs)


# ── 사례별 기대 성질 ───────────────────────────────────────────────
@PENDING
def test_identity_guess_needs_review():
    (fh,) = _frame_hits(_build(CASES["c09_identity_guess"]))
    assert fh["needs_review"] is True and fh["suggestion"]["text"].startswith("사람 확인 후 ")


@PENDING
def test_hold_safe_uncounted_frame_hits_are_not_customer_hits():
    assert not _frame_hits(_build(CASES["c12_visual_hold_safe_uncounted"]))


@PENDING
def test_visual_ok_no_hit_and_visual_off_have_no_frame_hits():
    for name in ("c03_visual_ok_no_hit", "c08_no_labels", "c08_visual_off"):
        out = _build(CASES[name])
        assert not _frame_hits(out) and out["status"] == "ok", name


@PENDING
def test_merged_subtitle_hit_keeps_both_occurrences_hidden_merge():
    """merged_from 은 내보내지 않는다(공통 시험). 합친 구간은 엔진이 start~end 로 넓혀 둔 한 장면(occurrence 1개)."""
    out = _build(CASES["c14_merged_subtitle_hit"])
    (h,) = out["hits"]
    assert h["occurrences"] == [{"start_sec": 40.0, "end_sec": 54.0, "location": None}]


@PENDING
def test_fallback_transcript_gaps_are_partial_without_safe():
    out = _build(CASES["c15_fallback_transcript_gaps"])
    assert out["status"] == "partial"
    assert all(i["level"] != "SAFE" for i in out["items"] if i["code"] != "B03")


@PENDING
def test_thumbnail_title_hit_item_is_partially_checked():
    out = _build(CASES["c13_thumbnail_title_hit"])
    a01 = next(i for i in out["items"] if i["code"] == "A01")
    assert a01["check_status"] == "partially_checked" and a01["hit_count"] == 1
    assert next(h for h in out["hits"] if h["item_code"] == "A01")["occurrences"][0]["location"] == "title"


# ── 7차 독립 검수 반영 ─────────────────────────────────────────────
@pytest.mark.parametrize("name", ["c04_visual_failed_no_meta", "c08_no_frames"])
def test_screen_only_item_with_failed_screen_is_not_media_not_supported(name):
    """M-1: 화면 라벨만 있는 항목(예: G19 A06·B02)은 화면 검사가 실패하면 엔진이 NOT_CHECKED/no_checkable_media 로 적고
    visual_unchecked 를 붙인다 — 미지원 매체가 아니라 visual_incomplete."""
    c = copy.deepcopy(CASES[name])
    c["report"]["risk_scoring"]["items"]["A06"].update(status="NOT_CHECKED", status_reason="no_checkable_media", level="UNKNOWN")
    a06 = next(i for i in _build(c)["items"] if i["code"] == "A06")
    assert (a06["check_status"], a06["check_reason"], a06["level"]) == ("undetermined", "visual_incomplete", None)


def test_screen_model_uncertain_item_is_not_safe():
    """M-2: visual.status=ok 라도 화면 모델이 판정 불가로 적은 항목은 SAFE·검사 완료가 아니다."""
    c = copy.deepcopy(CASES["c03_visual_ok_no_hit"])
    c["report"]["risk_scoring"]["visual"]["uncertain"] = [{"item": "B02", "reason": "화면이 어두워 판단 불가"}]
    out = _build(c)
    b02 = next(i for i in out["items"] if i["code"] == "B02")
    assert (b02["check_status"], b02["check_reason"], b02["level"]) == ("undetermined", "visual_incomplete", None)
    assert out["status"] == "partial" and out["axes"]["B"]["level"] != "SAFE"
    assert "화면이 어두워" not in json.dumps(out, ensure_ascii=False)


@pytest.mark.parametrize("unsure", [[{"item": "G02", "reason": "x"}], [{"item": ["A01"]}], [{"item": "A01"}] * 20])
def test_screen_model_uncertain_unknown_item_is_unscoped(unsure):
    """15개 밖 코드·형식이 다른 코드·엔진이 20개에서 자른 목록 = 어느 항목인지 모름 → 보수 판정."""
    c = copy.deepcopy(CASES["c03_visual_ok_no_hit"])
    c["report"]["risk_scoring"]["visual"]["uncertain"] = unsure
    out = _build(c)
    assert out["status"] == "partial"
    assert all(i["level"] != "SAFE" for i in out["items"] if i["code"] != "B03")
    assert all(a["level"] != "SAFE" for a in out["axes"].values())


@pytest.mark.parametrize("text", ["3번 칸에서 손가락 욕 장면", "프레임 12 의 손짓", "2번째 시트에 보이는 장면"])
def test_bare_frame_numbers_are_refused(text):
    """m-1: 괄호 없는 칸·프레임·시트 번호도 내보내지 않는다(인용부호 안 화면 글자는 그대로 — c10)."""
    c = copy.deepcopy(CASES["c02_visual_hits_with_subtitle"])
    next(h for h in c["report"]["risk_scoring"]["hits"] if h.get("location") == "frame")["evidence"] = text
    with pytest.raises(cr.ConversionError):
        _build(c)


# ── 8차: 정상 화면 묘사가 번호 은폐 규칙에 걸리는지(합성 입력). 규칙은 완화하지 않는다(PM 8차) ──────────
def _frame_text(text):
    c = copy.deepcopy(CASES["c02_visual_hits_with_subtitle"])
    for h in c["report"]["risk_scoring"]["hits"]:
        if h.get("location") == "frame":
            h["evidence"] = text
    return c


@pytest.mark.parametrize("text", ["인물이 상대를 향해 주먹을 휘두르는 장면", "화면 속 간판에 '3번 출구'라고 적혀 있다", "2명이 한 사람을 둘러싸고 밀치는 장면",
                                  "10초 동안 흉기를 든 손이 보인다", "1층 복도에서 싸우는 장면", "3번 버스 안에서 다투는 장면",
                                  "프레임 밖으로 사람을 끌고 나가는 장면", "시트지가 붙은 창문 앞에서 위협하는 장면", "[속보] 자막과 함께 폭행 장면",
                                  "3번째 장면에서 주먹질"])
def test_normal_screen_descriptions_convert(text):
    assert _frame_hits(_build(_frame_text(text)))


@pytest.mark.parametrize("text", ["침대 시트 2장이 흐트러진 방에서 인물이 위협하는 장면", "60프레임으로 빠르게 지나가는 폭력 장면",
                                  "계단 3칸 아래로 사람을 미는 장면"])
def test_known_false_refusals_stay_refused(text):
    """알려진 오거부(정상 묘사인데 칸·프레임·시트 + 숫자 꼴). 내부 번호와 글자만으로 구분할 수 없어 변환 거부를 유지한다 —
    줄이려면 엔진이 번호를 근거 문장에 쓰지 않음을 보장해야 한다(엔진 요청)."""
    with pytest.raises(cr.ConversionError):
        _build(_frame_text(text))


# ── 8차 독립 검수 반영 ─────────────────────────────────────────────
@pytest.mark.parametrize("text", ["인물 [3-5] 칸에서 손짓", "인물 [3, 4] 손짓", "frame 3 에서 손짓", "Sheet#2 의 장면", "12 frame 에서 주먹질"])
def test_bracket_ranges_lists_and_english_frame_numbers_are_refused(text):
    with pytest.raises(cr.ConversionError):
        _build(_frame_text(text))


def test_odd_flags_value_does_not_crash():
    c = copy.deepcopy(CASES["c02_visual_hits_with_subtitle"])
    for h in c["report"]["risk_scoring"]["hits"]:
        h["flags"] = 3
    assert _frame_hits(_build(c))


@pytest.mark.parametrize("mutate", ["unchecked_without_reason_visual_ok", "unchecked_without_visual", "frame_time_inf"])
def test_more_inconsistent_visual_records_are_refused(mutate):
    c = copy.deepcopy(CASES["c02_visual_hits_with_subtitle"])
    s = c["report"]["risk_scoring"]
    if mutate == "unchecked_without_reason_visual_ok":
        s["items"]["A01"]["visual_unchecked"] = {"labels": ["A01L08"]}
    elif mutate == "unchecked_without_visual":
        c = copy.deepcopy(CASES["c08_visual_off"])
        c["report"]["risk_scoring"]["items"]["A01"]["visual_unchecked"] = {"labels": ["A01L08"]}
    else:
        fh = next(h for h in s["hits"] if h.get("location") == "frame")
        fh["start_sec"] = fh["end_sec"] = float("inf")
    with pytest.raises(cr.ConversionError):
        _build(c)


def test_huge_integer_time_does_not_crash_number_check():
    assert cr._num(10 ** 400) and not cr._num(float("inf")) and not cr._num(float("nan")) and not cr._num(True)
