"""
customer_result.py(고객 결과 변환기) 테스트 — 계약 r3.4 §3·§4·§5·§6, D1~D12.
  ① 계약 §6 예시 6개를 엔진 입력으로 되돌려 만들고 출력이 예시와 같은지
  ② 고정 엔진(ai ae0711e, v2.3.8) 합성 출력 7종(fixtures/engine_v239_synthetic.json)이 허용 목록대로 변환되는지
  ③ 내부 값 누출 0, SAFE 금지, 계약 밖 입력은 변환 오류, D1 반올림, D6 버전
"""
import copy
import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import customer_result as cr   # noqa: E402

FIX = json.loads((Path(__file__).parent / "fixtures/engine_v239_synthetic.json").read_text(encoding="utf-8"))["cases"]


# ── 엔진 입력 만들기(§6 예시 역구성) ────────────────────────────────────────
def _item(status="CHECKED", reason=None, level="SAFE", hold=0, unchecked=("M03-label",)):
    return {"status": status, "status_reason": reason, "level": level, "hold_count": hold,
            "unchecked_labels": list(unchecked), "score": 12.5, "label_scores": {"X": 1}, "hit_count": 9,
            "manual_review": False, "grade_rule": "(내부)", "major_hits": []}


def _hit(label, item, score, level, start=None, end=None, loc=None, review=False):
    return {"label": label, "item": item, "label_name": f"(라벨명 {label})", "status": "hit", "counted": True,
            "score": score, "level": level, "start_sec": start, "end_sec": end, "location": loc,
            "evidence": "(인용)", "reason": "(판정 이유)", "score_note": "(내부 근거)", "manual_review": review,
            "s": 0.8, "f": 0.4, "p": 0.6, "m": 0.6, "h_index": 70.0, "cm_llm": "CM2", "flags": []}


def _engine(items=None, hits=(), cr_level="SAFE", requested=True, cr_ok=True, genre=("G02", "게임"),
            version="risk-labels/v2.3.9", duration=287.0):
    its = {c: _item() for c in cr.ITEMS}
    if requested and cr_ok:
        its["B03"] = _item(reason="copyright_detector", level={"LOW": "CARE", "MEDIUM": "ALERT", "HIGH": "DANGER"}.get(cr_level, cr_level))
    else:
        its["B03"] = _item("NOT_CHECKED", "copyright_failed" if requested else "copyright_not_requested", None, unchecked=())
    its.update(items or {})
    report = {"meta": {"duration_sec": duration, "llm_cost_usd": 0.5},
              "risk_scoring": {"version": version, "evaluation_status": "ok",
                               "genre": {"code": genre[0], "name": genre[1], "source": "auto", "reason": "(내부)"} if genre else None,
                               "items": its, "hits": list(hits), "rejected_hits": [{"raw": {}, "reason": "x"}],
                               "axes": {}, "transcript_gaps": []},
              "natam_risk": {"x": 1}}
    if requested:
        report["copyright"] = {"summary": {"overall_risk_level": cr_level}} if cr_ok else None
    jr = {"copyright_requested": requested, "copyright_ok": cr_ok if requested else None, "llm_cost_usd": 0.4}
    return report, jr


def _job(jid, status="ok", requested=True, name="a.mp4", finished="2026-12-09T10:00:00+09:00"):
    return {"id": jid, "status": status, "include_copyright": requested, "input_name": name, "finished_at": finished,
            "error": "RuntimeError: secret detail", "report_prefix": "s3://lake/ai-output/x/"}


def _by(out, code):
    return next(i for i in out["items"] if i["item_id"] == cr.ITEM_ID[code])


def _pick(out, codes):
    return [i for i in out["items"] if i["code"] in codes]


# ── ① 계약 §6 예시 ─────────────────────────────────────────────────────────
def test_example_6_1_ok_with_risk():
    j = "a" * 31 + "1"
    rep, jr = _engine(items={"A05": _item(level="CARE"), "B01": _item(level="ALERT")}, hits=[
        _hit("G02L03", "B01", 69.0, "ALERT", 41.2, 44.0), _hit("A05L01", "A05", 50.0, "ALERT", 198.0, 203.5),
        _hit("G02L03", "B01", 60.0, "ALERT", 133.5, 136.1), _hit("G02L03", "B01", 55.0, "ALERT", 250.0, 252.4)])
    out = cr.build_internal(_job(j, name="game_stream.mp4"), rep, jr)
    assert out["status"] == "ok" and out["error"] is None and out["error_details"] == []
    assert out["generated_at"] == "2026-12-09T10:00:00+09:00"
    assert out["engine"] == {"risk_model": "risk-labels/v2.3.9", "suggestion_rules": "suggestion-rules/v1"}
    assert out["video"] == {"input_name": "game_stream.mp4", "duration_sec": 287.0, "source_id": None}
    assert out["genre"] == {"code": "G02", "name": "게임"}
    assert out["coverage"] == {"status": "complete", "incomplete_items": [], "reference_incomplete_items": [], "excluded_items": []}
    assert out["axes"]["A"] == {"name": "커뮤니티", "level": "CARE", "check_status": "complete", "incomplete_items": [],
                                "excluded_items": [], "driving_items": ["A05"]}
    assert out["axes"]["B"]["level"] == "ALERT" and out["axes"]["B"]["driving_items"] == ["B01"]
    assert out["reference_c"] == {"name": "참고 기록", "items": ["C01", "C02"]}
    assert _pick(out, ("A05", "B01", "B03", "C01")) == [
        {"code": "A05", "name": "갈등 증폭 리스크", "axis": "A", "level": "CARE", "check_status": "partially_checked", "check_reason": "media_not_supported", "needs_review": False, "hit_count": 1},
        {"code": "B01", "name": "괴롭힘·혐오 차별 표현 리스크", "axis": "B", "level": "ALERT", "check_status": "partially_checked", "check_reason": "media_not_supported", "needs_review": False, "hit_count": 1},
        {"code": "B03", "name": "저작권 리스크", "axis": "B", "level": "SAFE", "check_status": "checked", "check_reason": None, "needs_review": False, "hit_count": 0},
        {"code": "C01", "name": "맥락 절단·클립화 리스크", "axis": "C", "level": "SAFE", "check_status": "partially_checked", "check_reason": "media_not_supported", "needs_review": False, "hit_count": 0}]
    h1, h2 = out["hits"]
    assert h1["hit_id"] == f"{j}-G02L03" and h1["hit_score"] == 69.0 and h1["hit_level"] == "ALERT"
    assert h1["occurrences"] == [{"start_sec": 41.2, "end_sec": 44.0, "location": None},
                                 {"start_sec": 133.5, "end_sec": 136.1, "location": None},
                                 {"start_sec": 250.0, "end_sec": 252.4, "location": None}]
    assert h1["suggestion"] == {"action": "rephrase", "text": "표현 수정을 권장합니다"} and h1["needs_review"] is False
    assert (h2["label_code"], h2["item_code"], h2["axis"], h2["hit_score"]) == ("A05L01", "A05", "A", 50.0)
    assert out["copyright"] == {"music_check": {"scope": "unknown"}, "requested": True, "status": "ok", "level": "SAFE", "suggestion": None}
    assert len(out["items"]) == 15


def test_example_6_2_no_risk():
    rep, jr = _engine(genre=("G01", "일상·브이로그"))
    out = cr.build_internal(_job("b" * 31 + "2", name="vlog.mp4"), rep, jr)
    assert out["status"] == "ok" and out["hits"] == []
    assert out["axes"]["A"]["level"] == out["axes"]["B"]["level"] == "SAFE"
    assert out["axes"]["A"]["check_status"] == out["axes"]["B"]["check_status"] == "complete"


def test_example_6_3_partial_b_axis_failed():
    j = "c" * 31 + "3"
    failed = {c: _item("NOT_CHECKED", "evaluation_failed", "UNKNOWN", unchecked=()) for c in ("B01", "B02", "B04", "B05")}
    rep, jr = _engine(genre=("G05", "먹방·푸드"), items=dict(failed, A03=_item(level="UNKNOWN", hold=1),
                                                         A07=_item("UNCERTAIN", "(사유 원문)", "ALERT")),
                      hits=[_hit("A07L02", "A07", 57.0, "ALERT", 412.5, 418.0)])
    out = cr.build_internal(_job(j, status="partial", name="talk.mp4"), rep, jr)
    assert out["status"] == "partial"
    assert out["coverage"] == {"status": "partial", "excluded_items": [], "reference_incomplete_items": [], "incomplete_items": [
        {"code": "A03", "check_status": "pending_review"}, {"code": "A07", "check_status": "undetermined"},
        {"code": "B01", "check_status": "failed"}, {"code": "B02", "check_status": "failed"},
        {"code": "B04", "check_status": "failed"}, {"code": "B05", "check_status": "failed"}]}
    assert out["axes"]["A"] == {"name": "커뮤니티", "level": "ALERT", "check_status": "incomplete",
                                "incomplete_items": ["A03", "A07"], "excluded_items": [], "driving_items": ["A07"]}
    assert out["axes"]["B"] == {"name": "플랫폼", "level": None, "check_status": "incomplete",
                                "incomplete_items": ["B01", "B02", "B04", "B05"], "excluded_items": [], "driving_items": []}
    a03, a07, b01, b03 = _pick(out, ("A03", "A07", "B01", "B03"))
    assert a03 == {"code": "A03", "name": "사생활 윤리 리스크", "axis": "A", "level": None, "check_status": "pending_review",
                   "check_reason": "pending_review", "needs_review": True, "hit_count": 0}
    assert a07 == {"code": "A07", "name": "감정 선동 리스크", "axis": "A", "level": "ALERT", "check_status": "undetermined",
                   "check_reason": "undetermined", "needs_review": True, "hit_count": 1}
    assert (b01["level"], b01["check_status"], b01["check_reason"], b01["needs_review"]) == (None, "failed", "evaluation_failed", False)
    assert (b03["level"], b03["check_status"]) == ("SAFE", "checked")   # B축 LLM 실패 ≠ 저작권 실패
    assert out["hits"][0]["needs_review"] is False and out["hits"][0]["hit_id"] == f"{j}-A07L02"
    assert out["error"] == {"code": "ANALYSIS_INCOMPLETE", "message": cr.MESSAGES["ANALYSIS_INCOMPLETE"],
                            "retryable": False, "fault": "system"}
    assert out["error_details"] == []


def test_example_6_4_failed():
    out = cr.build_failed(_job("d" * 32, status="failed", name="broken.mp4"), cr.job_error("failed", "VIDEO_UNREADABLE: x"))
    assert out == {
        "schema": "lavcca.result/v2", "job_id": "d" * 32, "status": "failed", "generated_at": "2026-12-09T10:00:00+09:00",
        "video": {"input_name": "broken.mp4", "duration_sec": None, "source_id": None},
        "genre": None, "coverage": {"status": "none", "incomplete_items": [], "reference_incomplete_items": [], "excluded_items": []},
        "axes": None, "reference_c": None, "items": [], "hits": [],
        "copyright": {"requested": True, "status": "failed", "level": None, "suggestion": None},
        "error": {"code": "VIDEO_UNREADABLE", "message": "영상을 읽을 수 없습니다. 다른 파일로 다시 요청해 주세요.",
                  "retryable": False, "fault": "customer"},
        "error_details": []}
    assert cr.build_failed(_job("d" * 32, "failed", requested=False), cr.job_error("failed", ""))["copyright"]["status"] == "not_requested"


def test_example_6_5_copyright_not_requested():
    rep, jr = _engine(requested=False, genre=("G10", "테크·리뷰"))
    out = cr.build_internal(_job("e" * 31 + "5", requested=False, name="review.mp4"), rep, jr)
    assert out["status"] == "ok" and out["video"]["source_id"] is None   # 예시는 가상 ID — 입력 경로가 없어 항상 null
    assert out["coverage"] == {"status": "complete", "incomplete_items": [], "reference_incomplete_items": [],
                               "excluded_items": [{"code": "B03", "check_status": "not_requested"}]}
    assert out["axes"]["B"] == {"name": "플랫폼", "level": "SAFE", "check_status": "complete", "incomplete_items": [],
                                "excluded_items": ["B03"], "driving_items": []}
    assert _pick(out, ("B03",)) == [{"code": "B03", "name": "저작권 리스크", "axis": "B", "level": None, "check_status": "not_requested",
                                    "check_reason": "copyright_not_requested", "needs_review": False, "hit_count": 0}]
    assert out["copyright"] == {"requested": False, "status": "not_requested", "level": None, "suggestion": None}


def test_example_6_6_copyright_failed_and_undetermined():
    j = "f" * 31 + "6"
    rep, jr = _engine(cr_ok=False, genre=("G04", "음악·커버"),
                      items={"A02": _item("UNCERTAIN", "(사유)", "UNKNOWN"), "A05": _item(level="CARE")},
                      hits=[_hit("G04L02", "A05", 32.5, "CARE", loc="title", review=True)])
    out = cr.build_internal(_job(j, status="partial", name="cover.mp4"), rep, jr)
    assert out["coverage"]["incomplete_items"] == [{"code": "A02", "check_status": "undetermined"}, {"code": "B03", "check_status": "failed"}]
    assert out["axes"]["A"]["level"] == "CARE" and out["axes"]["A"]["driving_items"] == ["A05"]
    assert out["axes"]["B"]["level"] is None and out["axes"]["B"]["incomplete_items"] == ["B03"]
    a02, a05, b03 = _pick(out, ("A02", "A05", "B03"))
    assert (a02["level"], a02["check_status"], a02["needs_review"]) == (None, "undetermined", True)
    assert (a05["level"], a05["needs_review"], a05["hit_count"]) == ("CARE", True, 1)
    assert (b03["check_status"], b03["check_reason"]) == ("failed", "copyright_failed")
    assert out["hits"][0]["occurrences"] == [{"start_sec": None, "end_sec": None, "location": "title"}]
    assert out["hits"][0]["suggestion"] == {"action": "rephrase", "text": "사람 확인 후 맥락상 오해 소지가 없는지 검토하세요"}
    assert out["copyright"] == {"music_check": {"scope": "unknown"}, "requested": True, "status": "failed", "level": None, "suggestion": None}
    assert out["error"]["code"] == "ANALYSIS_INCOMPLETE"
    assert out["error_details"] == [{"code": "COPYRIGHT_FAILED", "items": ["B03"]}]


def test_copyright_failure_only_is_primary():
    rep, jr = _engine(cr_ok=False)
    out = cr.build_internal(_job("j1", "partial"), rep, jr)
    assert out["error"]["code"] == "COPYRIGHT_FAILED" and out["error"]["retryable"] is False and out["error_details"] == []   # PM 4차: 유료 재요청을 권하지 않는다


# ── §4 편집 제안 ───────────────────────────────────────────────────────────
@pytest.mark.parametrize("item,level,loc,review,want", [
    ("B02", "DANGER", None, False, ("remove", "해당 발언 구간 삭제를 강력히 권고합니다")),
    ("B02", "DANGER", "description", False, ("remove", "해당 제목·설명 문구 구간 삭제를 강력히 권고합니다")),
    ("B05", "CARE", None, False, ("add_disclosure", "고지 필요 여부를 검토하세요")),
    ("A03", "ALERT", None, True, ("rephrase", "사람 확인 후 식별 정보 언급 삭제를 권장합니다")),
    ("B04", "DANGER", "title", False, ("rephrase", "해당 제목·설명 문구을 삭제하거나 표현을 바꾸세요")),
    ("C01", "ALERT", None, False, ("add_context", "앞뒤 맥락 보강을 권장합니다")),
    ("A01", "DANGER", None, False, ("rephrase", "해당 발언을 삭제하거나 표현을 바꾸세요")),
])
def test_suggestion_rules(item, level, loc, review, want):
    start = None if loc else 1.0
    rep, jr = _engine(items={item: _item(level=level)}, hits=[_hit("X01L01", item, 90.0, level, start, start, loc, review)])
    h = cr.build_internal(_job("j1"), rep, jr)["hits"][0]
    assert (h["suggestion"]["action"], h["suggestion"]["text"]) == want


def test_copyright_suggestion_for_risky_level():
    rep, jr = _engine(cr_level="HIGH")
    out = cr.build_internal(_job("j1"), rep, jr)
    assert out["copyright"] == {"music_check": {"scope": "unknown"}, "requested": True, "status": "ok", "level": "DANGER", "suggestion":
                                {"action": "mute_or_replace", "text": "해당 음원·영상을 삭제하거나 사용 권한이 있는 소재로 바꾸세요"}}
    assert _pick(out, ("B03",))[0]["level"] == "DANGER" and out["axes"]["B"]["driving_items"] == ["B03"]


# ── D1 반올림 · D4 히트 선별 ──────────────────────────────────────────────
@pytest.mark.parametrize("raw,shown", [(49.95, 50.0), (69.95, 70.0), (84.95, 85.0), (24.95, 25.0), (0.05, 0.1), (69.0, 69.0)])
def test_hit_score_round_half_up(raw, shown):
    rep, jr = _engine(items={"A01": _item(level="CARE")}, hits=[_hit("A01L01", "A01", raw, "CARE", 1.0, 2.0)])
    assert cr.build_internal(_job("j1"), rep, jr)["hits"][0]["hit_score"] == shown


def test_only_counted_risky_hits_are_public():
    hs = [_hit("A01L01", "A01", 30.0, "CARE", 1.0, 2.0), dict(_hit("A01L02", "A01", 10.0, "SAFE", 3.0, 4.0)),
          dict(_hit("A01L03", "A01", 0.0, None, 5.0, 6.0), status="hold", counted=False),
          dict(_hit("A01L04", "A01", 0.0, "CARE", 7.0, 8.0), counted=False)]
    rep, jr = _engine(items={"A01": _item(level="CARE", hold=1)}, hits=hs)
    out = cr.build_internal(_job("j1"), rep, jr)
    assert [h["label_code"] for h in out["hits"]] == ["A01L01"]
    a01 = _pick(out, ("A01",))[0]
    assert a01["hit_count"] == 1 and a01["needs_review"] is True   # 보류 라벨이 있으면 항목 검토 표시(D11)


# ── ② 고정 엔진 v2.3.8 합성 출력 ─────────────────────────────────────────
def _fx(name, status=None, requested=True):
    c = copy.deepcopy(FIX[name])
    return _job("e" * 32, status or c["engine_status"], requested), c["report"], c["job_result"]


@pytest.mark.parametrize("name,want_status,want_error", [
    ("ok_copyright_care", "ok", None),
    ("partial_b_failed", "partial", "ANALYSIS_INCOMPLETE"),
    ("copyright_failed_c_uncertain", "partial", "COPYRIGHT_FAILED"),
])
def test_engine_fixtures_convert(name, want_status, want_error):
    out = cr.build_internal(*_fx(name))
    assert out["status"] == want_status and (out["error"] or {}).get("code") == want_error
    assert out["engine"]["risk_model"] == "risk-labels/v2.3.9" and len(out["items"]) == 15
    assert out["genre"] == {"code": "G02", "name": FIX[name]["report"]["risk_scoring"]["genre"]["name"]}


def test_engine_fixture_title_hit_and_copyright_care():
    out = cr.build_internal(*_fx("ok_copyright_care"))
    title = [h for h in out["hits"] if h["occurrences"][0]["location"] == "title"]
    assert title and title[0]["needs_review"] is True and title[0]["suggestion"]["text"].startswith("사람 확인 후 ")
    assert out["copyright"]["level"] == "CARE" and out["copyright"]["suggestion"]["action"] == "mute_or_replace"
    assert [h["label_code"] for h in out["hits"] if h["label_code"] == "G02L03"] == ["G02L03"]   # 같은 라벨 2장면 = 1건
    assert len(next(h for h in out["hits"] if h["label_code"] == "G02L03")["occurrences"]) == 2


def test_engine_fixture_not_requested():
    out = cr.build_internal(*_fx("no_copyright_clean", requested=False))
    assert out["status"] == "ok" and out["genre"] is None and out["copyright"]["status"] == "not_requested"
    assert out["coverage"]["excluded_items"] == [{"code": "B03", "check_status": "not_requested"}]


def _partial(name, error):
    job, rep, jr = _fx(name, "partial")
    return cr.build_internal(dict(job, error=error), rep, jr)


def test_r2_c_axis_only_incomplete_is_partial():
    """R2(PM 2026-12-21): C 항목만 미완료여도 partial. 워커 기록이 그렇다고 할 때만 REFERENCE_INCOMPLETE, A·B 축은 그대로."""
    out = _partial("c_only_uncertain", "PARTIAL_RECORD_ONLY: C02")
    assert (out["status"], out["coverage"]["status"], out["error"]["code"]) == ("partial", "partial", "REFERENCE_INCOMPLETE")
    assert out["coverage"]["incomplete_items"] == [] and out["error_details"] == []
    assert out["coverage"]["reference_incomplete_items"] == [{"code": "C02", "check_status": "undetermined"}]
    assert [(a["level"], a["check_status"]) for a in out["axes"].values()] == [("SAFE", "complete")] * 2
    assert _pick(out, ("C02",))[0]["level"] is None


@pytest.mark.parametrize("error", ["LLM_BUDGET_EXCEEDED: x", "LLM_RESULT_UNKNOWN: x", None])
def test_r2_c_incomplete_without_record_only_mark_is_not_reference_only(error):
    out = _partial("c_only_uncertain", error)
    assert out["error"]["code"] == "ANALYSIS_INCOMPLETE" and out["error"]["retryable"] is False
    assert out["error_details"] == [{"code": "REFERENCE_INCOMPLETE", "items": ["C01", "C02"]}]   # 영향 범위 모름 → C01 도 판정 불가
    assert [(a["level"], a["check_status"]) for a in out["axes"].values()] == [(None, "incomplete")] * 2
    assert not [i for i in out["items"] if i["level"] == "SAFE" and i["code"] != "B03"]


def test_refine_budget_exhaustion_keeps_grades_but_stays_partial():
    """엔진 검토(이지후, PM 3차): 교정 예산 소진은 위험 항목 판정에 영향이 없다 — 전사 누락 표시도 없다. (Tier2 소진은 위험이 없으면 SAFE 를 거둔다, PM12300 6절)
    작업은 partial 로 남고(완료로 보이지 않음) 축 등급은 그대로다. 재요청을 권하지 않는다."""
    job, rep, jr = _fx("no_copyright_clean", "partial", requested=False)
    rep["meta"].update(refine_failed_budget=4, llm_budget_exceeded=[{"stage": "refine"}])
    assert rep["risk_scoring"]["evaluation_status"] == "ok" and not rep["risk_scoring"]["transcript_gaps"]
    out = cr.build_internal(dict(job, error="LLM_BUDGET_EXCEEDED: 분석 예산 한도로 일부 미판정(단계 refine)"), rep, jr)
    assert (out["status"], out["coverage"]["status"]) == ("partial", "partial")
    assert (out["error"]["code"], out["error"]["retryable"], out["error_details"]) == ("ANALYSIS_INCOMPLETE", False, [])
    assert out["error"]["message"] == "일부 분석 과정이 완료되지 않았습니다. 확인된 위험 등급은 유지됩니다."   # N-2: 못 한 항목이 있다고 말하지 않는다
    assert [(a["level"], a["check_status"]) for a in out["axes"].values()] == [("SAFE", "complete")] * 2
    assert all(i["check_reason"] != "transcript_incomplete" for i in out["items"])


def test_budget_exhaustion_with_risky_grades_keeps_them():
    job, rep, jr = _fx("ok_copyright_care", "partial")
    before = cr.build_internal(dict(job, status="ok"), copy.deepcopy(rep), jr)
    rep["meta"].update(refine_failed_budget=1, llm_budget_exceeded=[{"stage": "refine"}])
    out = cr.build_internal(dict(job, error="LLM_BUDGET_EXCEEDED: x"), rep, jr)
    assert (out["axes"], out["items"], out["hits"]) == (before["axes"], before["items"], before["hits"]) and out["status"] == "partial"


@pytest.mark.parametrize("meta,two_tier,engine", [
    ({}, None, "ok"),                                                                          # 기록 없음 — 단계를 추론하지 않는다
    ({"refine_failed_budget": 4}, None, "ok"),                                                 # 단계 목록 없음
    ({"llm_budget_exceeded": []}, None, "ok"),
    ({"llm_budget_exceeded": [{"stage": "refine"}]}, None, "ok"),                              # 교정이라는데 교정 기록 없음
    ({"llm_budget_exceeded": [{"stage": "refine"}], "refine_failed_budget": 0}, None, "ok"),
    ({"llm_budget_exceeded": [{"stage": "refine"}], "refine_failed_budget": True}, None, "ok"),
    ({"llm_budget_exceeded": [{"stage": "tier2"}], "refine_failed_budget": 4}, None, "ok"),    # Tier2 라는데 보류 기록 없음
    ({"llm_budget_exceeded": [{"stage": "tier2"}]}, {"adjudicated": [{"hold_reason": None}]}, "ok"),
    ({"llm_budget_exceeded": [{"stage": "refine"}, {"stage": "risk"}], "refine_failed_budget": 4}, None, "ok"),   # 판정 단계 포함
    ({"llm_budget_exceeded": [{"stage": "refine"}, {}], "refine_failed_budget": 4}, None, "ok"),
    ({"llm_budget_exceeded": [{"stage": "other"}], "refine_failed_budget": 4}, None, "ok"),
    ({"llm_budget_exceeded": "refine", "refine_failed_budget": 4}, None, "ok"),
    ({"llm_budget_exceeded": [{"stage": "refine"}], "refine_failed_budget": 4}, None, "partial"),   # 엔진 판정이 partial
])
def test_budget_partial_without_explicit_stage_evidence_stays_incomplete(meta, two_tier, engine):
    """PM 2026-12-21: 소진 단계·영향 범위를 명시 기록으로 확인하지 못하면 불완전 분석 — 두 축 미완료, SAFE 없음."""
    job, rep, jr = _fx("no_copyright_clean", "partial", requested=False)
    rep["meta"].update(meta)
    rep["risk_scoring"]["evaluation_status"] = engine
    if two_tier is not None:
        rep["two_tier"] = two_tier
    out = cr.build_internal(dict(job, error="LLM_BUDGET_EXCEEDED: x"), rep, jr)
    assert out["status"] == "partial" and out["error"]["code"] == "ANALYSIS_INCOMPLETE"
    assert all(a["check_status"] == "incomplete" and a["level"] != "SAFE" for a in out["axes"].values())


@pytest.mark.parametrize("error", ["LLM_RESULT_UNKNOWN: x", "PARTIAL_RECORD_ONLY: x", None])
def test_r2_partial_job_without_reason_items_is_never_complete(error):
    """작업은 partial 인데 사유 항목이 없다(한도 도달이 보류·보정 단계에만 걸림 등) → ok·SAFE 로 올리지 않는다."""
    job, rep, jr = _fx("ok_copyright_care", "partial")
    out = cr.build_internal(dict(job, error=error), rep, jr)
    assert out["status"] == "partial" and out["coverage"]["status"] == "partial"
    assert out["error"]["code"] == "ANALYSIS_INCOMPLETE"
    assert all(a["check_status"] == "incomplete" and a["level"] != "SAFE" for a in out["axes"].values())
    assert out["axes"]["B"]["level"] in cr.RISKY   # 확인된 위험 등급은 남긴다


def test_r2_hidden_limit_with_copyright_failure_does_not_invite_retry():
    """재검수 지적: 한도 도달(항목 사유 없음) + 저작권 실패 — COPYRIGHT_FAILED(retryable=true)가 주 오류가 되면 재요청을 권하게 된다."""
    out = _partial("copyright_failed_c_uncertain", "LLM_BUDGET_EXCEEDED: Tier2 보류")
    assert out["error"]["code"] == "ANALYSIS_INCOMPLETE" and out["error"]["retryable"] is False
    assert [d["code"] for d in out["error_details"]] == ["COPYRIGHT_FAILED", "REFERENCE_INCOMPLETE"]
    assert (out["axes"]["A"]["level"], out["axes"]["A"]["check_status"]) == (None, "incomplete")


@pytest.mark.parametrize("error,reason", [("LLM_BUDGET_EXCEEDED: C", "budget_exceeded"), ("LLM_RESULT_UNKNOWN: C", "evaluation_failed")])
def test_limit_on_reference_items_with_copyright_failure_does_not_invite_retry(error, reason):
    """독립 검수 A-1: 한도·응답 불명확 사유가 C 항목에만 있고 저작권도 실패 — 주 오류가 COPYRIGHT_FAILED(retryable=true)면 안 된다."""
    job, rep, jr = _fx("copyright_failed_c_uncertain", "partial")
    for c in ("C01", "C02"):
        rep["risk_scoring"]["items"][c].update(status="NOT_CHECKED", status_reason=reason, level="UNKNOWN")
    out = cr.build_internal(dict(job, error=error), rep, jr)
    assert (out["error"]["code"], out["error"]["retryable"]) == ("ANALYSIS_INCOMPLETE", False)
    assert [d["code"] for d in out["error_details"]] == ["COPYRIGHT_FAILED", "REFERENCE_INCOMPLETE"]


def test_engine_partial_is_never_ok_even_if_job_row_says_ok():
    job, rep, jr = _fx("ok_copyright_care")
    rep["risk_scoring"]["evaluation_status"] = "partial"
    out = cr.build_internal(job, rep, jr)
    assert out["status"] == "partial" and all(a["level"] != "SAFE" for a in out["axes"].values())


@pytest.mark.parametrize("bad", [{}, 0, "", False])
def test_transcript_gap_signal_must_be_well_formed(bad):
    job, rep, jr = _fx("ok_copyright_care")
    rep["risk_scoring"]["transcript_gaps"] = bad
    with pytest.raises(cr.ConversionError):
        cr.build_internal(job, rep, jr)
    job, rep, jr = _fx("ok_copyright_care")
    rep["risk_scoring"]["axes"]["A"]["transcript_gaps"] = [{"start": 1}]   # 축 표시가 bool 이 아님
    with pytest.raises(cr.ConversionError):
        cr.build_internal(job, rep, jr)


@pytest.mark.parametrize("text,first,last,want", [
    ("[52] 칸에 흉기를 든 인물", 52, 52, "흉기를 든 인물"),
    ("[52]~[53] 칸에 자막 '죽여버린다'가 크게 표시됨", 52, 53, "자막 '죽여버린다'가 크게 표시됨"),
    ("[52]번 칸에서 로고가 모자이크 없이 노출", 52, 52, "로고가 모자이크 없이 노출"),
    ("[52] 칸에는 흉기", 50, 55, "흉기"),
    ("번호 없는 근거 문장", 1, 2, "번호 없는 근거 문장"),
])
def test_screen_quote_strips_only_an_explicit_leading_cell_reference(text, first, last, want):
    assert cr.screen_quote(text, first, last) == (want, False)


@pytest.mark.parametrize("text,first,last", [
    ("간판에 [52]라고 적힌 가게 앞에서 다툼", 7, 8), ("간판에 [52]라고 적힌 가게 앞에서 다툼", 52, 52),   # 문장 안 번호 = 화면 글자일 수 있다
    ("[52] 칸에 간판에 [52]라고 적힌 가게", 52, 52), ("[52] 칸에 간판, [53] 이라고 적힘", 50, 55), ("[52] [53] 흉기", 50, 55),
    ("[52]~[53]~[54] 흉기", 50, 55), ("[7] 칸의 인물이 [3] 칸과 같은 옷을 입고 위협", 7, 8),
    ("[3] 칸에 화면 글자", 7, 8), ("[50]~[60] 칸에 범위 일부가 밖", 50, 55),
    ("흉기를 든 인물이 [8] 칸에서 카메라를 향함", 7, 8),
    ("[52] 화면 중앙에 흉기를 든 인물", 52, 52),   # "칸"·쌍점 없이 번호만 — 시트 번호인지 화면 글자인지 문장이 말하지 않는다
    ("[52] 칸막이 뒤에 사람", 50, 55), ("[52] 번호판이 보임", 50, 55),
    ("[52] 번 버스가 지나감", 50, 55), ("[52]번 버스가 지나감", 50, 55), ("[52] 는 화면의 숫자", 50, 55), ("[52]라고 적힌 간판", 50, 55),
    ("[52] 라는 숫자가 벽에 적힘", 52, 52), ("[52] 번째 줄 좌석에서 다툼", 52, 52), ("[52] 번지 간판 앞", 52, 52),
    ("[52] 호 열차 표지", 52, 52), ("[52] 만 원 지폐", 52, 52), ("[52] 명이 모여 있음", 52, 52), ("[52] % 할인 광고", 52, 52),
    ("[52] 에는 흉기", 52, 52), ("[52] 부터 계속 흉기", 52, 52), ("[52] 까지 흉기 노출", 52, 52),
    ("[52]", 50, 55), ("[52] 칸", 50, 55), ("[52] 칸에", 50, 55), ("[52]:", 50, 55),
    ("[52] 칸 수가 많은 표", 52, 52), ("[52]: 00 시계 표시", 52, 52), ("[52]:00 시계 표시", 52, 52), ("[52] : 점수 3", 52, 52),
    ("[52]-[53]: 점수판에 표시된 스코어", 52, 53), ("[5]-[3] 칸에 스코어", 3, 5), ("[52]번 칸 이동 안내 문구", 52, 52),
    ("[52] 칸 에 x", 52, 52), ("[52]번 칸: 로고", 52, 52), ("[7] 칸의 인물이 위협", 7, 8),
    ("［52］ 칸에 흉기", 50, 55), ("【52】 흉기", 50, 55), ("[５２] 칸에 흉기", 50, 55), ("[052] 칸에 흉기", 50, 55),
    ("[" + "9" * 5000 + "] 칸에 흉기", 50, 55),
    ("[52] 칸에 흉기", None, None), ("[52] 칸에 흉기", "50", "55"), ("[52] 칸에 흉기", True, 55),
])
def test_screen_quote_leaves_ambiguous_sentences_untouched_and_flags_them(text, first, last):
    """PM 2026-12-21: 실제 화면의 번호와 내부 시트 번호를 임의로 같다고 보지 않는다 — 불명확하면 원문 그대로 + 검토 필요."""
    assert cr.screen_quote(text, first, last) == (text, True)


@pytest.mark.parametrize("text", [None, 52, ["[52] 칸에 흉기"]])
def test_screen_quote_non_text_evidence_comes_back_unchanged_and_flagged(text):
    assert cr.screen_quote(text, 1, 2) == (text, True)
    assert cr.screen_quote("  ", 1, 2) == ("", True)


@pytest.mark.parametrize("flag", [1, 1.0, 0, "true", []])
def test_transcript_gap_axis_flag_must_be_bool(flag):
    job, rep, jr = _fx("ok_copyright_care")
    rep["risk_scoring"]["axes"]["A"]["transcript_gaps"] = flag
    with pytest.raises(cr.ConversionError):
        cr.build_internal(job, rep, jr)


@pytest.mark.parametrize("version", ["risk-labels/v2.3.٩", "risk-labels/v2.3.09", "risk-labels/v02.3.9", "risk-labels/v2.3.９"])
def test_version_string_must_be_plain_ascii_numbers(version):
    job, rep, jr = _fx("ok_copyright_care")
    rep["risk_scoring"]["version"] = version
    with pytest.raises(cr.ConversionError):   # 형식이 깨진 버전은 변환 실패(N-3) — 그 문자열이 고객 결과로 나가지 않는다
        cr.build_internal(job, rep, jr)


def test_frame_hits_are_still_rejected_until_the_contract_covers_them():
    rep, jr = _engine(hits=[dict(_hit("B02L01", "B02", 60.0, "ALERT", 83.0, 85.0, loc="frame"), frame_idx=52, frame_end_idx=53)])
    with pytest.raises(cr.ConversionError):
        cr.build_internal(_job("j1"), rep, jr)


def test_no_speech_and_no_audio_agree_between_internal_and_customer_tables():
    """PM 3차: API 내부 실패 표와 고객 변환기가 같은 원인을 같은 이름으로 — NO_AUDIO = 오디오 트랙 없음, NO_SPEECH = 전사 0구간."""
    import api
    for err, code in (("NoAudioError: 오디오 트랙 없음 — 소리가 없는 영상은 분석할 수 없음", "NO_AUDIO"),
                      ("NoSpeechError: 말소리를 찾지 못함(전사 0구간) — 분석할 발화 없음", "NO_SPEECH")):
        inner, outer = api.classify_failure("failed", err), cr.job_error("failed", err)
        assert inner["code"] == outer["code"] == code and inner["retryable"] is outer["retryable"] is False
        assert inner["message"] == outer["message"]


def test_grades_kept_wording_is_not_used_when_something_was_not_checked():
    """교정 소진 + 저작권 검사 실패: 검사하지 못한 항목이 있으므로 일반 문구."""
    job, rep, jr = _fx("copyright_failed_c_uncertain", "partial")
    rep["meta"].update(refine_failed_budget=1, llm_budget_exceeded=[{"stage": "refine"}])
    out = cr.build_internal(dict(job, error="LLM_BUDGET_EXCEEDED: x"), rep, jr)
    assert out["error"]["code"] == "ANALYSIS_INCOMPLETE" and out["error"]["message"] == cr.MESSAGES["ANALYSIS_INCOMPLETE"]


@pytest.mark.parametrize("error,code", [
    ("LLM_BUDGET_EXCEEDED: 분석 예산 한도로 일부 미판정(단계 risk) — SAFE 로 읽지 말 것. NATAM 평가 실패(전 항목 미판정)", "ANALYSIS_LIMIT_REACHED"),
    ("LLM_BUDGET_EXCEEDED: 분석 예산 한도로 일부 미판정(단계 risk·tier2, Tier2 보류 2건) — SAFE 로 읽지 말 것. NATAM 평가 실패(전 항목 미판정)", "ANALYSIS_LIMIT_REACHED"),
    ("LLM_BUDGET_EXCEEDED: 분석 예산 한도로 일부 미판정(단계 other) — SAFE 로 읽지 말 것. NATAM 평가 실패(전 항목 미판정)", "ANALYSIS_LIMIT_REACHED"),
    ("LLM_BUDGET_EXCEEDED: x", "ANALYSIS_LIMIT_REACHED"),
    # 소진 단계가 교정·Tier2 뿐이면 판정 전체 실패는 한도 때문이 아니다(독립 재검수)
    ("LLM_BUDGET_EXCEEDED: 분석 예산 한도로 일부 미판정(단계 tier2, Tier2 보류 2건) — SAFE 로 읽지 말 것. NATAM 평가 실패(전 항목 미판정)", "ANALYSIS_FAILED"),
    ("LLM_BUDGET_EXCEEDED: 분석 예산 한도로 일부 미판정(단계 refine) — SAFE 로 읽지 말 것. NATAM 평가 실패(전 항목 미판정)", "ANALYSIS_FAILED"),
    ("LLM_BUDGET_EXCEEDED: 분석 예산 한도로 일부 미판정(단계 refine·tier2) — SAFE 로 읽지 말 것. NATAM 평가 실패(전 항목 미판정)", "ANALYSIS_FAILED"),
    ("LLM_BUDGET_EXCEEDED: 분석 예산 한도로 일부 미판정(단계 refine) — SAFE 로 읽지 말 것. Tier2 판정 보류 3건", "ANALYSIS_FAILED"),
])
def test_s11_limit_code_does_not_cover_an_independent_failure(error, code):
    """S-11(PM 2026-12-21): 한도 도달이 원인이면 ANALYSIS_LIMIT_REACHED, 별개의 영구 실패가 함께 적혀 있으면 덮어쓰지 않는다."""
    out = cr.job_error("failed", error)
    assert (out["code"], out["retryable"]) == (code, False)


def test_only_server_recorded_system_faults_are_exempt_from_the_daily_limit():
    """S-6(PM 2026-12-21 4차): 면제 목록 = 서버가 적는 서버 쪽 원인뿐. 고객 귀책·원인 불명은 없다."""
    for p in cr.SYSTEM_FAULT_PREFIXES:
        assert p and cr.job_error("failed", p + ": x")["fault"] == "system"
        if p in cr.KEPT_EXEMPT_PREFIXES:   # 새 정책이 아니라 전부터 있던 자격 — test_all_judgments_lost_keeps_exemption_without_widening_it
            continue
        assert cr.job_error("failed", p + ": x")["code"] not in ("ANALYSIS_LIMIT_REACHED", "RESULT_UNCONFIRMED")
    # PM 확인 필요(구현자 해석): 실행 전 예산 거부는 분석을 시작하지 않아 면제한다 — 고객 코드는 한도 도달
    assert "BUDGET_EXCEEDED: 예산 확인에서 실행 거부".startswith(cr.SYSTEM_FAULT_PREFIXES)
    assert cr.job_error("failed", "BUDGET_EXCEEDED: 예산 확인에서 실행 거부")["code"] == "ANALYSIS_LIMIT_REACHED"
    not_exempt = ("NoSpeechError: x", "NoAudioError: x", "VIDEO_TOO_LONG: x", "VIDEO_UNREADABLE: x",
                  "RuntimeError: x", "KeyError: 'a'", "TransientAPIError: Gemini 429", "")
    assert not [e for e in not_exempt if e.startswith(cr.SYSTEM_FAULT_PREFIXES)]
    # 워커·dispatcher 가 실제로 적는 문구
    for e in ("리포트 3종 중 누락 있음(위 로그 참조)", "S3 업로드 실패: ClientError: x", "판정 누락: A축", "BUDGET_HOLD: 예산 확인에서 실행 거부",
              "HALTED: 예산 확인에서 실행 거부", "워커 시작 실패: ClientError", "대기열에서 처리되지 않음(시간 초과)", "대기열 지연 한도 초과",
              "실행 시간 초과(태스크 없음)", "디스패치 중단 2회(태스크 없음)", "제한 시간 900초 초과", "태스크 중지 요청(SIGTERM)",
              "Gemini 일시 장애로 판정 누락: B"):
        assert e.startswith(cr.SYSTEM_FAULT_PREFIXES)


def test_r1_limit_reached_items_have_no_grade():
    out = _partial("budget_exceeded", "LLM_BUDGET_EXCEEDED: 축 B")
    lost = _pick(out, ("B01", "B02", "B04", "B05"))
    assert all((i["check_status"], i["check_reason"], i["level"]) == ("failed", "limit_reached", None) for i in lost)
    assert out["status"] == "partial" and out["error"]["code"] == "ANALYSIS_INCOMPLETE"
    assert out["axes"]["B"]["level"] is None and out["axes"]["B"]["check_status"] == "incomplete"
    # PM 4차: 소진 단계 기록이 없으면 영향 범위를 모른다 — 다른 축도 완전·SAFE 로 두지 않는다(확인된 위험 등급은 남긴다)
    assert (out["axes"]["A"]["level"], out["axes"]["A"]["check_status"]) == ("CARE", "incomplete")


@pytest.mark.parametrize("prefix,key,reason", [("LLM_BUDGET_EXCEEDED", "llm_budget_exceeded", "budget_exceeded"),
                                               ("LLM_RESULT_UNKNOWN", "llm_result_unknown", "evaluation_failed")])
@pytest.mark.parametrize("stages,a_safe", [(["risk"], True), (["risk", "risk"], True), ([], False), (["risk", "genre"], False),
                                           (["stage1"], False), (["transcribe", "risk"], False), (["other"], False),
                                           (["refine"], False), (["risk", "refine"], False), ([None], False), ([["risk"]], False)])
def test_safe_on_another_axis_needs_proof_that_the_unfinished_stage_cannot_reach_it(prefix, key, reason, stages, a_safe):
    """PM 2026-12-21(4차): 미완료 단계가 축 평가에 영향을 줄 수 있으면 SAFE 를 내지 않는다. 항목 판정(risk) 단계에서만 멈췄고
    그 사유가 항목에 붙어 있을 때만 다른 축의 SAFE 를 유지한다. 탐지된 위험 등급은 어느 경우에도 남는다."""
    rep, jr = _engine(items={"B01": _item("NOT_CHECKED", reason, None), "B02": _item(level="ALERT")},
                      hits=[_hit("B02L01", "B02", 60.0, "ALERT", 1.0, 2.0)])
    rep["meta"][key] = [{"stage": s} for s in stages]
    out = cr.build_internal(dict(_job("j1", "partial"), error=prefix + ": x"), rep, jr)
    assert out["status"] == "partial" and out["error"]["code"] == "ANALYSIS_INCOMPLETE"
    assert (out["axes"]["A"]["level"], out["axes"]["A"]["check_status"]) == (("SAFE", "complete") if a_safe else (None, "incomplete"))
    assert (out["axes"]["B"]["level"], out["axes"]["B"]["check_status"]) == ("ALERT", "incomplete")   # 위험 등급 보존
    rep["meta"]["refine_failed_budget"] = 3   # 교정 기록이 있어도: 응답 불명확에는 교정·Tier2 의 영향 범위 기록이 없다
    rep["meta"][key] = [{"stage": "risk"}, {"stage": "refine"}]
    out = cr.build_internal(dict(_job("j1", "partial"), error=prefix + ": x"), rep, jr)
    assert (out["axes"]["A"]["level"] == "SAFE") is (prefix == "LLM_BUDGET_EXCEEDED")


def test_r4_transcript_gaps_make_everything_but_copyright_undetermined():
    out = _partial("transcript_gaps", None)
    assert out["status"] == "partial" and out["error"]["code"] == "ANALYSIS_INCOMPLETE"
    for i in out["items"]:
        if i["code"] == "B03":
            assert i["check_status"] == "checked"   # 저작권 탐지는 자막과 무관
        else:
            assert (i["check_status"], i["check_reason"], i["needs_review"]) == ("undetermined", "transcript_incomplete", True)
            assert i["level"] != "SAFE"
    assert all(a["check_status"] == "incomplete" and a["level"] != "SAFE" for a in out["axes"].values())
    assert "transcript_gaps" not in json.dumps(out)


def test_r4_keeps_confirmed_risk_and_rejects_inconsistent_signal():
    job, rep, jr = _fx("transcript_gaps")
    rep["risk_scoring"]["items"]["A05"]["level"] = "ALERT"
    assert _pick(cr.build_internal(job, rep, jr), ("A05",))[0]["level"] == "ALERT"
    for bad in ("yes", []):   # 목록이 아님 / 축 표시는 있는데 목록이 빔
        rep["risk_scoring"]["transcript_gaps"] = bad
        with pytest.raises(cr.ConversionError):
            cr.build_internal(job, rep, jr)


# ── ③ 누출·SAFE 금지·계약 밖 입력 ─────────────────────────────────────────
FORBIDDEN_KEYS = {"s", "f", "p", "m", "h_index", "cm_llm", "cm_applied", "m_factors", "cm_evidence", "quoted_speaker",
                  "hit_grade", "support_signal", "count", "segment_idx", "segment_end_idx", "media", "flags",
                  "rejected_hits", "score", "label_scores", "grade_rule", "major_hits", "hold_count", "unchecked_labels",
                  "source", "natam_risk", "attempt_id", "llm_cost_usd", "transcript_gaps", "status_reason", "counted"}
FORBIDDEN_TEXT = ("s3://", "attempts/", "_internal", "usd", "token", "(내부", "secret detail", "(사유", "(판정 불가")


def _walk(o):
    if isinstance(o, dict):
        for k, v in o.items():
            yield "key", k
            yield from _walk(v)
    elif isinstance(o, list):
        for v in o:
            yield from _walk(v)
    else:
        yield "val", o


@pytest.mark.parametrize("name", ["ok_copyright_care", "partial_b_failed", "copyright_failed_c_uncertain", "c_only_uncertain"])
def test_no_internal_values_leak(name):
    out = cr.build_internal(*_fx(name))
    keys = {v for kind, v in _walk(out) if kind == "key"}
    assert not keys & FORBIDDEN_KEYS
    text = json.dumps(out, ensure_ascii=False)
    assert not [t for t in FORBIDDEN_TEXT if t in text]


def test_failed_result_has_no_raw_error():
    out = cr.build_failed(_job("j1", "failed"), cr.job_error("failed", "RuntimeError: secret detail"))
    assert "secret detail" not in json.dumps(out, ensure_ascii=False)


def test_not_analyzed_items_are_never_safe():
    items = {"A01": _item("NOT_CHECKED", "no_checkable_media", None, unchecked=()),
             "A02": _item("UNCERTAIN", "x", "SAFE"), "A03": _item(level="UNKNOWN", hold=2),
             "A04": _item("NOT_CHECKED", "evaluation_failed", "UNKNOWN", unchecked=()), "A06": _item("UNCERTAIN", "x", "CARE")}
    rep, jr = _engine(items=items, requested=False)
    out = cr.build_internal(_job("j1", "partial", requested=False), rep, jr)
    lv = {i["code"]: i["level"] for i in out["items"]}
    assert [lv[c] for c in ("A01", "A02", "A03", "A04", "B03")] == [None] * 5
    assert lv["A06"] == "CARE"   # undetermined 는 CARE 이상만 유지
    assert out["axes"]["A"]["level"] == "CARE"


def test_axis_with_nothing_checked_is_not_safe():
    items = {c: _item("NOT_CHECKED", "no_checkable_media", None, unchecked=()) for c in cr.ITEMS if cr.ITEMS[c][0] == "A"}
    rep, jr = _engine(items=items)
    out = cr.build_internal(_job("j1"), rep, jr)
    assert out["axes"]["A"]["level"] is None and out["axes"]["A"]["check_status"] == "complete"


@pytest.mark.parametrize("mutate", [
    lambda r, j: r["risk_scoring"]["items"].update(A01=_item("NOT_CHECKED", "something_new", None)),
    lambda r, j: r["risk_scoring"]["items"].update(A01=_item("WEIRD")),
    lambda r, j: r["risk_scoring"]["items"].pop("C02"),
    lambda r, j: r["risk_scoring"]["items"].update(Z99=_item()),
    lambda r, j: r["risk_scoring"].update(transcript_gaps=[{"start": 1, "end": 2}]),   # R4: 목록만 있고 축 표시 없음(불일치)
    lambda r, j: r["risk_scoring"].update(genre={"code": "G99", "name": "x"}),
    lambda r, j: r["risk_scoring"]["hits"].append(_hit("A01L01", "A01", 120.0, "DANGER", 1.0, 2.0)),
    lambda r, j: r["risk_scoring"]["hits"].append(_hit("A01L01", "A01", 30.0, "CARE", 1.0, 2.0, loc="thumbnail")),
    lambda r, j: j.update(copyright_ok=False),            # B03 copyright_detector 인데 저작권 실패(⑦ 예외)
    lambda r, j: r["copyright"]["summary"].update(overall_risk_level="HIGH"),   # B03 등급 ≠ 저작권 등급(D12)
    lambda r, j: j.update(copyright_requested=False),     # 요청 여부 불일치
    lambda r, j: r["risk_scoring"].update(evaluation_status="failed"),
    lambda r, j: r["risk_scoring"].update(evaluation_status="weird"),
    # 리뷰 B1: 검사했다면서 등급이 없거나 이상함 → SAFE 로 추정 금지
    lambda r, j: r["risk_scoring"]["items"].update(A01=_item(level="UNKNOWN")),
    lambda r, j: r["risk_scoring"]["items"].update(A01=_item(level=None)),
    lambda r, j: r["risk_scoring"]["items"].update(A01=_item(level="CRITICAL")),
    lambda r, j: r["risk_scoring"]["hits"].append(_hit("A01L01", "A01", 30.0, "CARE", 5.0, None, loc="title")),   # D9
])
def test_out_of_contract_input_is_conversion_error(mutate):
    rep, jr = _engine()
    mutate(rep, jr)
    with pytest.raises(cr.ConversionError):
        cr.build_internal(_job("j1"), rep, jr)


@pytest.mark.parametrize("version", ["risk-labels/v2.3.1", "risk-labels/v2.2.9", "risk-labels/v2.3.2", "risk-labels/v2.3.5",
                                     "risk-labels/v2.3.6", "risk-labels/v2.3.7", "risk-labels/v2.3.8",
                                     "risk-labels/v1.0.0", "risk-labels/v0.0.0"])
def test_d6_legacy(version):
    """PM 2026-12-21(4차): 지원 범위 v2.3.9 뿐. 그 미만은 이전 결과 형식 — reason(내부 판정 근거)이 고객에게 나가지 않는다."""
    rep, jr = _engine(version=version, hits=[_hit("A01L01", "A01", 60.0, "ALERT", 1.0, 2.0)])
    rep["risk_scoring"]["hits"][0]["reason"] = "A01L01 정의 충족. S=0.8 P=0.6 CM2 적용"
    with pytest.raises(cr.LegacyResult):
        cr.build_internal(_job("j1"), rep, jr)
    rep["risk_scoring"]["hits"] = []   # 히트가 없어도 하한 미만은 변환하지 않는다
    with pytest.raises(cr.LegacyResult):
        cr.build_internal(_job("j1"), rep, jr)


@pytest.mark.parametrize("version", ["risk-labels/v2.3", "v2.3.5", "risk-labels/v2.3.10x", "risk-labels/v2.3.8 ", "risk-labels/v2.3.8-rc1",
                                     "", None, 232, ["risk-labels/v2.3.8"], "risk-labels/v2.3." + "9" * 5000])
def test_damaged_version_is_a_conversion_failure_not_a_legacy_result(version):
    """PM 2026-12-21(N-3): 형식이 깨진 결과를 구버전 정상 결과로 보이지 않는다."""
    rep, jr = _engine(version=version)
    with pytest.raises(cr.ConversionError):
        cr.build_internal(_job("j1"), rep, jr)
    rep["risk_scoring"] = None
    with pytest.raises(cr.ConversionError):
        cr.build_internal(_job("j1"), rep, jr)


@pytest.mark.parametrize("version", ["risk-labels/v2.3.9"])
def test_supported_engine_range(version):
    rep, jr = _engine(version=version)
    assert cr.build_internal(_job("j1"), rep, jr)["engine"]["risk_model"] == version
    rep, jr = _engine(version=version, hits=[_hit("A01L01", "A01", 60.0, "ALERT", 1.0, 2.0)])   # 근거를 따로 적는 새 형식(score_note 있음)
    assert cr.build_internal(_job("j1"), rep, jr)["hits"][0]["evidence"]["reason"] == "(판정 이유)"


@pytest.mark.parametrize("version", ["risk-labels/v2.3.6", "risk-labels/v2.3.7", "risk-labels/v2.3.8"])
def test_internal_reason_of_engines_before_v239_never_reaches_the_customer(version):
    """독립 재검수 차단 지적: 엔진 main 의 v2.3.8(ae0711e)까지 hits[].reason 은 내부 판정 근거(S·P·계수)다.
    score_note 칸이 없는 히트가 하나라도 있으면 이전 결과 형식으로 본다."""
    old = _hit("A01L01", "A01", 60.0, "ALERT", 1.0, 2.0)
    del old["score_note"]
    old["reason"] = "A01L01 정의 충족. S=0.8 P=0.6 CM2 적용"
    rep, jr = _engine(version=version, hits=[_hit("B02L01", "B02", 60.0, "ALERT", 3.0, 4.0), old])
    with pytest.raises(cr.LegacyResult):
        cr.build_internal(_job("j1"), rep, jr)
    rep["risk_scoring"]["version"] = "risk-labels/v2.3.9"   # 버전 표기가 v2.3.9 여도 칸이 없는 히트가 있으면 내지 않는다
    with pytest.raises(cr.LegacyResult):
        cr.build_internal(_job("j1"), rep, jr)


@pytest.mark.parametrize("report", [{}, {"meta": {}}, {"error": "boom"}, {"natam_risk": "x"}, {"risk_scoring": "str"}, {"risk_scoring": [1]}])
def test_empty_or_truncated_report_is_not_a_legacy_result(report):
    """독립 재검수: risk_scoring 이 없다는 것만으로 구버전으로 보지 않는다 — 그 시절 판정(natam_risk)이 있어야 한다."""
    with pytest.raises(cr.ConversionError):
        cr.build_internal(_job("j1"), report, {})


def test_pre_risk_label_report_is_legacy():
    with pytest.raises(cr.LegacyResult):
        cr.build_internal(_job("j1"), {"meta": {}, "natam_risk": {"A": {}}}, {})


def test_d6_numeric_compare_and_missing_scoring():
    assert cr.MIN_VERSION == cr.SUPPORTED_VERSIONS[0] == (2, 3, 9)
    for newer in ("risk-labels/v2.3.10", "risk-labels/v2.4.0", "risk-labels/v9.0.0"):   # 문자열 비교면 "2.3.10" < "2.3.8"
        rep, jr = _engine(version=newer)
        with pytest.raises(cr.ConversionError):   # 검증 안 된 새 엔진은 새 신호를 놓칠 수 있다(리뷰 I1)
            cr.build_internal(_job("j1"), rep, jr)
    with pytest.raises(cr.LegacyResult):
        cr.build_internal(_job("j1"), {"meta": {}, "natam_risk": {}}, {})          # risk_scoring 없는 옛 엔진


def test_only_finished_jobs_convert():
    rep, jr = _engine()
    with pytest.raises(cr.ConversionError):
        cr.build_internal(_job("j1", "running"), rep, jr)


# ── §5 주 오류(failed·retry_later) ─────────────────────────────────────────
@pytest.mark.parametrize("status,error,code,retryable,fault", [
    ("failed", "VIDEO_TOO_LONG: 영상 길이 2000초", "VIDEO_TOO_LONG", False, "customer"),
    ("failed", "VIDEO_UNREADABLE: ffprobe", "VIDEO_UNREADABLE", False, "customer"),
    ("failed", "제한 시간 3600초 초과", "TIMEOUT", False, "system"),
    ("failed", "실행 시간 초과(태스크 없음)", "TIMEOUT", False, "system"),
    ("failed", "판정 누락: A축", "ANALYSIS_FAILED", False, "system"),
    ("failed", "리포트 3종 중 누락 있음(위 로그 참조)", "REPORT_MISSING", True, "system"),
    ("failed", "S3 업로드 실패: ClientError: x", "UPLOAD_FAILED", True, "system"),
    ("failed", "대기열에서 처리되지 않음(시간 초과)", "QUEUE_TIMEOUT", False, "system"),
    # S-13(PM 2026-12-21): 분류 못 한 실패에 재요청을 권하지 않는다
    ("failed", "워커 시작 실패", "ANALYSIS_FAILED", False, "system"),
    ("failed", None, "ANALYSIS_FAILED", False, "system"),
    ("retry_later", "Gemini 일시 장애로 판정 누락: B", "UPSTREAM_TRANSIENT", False, "system"),
    ("retry_later", "태스크 중지 요청(SIGTERM)", "INTERRUPTED", False, "system"),
    ("failed", "태스크 중지 요청(SIGTERM)", "INTERRUPTED", False, "system"),
    ("retry_later", "대기열 지연 한도 초과", "QUEUE_TIMEOUT", False, "system"),
    # R3(PM 2026-12-21): 원인별 코드. 모두 재요청을 권하지 않는다
    ("failed", "NoSpeechError: 발화 없음", "NO_SPEECH", False, "customer"),
    ("failed", "NoAudioError: 오디오 트랙 없음", "NO_AUDIO", False, "customer"),
    ("failed", "LLM_BUDGET_EXCEEDED: 분석 예산 한도로 중단", "ANALYSIS_LIMIT_REACHED", False, "system"),
    ("failed", "LLM_RESULT_UNKNOWN: LLM 결과 불명확 … 판정 누락: x", "RESULT_UNCONFIRMED", False, "system"),
    ("failed", "BUDGET_EXCEEDED: 예산 확인에서 실행 거부", "ANALYSIS_LIMIT_REACHED", False, "system"),
    # 묶는 범위 미결(S-10): 한도 도달로 단정하지 않는다
    ("failed", "BUDGET_HOLD: 예산 확인에서 실행 거부", "ANALYSIS_FAILED", False, "system"),
    ("failed", "BUDGET_UNAVAILABLE: 예산 확인에서 실행 거부", "ANALYSIS_FAILED", False, "system"),
    ("failed", "HALTED", "ANALYSIS_FAILED", False, "system"),
])
def test_job_error_mapping(status, error, code, retryable, fault):
    e = cr.job_error(status, error)
    assert dict(e, message=None) == {"code": code, "message": None, "retryable": retryable, "fault": fault}
    assert e["message"] == cr.MESSAGES[code] + (" 이번 분석은 일일 분석 한도에 포함됩니다." if retryable else "")   # 면제 스위치 꺼짐


@pytest.mark.parametrize("error, code, exempt", [
    ("리포트 3종 중 누락 있음(위 로그 참조)", "REPORT_MISSING", True),
    ("S3 업로드 실패: ClientError: x", "UPLOAD_FAILED", True),
])
@pytest.mark.parametrize("setting, n", [("3", 3), ("1", 1), ("", 0), ("4", 0)])
def test_retry_wording_states_the_real_charge_rule(monkeypatch, error, code, exempt, setting, n):
    """L-4·PD-04 9~11번(PM 6차): 재요청을 권할 때 면제 조건을 그대로 적는다 — 상한을 넘어도 면제되는 것처럼 말하지 않는다."""
    monkeypatch.setenv("DAILY_FAULT_EXEMPT_MAX", setting)
    e = cr.job_error("failed", error)
    assert e["code"] == code and e["retryable"] is True and e["message"].startswith(cr.MESSAGES[code])
    if exempt and n:
        assert e["message"].endswith(f"하루 {n}건까지 일일 분석 한도에서 빠지며, 그보다 많으면 한도에 포함됩니다.")
    else:
        assert e["message"].endswith("이번 분석은 일일 분석 한도에 포함됩니다.") and "빠지" not in e["message"]


def test_non_retry_wording_has_no_charge_note(monkeypatch):
    monkeypatch.setenv("DAILY_FAULT_EXEMPT_MAX", "3")
    for err in ("HALTED", "제한 시간 3600초 초과", None, "NoAudioError: x", "대기열에서 처리되지 않음(시간 초과)", "워커가 대기열 메시지를 놓침"):
        e = cr.job_error("failed", err)
        assert e["message"] == cr.MESSAGES[e["code"]]
    assert cr.job_error("retry_later", "Gemini 429")["message"] == cr.MESSAGES["UPSTREAM_TRANSIENT"]


def test_pre_run_rejections_are_all_server_fault():
    """L-1(PM 6차): dispatcher 가 실행 전에 거부한 작업(분석 안 함)은 코드가 무엇이든 면제 기록이다.
    가능한 코드 = lavcca_budget_prepare_run·reserve_locked 의 거부 코드(0011·0015) + dispatcher 기본값."""
    for code in ("BUDGET_EXCEEDED", "BUDGET_HOLD", "BUDGET_UNAVAILABLE", "HALTED", "JOB_NOT_FOUND"):
        assert f"{code}: 예산 확인에서 실행 거부".startswith(cr.SYSTEM_FAULT_PREFIXES), code
    assert "태스크 기동 실패: CannotPullContainerError".startswith(cr.SYSTEM_FAULT_PREFIXES)   # L-1(7차): 증명된 기동 실패
    for charged in ("태스크 중지(exit=137): x", "태스크 중지(exit=None): x"):   # L-2: 현행 차감
        assert not charged.startswith(cr.SYSTEM_FAULT_PREFIXES), charged


@pytest.mark.parametrize("status", ["ok", "partial", "queued", "running", "uploading"])
def test_job_error_none_for_other_states(status):
    assert cr.job_error(status, "x") is None


def test_error_tables_cover_contract_codes():
    contract = {"VIDEO_TOO_LONG", "VIDEO_UNREADABLE", "TIMEOUT", "ANALYSIS_FAILED", "REPORT_MISSING", "UPLOAD_FAILED",
                "QUEUE_TIMEOUT", "INTERNAL", "UPSTREAM_TRANSIENT", "INTERRUPTED", "ANALYSIS_INCOMPLETE", "COPYRIGHT_FAILED",
                "NO_AUDIO", "NO_SPEECH", "ANALYSIS_LIMIT_REACHED", "RESULT_UNCONFIRMED", "REFERENCE_INCOMPLETE"}   # r3.4 12 + r3.5 후보 5
    assert set(cr.ERROR_POLICY) == set(cr.MESSAGES) == contract   # 계약 §5 밖 코드를 고객에게 내지 않는다
    retryable = {"REPORT_MISSING", "UPLOAD_FAILED", "INTERNAL"}   # PM13200: 대기 초과, PM 4차: retry_later 두 코드·COPYRIGHT_FAILED 는 권하지 않는다
    assert {c for c in contract if cr.ERROR_POLICY[c][0]} == retryable
    banned = ("예산", "Gemini", "LLM", "Proxy", "BUDGET", "$", "토큰")   # PD-04: 내부 코드·비용·공급자 미노출
    assert not [m for m in cr.MESSAGES.values() if any(b in m for b in banned)]
    assert all(cr.MESSAGES.values())
    assert cr.WORDING_APPROVED is True    # PD-04 PM 12차 최종 승인. 문구를 바꾸면 PM 재승인 후 이 줄과 함께


def test_failed_result_never_carries_a_version():
    """ai#49: 실패 결과에도 엔진·라벨 버전이 없다 — 작업 행에 버전 값이 있어도 내보내지 않는다."""
    job = dict(_job("j1", "failed"), model_version="1.9.3", pipeline_version="risk-labels/v2.3.8", risk_model="risk-labels/v2.3.8")
    out = cr.build_failed(job, cr.job_error("failed", "VIDEO_UNREADABLE: x"))
    assert "engine" not in out and "risk-labels" not in json.dumps(out) and "1.9.3" not in json.dumps(out)


@pytest.mark.parametrize("status,error", [("retry_later", "대기열 지연 한도 초과"), ("failed", "대기열에서 처리되지 않음(시간 초과)")])
@pytest.mark.parametrize("setting", ["", "3"])
def test_a_wait_that_ran_out_says_only_that(monkeypatch, status, error, setting):
    """PM13200 2-2: 대기 한도가 끝난 고객에게는 이 문장만 보인다. 재요청을 권하지 않는다. 일일 한도 면제 기록은 그대로다."""
    monkeypatch.setenv("DAILY_FAULT_EXEMPT_MAX", setting)
    assert cr.job_error(status, error) == {"code": "QUEUE_TIMEOUT", "message": "대기 시간이 초과되었습니다.", "retryable": False, "fault": "system"}
    assert error.startswith(cr.SYSTEM_FAULT_PREFIXES)


def test_retry_later_wording_matches_no_auto_requeue():
    """M2(PM 2026-12-21): 고객 작업은 자동 재투입하지 않는다(dispatcher 4c) — 기다리라는 문구는 끝나지 않는 대기가 된다."""
    for err in ("대기열 지연 한도 초과", "TransientAPIError: Gemini 429", "태스크 중지(SIGTERM)", None):
        e = cr.job_error("retry_later", err)
        assert e["code"] in ("UPSTREAM_TRANSIENT", "INTERRUPTED", "QUEUE_TIMEOUT") and (e["retryable"], e["fault"]) == (False, "system")
        # PM 4차: 최종 실패 — 기다리라고도, 다시 요청하라고도 하지 않는다
        assert "다시 요청" not in e["message"] and "잠시 후" not in e["message"] and "상태를 다시 확인" not in e["message"]


# ── 독립 재검수(4차) 지적 ──────────────────────────────────────────────────
@pytest.mark.parametrize("key", ["llm_result_unknown", "llm_budget_exceeded"])
@pytest.mark.parametrize("stage", ["genre", "stage1", "other", "transcribe", "refine", "risk"])
@pytest.mark.parametrize("job_error", [None, "PARTIAL_RECORD_ONLY: C02", "NATAM 일부 미검사: A축 판정 실패"])
def test_unfinished_stage_in_report_hides_safe_even_when_the_job_row_does_not_say_so(key, stage, job_error):
    """워커는 판정 누락이 없는 응답 불명확(예: 장르 분류 실패 → 기본 라벨 세트)을 앞머리 없이 ok 로 끝낸다.
    리포트의 단계 기록만으로도 완료·SAFE 로 내지 않는다."""
    rep, jr = _engine()
    rep["meta"][key] = [{"stage": stage}]
    out = cr.build_internal(dict(_job("j1", "partial" if job_error else "ok"), error=job_error), rep, jr)
    assert out["status"] == "partial" and out["error"]["code"] == "ANALYSIS_INCOMPLETE"
    assert all((a["level"], a["check_status"]) == (None, "incomplete") for a in out["axes"].values())


def test_limit_on_reference_items_only_keeps_the_final_axes():
    """항목 판정 단계에서 C 항목만 못 봤고 기록이 그렇게 말하면 A·B 는 영향이 없다 — SAFE 유지."""
    rep, jr = _engine(items={c: _item("NOT_CHECKED", "budget_exceeded", None) for c in ("C01", "C02")})
    rep["meta"]["llm_budget_exceeded"] = [{"stage": "risk"}]
    out = cr.build_internal(dict(_job("j1", "partial"), error="LLM_BUDGET_EXCEEDED: x"), rep, jr)
    assert [(a["level"], a["check_status"]) for a in out["axes"].values()] == [("SAFE", "complete")] * 2
    assert (out["status"], out["error"]["code"]) == ("partial", "ANALYSIS_INCOMPLETE")
    assert out["error_details"] == [{"code": "REFERENCE_INCOMPLETE", "items": ["C01", "C02"]}]


def test_limit_reason_on_items_without_any_stage_record_hides_safe():
    rep, jr = _engine(items={"B01": _item("NOT_CHECKED", "budget_exceeded", None)})
    out = cr.build_internal(dict(_job("j1", "partial"), error="판정 누락: x"), rep, jr)
    assert all(a["level"] is None and a["check_status"] == "incomplete" for a in out["axes"].values())


@pytest.mark.parametrize("note", [None, "", "  ", 3, ["x"]])
def test_hit_without_score_note_keeps_the_grade_but_drops_the_reason(note):
    """J-06(PM 65차): 모델이 score_note 를 빠뜨려도 결과 전체를 버리지 않는다. 그때 reason 은 내부 근거일 수 있어 어디에도 옮기지 않는다."""
    secret = "S 0.8: 직접 위협, P 0.6"
    h, other = _hit("A01L01", "A01", 60.0, "ALERT", 1.0, 2.0), _hit("B01L01", "B01", 40.0, "CARE", 3.0, 4.0)
    h.update(score_note=note, reason=secret)
    items = {"A01": _item(level="ALERT"), "B01": _item(level="CARE")}
    rep, jr = _engine(items=items, hits=[h, other])
    whole, _ = _engine(items=items, hits=[dict(h, score_note="(내부 근거)"), other])
    out, want = (cr.build(_job("j1"), r, jr) for r in (rep, whole))
    assert secret not in json.dumps(cr.build_internal(_job("j1"), rep, jr), ensure_ascii=False)
    assert [x["needs_review"] for x in out["hits"]] == [True, False]
    assert out["hits"][0]["evidence"]["reason"] == cr.REASON_HIDDEN_MSG
    assert [i["item_id"] for i in out["items"] if i["needs_review"]] == [cr.ITEM_ID["A01"]]
    for r in (out, want):                    # 사람 확인 표시 말고는 score_note 가 있을 때와 같다(등급·상태·인용·항목)
        for x in r["hits"] + r["items"]:
            x.pop("needs_review"), x.pop("suggestion", None)
    assert out == want and out["status"] == "ok" and out["axes"]["A"]["level"] == "ALERT"
    assert h["reason"] == secret             # 저장된 원본은 바꾸지 않는다


def test_unfinished_copyright_image_search_only_marks_the_copyright_item():
    """PM 65차 6절: 저작권 위험은 찾았지만 이미지 검색을 다 못 했다 — 찾은 등급은 남기고 저작권 항목만 미완료. 다른 축 등급은 그대로다."""
    rep, jr = _engine(cr_level="HIGH")
    rep["risk_scoring"]["evaluation_status"], rep["risk_scoring"]["items"]["B03"]["search_incomplete"] = "partial", True
    job = dict(_job("j1", "partial"), error="NATAM 일부 미검사: 판정 불가 항목 있음 — SAFE 로 읽지 말 것")
    out = cr.build(job, rep, jr)
    b03 = next(i for i in out["items"] if i["item_id"] == cr.ITEM_ID["B03"])
    assert (out["status"], b03["level"], b03["check_status"]) == ("partial", "DANGER", "undetermined")
    assert out["coverage"]["incomplete_items"] == [{"item_id": cr.ITEM_ID["B03"], "check_status": "undetermined"}]
    assert (out["axes"]["A"]["level"], out["axes"]["B"]["level"]) == ("SAFE", "DANGER")
    assert out["error"]["code"] == "ANALYSIS_INCOMPLETE" and out["copyright"]["level"] == "DANGER"
    rep, jr = _engine(cr_level="SAFE")       # 다 못 찾았는데 SAFE 라는 기록은 내보내지 않는다
    rep["risk_scoring"]["items"]["B03"]["search_incomplete"] = True
    with pytest.raises(cr.ConversionError):
        cr.build(job, rep, jr)


@pytest.mark.parametrize("version", ["risk-labels/v2.3.10", "risk-labels/v2.4.0"])
def test_unverified_new_engine_is_never_reported_as_a_legacy_result(version):
    old = _hit("A01L01", "A01", 60.0, "ALERT", 1.0, 2.0)
    del old["score_note"]
    rep, jr = _engine(version=version, hits=[old])
    with pytest.raises(cr.ConversionError):
        cr.build_internal(_job("j1"), rep, jr)


@pytest.mark.parametrize("hits", [[None], ["x"], {"a": 1}, "x", 3])
def test_damaged_hits_are_a_conversion_failure(hits):
    rep, jr = _engine()
    rep["risk_scoring"]["hits"] = hits
    with pytest.raises(cr.ConversionError):
        cr.build_internal(_job("j1"), rep, jr)


# ── PM 2026-12-21(5차): 영향 범위를 모르면 항목도 SAFE 로 내지 않는다 ─────────────────
@pytest.mark.parametrize("error,meta", [("LLM_BUDGET_EXCEEDED: x", {}), ("LLM_RESULT_UNKNOWN: x", {}), (None, {}),
                                        (None, {"llm_result_unknown": [{"stage": "genre"}]}),
                                        ("LLM_BUDGET_EXCEEDED: x", {"llm_budget_exceeded": [{"stage": "transcribe"}]})])
def test_unknown_scope_removes_safe_from_items_but_keeps_detected_risk_and_copyright(error, meta):
    rep, jr = _engine(items={"B02": _item(level="ALERT"), "A05": _item(level="CARE")}, cr_level="LOW",
                      hits=[_hit("B02L01", "B02", 60.0, "ALERT", 1.0, 2.0)])
    rep["meta"].update(meta)
    out = cr.build_internal(dict(_job("j1", "partial"), error=error), rep, jr)
    by = {i["code"]: i for i in out["items"]}
    assert len(by) == 15 and not [c for c, i in by.items() if i["level"] == "SAFE"]
    assert (by["B02"]["level"], by["A05"]["level"]) == ("ALERT", "CARE")   # 탐지된 위험 등급 보존
    assert out["hits"][0]["evidence"] == {"quote": "(인용)", "reason": "(판정 이유)", "quote_checked": True} and by["B02"]["hit_count"] == 1   # 근거 보존
    assert (by["B03"]["check_status"], by["B03"]["level"]) == ("checked", "CARE")   # 독립 탐지기로 검사 완료가 확인된 항목
    others = [i for c, i in by.items() if c != "B03"]
    assert all((i["check_status"], i["check_reason"], i["needs_review"]) == ("undetermined", "undetermined", True) for i in others)
    assert {i["code"] for i in out["coverage"]["incomplete_items"]} == {c for c in by if c[0] in "AB" and c != "B03"}
    assert [i["code"] for i in out["coverage"]["reference_incomplete_items"]] == ["C01", "C02"]
    assert out["axes"]["B"]["level"] == "ALERT" and out["axes"]["A"]["level"] == "CARE"
    assert all(a["check_status"] == "incomplete" for a in out["axes"].values())


def test_known_scope_keeps_item_grades():
    """범위가 확인된 경우(항목 판정 단계 + 사유 붙은 항목, 교정·Tier2 예산 소진)는 검사한 항목의 SAFE 를 그대로 둔다."""
    rep, jr = _engine(items={"B01": _item("NOT_CHECKED", "budget_exceeded", None)})
    rep["meta"]["llm_budget_exceeded"] = [{"stage": "risk"}]
    out = cr.build_internal(dict(_job("j1", "partial"), error="LLM_BUDGET_EXCEEDED: x"), rep, jr)
    assert {i["code"] for i in out["items"] if i["level"] == "SAFE"} >= {"A01", "A08", "B02", "C01"}
    rep, jr = _engine()
    rep["meta"].update(refine_failed_budget=2, llm_budget_exceeded=[{"stage": "refine"}])
    out = cr.build_internal(dict(_job("j1", "partial"), error="LLM_BUDGET_EXCEEDED: x"), rep, jr)
    assert all(i["level"] == "SAFE" and i["check_status"] in ("checked", "partially_checked") for i in out["items"])


def test_c_axis_only_failure_recorded_by_the_engine_keeps_the_final_axes_and_items():
    """5차 검수 지적: C 축 판정만 실패했다고 엔진이 적었으면(meta.natam_failed_axes == ["C"]) A·B 는 검사 완료가 확인된 것이다."""
    rep, jr = _engine(items={c: _item("NOT_CHECKED", "evaluation_failed", None) for c in ("C01", "C02")})
    err = "NATAM 일부 미검사: C축 판정 실패 — SAFE 로 읽지 말 것"
    rep["meta"]["natam_failed_axes"] = ["C"]
    out = cr.build_internal(dict(_job("j1", "partial"), error=err), rep, jr)
    assert [(a["level"], a["check_status"]) for a in out["axes"].values()] == [("SAFE", "complete")] * 2
    assert out["error"]["code"] == "REFERENCE_INCOMPLETE" and len([i for i in out["items"] if i["level"] == "SAFE"]) == 13
    for axes in (["A", "C"], [], None, "C"):   # 기록이 다르면 범위를 모른다
        rep["meta"]["natam_failed_axes"] = axes
        out = cr.build_internal(dict(_job("j1", "partial"), error=err), rep, jr)
        assert all(a["level"] is None for a in out["axes"].values())


def test_b03_keeps_safe_under_unknown_scope_only_when_it_is_the_detector_result():
    rep, jr = _engine()
    rep["meta"]["llm_result_unknown"] = [{"stage": "genre"}]
    assert {i["code"] for i in cr.build_internal(_job("j1"), rep, jr)["items"] if i["level"] == "SAFE"} == {"B03"}
    rep["risk_scoring"]["items"]["B03"].update(status_reason=None, unchecked_labels=[])   # 탐지기 결과라는 기록이 없으면 다른 항목과 같이
    assert not [i for i in cr.build_internal(_job("j1"), rep, jr)["items"] if i["level"] == "SAFE"]


# ── ai #51(PM 136차): 선택 기능 실패는 등급에 영향이 없다. 믿을 수 없는 기록은 지금처럼 전 축을 내린다 ─────
@pytest.mark.parametrize("key", ["llm_budget_exceeded", "llm_result_unknown"])
@pytest.mark.parametrize("events,kept", [([{"stage": "other", "purpose": "case_summary"}], True), ([{"stage": "other", "purpose": "case_search"}], True), ([], True),
                                         ([{"stage": "other", "purpose": "overview"}], False), ([{"stage": "other"}], False),
                                         ([{"stage": "risk", "purpose": "case_summary"}], False), ("깨진 값", False),
                                         ([{"stage": "other", "purpose": "case_summary"}, {"stage": "other", "purpose": "x"}], False)])
def test_optional_failures_keep_grades_only_when_trusted(key, events, kept):
    job, rep, jr = _fx("no_copyright_clean", "ok", requested=False)
    rep["meta"]["similar_index"] = {"status": "search_failed", key: events}
    out = cr.build(dict(job, error=None), rep, jr)
    assert (out["status"], out["axes"]["A"]["level"], out["axes"]["B"]["level"]) == (("ok", "SAFE", "SAFE") if kept else ("partial", None, None))
    assert "case_s" not in json.dumps(out) and "search_failed" not in json.dumps(out)                       # 내부 증거는 고객 결과에 없다


def test_optional_rule_is_identical_in_worker_and_converter():
    import inspect
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "worker"))
    import worker
    assert worker.OPTIONAL_PURPOSES == cr.OPTIONAL_PURPOSES
    assert inspect.getsource(worker.split_optional) == inspect.getsource(cr.split_optional)


@pytest.mark.parametrize("key", ["llm_budget_exceeded", "llm_result_unknown"])
def test_optional_failure_with_tier2_gap_never_reads_safe(key):
    job, rep, jr = _fx("no_copyright_clean", "partial", requested=False)
    rep["meta"]["similar_index"] = {"status": "search_failed", key: [{"stage": "other", "purpose": "case_search"}]}
    rep["two_tier"] = {**(rep.get("two_tier") or {}), "adjudicated": [{"adjudication": "unverified", "transient": True}]}
    out = cr.build(dict(job, error="판정 누락: Tier2 일시 장애 1건 — 선택 기능의 예산 초과·결과 불명확이 겹쳐 자동 재실행 안 함"), rep, jr)
    assert (out["status"], out["error"]["code"]) == ("partial", "ANALYSIS_INCOMPLETE")
    assert not [i for i in out["items"] if i["level"] == "SAFE" and i["axis"] != "C"] and not [a for a in out["axes"].values() if a["level"] == "SAFE"]
    assert "case_s" not in json.dumps(out)


def test_casedb_evidence_in_job_result_never_reaches_customer():
    job, rep, jr = _fx("no_copyright_clean", "ok", requested=False)
    before = cr.build(dict(job, error=None), rep, jr)
    jr = {**jr, "casedb": {"download": {"status": "failed", "reason": "HASH_MISMATCH"},
                           "search": {"status": "load_failed", "reason": "HASH_MISMATCH", "limits": [], "llm_budget_exceeded": [], "llm_result_unknown": [],
                                      "rejected": [{"list": "llm_budget_exceeded", "stage": "risk", "purpose": "overview"}]}}}
    assert cr.build(dict(job, error=None), rep, jr) == before


def test_all_judgments_lost_keeps_exemption_without_widening_it():
    """필수 분석 전부 실패가 partial → failed 로 바뀌어도 면제 자격은 그대로. 응답 유실은 모두 면제 후보(PM 72차), 한도 도달로 전체가 실패한 것도 같다(PM12200 2.3절). 고객 코드도 그대로."""
    for head, code in (("LLM_BUDGET_EXCEEDED", "ANALYSIS_LIMIT_REACHED"), ("LLM_RESULT_UNKNOWN", "RESULT_UNCONFIRMED")):
        lost = f"{head}: 전 항목 미판정(단계 risk) — SAFE 로 읽지 말 것"
        assert lost.startswith(cr.SYSTEM_FAULT_PREFIXES) and cr.job_error("failed", lost)["code"] == code
        for free in (f"{head}: 분석 예산 한도로 일부 미판정(단계 risk)", f"{head}: LLM 결과 불명확으로 일부 미판정(단계 risk)",
                        f"{head}: 분석 예산 한도로 중단. x", f"{head}: x"):
            assert free.startswith(cr.SYSTEM_FAULT_PREFIXES), free
        assert not f"{head}_X: x".startswith(cr.SYSTEM_FAULT_PREFIXES)   # 앞머리가 비슷한 다른 기록은 넣지 않는다


# ── N-016(PM 59차): 고객 결과에 쓰지 않는 사건 개요·사실 주장 추출의 실패 ─────
SUMMARY, CLAIMS = {"stage": "other", "purpose": "incident_summary"}, {"stage": "stage1", "purpose": "claims"}
KINDS = [("llm_budget_exceeded", "LLM_BUDGET_EXCEEDED: x"), ("llm_result_unknown", None)]


def _side(events, key="llm_budget_exceeded", error="LLM_BUDGET_EXCEEDED: x", **meta):
    job, rep, jr = _fx("ok_copyright_care", "partial" if error else "ok")
    before = cr.build_internal(dict(job, status="ok"), copy.deepcopy(rep), jr)
    rep["meta"].update({key: events}, **meta)
    return cr.build_internal(dict(job, error=error), rep, jr), before


@pytest.mark.parametrize("key,error", KINDS)
@pytest.mark.parametrize("events", [[SUMMARY], [CLAIMS], [SUMMARY, dict(CLAIMS, scope="job_cap", model="m")]])
def test_n016_side_call_failure_keeps_every_grade(events, key, error):
    out, before = _side(events, key, error)
    assert all(out[k] == before[k] for k in ("axes", "items", "hits", "copyright"))
    assert out["status"] == "partial" and (out["error"]["code"], out["error"]["retryable"]) == ("ANALYSIS_INCOMPLETE", False)
    assert out["error"]["message"] == cr.GRADES_KEPT_MSG


@pytest.mark.parametrize("key,error", KINDS)
@pytest.mark.parametrize("bad", [
    {"stage": "other"}, {"stage": "stage1"}, {"stage": "stage1", "purpose": "incident_summary"}, {"stage": "other", "purpose": "claims"},
    {"stage": "transcribe", "purpose": "claims"}, {"stage": "genre", "purpose": "incident_summary"}, {"stage": "risk", "purpose": "claims"},
    {"stage": "other", "purpose": "case_search"}, {"stage": "other", "purpose": ["incident_summary"]}, {"purpose": "claims"}, "stage1"])
def test_n016_only_the_exact_pair_is_trusted(bad, key, error):
    """짝이 다르거나 용도가 없으면, 옆에 맞는 기록이 있어도 지금처럼 전 항목 판정 불가"""
    out, _ = _side([SUMMARY, bad], key, error)
    assert not [i for i in out["items"] if i["level"] == "SAFE" and i["code"] != "B03"] and out["status"] == "partial"


def test_n016_side_call_with_refine_still_needs_the_refine_record():
    events = [SUMMARY, {"stage": "refine"}]
    assert _side(events, refine_failed_budget=2)[0]["axes"]["A"]["check_status"] == "complete"
    assert _side(events)[0]["axes"]["A"]["check_status"] == "incomplete"


@pytest.mark.parametrize("mark,only_that_item", [(("NOT_CHECKED", "budget_exceeded"), False), (("UNCERTAIN", None), True)])
def test_n016_side_call_next_to_an_unjudged_item(mark, only_that_item):
    """다른 까닭으로 못 본 항목은 그 항목만. 한도 때문이라는데 단계 기록이 선택 호출뿐이면 기록이 어긋난 것 → 전 항목 판정 불가"""
    job, rep, jr = _fx("ok_copyright_care", "partial")
    rep["risk_scoring"]["items"]["A01"].update(status=mark[0], status_reason=mark[1], level="UNKNOWN")
    rep["risk_scoring"]["evaluation_status"] = "partial"
    rep["meta"]["llm_budget_exceeded"] = [CLAIMS]
    out = cr.build_internal(dict(job, error="LLM_BUDGET_EXCEEDED: x"), rep, jr)
    lost = [i["code"] for i in out["items"] if i["check_status"] in ("undetermined", "failed")]
    assert out["status"] == "partial" and "A01" in lost and (lost == ["A01"]) is only_that_item


@pytest.mark.parametrize("key,error", KINDS)
@pytest.mark.parametrize("requested", [True, False])
def test_n016_side_call_does_not_save_a_job_with_no_valid_required_grade(key, error, requested):
    """A·B 가 모두 미판정이면 부수 호출 기록이 있어도 전체 실패다. 저작권 검사만 성공한 작업(requested)도 같다(PM 54·56차)."""
    job, rep, jr = _fx("ok_copyright_care", "partial", requested)
    if not requested:
        rep.pop("copyright", None)
        jr.update(copyright_requested=False, copyright_ok=None)
        rep["risk_scoring"]["items"]["B03"].update(status="NOT_CHECKED", status_reason="copyright_not_requested", level="UNKNOWN")
    rep["meta"][key] = [SUMMARY, CLAIMS]
    job["error"] = error
    assert not cr.nothing_judged(job, rep, jr)   # 판정이 남아 있으면 걸리지 않는다
    for code, v in rep["risk_scoring"]["items"].items():
        if code != "B03":
            v.update(status="NOT_CHECKED", status_reason="evaluation_failed", level="UNKNOWN")
    rep["risk_scoring"].update(evaluation_status="failed", hits=[])
    rep["meta"]["natam_evaluation_status"] = "failed"
    jr.update(job_id=job["id"], status="partial", quality={**(jr.get("quality") or {}), "natam_evaluation_status": "failed"})
    assert cr.nothing_judged(job, rep, jr)
    with pytest.raises(cr.NoJudgment):
        cr.build_internal(job, rep, jr)


# ── G-05(PM 58차): Tier2 보류만 남은 partial 은 등급을 유지한다 ─────────────────
TIER2_ERR = cr.TIER2_HELD + "Tier2 판정 보류 1건 — 자동 재실행 안 함"
UNVERIFIED = [{"adjudication": "unverified", "transient": False, "hold_reason": None}]


def _held(error=TIER2_ERR, adjudicated=UNVERIFIED, **engine):
    report, jr = _engine(**engine)
    report["two_tier"] = {"adjudicated": adjudicated}
    return cr.build(dict(_job("e" * 32, status="partial"), error=error), report, dict(jr, status="partial"))


def test_tier2_hold_keeps_grades_and_is_partial():
    out = _held(items={"A05": _item(level="CARE")}, hits=[_hit("A05L01", "A05", 50.0, "ALERT", 1.0, 2.0)])
    full = cr.build(_job("e" * 32), *_engine(items={"A05": _item(level="CARE")}, hits=[_hit("A05L01", "A05", 50.0, "ALERT", 1.0, 2.0)]))
    assert out["status"] == "partial" and (out["axes"], out["items"], out["hits"]) == (full["axes"], full["items"], full["hits"])
    assert out["error"]["code"] == "ANALYSIS_INCOMPLETE" and out["error"]["message"] == cr.GRADES_KEPT_MSG
    assert "Tier2" not in json.dumps(out, ensure_ascii=False) and "unverified" not in json.dumps(out)


SPEECH_NOTE = [{"kind": "speech", "message": "일부 발화를 판정하지 못했습니다. 판정하지 못한 발화가 안전하다는 뜻은 아닙니다."}]


@pytest.mark.parametrize("record,adjudicated,want", [
    (None, UNVERIFIED, None),                                                            # 옛 엔진: 어느 항목인지 모른다
    ({"count": 1, "items": None, "segments": [3]}, UNVERIFIED, None),
    ({"count": 1, "items": ["A05"], "segments": [3]}, UNVERIFIED, {"A05"}),
    ({"count": 1, "items": ["A05", "없는 항목"], "segments": [3]}, UNVERIFIED, None),        # 믿을 수 없는 목록
    ({"count": 1, "items": [], "segments": []}, UNVERIFIED, None), ("깨짐", UNVERIFIED, None),
    ({"count": 2, "items": None, "segments": [301, 302], "ranges": [{"start": 900.0, "end": 904.0}]}, [], None)])   # 한도를 넘어 묻지 못한 문장
def test_tier2_hold_tells_the_customer_and_drops_the_all_checked_sentence(record, adjudicated, want):   # PM 95차 C45
    # 유효한 위험이 있어 Tier2 가 보강인 결과. 위험이 없으면 SAFE 를 거둔다(PM12300 6절, PM12400 4절)
    kw = dict(version="risk-labels/v2.4.2", items={c: {**_item(level="CARE" if c == "A01" else "SAFE"), "checked_labels": [c + "L09"]} for c in cr.ITEMS if c != "B03"},
              hits=[_hit("A01L01", "A01", 40.0, "CARE", 1.0, 2.0)])
    def go(held):
        rep, jr = _engine(**kw)
        rep["risk_scoring"]["scan_scope"] = {"speech": {"status": "checked"}, "frames": {"status": "checked"}}
        rep["meta"]["screen_coverage"] = {"scope": "full", "max_gap_sec": 2.0}
        rep["risk_scoring"]["visual"] = {"status": "ok"}
        if held:
            rep["two_tier"] = {"adjudicated": adjudicated}
            if record is not None:
                rep["risk_scoring"]["tier2_hold"] = record
        return cr.build(dict(_job("e" * 32, status="partial" if held else "ok"), error=TIER2_ERR if held else None), rep, dict(jr, status="partial" if held else "ok"))
    base, out = go(False), go(True)
    assert (out["axes"], out["items"], out["hits"]) == (base["axes"], base["items"], base["hits"])      # 등급과 축은 그대로
    assert "undecided_notes" not in base and out["undecided_notes"] == SPEECH_NOTE
    before, after = ({s["item_id"]: s["scope"] for s in o["check_summary"]["item_scopes"]} for o in (base, out))
    full = {i for i, s in before.items() if s == "full" and i != cr.ITEM_ID["B03"]}
    touched = full if want is None else {cr.ITEM_ID[c] for c in want}
    assert touched and touched <= full
    assert {i for i in after if after[i] != before[i]} == touched and {after[i] for i in touched} == {"unknown" if want is None else "partial"}
    assert out["check_summary"]["scope"] == "partial" and not out["check_summary"]["all_checked"]


@pytest.mark.parametrize("cause", ["cut", "damaged", "failed", "not_sent", None])
def test_every_kind_of_transcript_gap_keeps_the_risk_and_never_reads_safe(cause):   # PM 95차 C46
    rep, jr = _engine(items={"A05": _item(level="CARE")}, hits=[_hit("A05L01", "A05", 50.0, "ALERT", 1.0, 2.0)])
    rep["risk_scoring"]["transcript_gaps"] = [{"start": 5.0, "end": 9.0, "reason": "transcript_truncated", **({"cause": cause} if cause else {})}]
    rep["risk_scoring"]["axes"] = {a: {"transcript_gaps": True} for a in "ABC"}
    out = cr.build(dict(_job("e" * 32, status="partial"), error="NATAM 일부 미검사: 전사 못 한 구간"), rep, dict(jr, status="partial"))
    assert out["status"] == "partial" and next(i for i in out["items"] if i["item_id"] == cr.ITEM_ID["A05"])["level"] == "CARE" and len(out["hits"]) == 1
    assert "SAFE" not in {i["level"] for i in out["items"] if i["item_id"] != cr.ITEM_ID["B03"]} and out["undecided_notes"] == SPEECH_NOTE
    assert "full" not in {s["scope"] for s in out["check_summary"]["item_scopes"] if s["item_id"] != cr.ITEM_ID["B03"]}


UNKNOWN_ERR = "LLM_RESULT_UNKNOWN: LLM 결과 불명확으로 일부 미판정(단계 tier2) — 자동 재실행 안 함, SAFE 로 읽지 말 것. Tier2 판정 보류 1건"


def _tier2_unknown(adjudicated=UNVERIFIED, stages=("tier2",), **engine):
    report, jr = _engine(**engine)
    report["two_tier"] = {"adjudicated": adjudicated}
    report["meta"] = {**(report.get("meta") or {}), "llm_result_unknown": [{"stage": s, "reason": "PROVIDER_503"} for s in stages]}
    return cr.build(dict(_job("e" * 32, status="partial"), error=UNKNOWN_ERR), report, dict(jr, status="partial"))


def test_tier2_unknown_response_keeps_confirmed_grades():   # PM 61차 2절
    kw = dict(items={"A05": _item(level="CARE")}, hits=[_hit("A05L01", "A05", 50.0, "ALERT", 1.0, 2.0)])
    out, full = _tier2_unknown(**kw), cr.build(_job("e" * 32), *_engine(**kw))
    assert out["status"] == "partial" and (out["axes"], out["items"], out["hits"]) == (full["axes"], full["items"], full["hits"])
    assert out["error"]["code"] == "ANALYSIS_INCOMPLETE" and out["error"]["message"] == cr.GRADES_KEPT_MSG
    assert "PROVIDER" not in json.dumps(out) and "Tier2" not in json.dumps(out, ensure_ascii=False)


@pytest.mark.parametrize("kw", [dict(adjudicated=[]), dict(adjudicated=[{"is_controversy": False, "severity": "NONE"}]),
                                dict(stages=("tier2", "stage1")), dict(stages=("tier2", "refine")), dict(stages=("risk",))])
def test_unknown_response_without_proof_of_tier2_only_hides_safe(kw):
    out = _tier2_unknown(**kw)
    assert out["status"] == "partial" and all(a["level"] is None for a in out["axes"].values())


@pytest.mark.parametrize("severity", ["DANGER", "UNKNOWN", None])
def test_unreadable_danger_label_is_partial_without_a_confirmed_hit(severity):   # D60-07, PM 61차(등급도 못 읽은 것)
    rej = {"adjudication": "label_rejected", "label_record": "unknown_label", "is_controversy": True, "severity": severity}
    out = _held(adjudicated=[rej])
    assert out["status"] == "partial" and _no_safe(out)   # 위험으로도 안전으로도 확정하지 않는다
    assert out["hits"] == [] and not [i for i in out["items"] if i["level"] == "DANGER"]
    assert "label" not in json.dumps(out["error"]) and "unknown_label" not in json.dumps(out)


@pytest.mark.parametrize("adjudicated", [[], None, "깨진 값", [{"adjudication": "ok"}],
                                         [{"adjudication": "label_rejected", "severity": "CAUTION"}]])
def test_tier2_hold_text_without_a_matching_record_is_not_trusted(adjudicated):
    out = _held(adjudicated=adjudicated)
    assert all(a["level"] is None for a in out["axes"].values())
    assert not [i for i in out["items"] if i["level"] == "SAFE" and i["item_id"] != cr.ITEM_ID["B03"]]


def test_tier2_hold_does_not_hide_an_unchecked_item():
    out = _held(items={"A05": _item("NOT_CHECKED", "evaluation_failed", None, unchecked=()), "A04": _item(level="CARE")}, hits=[_hit("A04L01", "A04", 40.0, "CARE", 1.0, 2.0)],
                error="NATAM 일부 미검사: A축 판정 실패 — SAFE 로 읽지 말 것. " + TIER2_ERR)
    by = {i["item_id"]: i for i in out["items"]}
    assert by[cr.ITEM_ID["A05"]]["level"] is None and out["axes"]["A"]["level"] != "SAFE"
    assert out["axes"]["B"]["level"] == "SAFE"
    assert out["error"]["message"] != cr.GRADES_KEPT_MSG   # 미검사 항목이 있으면 '등급은 유지' 문구를 쓰지 않는다


def test_tier2_hold_with_only_a_partly_seen_risk_keeps_that_risk():
    """유효한 판정이 '일부 구간을 못 봤지만 위험이 확정된 항목' 하나뿐: 그 등급만 남고 나머지는 SAFE 로 읽히지 않는다."""
    lost = {c: _item("UNCERTAIN", "evaluation_failed", "UNKNOWN", unchecked=()) for c in cr.ITEMS if c[0] in "AB" and c != "B03"}
    lost["B01"] = _item("UNCERTAIN", "evaluation_failed", "DANGER", unchecked=())
    report, jr = _engine(items=lost, hits=[_hit("B01L01", "B01", 75.0, "DANGER", 1.0, 2.0)])
    report["risk_scoring"]["evaluation_status"] = "partial"
    report["two_tier"] = {"adjudicated": UNVERIFIED}
    out = cr.build(dict(_job("e" * 32, status="partial"), error="NATAM 일부 미검사: 판정 불가 항목 있음 — SAFE 로 읽지 말 것. " + TIER2_ERR),
                   report, dict(jr, status="partial"))
    by = {i["item_id"]: i for i in out["items"]}
    b01 = by[cr.ITEM_ID["B01"]]
    assert out["status"] == "partial" and out["error"]["code"] == "ANALYSIS_INCOMPLETE" and out["error"]["message"] != cr.GRADES_KEPT_MSG
    assert (b01["level"], b01["check_status"]) == ("DANGER", "undetermined") and len(out["hits"]) == 1
    assert (out["axes"]["B"]["level"], out["axes"]["B"]["check_status"], out["axes"]["A"]["level"]) == ("DANGER", "incomplete", None)
    assert not [i for i in out["items"] if i["level"] == "SAFE" and i["axis"] != "C" and i["item_id"] != cr.ITEM_ID["B03"]]


def test_tier2_hold_with_failed_copyright_reports_the_copyright_gap():
    out = _held(cr_ok=False, items={"A05": _item(level="CARE")}, hits=[_hit("A05L01", "A05", 40.0, "CARE", 1.0, 2.0)])
    assert out["error"]["code"] == "COPYRIGHT_FAILED" and out["axes"]["A"]["level"] == "CARE" and out["axes"]["B"]["level"] != "SAFE"


@pytest.mark.parametrize("key", ["llm_budget_exceeded", "llm_result_unknown"])
def test_tier2_hold_does_not_weaken_the_unknown_scope_rule(key):
    report, jr = _engine()
    report["meta"][key] = [{"stage": "other"}]
    report["two_tier"] = {"adjudicated": UNVERIFIED}
    out = cr.build(dict(_job("e" * 32, status="partial"), error=TIER2_ERR), report, dict(jr, status="partial"))
    assert all(a["level"] is None for a in out["axes"].values())


def test_worker_and_converter_share_the_tier2_hold_prefix():
    src = (Path(__file__).resolve().parents[2] / "worker/worker.py").read_text(encoding="utf-8")
    assert f'"{cr.TIER2_HELD}"' in src


@pytest.mark.parametrize("empty", ["", "  "])
def test_empty_evidence_or_reason_becomes_notice_and_review(empty):
    """N-013: 빈 근거·이유가 빈칸으로 고객에게 나가지 않는다. 한 건 때문에 결과 전체를 거부하지도 않는다."""
    h = _hit("A01L01", "A01", 60.0, "ALERT", 1.0, 2.0)
    h.update(evidence=empty, reason=empty)
    rep, jr = _engine(hits=[h])
    (out,) = cr.build(_job("j1"), rep, jr)["hits"]
    assert out["evidence"] == {"quote": cr.REASON_HIDDEN_MSG, "reason": cr.REASON_HIDDEN_MSG}
    assert out["needs_review"] is True


# ── B18 분리(PM 62차): 음악을 검사하지 않은 저작권 결과 ─────────────────────────────
@pytest.mark.parametrize("cr_level", ["SAFE", "HIGH"])
def test_music_not_checked_is_told_without_changing_anything_else(cr_level):
    rep, jr = _engine(cr_level=cr_level)
    before = cr.build(_job("j1"), rep, jr)
    rep["copyright"]["music_enabled"] = False
    out = cr.build(_job("j1"), rep, jr)
    assert "music_checked" not in before["copyright"]                     # 기록이 없는 기존 결과는 그대로
    assert out["copyright"].pop("music_checked") is False
    assert (before["copyright"].pop("music_check"), out["copyright"].pop("music_check")) == ({"scope": "unknown"}, {"scope": "off"})
    assert out["check_summary"]["all_checked"] is False
    assert {**out, "generated_at": None, "check_summary": 0} == {**before, "generated_at": None, "check_summary": 0}


@pytest.mark.parametrize("value", [True, None, "false", 0])
def test_music_checked_is_never_claimed_from_a_setting(value):
    rep, jr = _engine(cr_level="SAFE")
    rep["copyright"]["music_enabled"] = value
    assert "music_checked" not in cr.build(_job("j1"), rep, jr)["copyright"]


@pytest.mark.parametrize("requested", [False, True])
def test_music_checked_is_absent_without_a_copyright_result(requested):
    rep, jr = _engine(requested=requested, cr_ok=False)
    rep["copyright"] = {"music_enabled": False}   # 미요청·검사 실패인데 기록만 남은 경우
    assert "music_checked" not in cr.build(dict(_job("j1"), include_copyright=requested), rep, jr)["copyright"]


# ── PM 70차 6절: 새 엔진의 음악 검사 상태 ─────────────────────────────
@pytest.mark.parametrize("check,told", [
    ({"status": "not_found", "incomplete": False}, True), ({"status": "found", "incomplete": False}, True),
    ({"status": "not_applicable", "incomplete": False}, True), ({"status": "not_applicable", "incomplete": True}, False),   # 소리 없는 영상
    ({"status": "found", "incomplete": True}, False), ({"status": "found"}, False), ({"status": "provider_error", "incomplete": True}, False),
    ({"status": "response_error", "incomplete": True}, False), ({"status": "incomplete", "incomplete": True}, False),
    ({"status": "disabled", "incomplete": False}, False), ({}, False), (None, False), ("found", False)])
def test_music_that_did_not_finish_is_told_as_not_checked(check, told):
    rep, jr = _engine(cr_level="HIGH")
    before = cr.build(_job("j1"), rep, jr)
    rep["copyright"].update(music_enabled=True, music_check=check)
    out = cr.build(_job("j1"), rep, jr)
    assert out["copyright"].pop("music_checked", None) is (None if told else False)   # 끝났어도 "검사함"이라고는 하지 않는다(기존 계약)
    before["copyright"].pop("music_check")
    st = check.get("status") if isinstance(check, dict) else None
    assert out["copyright"].pop("music_check") == {"scope": ("no_audio" if st == "not_applicable" else "done") if told else "off" if st == "disabled" else "failed"}
    assert {**out, "generated_at": None, "check_summary": 0} == {**before, "generated_at": None, "check_summary": 0}   # 등급·상태는 그대로


def test_music_check_is_not_done_when_the_copyright_check_failed_or_was_not_requested():
    done = {"music_enabled": True, "music_check": {"status": "not_found", "incomplete": False}}
    rep, jr = _engine(cr_ok=False)
    rep["copyright"] = {**(rep.get("copyright") or {}), **done}
    assert cr.build(_job("j1"), rep, jr)["copyright"]["music_check"] == {"scope": "unknown"}
    rep, jr = _engine(requested=False)
    assert "music_check" not in cr.build(dict(_job("j1"), include_copyright=False), rep, jr)["copyright"]


# ── PM 70차 3절: 저작권 검사만 시스템 원인으로 못 끝낸 부분 분석 ─────────────────────────────
def _late(reason, items=None, error=None, **jr_more):
    rep, jr = _engine(cr_ok=False, items={"A05": _item(level="ALERT"), **(items or {})})
    jr["_report"] = rep   # 면제 판정은 엔진 기록도 본다
    jr.update(copyright_fail_reason=reason, **jr_more)
    job = dict(_job("j1", status="partial"), error=error)
    return job, cr.build(job, rep, jr), jr


def test_late_copyright_keeps_grades_and_says_why():
    job, out, jr = _late("timeout")
    assert (out["status"], out["error"]["code"], out["error"]["message"]) == ("partial", "COPYRIGHT_FAILED", cr.COPYRIGHT_TIMEOUT_MSG)
    assert out["axes"]["A"]["level"] == "ALERT" and out["copyright"]["status"] == "failed" and out["copyright"]["level"] is None
    b03 = next(i for i in out["items"] if i["item_id"] == cr.ITEM_ID["B03"])
    assert (b03["level"], b03["check_status"]) == (None, "failed")            # 검사하지 못한 저작권은 SAFE 가 아니다
    rep, jr = _engine(cr_level="HIGH")                                        # 위험을 찾았지만 시간이 모자란 경우: 등급은 남고 까닭을 말한다
    rep["risk_scoring"]["items"]["B03"]["search_incomplete"] = True
    found = cr.build(dict(_job("j1", status="partial"), error=None), rep, dict(jr, copyright_fail_reason="timeout"))
    assert (found["error"]["message"], found["copyright"]["level"]) == (cr.COPYRIGHT_TIMEOUT_MSG, "DANGER")
    _, mixed, _ = _late("timeout", {"A01": _item("UNCERTAIN", None, None)})   # 다른 항목도 덜 끝났으면 저작권만 말하지 않는다
    assert mixed["error"]["message"] == cr.MESSAGES["ANALYSIS_INCOMPLETE"]
    _, other, _ = _late("process")
    assert other["error"]["message"] == cr.MESSAGES["COPYRIGHT_FAILED"]


@pytest.mark.parametrize("reason,error,items,want", [
    *[(r, None, None, True) for r in ("timeout", "process", "provider", "disabled")],
    *[(r, None, None, False) for r in ("limit", "input", None, "새 값", ["timeout"])],
    ("timeout", "NATAM 일부 미검사: 판정 불가 항목 있음 — SAFE 로 읽지 말 것", None, True),
    ("timeout", "NATAM 일부 미검사: 판정 불가 항목 있음. Tier2 판정 보류: x", None, False),
    ("timeout", "Tier2 판정 보류: x", None, False), ("timeout", "LLM_BUDGET_EXCEEDED: x(단계 risk)", None, False),
    ("timeout", "LLM_RESULT_UNKNOWN: x(단계 risk)", None, True),   # PM 71차 3절
    ("limit", "LLM_RESULT_UNKNOWN: x(단계 risk)", None, False),    # 저작권을 못 끝낸 까닭이 시스템이 아니다
    ("timeout", None, {"A01": _item("UNCERTAIN", None, None)}, False), ("timeout", None, {"C01": _item("UNCERTAIN", None, None)}, False)])
def test_only_a_system_copyright_failure_can_skip_the_daily_limit(reason, error, items, want):
    nothing = {c: {**_item(), "checked_labels": []} for c in cr.ITEMS if c[0] != "C" and c != "B03"}   # 근거 없는 SAFE = 유효한 판정이 아니다
    job, out, jr = _late(reason, {**nothing, **(items or {})}, error)
    assert cr.system_partial(job, out, jr, jr["_report"]) is want
    job, out, jr = _late(reason, items, error)
    lost = str(error).startswith("LLM_RESULT_UNKNOWN")   # 응답 유실 예외는 유효한 판정이 있어도 남는다(PM 87·92차)
    assert cr.system_partial(job, out, jr, jr["_report"]) is (want and lost)   # A05 = ALERT: 저작권만 못 끝냈으면 센다(PM 92차)


@pytest.mark.parametrize("error,more,status,want", [
    ("LLM_RESULT_UNKNOWN: LLM 결과 불명확으로 일부 미판정(단계 risk) — x", {}, "partial", True),
    ("NATAM 일부 미검사: A축 판정 실패 — SAFE 로 읽지 말 것", {}, "partial", True),   # 엔진이 첫 유실에서 멈추면 이 문구로 끝난다
    (None, {}, "ok", True),                                                          # 워커는 ok, 고객에게는 부분 분석(장르 응답 유실)
    ("NATAM 일부 미검사: A축 판정 실패 — SAFE 로 읽지 말 것", {"llm_result_unknown": []}, "partial", True),   # 유실 기록이 없어도 엔진이 필수 판정의 호출 실패를 항목에 적었다(PM12200 2.6절)
    ("LLM_BUDGET_EXCEEDED: x(단계 risk)", {}, "partial", True),                       # 예산 도달이 필수 실패를 덮어쓰지 않는다(PM12200 2.3절)
    ("NATAM 일부 미검사: x", {"llm_budget_exceeded": [{"stage": "risk"}]}, "partial", True)])
def test_partial_result_from_a_lost_provider_answer_can_skip_the_daily_limit(error, more, status, want):
    lost = _item("NOT_CHECKED", "evaluation_failed", None)
    for found in (lost, _item(level="ALERT"), {**_item(), "checked_labels": ["A05L01"]}):   # 유효한 판정이 있어도 응답 유실 예외는 그대로다(PM 87·92차)
        rep, jr = _engine(items={**{c: lost for c in cr.ITEMS if c[0] != "C" and c != "B03"}, "A05": found})
        rep["meta"] = {**(rep.get("meta") or {}), "llm_result_unknown": [{"stage": "risk", "reason": "UPSTREAM_ERROR"}], **more}
        job = dict(_job("j1", status=status), error=error)
        out = cr.build(job, rep, jr)
        assert out["status"] == "partial" and cr.system_partial(job, out, jr, rep) is want


@pytest.mark.parametrize("stages,change,want", [
    (["tier2"], {"A05": _item(level="ALERT")}, False),                                                    # 필수 판정을 마쳤고 확인한 위험을 줬다 → 차감
    (["tier2"], {}, True),                                                                                # SAFE 뿐이면 면제 그대로
    (["tier2"], {"B03": _item(level="DANGER")}, True),                                                    # 저작권 위험은 A·B 판정이 아니다
    (["tier2"], {"A05": _item(level="ALERT"), "A01": _item("NOT_CHECKED", "evaluation_failed", None)}, True),   # 필수 판정이 빠졌다
    (["tier2", "risk"], {"A05": _item(level="ALERT")}, True), (["transcribe"], {"A05": _item(level="ALERT")}, True)])
def test_only_a_tier2_loss_with_a_delivered_risk_counts_toward_the_daily_limit(stages, change, want):   # PM 96차 6절
    rep, jr = _engine(items={c: v for c, v in change.items() if c != "B03"}, cr_level="HIGH" if "B03" in change else "SAFE")
    rep["meta"] = {**(rep.get("meta") or {}), "llm_result_unknown": [{"stage": s, "reason": "UPSTREAM_ERROR"} for s in stages]}
    rep["two_tier"] = {"adjudicated": [{"adjudication": "unverified"}]}
    job = dict(_job("j1", status="partial"), error=UNKNOWN_ERR)
    out = cr.build(job, rep, jr)
    assert out["status"] == "partial" and cr.system_partial(job, out, jr, rep) is want


def test_complete_result_never_skips_the_daily_limit():
    rep, jr = _engine()
    job = dict(_job("j1"), error=None)
    assert cr.system_partial(job, cr.build(job, rep, jr), dict(jr, copyright_fail_reason="timeout"), rep) is False


# ── PM 83·86차: 시스템 원인으로 유효한 A·B 판정이 하나도 없는 부분 분석 ─────────────────────────────
UNREAD = {"speech": {"status": "failed"}, "frames": {"status": "not_checked"}}
RISK_ITEMS = [c for c in cr.ITEMS if c[0] != "C" and c != "B03"]
FAILED_ITEM, UNSURE_ITEM = _item("NOT_CHECKED", "evaluation_failed", None), _item("UNCERTAIN", "모델이 판정 불가로 답함", "UNKNOWN")


def _exempt(items, copyright_=False, error="NATAM 일부 미검사: 판정 불가 항목 있음 — SAFE 로 읽지 말 것", meta=None, **scoring):
    rep, jr = _engine(items=items, requested=copyright_, version="risk-labels/v2.4.2" if "visual" in scoring else "risk-labels/v2.3.9")
    rep["risk_scoring"].update(scoring)
    rep["meta"].update(meta or {})
    job = dict(_job("j1", status="partial", requested=copyright_), error=error)
    out = cr.build(job, rep, jr)
    assert out["status"] == "partial" and cr.no_valid_judgment(job, {**out, "status": "ok"}, rep) is False   # 끝난 분석은 언제나 센다
    return cr.no_valid_judgment(job, out, rep)


@pytest.mark.parametrize("change,scan,copyright_,want", [
    ({}, None, False, True), ({"C01": _item(level="DANGER")}, None, False, True),          # 전 항목 판정 실패. 참고 정보만 있어도 같다
    ({"A01": _item()}, None, False, False),                                                # 옛 엔진: 본 기록을 적지 않았다 → 전처럼 차감
    ({"A01": {**_item(), "checked_labels": ["A01L01"]}}, None, False, False),              # 실제로 본 SAFE
    ({"A01": {**_item(), "checked_labels": []}}, None, False, False),                      # 단순 미검사 SAFE: 유효가 아니지만 원인 기록이 없다
    ({"B01": _item("UNCERTAIN", None, "CARE")}, UNREAD, False, False),                     # 일부만 봤어도 찾은 위험은 유효하다
    ({"A01": UNSURE_ITEM}, None, False, False),                                            # 원인을 모르는 항목이 하나라도 섞였다
    ({"A01": _item("NOT_CHECKED", "no_checkable_media", None)}, None, False, True),        # 검사 대상이 아닌 항목은 따지지 않는다
    ({}, None, True, True),                                                                # 저작권 등급만 나왔다 → 면제 후보(PM 84차)
    ({"A01": {**_item(), "checked_labels": ["A01L01"]}}, None, True, False),               # 저작권과 실제로 본 SAFE 하나
    ({"A01": UNSURE_ITEM}, None, True, False)])                                            # 저작권만 유효해도 원인 조건은 같다
def test_only_a_partial_without_any_valid_judgment_can_skip_the_daily_limit(change, scan, copyright_, want):
    assert _exempt({**dict.fromkeys(RISK_ITEMS, FAILED_ITEM), **change}, copyright_, **({"scan_scope": scan} if scan else {})) is want


def _gaps(*reasons):   # "이유/cause" 도 받는다
    return {"transcript_gaps": [{"start": 0, "end": 9, **dict(zip(("reason", "cause"), (r or "").split("/")))} if r else {"start": 0, "end": 9, "reason": r} for r in reasons], "axes": {"A": {"transcript_gaps": True}}}


GENRE_DOWN = {"status": "failed", "reason": "evaluation_failed", "unchecked_labels": {c: ["G01L01"] for c in RISK_ITEMS}, "judged_items": RISK_ITEMS}


@pytest.mark.parametrize("item,given,want", [
    (UNSURE_ITEM, {"genre_status": GENRE_DOWN}, True),                                     # 장르 분류 실패(#226 이 partial 로 바꾸는 경우). 문구로는 안 보인다
    (UNSURE_ITEM, {"genre_status": {**GENRE_DOWN, "unchecked_labels": {"A01": ["G01L01"]}}}, False),   # 장르로 설명되지 않는 항목이 있다
    (UNSURE_ITEM, {"failed_axes": ["A", "B"]}, True), (UNSURE_ITEM, {"failed_axes": ["A"]}, False),
    (UNSURE_ITEM, {"failed_axes": 7, "genre_status": "깨짐"}, False),                       # 형식이 깨진 기록은 근거가 아니다(예외도 내지 않는다)
    (UNSURE_ITEM, {}, False),                                                              # 원인 기록 없음
    (UNSURE_ITEM, {"meta": {"llm_budget_exceeded": [{"stage": "refine"}]}}, False),        # 다른 단계의 한도는 모델의 판정 불가를 설명하지 않는다
    (_item("NOT_CHECKED", "budget_exceeded", None), {"error": "LLM_BUDGET_EXCEEDED: x(단계 risk)", "meta": {"llm_budget_exceeded": [{"stage": "risk"}]}}, True),   # 실행 중 한도 도달로 필수 판정을 못 줌(PM12200 2.3절)
    (UNSURE_ITEM, {"genre_status": GENRE_DOWN, "meta": {"llm_budget_exceeded": [{"stage": "refine"}]}}, True),   # 선택 단계의 한도 도달은 필수 실패를 덮어쓰지 않는다
    (_item(), {"error": "LLM_BUDGET_EXCEEDED: x"}, False),
    (_item(), {"error": "모르는 문구"}, False),
    (_item(), _gaps("transcript_truncated"), True), (FAILED_ITEM, _gaps("transcript_truncated"), True),   # 전사 응답이 잘렸다 = 시스템
    (UNSURE_ITEM, _gaps("transcript_truncated"), False),                                   # 모델의 판정 불가가 섞였다
    (_item(), _gaps("audio_unreadable"), False), (FAILED_ITEM, _gaps("audio_unreadable"), False),         # 입력 문제가 섞이면 차감
    (_item(), _gaps("transcript_truncated", "audio_unreadable"), False), (_item(), _gaps(None), False),
    (_item("NOT_CHECKED", "no_checkable_media", None), {}, False)])                        # 볼 매체가 없던 파일 = 입력
def test_exemption_needs_a_system_failure_record_for_every_undecided_item(item, given, want):
    assert _exempt(dict.fromkeys(RISK_ITEMS, item), **given) is want


@pytest.mark.parametrize("reason,want", [("evaluation_failed", True), ("no_frames", False)])
def test_a_screen_that_could_not_be_extracted_is_not_a_system_record(reason, want):
    screen = {**_item(), "visual_unchecked": {"reason": reason, "labels": ["X"]}}
    visual = {"status": "failed" if want else "no_frames"}
    assert _exempt(dict.fromkeys(RISK_ITEMS, screen), visual=visual) is want
    assert _exempt({**dict.fromkeys(RISK_ITEMS, screen), "A01": {**screen, **UNSURE_ITEM}}, visual=visual) is False   # 모델도 판정 불가라고 답한 항목


# ── PM 71차 2절: 화면을 어디까지 봤는지, EV-4: 화면 판정 단계 ─────────────────────────────
def _screen(cov, status="ok", stage=None, key="llm_result_unknown", unchecked=("A07",), items=None):
    rep, jr = _engine(version="risk-labels/v2.4.2", items=items)
    rep["meta"].update({"screen_coverage": cov} if cov is not None else {}, **({key: [{"stage": s} for s in stage]} if stage else {}))
    rep["risk_scoring"]["visual"] = {"status": status}
    why = {"failed": "evaluation_failed", "budget_exceeded": "budget_exceeded", "no_frames": "no_frames"}.get(status)
    for c in unchecked if why else ():
        rep["risk_scoring"]["items"][c]["visual_unchecked"] = {"reason": why, "labels": [c + "L01"]}
    return cr.build(dict(_job("j1"), error=None), rep, jr)


SCREEN_ITEM_IDS = {cr.ITEM_ID[c] for c in ("A01", "A02", "A03", "A06", "B01", "B02", "B04", "B05", "C02")}   # 물어본 라벨 기록이 없을 때


@pytest.mark.parametrize("cov,status,want", [
    ({"scope": "full", "max_gap_sec": 6.2, "last_checked_sec": 280}, "ok",
     ("full", "영상 전체 시간 범위에서 화면을 최대 약 7초 간격으로 확인했습니다. 검사 간격보다 짧게 나타난 장면은 확인하지 못했을 수 있습니다.")),
    ({"scope": "partial", "max_gap_sec": None, "last_checked_sec": 183.9}, "ok",
     ("partial", "화면 검사는 영상의 일부 구간에서만 진행되었습니다. 마지막으로 검사한 시각은 03분 03초입니다.")),
    *[({"scope": "none", "max_gap_sec": None, "last_checked_sec": None}, s,
       ("none", "화면을 확인하지 못했습니다. 화면에 포함된 위험 요소는 평가 결과에 반영되지 않았을 수 있습니다.")) for s in ("failed", "no_frames", "budget_exceeded")],
    # 추정하지 않는다: 기록 없음, 화면 없음, 값 없음·이상, 화면 분석 상태와 어긋남
    (None, "ok", None), ("full", "ok", None), ({"scope": "no_screen"}, "ok", None), ({"scope": "새 값", "max_gap_sec": 5}, "ok", None),
    *[({"scope": "full", "max_gap_sec": v}, "ok", None) for v in (None, 0, -1, True, "6", float("nan"), float("inf"), 9999)],
    ({"scope": "partial", "last_checked_sec": 0.0}, "ok", ("partial", "화면 검사는 영상의 일부 구간에서만 진행되었습니다. 마지막으로 검사한 시각은 00분 00초입니다.")),
    ({"scope": "partial", "last_checked_sec": None}, "ok", None),
    ({"scope": "full", "max_gap_sec": 5}, "failed", None), ({"scope": "partial", "last_checked_sec": 5}, "no_frames", None),
    ({"scope": "none"}, "ok", None)])
def test_screen_coverage_says_only_what_the_engine_recorded(cov, status, want):
    out = _screen(cov, status)
    assert out.get("screen_coverage") == (None if want is None else {"scope": want[0], "message": want[1]})
    assert set(out) - {"screen_coverage", "check_summary", "keyword_check"} == cr.PUBLIC_TOP_KEYS
    plain = _screen(None, status)
    if status == "ok" and isinstance(cov, dict) and cov["scope"] == "partial":   # 일부만 봤다: 화면으로 보는 항목만 미판정이다(PM 103차). 마지막 시각을 몰라도 같다
        same = [i["item_id"] for i, was in zip(out["items"], plain["items"]) if i == was]
        assert set(cr.ITEM_ID.values()) - set(same) == SCREEN_ITEM_IDS and all(i["level"] is None for i in out["items"] if i["item_id"] not in same)
        return
    assert {k: v for k, v in out.items() if k not in ("screen_coverage", "check_summary", "generated_at")} == {k: v for k, v in plain.items() if k not in ("check_summary", "generated_at")}   # 등급·상태는 그대로


@pytest.mark.parametrize("key,status", [("llm_result_unknown", "failed"), ("llm_budget_exceeded", "budget_exceeded")])
def test_lost_screen_call_touches_only_the_items_it_was_for(key, status):
    code = {v: k for k, v in cr.ITEM_ID.items()}
    by = lambda out: {code[i["item_id"]]: (i["level"], i["check_status"]) for i in out["items"]}
    base = by(_screen(None, "ok"))["A05"]
    assert base[0] == "SAFE"
    out = _screen(None, status, ["visual"], key)
    assert out["status"] == "partial" and out["error"]["code"] == "ANALYSIS_INCOMPLETE"
    assert by(out)["A07"] == (None, "undetermined") and by(out)["A05"] == base
    both = _screen(None, status, ["visual", "risk"], key, items={"A01": _item("NOT_CHECKED", "evaluation_failed" if status == "failed" else "budget_exceeded", None)})
    assert by(both)["A01"][0] is None and by(both)["A05"] == base
    for bad in (_screen(None, "ok", ["visual"], key), _screen(None, status, ["visual", "stage1"], key)):   # 기록이 어긋나거나 범위를 모르는 단계가 섞임
        assert by(bad)["A05"] == (None, "undetermined")


# ── PM 74차 3절: 등급은 SAFE 그대로, 낮은 위험은 따로 알린다 ─────────────────────────────
def _noted(notes, **kw):
    rep, jr = _engine(version="risk-labels/v2.4.2", **kw)
    if notes is not None:
        rep["risk_scoring"]["low_notes"] = notes
    return cr.build(dict(_job("j1"), error=None), rep, jr)


def _note(item="A06", kind="confirmed", **o):
    return {"item": item, "kind": kind, "occurrences": [{"start_sec": 10.0, "end_sec": 12.5, "location": None, **o}]}


def test_low_notes_add_only_their_own_key_and_keep_every_grade():
    base = _noted(None)
    assert "low_notes" not in base and _noted([]) == base   # v2.4.2 결과는 그대로
    got = _noted([_note(), _note(kind="check", start_sec=None, end_sec=None, location="title"), _note("A07", start_sec=286.0, end_sec=287.4, location="frame")])
    notes = got.pop("low_notes")
    assert got == base   # 등급·상태·needs_review·히트 무변경
    assert [(n["item_id"], n["kind"]) for n in notes] == [(cr.ITEM_ID["A06"], "confirmed"), (cr.ITEM_ID["A06"], "check"), (cr.ITEM_ID["A07"], "confirmed")]
    assert all(set(n) == {"item_id", "kind", "message", "occurrences"} and n["message"] == cr.LOW_NOTE_MSG[n["kind"]] for n in notes)
    assert "A06" not in str(notes) and "위험으로 판단하지 않았습니다" in notes[1]["message"]


@pytest.mark.parametrize("bad", [
    {}, "x", None, [1], [_note("Z99")], [_note(["A06"])], [_note(kind="danger")], [_note(kind=["check"])], [_note(), _note()],
    [{**_note(), "occurrences": []}], [{**_note(), "label": "A06L01"}], [_note(score=3)], [_note(start_sec="1")], [_note(start_sec=float("nan"))],
    [_note(location="title")], [_note(location=["frame"])], [_note(location="frame", start_sec=None)], [_note(location="frame", start_sec=9.0, end_sec=1.0)]])
def test_malformed_low_notes_are_refused_not_dropped(bad):
    rep, jr = _engine(version="risk-labels/v2.4.2")
    rep["risk_scoring"]["low_notes"] = bad
    with pytest.raises(cr.ConversionError):
        cr.build(dict(_job("j1"), error=None), rep, jr)


# ── PM 77차 5절: 일부 미판정 안내 ─────────────────────────────
@pytest.mark.parametrize("change,want", [
    ({}, []),
    ({"failed_axes": ["B"]}, ["speech"]),
    ({"hold": [None]}, ["speech"]), ({"hold": ["title"]}, ["speech"]), ({"hold": ["frame"]}, ["screen"]),
    ({"hold": ["frame", None]}, ["speech", "screen"]),
    ({"uncertain": [{"item": "A07", "label": "A07L01"}]}, ["screen"]), ({"uncertain": []}, []),
    ({"status": "failed"}, []),   # 화면 전체 실패는 '일부'가 아니다(항목의 visual_incomplete 가 알린다)
    ({"visual": None, "hold": ["description"]}, ["speech"])])
def test_undecided_notes_follow_the_engine_record_and_change_nothing_else(change, want):
    rep, jr = _engine(version="risk-labels/v2.4.2")
    sc = rep["risk_scoring"]
    sc["visual"] = {"status": change.get("status", "ok"), "uncertain": change.get("uncertain", [])}
    if "visual" in change:
        del sc["visual"]
    sc["hits"] = [*sc["hits"], *(dict(_hit("A01L03", "A01", 0.0, None, None if w == "title" else 5.0, None if w == "title" else 6.0), status="hold", counted=False, location=w)
                                 for w in change.get("hold", []))]
    sc["failed_axes"] = change.get("failed_axes", [])
    out = cr.build(dict(_job("j1"), error=None), rep, jr)
    assert out.get("undecided_notes", []) == [{"kind": k, "message": cr.UNDECIDED_MSG[k]} for k in want] and ("undecided_notes" in out) == bool(want)
    for h in sc["hits"]:   # 같은 입력에서 보류·실패 축 기록만 지운 결과와 등급·상태·히트가 같다
        h["status"] = "rejected" if h["status"] == "hold" else h["status"]
    sc["failed_axes"] = []
    same = cr.build(dict(_job("j1"), error=None), rep, jr)
    drop = lambda o: {k: v for k, v in o.items() if k not in ("undecided_notes", "check_summary")}   # check_summary 는 이 안내를 요약한 칸
    assert drop(out) == drop(same)


@pytest.mark.parametrize("scoring,want", [   # 엔진 신호 줄(speech_signal·visual_signal)과 같은 조건
    ({"items": {"A07": {"status": "UNCERTAIN", "status_reason": "근거 부족"}}}, ["speech"]),
    ({"items": {"A07": {"status": "UNCERTAIN", "status_reason": cr.UNREAD_REASON}}}, ["speech"]),
    ({"items": {"A07": {"status": "UNCERTAIN", "status_reason": cr.UNREAD_REASON}}, "visual": {"uncertain": [{"item": None}]}}, ["screen"]),
    ({"items": {"A07": {"status": "NOT_CHECKED"}}}, []),
    ({"rejected_hits": [{"raw": {"label": "A07L01"}, "reason": "bad_segment"}]}, ["speech"]),
    ({"rejected_hits": [{"raw": {"label": "A07L01", "frame": 3}, "reason": "bad_frame"}]}, ["screen"]),
    ({"rejected_hits": [{"raw": {"label": "A07L01"}, "reason": "no_aux_signal"}]}, []),
    ({"rejected_hits": [{"raw": None, "reason": "bad_location"}, "x"]}, ["speech"]),
    ({"tier2_unmatched": {"count": 1, "segments": [0]}}, ["speech"]),
    ({"visual": {"held": 2}}, ["screen"]), ({}, [])])
def test_undecided_notes_use_the_same_conditions_as_the_engine_report(scoring, want):
    assert [n["kind"] for n in cr._undecided_notes(scoring, "ok")] == want


def test_missing_transcript_is_an_undecided_speech_and_old_results_stay_as_they_were():
    assert [n["kind"] for n in _partial("transcript_gaps", None)["undecided_notes"]] == ["speech"]
    rep, jr = _engine()
    for k in ("failed_axes", "visual", "transcript_gaps"):
        rep["risk_scoring"].pop(k, None)
    assert "undecided_notes" not in cr.build(dict(_job("j1"), error=None), rep, jr)


# ── PM 78차 4절 후보: 웹 맨 위 문장용 요약 ─────────────────────────
FULL, PART = {"scope": "full", "max_gap_sec": 4.2}, {"scope": "partial", "last_checked_sec": 10.0}


MUSIC = {"music_enabled": True, "music_check": {"status": "not_found", "incomplete": False}}


def _summary(cov=FULL, status="ok", change=None, music=MUSIC, scoring=None, unasked=(), **engine):
    rep, jr = _engine(version="risk-labels/v2.4.2", **engine)
    if isinstance(cov, dict) and cov["scope"] == "no_screen":   # 화면이 없는 파일을 엔진은 no_frames 로 적는다
        status = "no_frames"
    rep["meta"].update({"screen_coverage": cov} if cov is not None else {})
    rep["risk_scoring"].update({"visual": {"status": status, **(change or {})}, **(scoring or {})})
    for c, v in rep["risk_scoring"]["items"].items():   # 필수 라벨을 다 물은 기록. unasked = 묻지 않은 것
        v.setdefault("checked_labels", [c + "L99"] + [x for x in cr.REQUIRED_LABELS if x[:3] == c and x not in unasked])
        if v["unchecked_labels"] == ["M03-label"]:   # 못 본 라벨이 없는 결과가 기본. 남기려면 items 로 준다
            v["unchecked_labels"] = []
    rep["risk_scoring"].setdefault("scan_scope", {"speech": {"status": "checked", "reason": None}, "frames": {"status": "checked" if status == "ok" else "failed", "reason": None}})
    rep.setdefault("rule_scan", {"hit": False, "unchecked": []})   # 키워드를 다 본 기록이 기본
    if status != "ok":
        rep["risk_scoring"]["items"]["A07"]["visual_unchecked"] = {"reason": "no_frames" if status == "no_frames" else "evaluation_failed", "labels": ["A07L01"]}
    if rep.get("copyright"):
        rep["copyright"].update(music or {})
    if engine.get("cr_level") == "HIGH":
        rep["risk_scoring"]["items"]["B03"]["search_incomplete"] = True   # 검색을 다 못 했는데 SAFE 인 기록은 변환이 거부한다
    return cr.build(dict(_job("j1", requested=engine.get("requested", True)), error=None), rep, jr)


UNSURE, OFF, NO_CR = {"uncertain": [{"item": "A07"}]}, {"music_enabled": False}, {"requested": False}
BROKEN = {"music_enabled": True, "music_check": {"status": "provider_error", "incomplete": True}}


@pytest.mark.parametrize("given,scope,not_covered", [
    ({}, "complete", []), ({"cov": {"scope": "no_screen"}}, "complete", []),                             # 소리만 있는 파일
    ({"cov": PART}, "partial", []), ({"cov": {"scope": "none"}, "status": "failed"}, "partial", []),
    ({"change": UNSURE}, "undecided", []), ({"cov": PART, "change": UNSURE}, "partial", []), ({"cov": None, "change": UNSURE}, "undecided", []),
    ({"cov": None}, "unknown", []), ({"cov": "깨짐"}, "unknown", []), ({"music": None}, "unknown", []),    # 기록이 없던 옛 결과
    ({"music": {"music_enabled": True}}, "unknown", []),                                                 # 설정값만으로는 검사했다고 하지 않는다
    ({"music": OFF}, "partial", [("music", "not_provided")]), ({"music": BROKEN}, "partial", []),        # 꺼 둔 음악 검사도 완료가 아니다(PM 96차 3절)
    ({"music": {"music_enabled": True, "music_check": {"status": "not_configured", "incomplete": True}}}, "partial", [("music", "not_provided")]),
    ({"music": {"music_enabled": True, "music_check": {"status": "not_applicable", "incomplete": False}}}, "complete", []),   # 검사할 소리가 없다
    ({"music": OFF, "cov": None}, "partial", [("music", "not_provided")]),
    ({**NO_CR}, "complete", [("copyright", "not_requested")]),
    ({"cr_ok": False}, "partial", []), ({"cr_level": "HIGH"}, "partial", []),                            # 저작권 실패, 이미지 검색 미완료(≠ 판정 불가)
    ({"items": {"A08": _item("NOT_CHECKED", "no_checkable_media", None, unchecked=())}}, "complete", [("items", "not_provided")]),
])
def test_check_summary_tells_the_seven_states_apart(given, scope, not_covered, monkeypatch):
    out = _summary(**given)
    got = out.pop("check_summary")
    assert (got["scope"], [(n["check"], n["reason"]) for n in got["not_covered"]]) == (scope, not_covered)
    assert got["all_checked"] is (scope == "complete" and not not_covered)
    assert got.get("message") == (cr.REQUESTED_DONE_MSG if scope == "complete" and not_covered else None)   # 부분·판정 불가·범위 불명에는 쓰지 않는다
    assert [n.get("message") for n in got["not_covered"]] == [cr.MUSIC_OFF_MSG if n["check"] == "music" else None for n in got["not_covered"]]
    assert got["risk_found"] is any(i["axis"] != "C" and i["level"] in cr.RISKY for i in out["items"])
    real = cr._check_summary
    monkeypatch.setattr(cr, "_check_summary", lambda *a: {"scope": "x"})
    plain = _summary(**given)
    monkeypatch.setattr(cr, "_check_summary", real)
    drop = lambda o: {k: v for k, v in o.items() if k not in ("generated_at", "check_summary")}
    assert drop(out) == drop(plain)   # 등급·상태·다른 칸 그대로


def test_music_that_is_off_leaves_the_copyright_item_partial_and_keeps_its_grade():   # PM 110차 U-1c
    done, off = _summary(), _summary(music=OFF)
    b03 = lambda o: next(s["scope"] for s in o["check_summary"]["item_scopes"] if s["item_id"] == cr.ITEM_ID["B03"])
    assert (b03(done), b03(off)) == ("full", "partial")
    drop = lambda o: {**{k: v for k, v in o.items() if k not in ("generated_at", "check_summary")}, "copyright": o["copyright"]["level"]}
    assert drop(done) == drop(off)


def test_failed_job_has_no_summary():
    assert "check_summary" not in cr.build_failed(_job("j1", "failed"), {"code": "ANALYSIS_INCOMPLETE", "message": "x", "retryable": False, "fault": "system"})


def test_check_notes_say_count_or_time_is_unknown_and_change_nothing_else():   # PM 80차 확정 문장
    def made(flags=(), start=1.0, level="CARE", counted=True, loc=None):
        h = dict(_hit("A05L01", "A05", 50.0 if level != "SAFE" else 10.0, level, start, start, loc), flags=list(flags), counted=counted)
        return _summary(items={"A05": _item(level=level)}, hits=[h])
    drop = lambda o: {k: v for k, v in o.items() if k not in ("generated_at", "check_notes")}
    plain = made()
    assert "check_notes" not in plain and "check_notes" not in made(["count_missing"], counted=False)
    for flag in ("count_missing", "count_invalid"):
        got = made([flag])
        assert got["check_notes"] == [{"item_id": cr.ITEM_ID["A05"], "kind": "count_unknown", "message": cr.CHECK_NOTE_MSG["count_unknown"],
                                       "occurrences": [{"start_sec": 1.0, "end_sec": 1.0, "location": None}]}]
        assert drop(got) == drop(plain)
    assert [n["kind"] for n in made(["count_missing"], start=None)["check_notes"]] == ["count_unknown", "time_unknown"]
    assert [n["kind"] for n in made(start=None, level="SAFE")["check_notes"]] == ["time_unknown"]   # 저점수 히트도 안내한다
    assert "check_notes" not in made(["count_missing"], level="SAFE", loc="title")   # 위치 형식이 틀린 저점수 히트 때문에 결과를 거부하지 않는다
    assert "check_notes" not in made(start=None, loc="title")   # 제목·설명에는 원래 시각이 없다


def _item_of(out, code):
    return next(i for i in out["items"] if i["item_id"] == cr.ITEM_ID[code])


@pytest.mark.parametrize("flag", ["evidence_missing", "reason_missing", "score_note_missing"])
def test_a_confirmed_risk_with_a_missing_ground_keeps_its_grade_and_says_so(flag):   # PM 89차 1·2절
    def made(level="DANGER", counted=True, flags=(flag,)):
        h = dict(_hit("A03L07", "A03", 80.0 if level != "SAFE" else 5.0, level, 3.0, 4.0, "frame"), counted=counted, flags=list(flags), manual_review=True)
        return _summary(items={"A03": _item(level=level)}, hits=[h])
    got = made()
    assert [(n["kind"], n["message"]) for n in got["check_notes"]] == [("evidence_missing", cr.CHECK_NOTE_MSG["evidence_missing"])]
    assert _item_of(got, "A03")["level"] == "DANGER" and got["hits"][0]["needs_review"] is True
    assert "check_notes" not in made(level="SAFE") and "check_notes" not in made(counted=False) and "check_notes" not in made(flags=())


def _speech_lost(hits, items):
    rep, jr = _engine(requested=False, version="risk-labels/v2.4.2", hits=hits,
                      items={**{c: _item("NOT_CHECKED", "evaluation_failed", None, unchecked=()) for c in cr.ITEMS if c != "B03"}, **items})
    rep["risk_scoring"].update(evaluation_status="partial", failed_axes=["A", "B", "C"], visual={"status": "ok", "uncertain": []},
                               scan_scope={"speech": {"status": "failed", "reason": "evaluation_failed"}, "frames": {"status": "checked"}})
    return rep, jr


@pytest.mark.parametrize("error,meta", [("NATAM 일부 미검사: A·B·C축 판정 실패", {}), ("LLM_RESULT_UNKNOWN: LLM 결과 불명확", {"llm_result_unknown": [{"stage": "risk"}]})])
def test_all_speech_lost_with_a_screen_risk_is_a_partial_result_and_is_free(error, meta):   # PM 89차 1·2절. 한도는 PM12200 2.6절(91차 C25 의 차감 대체)
    risk = _hit("A03L07", "A03", 80.0, "DANGER", 3.0, 4.0, "frame")
    rep, jr = _speech_lost([risk], {"A03": _item("UNCERTAIN", "evaluation_failed", "DANGER")})
    rep["meta"].update(meta)
    job = dict(_job("j1", "partial", requested=False), error=error)
    out = cr.build(job, rep, jr)
    assert out["status"] == "partial" and _item_of(out, "A03")["level"] == out["axes"]["A"]["level"] == "DANGER" and len(out["hits"]) == 1
    assert "SAFE" not in {i["level"] for i in out["items"]} and out["axes"]["B"]["level"] is None and out["check_summary"]["scope"] == "partial"
    assert out["undecided_notes"] == [{"kind": "speech_failed", "message": cr.UNDECIDED_MSG["speech_failed"]}]   # '일부 발화' 문장과 겹치지 않는다
    assert cr.system_partial(job, out, jr, rep)
    for h in rep["risk_scoring"]["hits"]:
        h.update(location="title", start_sec=None, end_sec=None)
    title = cr.build(job, rep, jr)
    assert _item_of(title, "A03")["level"] == "DANGER" and cr.system_partial(job, title, jr, rep)
    rep["risk_scoring"].update(failed_axes=["B"], scan_scope={"speech": {"status": "partial", "failed_axes": ["B"]}, "frames": {"status": "checked"}})
    some = cr.build(job, rep, jr)
    assert [n["kind"] for n in some["undecided_notes"]] == ["speech"] and cr.system_partial(job, some, jr, rep)


@pytest.mark.parametrize("scan", [None, "깨짐", {"speech": None}, {"speech": "failed"}, {"speech": {"status": "checked"}}])
def test_all_speech_lost_needs_the_engine_record(scan):
    assert cr._speech_failed({"scan_scope": scan}) is False and cr._speech_failed({}) is False


@pytest.mark.parametrize("given,mark,scope", [
    ({}, True, "complete"), ({**NO_CR}, True, "complete"), ({"cov": PART}, False, "partial"), ({"music": BROKEN}, True, "partial"),   # 다른 빈 곳은 그대로 알린다
    ({"dropped": None}, None, "complete"), ({"dropped": []}, None, "complete"), ({"dropped": "A05L01"}, None, "complete"),             # 기록이 없거나 깨지면 제외라고 하지 않는다
    ({"dropped": ["A05L01"], "code": "B03"}, None, "complete"),                                                                        # 저작권은 라벨이 아니라 탐지기로 본다
    ({"dropped": ["A03L07"], "code": "A03", "unasked": ("A03L07",)}, None, "partial"),                                                 # 필수 라벨의 누락은 제외가 아니다
])
def test_checks_left_out_by_genre_are_told_apart_from_missed_ones(given, mark, scope):   # PM 110차 U-7
    given = dict(given)
    dropped, code = given.pop("dropped", ["A05L01"]), given.pop("code", "A05")
    base = _summary(**given)
    got = _summary(items={code: {**_item(), "out_of_set_labels": dropped}}, **given)
    row = next(s for s in got["check_summary"]["item_scopes"] if s["item_id"] == cr.ITEM_ID[code])
    line = {"check": "genre", "reason": "not_applicable", "message": "이번 영상의 장르에 적용하지 않는 검사는 제외했습니다."}
    assert got["check_summary"]["scope"] == base["check_summary"]["scope"] == scope
    assert (line in got["check_summary"]["not_covered"]) is (mark is not None)
    assert (row.get("not_applicable_only"), row["message"] == line["message"]) == ((True, True) if mark else (None, False))
    if mark:
        assert row["scope"] == "partial" and got["check_summary"]["all_checked"] is False
        assert got["check_summary"].get("message") == (line["message"] if scope == "complete" else None)
    drop = lambda o: {k: v for k, v in o.items() if k not in ("generated_at", "check_summary")}
    assert drop(got) == drop(base) and "L01" not in json.dumps(got["check_summary"])   # 등급·상태는 그대로, 내부 코드 없음


def test_fixed_sentences_of_pm_80():
    assert cr.CHECK_NOTE_MSG == {"count_unknown": "위험 표현의 발생 횟수를 정확히 확인하지 못했습니다. 해당 내용을 직접 확인해 주세요.",
                                 "time_unknown": "정확한 발생 시각을 확인하지 못했습니다.",
                                 "evidence_missing": "확인된 위험이 있으나 일부 판정 근거를 확인하지 못했습니다. 추가 검토가 필요합니다."}   # PM 89차 2절
    assert cr.UNDECIDED_MSG["speech_failed"] == "영상 속 말을 판정하지 못했습니다. 확인하지 못한 말이 안전하다는 뜻은 아닙니다."
    assert cr.MUSIC_OFF_MSG == "음악 저작권 검사는 현재 제공되지 않습니다. 배경음악·삽입곡의 저작권 위험은 이 결과에 포함되지 않습니다."
    assert cr.REQUESTED_DONE_MSG == "요청하신 검사를 완료했습니다. 제공되지 않거나 요청하지 않은 검사 항목은 결과에 포함되지 않습니다."


def test_unasked_required_label_is_told_in_the_summary_and_changes_nothing_else():   # A-3: A03L07 을 묻지 않았는데 검사 완료로 보였다
    clean, got = _summary(**NO_CR), _summary(**NO_CR, unasked=("A03L07",))
    assert clean["check_summary"]["message"] == cr.REQUESTED_DONE_MSG
    assert (got["check_summary"]["scope"], got["check_summary"]["all_checked"]) == ("partial", False) and "message" not in got["check_summary"]
    drop = lambda o: {k: v for k, v in o.items() if k not in ("generated_at", "check_summary")}
    assert drop(got) == drop(clean) and "A03L07" not in json.dumps(got)


def test_required_label_without_a_screen_to_check_is_unsupported_not_unasked():
    got = _summary(cov={"scope": "no_screen"}, items={"A03": dict(_item(unchecked=("A03L07", "A03L08")), checked_labels=["A03L01", "A03L06"])})
    assert (got["status"], got["check_summary"]["scope"]) == ("ok", "complete")


def test_no_record_of_asked_labels_never_claims_completion():   # 기록이 없는 결과: 등급·상태는 그대로, 완료 문장만 쓰지 않는다
    old = _summary(items={"A03": dict(_item(), checked_labels=None)}, **NO_CR)
    new = _summary(**NO_CR)
    assert (old["check_summary"]["scope"], old["check_summary"]["all_checked"]) == ("unknown", False) and "message" not in old["check_summary"]
    assert new["check_summary"]["message"] == cr.REQUESTED_DONE_MSG
    drop = lambda o: {k: v for k, v in o.items() if k not in ("generated_at", "check_summary")}
    assert drop(old) == drop(new)


def test_item_scopes_tell_safe_from_not_checked_and_changes_nothing_else(monkeypatch):   # PM 81차 5절
    scope = lambda o, c: next(i["scope"] for i in o["check_summary"]["item_scopes"] if i["item_id"] == cr.ITEM_ID[c])
    given = dict(unasked=("A03L07",), items={
        "A01": _item(unchecked=()), "A02": dict(_item(unchecked=()), checked_labels=["A02L02", "A02L07"]), "A04": _item("UNCERTAIN", "x", None),
        "A08": _item("NOT_CHECKED", "no_checkable_media", None, unchecked=()), "B04": _item("NOT_CHECKED", "evaluation_failed", None, unchecked=())})
    got = _summary(**given)
    assert {c: scope(got, c) for c in ("A01", "A02", "A03", "A04", "A05", "A08", "B04")} == {
        "A01": "full", "A02": "full", "A03": "required_missing", "A04": "undecided", "A05": "full", "A08": "none", "B04": "none"}
    a03 = next(i for i in got["items"] if i["item_id"] == cr.ITEM_ID["A03"])
    assert (a03["level"], a03["check_status"]) == ("SAFE", "checked")   # 원본 등급은 그대로, 뜻은 item_scopes 가 가른다
    assert scope(_summary(items={"A03": dict(_item(), checked_labels=None)}), "A03") == "unknown"
    assert scope(_summary(**NO_CR), "B03") == "none"
    assert scope(_summary(cr_level="HIGH"), "B03") == "partial"   # 검색을 다 못 했고 찾은 위험은 있다: 판정 불가가 아니라 일부 검사
    monkeypatch.setattr(cr, "_item_scope", lambda *a: "full")
    strip = lambda o: {k: v for k, v in o.items() if k != "generated_at"} | {"check_summary": {k: v for k, v in o["check_summary"].items() if k != "item_scopes"}}
    assert strip(got) == strip(_summary(**given))


def test_item_scope_sentences_are_the_pm_ones_and_never_call_an_unchecked_item_safe():   # PM 82차
    got = _summary(unasked=("A03L07",))["check_summary"]["item_scopes"]
    assert len(got) == 15 and all(set(n) == {"item_id", "scope", "message"} and n["message"] == cr.ITEM_SCOPE_MSG[n["scope"]] for n in got)
    assert cr.ITEM_SCOPE_MSG == {
        "full": "현재 지원되는 검사 항목을 모두 확인했습니다. 지원하지 않는 검사 항목은 결과에 포함되지 않습니다.",
        "partial": "제공되는 검사 항목 중 일부를 확인하지 못했습니다. 확인하지 못한 항목이 안전하다는 뜻은 아닙니다.",
        "required_missing": "일부 필수 검사 항목을 확인하지 못했습니다. 안전하다는 의미는 아닙니다.",
        "undecided": "검사 결과를 바탕으로 위험 여부를 판단하지 못했습니다.", "none": "해당 항목은 검사하지 못했습니다.",
        "unknown": "검사 범위를 확인할 수 있는 기록이 없습니다."}


SEEN = {"status": "checked", "reason": None}
OFFERED = {"speech": SEEN, "frames": SEEN, "thumbnail": {"status": "not_checked", "reason": "engine_does_not_read"}}


def _left(scan=OFFERED, code="A05", labels=("A05L07",), checked=("A05L01",), **given):   # 소리 라벨 하나를 못 본 항목
    return _summary(items={code: dict(_item(unchecked=labels), checked_labels=list(checked))}, scoring={"scan_scope": scan} if scan else None, **given)


@pytest.mark.parametrize("given,scope", [
    ({}, "full"), ({"cov": {"scope": "no_screen"}, "scan": {"speech": SEEN}}, "full"),       # 제공하지 않는 매체만 남음 / 화면 없는 파일
    ({"scan": {**OFFERED, "frames": {"status": "not_checked", "reason": None}}}, "partial"),  # 화면 판정을 껐다
    ({"scan": {**OFFERED, "speech": {"status": "partial", "reason": "transcript_gaps"}}}, "partial"),
    ({"scan": {"speech": "깨짐"}}, "partial"), ({"checked": ()}, "unknown"),                  # 기록이 없거나 깨짐, 본 라벨이 없음
    ({"code": "A03", "labels": ("A03L07",), "checked": ("A03L01", "A03L06", "A03L08")}, "partial"),   # 필수 라벨이 남았다
    ({"code": "A03", "labels": ("A03L07", "A03L08"), "checked": ("A03L01", "A03L06"), "cov": {"scope": "no_screen"}, "scan": {"speech": SEEN}}, "full"),   # 화면이 없으면 적용되지 않는 라벨
    ({"code": "A03", "labels": ("A03L06", "A03L07", "A03L08"), "checked": ("A03L01",), "cov": {"scope": "no_screen"}, "scan": {"speech": SEEN}}, "partial"),   # 적용되는 필수 라벨이 남았다(PM 84차)
    ({"cov": PART}, "partial"), ({"cov": None}, "unknown"),                                   # 화면을 일부만 봄 / 어디까지 봤는지 기록 없음
])
def test_an_item_is_done_only_when_what_is_left_is_not_offered(given, scope):   # PM 83차 3절
    out, code = _left(**given), cr.ITEM_ID[given.get("code", "A05")]
    got, item = next(i for i in out["check_summary"]["item_scopes"] if i["item_id"] == code), next(i for i in out["items"] if i["item_id"] == code)
    held = scope != "full" and (given.get("cov") or {}).get("scope") == "no_screen"   # 화면이 없는 파일은 필수 검사가 남으면 SAFE 도 거둔다(PM 87차 4절)
    assert got["scope"] == scope and (item["level"], item["check_status"], item["check_reason"]) \
        == ((None, "undetermined", "undetermined") if held else ("SAFE", "partially_checked", "media_not_supported"))
    told = {"check": "media", "reason": "not_provided"} in out["check_summary"]["not_covered"]
    assert told is (scope == "full")
    if scope == "full":   # 보지 않는 매체가 있으므로 "모두 검사했다"고 하지 않는다
        assert out["check_summary"]["all_checked"] is False and out["check_summary"]["message"] == cr.REQUESTED_DONE_MSG


GONE = object()


@pytest.mark.parametrize("medium", ["speech", "frames"])
@pytest.mark.parametrize("rec,scope", [
    (GONE, "unknown"), (None, "unknown"), ("깨짐", "unknown"), ({}, "unknown"), ({"status": "새 값"}, "unknown"),
    ({"status": "partial", "reason": "transcript_gaps"}, "partial"), ({"status": "partial"}, "partial"), ({"status": "partial", "failed_axes": []}, "partial"),
    ({"status": "partial", "failed_axes": ["A"]}, "partial"), ({"status": "partial", "failed_axes": ["C"]}, "full"),   # C축만 실패 → A축은 다 읽었다
    ({"status": "partial", "failed_axes": ["?"]}, "partial"), ({"status": "failed"}, "partial"), ({"status": "not_checked"}, "partial"), (SEEN, "full"),
])
def test_an_item_with_nothing_left_still_needs_the_record_of_what_was_seen(medium, rec, scope):   # QA 재현: 못 본 라벨이 없으면 기록을 읽지 않고 full 이었다
    scan = {k: v for k, v in {**OFFERED, medium: rec}.items() if v is not GONE}
    out, base = (_left(scan=s, labels=()) for s in (scan, OFFERED))
    of = lambda o: next(i["scope"] for i in o["check_summary"]["item_scopes"] if i["item_id"] == cr.ITEM_ID["A05"])
    assert (of(out), of(base)) == (scope, "full")
    assert base["check_summary"]["scope"] == "complete"
    if scope != "full":
        assert out["check_summary"]["scope"] == scope and out["check_summary"]["all_checked"] is False and "message" not in out["check_summary"]
    drop = lambda o: {k: v for k, v in o.items() if k not in ("generated_at", "check_summary", "undecided_notes")}
    if medium == "frames" and isinstance(rec, dict) and rec.get("status") == "partial":   # 화면 라벨(A03)을 물은 항목만 미판정(PM 103차). A05 는 그대로
        half = [i["item_id"] for i, was in zip(out["items"], base["items"]) if i != was]
        assert half == ([] if scope == "full" else [cr.ITEM_ID["A03"]])
        return
    assert drop(out) == drop(base)   # 등급·히트·상태는 그대로
    lost = medium == "speech" and rec == {"status": "failed"}   # 말 판정이 모두 실패했다는 기록만 안내를 붙인다(PM 89차 2절)
    assert [n["kind"] for n in out.get("undecided_notes", [])] == ["speech_failed"] * lost and "undecided_notes" not in base


def test_no_scan_record_at_all_is_unknown_and_a_file_without_a_screen_needs_only_speech():
    assert _summary(scoring={"scan_scope": None})["check_summary"]["scope"] == "unknown"
    only = _left(scan={"speech": SEEN}, labels=(), cov={"scope": "no_screen"})["check_summary"]
    assert only["scope"] == "complete" and {i["scope"] for i in only["item_scopes"]} <= {"full", "none"}


def test_held_answers_are_not_shown_as_a_finished_item():
    out = _summary(items={"B01": dict(_item(level="CARE", hold=1, unchecked=()))})
    row = next(i for i in out["check_summary"]["item_scopes"] if i["item_id"] == cr.ITEM_ID["B01"])
    assert row["scope"] == "undecided" and out["check_summary"]["scope"] == "undecided"
    assert next(i for i in out["items"] if i["item_id"] == cr.ITEM_ID["B01"])["level"] == "CARE"


def test_the_top_sentence_and_the_items_never_disagree():   # PM 83차 3절
    items = [{}, {"A03": dict(_item(unchecked=("A03L07",)))}, {"A05": dict(_item(), checked_labels=None)}, {"B01": _item(level="CARE", hold=1, unchecked=())},
             {"A04": _item("UNCERTAIN", "x", None)}, {"B04": _item("NOT_CHECKED", "evaluation_failed", None, unchecked=())},
             {"A08": _item("NOT_CHECKED", "no_checkable_media", None, unchecked=())}, {"A05": _item(unchecked=("A05L07",))}]
    n = 0
    for change in items:
        for cov in (FULL, PART, None, {"scope": "none"}, {"scope": "no_screen"}):
            for music in (MUSIC, OFF, None, BROKEN):
                for scan in (OFFERED, {}, {**OFFERED, "frames": {"status": "not_checked", "reason": None}}):
                    for unasked in ((), ("A03L07",)):
                        for extra in ({}, NO_CR, {"cr_ok": False}):
                            top = _summary(items=copy.deepcopy(change), cov=cov, music=music, scoring={"scan_scope": scan}, unasked=unasked,
                                           status="failed" if cov == {"scope": "none"} else "ok", **extra)["check_summary"]
                            got = {i["scope"] for i in top["item_scopes"]}
                            if top["scope"] == "complete":
                                assert got <= {"full", "none"}, (change, cov, music, scan, unasked, extra)
                            else:   # 다 봤다고 하지 않는 결과에는 까닭이 되는 항목이 보인다
                                assert got != {"full"}, (change, cov, music, scan, unasked, extra)
                            n += 1
    assert n == 8 * 5 * 4 * 3 * 2 * 3


@pytest.mark.parametrize("cov,seen", [({"scope": "no_screen"}, True), ({"scope": "none"}, False), ("깨짐", False),
                                      (None, False)])   # None = v2.4.2(12/28 E2E 엔진): 범위 기록이 없어 결과가 그대로다
def test_sound_only_file_is_not_a_failed_screen_check(cov, seen, monkeypatch):   # PM 84차 2절. 실제 엔진은 소리만 있는 파일도 no_frames 로 적는다
    real, scan = cr.build, {"speech": {"status": "checked"}, "frames": {"status": "not_checked", "reason": "no_frames"}}
    def build(job, rep, jr):
        rs = rep["risk_scoring"]
        rs["visual"], rs["scan_scope"] = {"status": "no_frames"}, {**rs.get("scan_scope", {}), **scan}
        rs["items"]["A07"].update(unchecked_labels=["A07L07"], visual_unchecked={"reason": "no_frames", "labels": ["A07L07"]})
        return real(job, rep, jr)
    monkeypatch.setattr(cr, "build", build)
    item = _summary(cov=cov)["items"][list(cr.ITEMS).index("A07")]
    assert (item["level"], item["check_reason"]) == (("SAFE", "media_not_supported") if seen else (None, "visual_incomplete"))


SOUND = {"scope": "no_screen"}
SOUND_MSG = "이 파일에는 화면이 없어 말소리만 확인했습니다. 화면에 관한 검사는 결과에 포함되지 않습니다."   # PM 87차 5절 확정


def _a03(status="CHECKED", why=None, level="SAFE", checked=("A03L01", "A03L06"), left=("A03L07", "A03L08"), hold=0):
    return {"A03": {**_item(status, why, level, unchecked=left), "checked_labels": list(checked), "hold_count": hold}}


@pytest.mark.parametrize("given,scope,level,axis", [
    ({"items": _a03()}, "full", "SAFE", "SAFE"),                                                       # 화면만 보는 A03L07·A03L08 은 적용되지 않는다
    ({"items": _a03(checked=("A03L01",))}, "required_missing", None, None),                            # 장르 라벨에 없어 묻지 않은 필수 라벨
    ({"items": _a03(checked=("A03L01",), left=("A03L06", "A03L07"))}, "partial", None, None),
    ({"items": _a03("NOT_CHECKED", "no_checkable_media", None, (), ())}, "required_missing", None, None),   # 장르 라벨이 화면뿐인 항목
    ({"items": _a03(hold=1)}, "undecided", None, None),
    ({"items": _a03(checked=("A03L01",), level="ALERT"), "hits": [_hit("A03L01", "A03", 70, "ALERT", 1.0, 2.0)]}, "required_missing", "ALERT", "ALERT"),   # 찾은 위험은 남긴다
])
def test_sound_only_file_is_safe_only_when_every_check_that_applies_is_done(given, scope, level, axis):   # PM 87차 4·5절
    out = _summary(cov=SOUND, scoring={"hits": given["hits"]} if "hits" in given else None, items=given["items"])
    item = out["items"][list(cr.ITEMS).index("A03")]
    assert (item["level"], out["axes"]["A"]["level"], out["axes"]["B"]["level"]) == (level, axis, "SAFE")   # 다른 축은 그대로
    assert next(s["scope"] for s in out["check_summary"]["item_scopes"] if s["item_id"] == item["item_id"]) == scope
    assert out["status"] == ("ok" if scope == "full" else "partial") and out["screen_coverage"] == {"scope": "no_screen", "message": SOUND_MSG}
    assert out["check_summary"]["scope"] == {"full": "complete", "undecided": "undecided"}.get(scope, "partial")


def test_sound_only_and_tier2_hold_together_keep_both_reasons():   # PM 87차 4절 + 95차 C45: 거둔 까닭은 그대로, 나머지는 "모두 확인"만 거둔다
    scopes = lambda **more: {s["item_id"]: s["scope"] for s in _summary(cov=SOUND, items=_a03(checked=("A03L01",)), **more)["check_summary"]["item_scopes"]}
    before, after = scopes(), scopes(scoring={"tier2_hold": {"count": 1, "items": None}})
    assert before[cr.ITEM_ID["A03"]] == after[cr.ITEM_ID["A03"]] == "required_missing" and "full" in before.values()
    assert all(after[i] == ("unknown" if s == "full" and i != cr.ITEM_ID["B03"] else s) for i, s in before.items())


@pytest.mark.parametrize("status", ["ok", "failed", "budget_exceeded"])
def test_a_screen_record_beats_the_no_screen_mark(status):   # 화면을 봤거나 보다가 실패한 기록이 있으면 소리 전용이 아니다
    assert "screen_coverage" not in _screen(SOUND, status) and "screen_coverage" not in _summary(cov=None)


def test_sound_only_gaps_keep_both_notices_and_are_not_exempt():   # 말도 다 못 들었으면 그 안내를 따로 단다. 필수 누락은 시스템 실패가 아니다(차감)
    gaps = {"transcript_gaps": [{"start": 1.0, "end": 9.0, "reason": "audio_unreadable"}], "axes": {"A": {"transcript_gaps": True}}}
    out = _summary(cov=SOUND, scoring=gaps)
    assert out["screen_coverage"]["message"] == SOUND_MSG and [n["kind"] for n in out["undecided_notes"]] == ["speech"]
    assert out["axes"]["A"]["level"] is None and out["check_summary"]["scope"] == "partial"
    rep, jr = _engine(version="risk-labels/v2.4.2")
    rep["meta"]["screen_coverage"] = SOUND   # 필수 라벨을 물었는지 기록이 없다 → 필수 라벨이 있는 항목의 SAFE 를 거둔다
    job = dict(_job("j1"), error=None)
    held = cr.build(job, rep, jr)
    assert held["status"] == "partial" and not cr.no_valid_judgment(job, held, rep) and not cr.system_partial(job, held, jr, rep)


DONE = {"status": "not_found", "incomplete": False}


@pytest.mark.parametrize("music,want", [
    ({"music_enabled": False}, "MUSIC_ABSENT_MSG"), ({"music_enabled": True, "music_check": {"status": "disabled", "incomplete": False}}, "MUSIC_ABSENT_MSG"),
    *[({"music_enabled": True, "music_check": {"status": s, "incomplete": True}}, "MUSIC_FAILED_MSG") for s in ("provider_error", "response_error", "incomplete", "found", "failed")],
    ({"music_enabled": True, "music_check": {"status": "not_configured", "incomplete": True}}, "MUSIC_ABSENT_MSG"),   # 엔진 int90: 키가 없어 수행하지 않음
    ({"music_enabled": True, "music_check": {"status": "not_applicable", "incomplete": False}}, "MUSIC_FAILED_MSG"),   # 화면도 소리도 없으면 본 것이 없다
    ({"music_enabled": True}, "MUSIC_FAILED_MSG"), ({}, "MUSIC_FAILED_MSG"), ({"music_check": "깨짐"}, "MUSIC_FAILED_MSG"),   # 했는지 모른다
    ({"music_enabled": True, "music_check": DONE}, None)])
def test_sound_only_copyright_says_why_it_could_not_be_checked(music, want):   # PM 89차 4절 확정 문장
    rep, jr = _engine(cr_level="SAFE")
    rep["copyright"].update(music)
    assert "message" not in cr.build(_job("j1"), rep, jr)["copyright"]        # 화면이 있는 파일은 그대로
    rep["meta"]["screen_coverage"] = SOUND
    out = cr.build(_job("j1"), rep, jr)
    assert out["copyright"].get("message") == (want and getattr(cr, want))
    assert out["copyright"]["status"] == ("failed" if want else "ok") and (not want or out["status"] == "partial")


def test_sound_only_copyright_message_when_the_whole_check_failed_or_was_not_asked():
    rep, jr = _engine(items={"B03": _item("NOT_CHECKED", "copyright_failed", None, unchecked=())})
    rep["meta"]["screen_coverage"], rep["copyright"], jr["copyright_ok"] = SOUND, None, False
    assert cr.build(_job("j1", "partial"), rep, jr)["copyright"]["message"] == cr.MUSIC_FAILED_MSG
    rep, jr = _engine(requested=False)
    rep["meta"]["screen_coverage"] = SOUND
    assert "message" not in cr.build(_job("j1", requested=False), rep, jr)["copyright"]


@pytest.mark.parametrize("visual", ["깨짐", ["ok"], 7])
def test_broken_visual_record_on_a_sound_file_is_a_conversion_error(visual):
    rep, jr = _engine()
    rep["meta"]["screen_coverage"], rep["risk_scoring"]["visual"] = SOUND, visual
    with pytest.raises(cr.ConversionError):
        cr.build(_job("j1"), rep, jr)


@pytest.mark.parametrize("raw,music,level", [
    ("SAFE", {"music_enabled": False}, None),                                                             # 음악 검사를 껐다
    ("SAFE", {"music_enabled": True}, None),                                                              # 켰다는 설정뿐 — 엔진은 실패해도 이렇게 적는다
    ("SAFE", {"music_enabled": True, "music_check": {"status": "failed", "incomplete": True}}, None),
    ("SAFE", {"music_enabled": True, "music_check": {**DONE, "incomplete": True}}, None),
    ("SAFE", {"music_enabled": True, "music_check": DONE}, "SAFE"),
    ("HIGH", {"music_enabled": True}, "DANGER"),                                                          # 찾은 위험은 남긴다
])
@pytest.mark.parametrize("why", [None, "provider"])
@pytest.mark.parametrize("told", [False, True])   # 엔진이 B03 만 실패로 적은 경우(요약은 SAFE)
def test_sound_only_copyright_is_safe_only_when_the_music_check_finished(raw, music, level, why, told):   # PM 87차 4절
    rep, jr = _engine(cr_level=raw)
    rep["copyright"].update(music)
    if told and level is None:
        rep["risk_scoring"]["items"]["B03"] = _item("NOT_CHECKED", "copyright_failed", None, unchecked=())
    on_screen = copy.deepcopy(rep)
    rep["meta"]["screen_coverage"] = SOUND
    jr["copyright_fail_reason"] = why
    job = dict(_job("j1"), error=None)
    out = cr.build(job, rep, jr)
    b03 = _by(out, "B03")
    assert (out["copyright"]["level"], b03["level"]) == (level, level)
    assert (out["copyright"]["status"], b03["check_status"]) == (("ok", "checked") if level else ("failed", "failed"))
    assert cr.copyright_checked(job, rep, {**jr, "job_id": job["id"]}) is bool(level) and not cr.system_partial(job, out, jr, rep)   # 면제로 바뀌지 않는다
    if level is None:
        assert cr.system_partial({**job, "error": "LLM_RESULT_UNKNOWN"}, out, jr, rep)   # 승인된 응답 유실 면제는 그대로
    if level is None:
        assert out["axes"]["B"]["level"] is None and out["status"] == "partial" and out["check_summary"]["scope"] == "partial"
        if not told:
            seen = cr.build(job, on_screen, jr)   # 화면이 있으면 음악 검사가 실패했을 때만 종합 SAFE 를 거둔다(PM 96차 3절)
            assert seen["copyright"]["level"] == _by(seen, "B03")["level"] == (None if "music_check" in music else "SAFE")
            assert "message" not in seen["copyright"]   # "화면이 없습니다" 문장은 소리 전용 파일에만 쓴다


@pytest.mark.parametrize("seen", [{"rule_scan": {"hit": False, "unchecked": [], "screen_read": {"checked": 2, "unread": 0}}}, "scan"])
def test_a_file_whose_screen_was_read_is_not_sound_only(seen):
    rep, _ = _engine()
    rep["meta"]["screen_coverage"] = SOUND
    assert cr._sound_only(rep)
    rep["risk_scoring"]["scan_scope"] = {"frames": {"status": "checked"}} if seen == "scan" else None
    rep.update({} if seen == "scan" else seen)
    assert not cr._sound_only(rep)


LIMIT, NONE_READ = {"suspected": 12, "checked": 8, "over_limit": 4, "limit_reason": "max_frames"}, {"checked": 0, "unread": 3}
NO_SCREEN = {"scope": "no_screen"}


@pytest.mark.parametrize("missed,read,cov,scope,top", [
    ([], LIMIT, FULL, None, "complete"),                                  # 장면이 8개를 넘었다는 것만으로 못 봤다고 하지 않는다
    (["screen_text"], NONE_READ, FULL, "screen_unread", "partial"),
    (["screen_text", "speech"], NONE_READ, FULL, "partial", "partial"),   # 화면만의 문제가 아니다
    (["screen_text"], None, FULL, "partial", "partial"),                  # 읽은 장면 수 기록이 없으면 하나도 못 읽었다고 하지 않는다
    (["screen_text"], {"checked": False}, FULL, "partial", "partial"),
    (["screen_text_limit"], LIMIT, FULL, "screen_partial", "partial"), (["screen_text"], {"checked": 2, "unread": 1}, FULL, "screen_partial", "partial"),
    (["speech", "screen_text_limit"], LIMIT, FULL, "screen_partial", "partial"),   # 엔진 PDF·MD 와 같은 조건
    (["screen_text_limit"], None, FULL, "partial", "partial"), (["speech"], LIMIT, FULL, "partial", "partial"),
    # 외국어(PM 100차 C43): 전용 문장은 PM 확정 전이고 웹은 모르는 값을 "확인할 수 없음"으로 읽는다 → 확정될 때까지 partial
    (["language"], None, FULL, "language", "partial"), (["language", "speech"], NONE_READ, FULL, "language", "partial"),
    (["language", "screen_text_limit"], LIMIT, FULL, "language", "partial"), (["language", "screen_text"], NONE_READ, NO_SCREEN, "language", "partial"), (["rules", "language"], None, FULL, "failed", "partial"),
    (["screen_text"], NONE_READ, NO_SCREEN, None, "complete"), (["speech", "screen_text"], NONE_READ, NO_SCREEN, "partial", "partial"),   # 화면 없는 파일
    (["rules"], LIMIT, FULL, "failed", "partial"), (["rules", "screen_text"], NONE_READ, FULL, "failed", "partial"),
    (None, LIMIT, FULL, "unknown", "unknown"), ("깨짐", LIMIT, FULL, "unknown", "unknown"), ([1], LIMIT, FULL, "unknown", "unknown")])   # 옛 결과·형식 틀림
def test_keyword_check_tells_the_states_apart(missed, read, cov, scope, top, monkeypatch):   # PM 83차
    real = cr.build
    record = {"hit": False, "screen_read": read, **({} if missed is None else {"unchecked": missed})}
    monkeypatch.setattr(cr, "build", lambda job, rep, jr: real(job, {**rep, "rule_scan": record}, jr))
    got = _summary(cov=cov)
    undecided = _summary(cov=cov, change=UNSURE)["check_summary"]["scope"] if cov is FULL else None
    monkeypatch.setattr(cr, "build", real)
    plain = _summary(cov=cov)
    said = {"screen_unread": "화면의 글자를 확인하지 못해 관련 키워드 검사를 수행하지 못했습니다.", "failed": "키워드 검사를 완료하지 못했습니다.",
            "language": "영상 속 발화의 언어 특성으로 인해 한국어 기준 키워드 검사를 완료하지 못했습니다.",   # PM 101차
            "partial": "일부 키워드를 확인하지 못했습니다.", "unknown": "키워드 검사 여부를 확인할 수 없습니다."}
    said = {**{k: v + " 검사하지 못한 항목이 안전하다는 뜻은 아닙니다." for k, v in said.items()},
            "screen_partial": "화면 글자는 일부 장면에서만 확인했습니다. 확인하지 못한 화면 글자가 안전하다는 뜻은 아닙니다."}   # PM 84차
    also = got.get("keyword_check", {}).pop("also", None)
    assert got.get("keyword_check") == ({"scope": scope, "message": said[scope]} if scope else None)
    assert (also is not None) == (scope == "language" and cov is not NO_SCREEN and any("screen" in m for m in missed))   # PM 102차: 두 사유를 다 남긴다
    assert (got["check_summary"]["scope"], got["check_summary"]["all_checked"]) == (top, top == "complete") and "keyword_check" not in plain
    assert undecided in (None, "partial" if top == "partial" else "undecided")   # 모름이 더 분명한 상태를 덮지 않는다
    drop = lambda o: {k: v for k, v in o.items() if k not in ("generated_at", "check_summary", "keyword_check")}
    assert drop(got) == drop(plain) and got["check_summary"]["item_scopes"] == plain["check_summary"]["item_scopes"]   # 등급·히트·항목 범위 그대로
    assert "max_frames" not in json.dumps(got) and "screen_text" not in json.dumps(got)


@pytest.mark.parametrize("missed,read,scope,message", [
    (["language", "screen_text"], {"checked": 0, "unread": 3}, "screen_unread", "화면의 글자를 확인하지 못해 관련 키워드 검사를 수행하지 못했습니다."),
    (["language", "speech", "screen_text_limit"], {"checked": 8, "over_limit": 4}, "screen_partial",
     "화면 글자는 일부 장면에서만 확인했습니다. 확인하지 못한 화면 글자가 안전하다는 뜻은 아닙니다."),
    (["language", "screen_text"], None, "partial", "일부 키워드를 확인하지 못했습니다.")])
def test_foreign_speech_and_unread_screen_text_are_both_told(missed, read, scope, message):   # PM 102차 3절 21항
    got = cr._keyword_check({"rule_scan": {"unchecked": missed, "screen_read": read}})
    assert got["scope"] == "language" and got["also"] == [{"scope": scope, "message": message}]
    assert (got["message"] + message).count("검사하지 못한 항목이 안전하다는 뜻은 아닙니다.") == 1   # 같은 주의를 되풀이하지 않는다


def test_a_result_without_any_keyword_record_is_unknown():   # 엔진 v2.4.2 처럼 칸이 없던 결과
    rep, jr = _engine()
    assert "rule_scan" not in rep and cr.build(_job("j1"), rep, jr)["keyword_check"]["scope"] == "unknown"


def _quota(events, items=None, two_tier=None, job_status="ok", **meta):
    rep, jr = _engine(items=items, version="risk-labels/v2.4.2")
    rep["meta"].update(llm_quota_exhausted=events, **meta)
    if two_tier is not None:
        rep["two_tier"] = two_tier
    return cr.build(dict(_job("j1", job_status), error=None), rep, jr)


@pytest.mark.parametrize("stage", ["genre", "transcribe", "other", "risk", "tier2", "refine", "visual", "새 단계"])
def test_quota_refusal_with_no_other_trace_is_not_shown_as_checked(stage):
    """어디까지 영향인지 확인되지 않는 한도 거부 기록은 예산 소진과 같이 어느 항목도 SAFE·검사 완료로 내지 않는다."""
    out = _quota([{"stage": stage, "reason": "daily_quota", "model": "m"}])
    assert out["status"] == "partial" and out["check_summary"]["scope"] != "complete"
    assert all(i["level"] != "SAFE" and i["check_status"] not in ("checked", "partially_checked")
               for i in out["items"] if i["item_id"] != cr.ITEM_ID["B03"])


@pytest.mark.parametrize("given", [
    {"events": [{"stage": "risk"}], "items": {"B01": _item("NOT_CHECKED", "evaluation_failed", "UNKNOWN")}},
    {"events": [{"stage": "refine"}], "refine_failed_segments": 2},
    {"events": [{"stage": "other", "purpose": "incident_summary"}]},
])
def test_quota_refusal_whose_reach_is_recorded_keeps_the_other_items(given):
    out = _quota(**given)
    hit = set(given.get("items", {}))
    assert out["status"] == "partial" and out["check_summary"]["scope"] != "complete"
    for i in out["items"]:
        if i["item_id"] in {cr.ITEM_ID[c] for c in hit}:
            assert i["level"] != "SAFE" and i["check_status"] not in ("checked", "partially_checked")
        elif i["item_id"] != cr.ITEM_ID["B03"]:
            assert i["level"] == "SAFE"


@pytest.mark.parametrize("value", ["깨짐", 7, {"stage": "risk"}, ["risk"], [1], [{}], [{"stage": 1}]])
def test_unreadable_quota_record_is_not_shown_as_checked(value):
    """비어 있지 않은데 읽을 수 없으면 예산 기록과 같이 영향 범위를 모르는 것이다. 찾은 위험은 남긴다."""
    out = _quota(value, items={"B01": _item(level="ALERT")})
    levels = {i["item_id"]: i["level"] for i in out["items"] if i["item_id"] != cr.ITEM_ID["B03"]}
    assert out["status"] == "partial" and "SAFE" not in levels.values() and levels[cr.ITEM_ID["B01"]] == "ALERT"


@pytest.mark.parametrize("value", [None, [], {}, ""])
def test_empty_quota_record_changes_nothing(value):
    rep, jr = _engine(items={"B01": _item(level="ALERT")}, version="risk-labels/v2.4.2")
    job = dict(_job("j1"), error=None)
    drop = lambda o: {k: v for k, v in o.items() if k != "generated_at"}
    assert drop(cr.build(job, {**rep, "meta": {**rep["meta"], "llm_quota_exhausted": value}}, jr)) == drop(cr.build(job, rep, jr))


@pytest.mark.parametrize("raw,b03,want", [
    ("SAFE", {"status": "NOT_CHECKED", "status_reason": "copyright_failed", "level": None}, ("failed", None, "failed")),   # 검색을 못 끝냈고 찾은 것도 없다
    ("SAFE", None, ("ok", "SAFE", "checked")),
])
def test_unfinished_image_search_that_found_nothing_is_a_failed_check_not_a_lost_result(raw, b03, want):
    rep, jr = _engine(items={"A01": _item(level="ALERT")}, requested=True)
    rep["copyright"]["summary"]["overall_risk_level"] = raw
    rep["risk_scoring"]["items"]["B03"].update(b03 or {})
    out = cr.build(dict(_job("j1", "partial" if b03 else "ok", requested=True), error="NATAM 일부 미검사: 판정 불가 항목 있음" if b03 else None), rep, jr)
    items = {i["item_id"]: i for i in out["items"]}
    assert (out["copyright"]["status"], out["copyright"]["level"], items[cr.ITEM_ID["B03"]]["check_status"]) == want
    assert items[cr.ITEM_ID["A01"]]["level"] == "ALERT" and items[cr.ITEM_ID["B03"]]["level"] == want[1]


@pytest.mark.parametrize("raw", ["LOW", "MEDIUM", "HIGH"])
def test_a_found_copyright_risk_that_disagrees_with_the_item_is_still_refused(raw):
    rep, jr = _engine(requested=True)
    rep["copyright"]["summary"]["overall_risk_level"] = raw
    rep["risk_scoring"]["items"]["B03"].update(status="NOT_CHECKED", status_reason="copyright_failed", level=None)
    with pytest.raises(cr.ConversionError):
        cr.build(_job("j1", "partial", requested=True), rep, jr)


@pytest.mark.parametrize("b03", ["깨짐", ["copyright_failed"], 7, None])
def test_a_broken_copyright_item_is_a_conversion_error(b03):
    rep, jr = _engine(requested=True)
    rep["risk_scoring"]["items"]["B03"] = b03
    with pytest.raises(cr.ConversionError):
        cr.build(_job("j1", requested=True), rep, jr)


# ── PM 12/27 4차 6절: 근거 칸도 인용도 확인되지 않은 히트는 보류(엔진과 같은 계약) ──
NO_PROOF = [({"evidence": ""}, "no_quote"), ({"flags": ["evidence_missing"]}, "missing"),
          ({"flags": ["evidence_not_in_transcript"]}, "not_in_transcript"), ({"flags": ["evidence_not_in_meta"]}, "not_in_meta")]


@pytest.mark.parametrize("note", [None, "", "  ", 3])
@pytest.mark.parametrize("bad", [b for b, _ in NO_PROOF], ids=[n for _, n in NO_PROOF])
def test_unverifiable_hit_is_held_not_shown_and_not_safe(note, bad):
    h = {**_hit("A01L01", "A01", 60.0, "ALERT", 1.0, 2.0), "score_note": note, **bad}
    rep, jr = _engine(items={"A01": _item(level="ALERT")}, hits=[h])
    before = json.dumps(rep, ensure_ascii=False, sort_keys=True)
    out = cr.build(_job("j1"), rep, jr)
    a01, = [i for i in out["items"] if i["item_id"] == cr.ITEM_ID["A01"]]
    assert (a01["check_status"], a01["level"], a01["needs_review"], a01["hit_count"]) == ("pending_review", None, True, 0)
    assert not out["hits"] and out["axes"]["A"]["level"] != "SAFE" and out["check_summary"]["all_checked"] is False
    assert json.dumps(rep, ensure_ascii=False, sort_keys=True) == before          # 저장된 원본은 바꾸지 않는다


def test_a_verified_risk_on_the_same_item_keeps_its_grade_and_evidence():
    bad = {**_hit("A01L02", "A01", 90.0, "ALERT", 1.0, 2.0), "score_note": "", "flags": ["evidence_not_in_transcript"]}
    good = _hit("A01L01", "A01", 60.0, "ALERT", 3.0, 4.0)
    rep, jr = _engine(items={"A01": _item(level="ALERT")}, hits=[bad, good])
    out = cr.build(_job("j1"), rep, jr)
    a01, = [i for i in out["items"] if i["item_id"] == cr.ITEM_ID["A01"]]
    assert (a01["level"], a01["needs_review"], a01["hit_count"]) == ("ALERT", True, 1) and out["axes"]["A"]["level"] == "ALERT"
    assert [h["evidence"]["quote"] for h in out["hits"]] == ["(인용)"]


@pytest.mark.parametrize("change", [{}, {"score_note": ""}, {"flags": ["evidence_not_in_transcript"]}, {"evidence": ""}],
                         ids=["plain", "note_only", "quote_only", "empty_quote_with_note"])
def test_only_one_missing_side_still_keeps_the_hit(change):
    """근거 칸만 비었거나 인용만 확인 못 한 히트는 등급과 증거가 남는다(사람 확인은 전처럼)."""
    h = {**_hit("A01L01", "A01", 60.0, "ALERT", 1.0, 2.0), **change}
    rep, jr = _engine(items={"A01": _item(level="ALERT")}, hits=[h])
    out = cr.build(_job("j1"), rep, jr)
    assert [x["hit_level"] for x in out["hits"]] == ["ALERT"] and out["axes"]["A"]["level"] == "ALERT"


# ── PM 99차 C01~C06: 화면 위험의 보류(15번 계약) ──
def _screen_hit(**over):
    return {**_hit("A03L07", "A03", 60.0, "ALERT", 5.0, 6.0, loc="frame"), "evidence_media": "frames", **over}


@pytest.mark.parametrize("over,flag", [({"score_note": ""}, "score_note_missing"), ({"evidence": ""}, "evidence_missing")], ids=["근거만 빔", "인용만 빔"])
def test_a_screen_risk_missing_only_one_side_keeps_its_grade(over, flag):
    rep, jr = _engine(items={"A03": _item(level="ALERT")}, hits=[_screen_hit(**over, flags=[flag])], version="risk-labels/v2.4.2")
    rep["risk_scoring"]["visual"] = {"status": "ok"}
    out = cr.build(_job("j1"), rep, jr)
    a03, = [i for i in out["items"] if i["item_id"] == cr.ITEM_ID["A03"]]
    assert (a03["level"], a03["needs_review"], a03["hit_count"], out["axes"]["A"]["level"]) == ("ALERT", True, 1, "ALERT")


@pytest.mark.parametrize("others", ["없음", "같은 항목의 확인된 위험", "다른 항목의 확인된 위험"])
def test_a_screen_risk_with_neither_side_is_undecided_not_safe(others):
    held = _screen_hit(score_note="", evidence="", flags=["evidence_missing"])
    good = {"없음": [], "같은 항목의 확인된 위험": [_hit("A03L01", "A03", 60.0, "ALERT", 1.0, 2.0)], "다른 항목의 확인된 위험": [_hit("A01L01", "A01", 60.0, "ALERT", 1.0, 2.0)]}[others]
    rep, jr = _engine(items={"A03": _item(level="ALERT"), **({"A01": _item(level="ALERT")} if others.startswith("다른") else {})}, hits=[held, *good], version="risk-labels/v2.4.2")
    rep["risk_scoring"]["visual"] = {"status": "ok"}
    before = json.dumps(rep, ensure_ascii=False, sort_keys=True)
    out = cr.build(_job("j1"), rep, jr)
    a03, = [i for i in out["items"] if i["item_id"] == cr.ITEM_ID["A03"]]
    assert json.dumps(rep, ensure_ascii=False, sort_keys=True) == before and a03["needs_review"] is True
    assert a03["level"] == ("ALERT" if others.startswith("같은") else None) and len(out["hits"]) == len(good)
    assert out["axes"]["A"]["level"] == ("ALERT" if good else None)          # 남은 위험은 그대로, 없으면 SAFE 가 아니라 등급 없음
    assert out["check_summary"]["all_checked"] is False and out["check_summary"]["risk_found"] is bool(good)
    if not good:
        assert (out["status"], a03["check_status"], out["check_summary"]["scope"]) == ("partial", "pending_review", "undecided")


# ── PM 100차 C01~C05: 누락 의심은 한도 판단을 어느 쪽으로도 바꾸지 않는다. 이웃 조각만 근거인 누락도 의심이다(PM 101차 2절 4항) ─────────────────
SUSPECTS = ["transcript_skipped", "transcript_skipped/neighbor_heard", "transcript_truncated/neighbor_heard"]   # 마지막은 엔진 5fa9d61 이 적던 모양


@pytest.mark.parametrize("suspect", SUSPECTS)
@pytest.mark.parametrize("item,given,want", [
    (_item(), {}, False),                                                                  # 의심뿐이다: 의심이 없던 때(끝난 분석)와 같이 센다 — 면제의 근거가 아니다
    (FAILED_ITEM, {}, True), (UNSURE_ITEM, {"failed_axes": ["A", "B"]}, True),             # 확인된 시스템 실패 → 의심이 붙어도 면제 후보 그대로
    (UNSURE_ITEM, {"genre_status": GENRE_DOWN}, True), (UNSURE_ITEM, {}, False),
    (FAILED_ITEM, {"meta": {"llm_budget_exceeded": [{"stage": "refine"}]}}, True)])   # 선택 단계의 한도 도달은 필수 실패를 덮어쓰지 않는다(PM12200 2.3절)
def test_a_suspected_gap_neither_charges_nor_exempts(item, given, want, suspect):
    items = dict.fromkeys(RISK_ITEMS, item)
    assert _exempt(items, **{**given, **_gaps(suspect)}) is want
    if item != _item():                                                                    # 의심을 뺀 같은 결과와 판단이 같다(_item() 만이면 끝난 분석이라 비교 대상이 아니다)
        assert _exempt(items, **given) is want


@pytest.mark.parametrize("suspect", SUSPECTS)
@pytest.mark.parametrize("also,want", [("transcript_truncated", True), ("transcript_truncated/cut", True), ("audio_unreadable", False)])
def test_a_confirmed_gap_decides_even_next_to_a_suspected_one(also, want, suspect):   # 응답이 잘림 = 공급자, 소리를 못 읽음 = 입력
    for order in ((also, suspect), (suspect, also)):
        assert _exempt(dict.fromkeys(RISK_ITEMS, _item()), **_gaps(*order)) is want


@pytest.mark.parametrize("reason", SUSPECTS + ["transcript_truncated", "audio_unreadable"])
def test_any_gap_is_told_to_the_customer_and_is_never_safe(reason):   # 무엇이 원인이든 '끝난 분석'으로 보이지 않는다. 안내에 한도 이야기를 섞지 않는다
    rep, jr = _engine()
    rep["risk_scoring"].update(_gaps(reason))
    out = cr.build(dict(_job("j1", status="partial"), error="NATAM 일부 미검사: x"), rep, jr)
    assert out["status"] == "partial" and {out["axes"][a]["level"] for a in "AB"} == {None}
    assert [n["kind"] for n in out["undecided_notes"]] == ["speech"] and "한도" not in json.dumps(out, ensure_ascii=False)


@pytest.mark.parametrize("gap,want", [("transcript_truncated/cut", True), ("transcript_truncated/failed", True), (None, False), *((s, False) for s in SUSPECTS)])
def test_tier2_loss_with_a_risk_is_exempt_only_next_to_a_confirmed_gap(gap, want):   # PM 102차 3절 19항: 확정된 시스템 누락이 96차 6절(차감)보다 앞선다
    rep, jr = _engine(items={**dict.fromkeys(RISK_ITEMS, READ_SAFE), "A05": _item(level="ALERT")})
    rep["meta"].update(LOSS)
    rep["two_tier"] = {"adjudicated": [{"adjudication": "unverified"}]}
    rep["risk_scoring"].update(_gaps(gap) if gap else {}, evaluation_status="partial" if gap else "ok")
    job = dict(_job("j1", status="partial"), error=UNKNOWN_ERR)
    out = cr.build(job, rep, jr)
    assert cr.system_partial(job, out, jr, rep) is want and "ALERT" in {i["level"] for i in out["items"]}


def test_measured_silence_is_not_a_gap():
    """정상 무음은 내부 기록(meta)일 뿐이다 — 결과·한도·안내가 그 기록이 없을 때와 같다."""
    rep, jr = _engine()
    job = dict(_job("j1"), error=None)
    plain = cr.build(job, rep, jr)
    rep["meta"].update(transcript_silence=[[10.0, 200.0]], transcript_no_speech=[[10.0, None]], transcript_language="korean")
    out = cr.build(job, rep, jr)
    assert {k: v for k, v in out.items() if k != "generated_at"} == {k: v for k, v in plain.items() if k != "generated_at"}
    assert not cr.no_valid_judgment(job, out, rep) and not cr.system_partial(job, out, jr, rep)


LOSS = {"llm_result_unknown": [{"stage": "tier2", "reason": "UPSTREAM_ERROR"}]}
READ_SAFE = {**_item(), "checked_labels": ["A01L01"]}


@pytest.mark.parametrize("meta,error", [
    ({}, None), (LOSS, UNKNOWN_ERR), ({"llm_result_unknown": [{"stage": "risk"}]}, UNKNOWN_ERR), ({"llm_budget_exceeded": [{"stage": "refine"}]}, "LLM_BUDGET_EXCEEDED: x")],
    ids=["기록 없음", "Tier2 유실", "필수 유실", "예산"])
@pytest.mark.parametrize("base", [READ_SAFE, {**_item(), "checked_labels": []}, FAILED_ITEM, UNSURE_ITEM], ids=["본 SAFE", "안 본 SAFE", "판정 실패", "판정 불가"])
@pytest.mark.parametrize("one", [None, _item(level="ALERT"), FAILED_ITEM, UNSURE_ITEM], ids=["-", "+위험", "+실패", "+불가"])
@pytest.mark.parametrize("lost_copyright", [False, True])
def test_a_suspected_gap_never_changes_the_daily_limit_answer(meta, error, base, one, lost_copyright):
    """같은 작업에 의심 구간만 더해도 한도 답이 같다(세션 A 가 찾은 경우: Tier2 만 유실 + 위험 제공 = 차감이 면제로 바뀜)."""
    def exempt(gap):
        rep, jr = _engine(items={**dict.fromkeys(RISK_ITEMS, base), **({"A05": one} if one else {})}, requested=lost_copyright, cr_ok=not lost_copyright)
        jr.update(copyright_fail_reason="timeout" if lost_copyright else None)
        rep["meta"].update(meta)
        rep["two_tier"] = {"adjudicated": [{"adjudication": "unverified"}] if meta is LOSS else []}
        rep["risk_scoring"].update(gap, evaluation_status="partial" if gap or base in (FAILED_ITEM, UNSURE_ITEM) or one in (FAILED_ITEM, UNSURE_ITEM) else "ok")
        partial = bool(gap or error or base in (FAILED_ITEM, UNSURE_ITEM) or one in (FAILED_ITEM, UNSURE_ITEM) or lost_copyright)
        job = dict(_job("j1", status="partial" if partial else "ok", requested=lost_copyright), error=error or ("NATAM 일부 미검사: x" if partial else None))
        try:
            out = cr.build(job, rep, jr)
        except cr.NoJudgment:
            pytest.skip("전부 미판정은 failed 로 끝나 이 판단까지 오지 않는다")
        return cr.system_partial(job, out, jr, rep), cr.no_valid_judgment(job, out, rep)
    plain = exempt({})
    assert [exempt(_gaps(s)) for s in SUSPECTS] == [plain] * 3


# ── PM 102차 3절 7·9·10항: 엔진이 합친 히트에 원래 판정을 남기고, 같은 사건인지 모르면 사람 확인으로 돌린다 ─────────────────
def _merged_hit(level="DANGER", review=True, **extra):
    return dict(_hit("A05L01", "A05", 90.0 if level == "DANGER" else 60.0, level, 1.0, 9.0, review=review), **extra)


def test_original_judgments_kept_by_the_engine_never_reach_the_customer():
    one = {"segment_idx": 3, "segment_end_idx": 3, "start_sec": 1.0, "end_sec": 4.0, "evidence": "비밀-근거", "reason": "비밀-이유", "reason_internal": "비밀-내부", "score_note": "비밀-메모", "hit_grade": "indirect",
           "support_signal": "비밀-V07", "cm_llm": "CM5", "cm_evidence": "비밀-맥락", "cm_source": "llm", "m_factors": {"비밀-요건": True}, "quoted_speaker": "비밀-사람", "s": 0.8, "p": 0.6, "count": 7, "flags": ["비밀-표식"], "manual_review": True}
    plain, kept = (_summary(items={"A05": _item(level="DANGER")}, hits=[_merged_hit(**x)]) for x in ({}, {"merged": 2, "merged_from": [one, dict(one, count=1)], "reason_internal": "비밀-내부", "apart_count": 987654}))
    assert {**kept, "generated_at": 0} == {**plain, "generated_at": 0} and not any(x in json.dumps(kept, ensure_ascii=False) for x in ("비밀-", "987654", "apart_count"))


@pytest.mark.parametrize("level", ["ALERT", "DANGER"])
@pytest.mark.parametrize("review", [True, False])
def test_an_event_that_may_be_a_repeat_keeps_its_grade_and_asks_for_a_person(level, review):
    out = _summary(items={"A05": _item(level=level)}, hits=[_merged_hit(level, review, flags=["same_screen_merged", "danger_if_apart"])])
    assert (_item_of(out, "A05")["level"], out["axes"]["A"]["level"], out["hits"][0]["hit_level"]) == (level,) * 3
    assert out["hits"][0]["needs_review"] is _item_of(out, "A05")["needs_review"] is review and not any(x in json.dumps(out) for x in ("same_screen_merged", "danger_if_apart"))


# ── PM 102차 7절 C19·C20: 확정 전의 B06~B13 결과를 조용히 흘리지 않는다 ─────────────────
@pytest.mark.parametrize("extra", [["B06"], [f"B{n:02d}" for n in range(6, 14)]])
def test_items_outside_the_contract_are_refused_not_dropped(extra):
    rep, jr = _engine(items={c: _item() for c in extra})
    with pytest.raises(cr.ConversionError):
        cr.build(_job("j1"), rep, jr)


# ── PM 103차 2절: 화면을 일부만 봤으면 화면으로 보는 항목만 미판정 ─────────────────────────
NOT_READ = {"status": "partial", "reason": "screen_not_read", "unchecked": [{"start": 10.0, "end": 90.0}]}


def _half(levels=None, marked=True, cov=PART, error=None, meta=None, change=None, **extra):
    """A03·B02·C02 만 화면 라벨을 물은 결과. marked = 새 엔진(항목 표시 + UNKNOWN), 아니면 옛 엔진(SAFE 그대로). → (고객 결과, 작업, 리포트, 작업 결과)"""
    rep, jr = _engine(version="risk-labels/v2.4.2", requested=False, items={c: _item(level=lv) for c, lv in (levels or {}).items()},
                      hits=[_hit(c + "L01", c, {"CARE": 40, "ALERT": 60, "DANGER": 90}[lv], lv, 1.0, 2.0) for c, lv in (levels or {}).items()])
    sc, rep["rule_scan"] = rep["risk_scoring"], {"hit": False, "unchecked": []}
    rep["meta"].update({"screen_coverage": cov}, **(meta or {}))
    if {"stage": "tier2"} in (meta or {}).get("llm_result_unknown", []):   # 응답을 잃어 보류된 문장의 기록
        rep["two_tier"] = {"adjudicated": [{"adjudication": "unverified", "severity": "WARNING"}]}
    sc.update(visual={"status": "ok", **(change or {})}, scan_scope={"speech": SEEN, "frames": NOT_READ if marked else SEEN}, **extra)
    if sc["transcript_gaps"]:
        sc["axes"] = {x: {"transcript_gaps": True} for x in "ABC"}
    for c, v in sc["items"].items():
        v["checked_labels"], v["unchecked_labels"] = [c + "L01"] + [x for x in cr.REQUIRED_LABELS if x[:3] == c], []
        if c in ("A03", "B02", "C02"):
            v["checked_labels"].append({"A03": "A03L07", "B02": "B02L07", "C02": "C02L06"}[c])
            if marked and cov is not FULL:
                v.update(visual_unchecked={"reason": "screen_not_read", "labels": v["checked_labels"][-1:]}, **({} if v["level"] in cr.RISKY else {"level": "UNKNOWN"}))
    job = dict(_job("j1", requested=False), error=error, **({"status": "partial"} if error else {}))
    return cr.build(job, rep, jr), job, rep, jr


@pytest.mark.parametrize("marked", [True, False], ids=["새 엔진", "표시 없는 옛 결과"])
def test_a_partly_seen_screen_leaves_only_screen_items_undecided(marked):
    out, code = _half(marked=marked)[0], {v: k for k, v in cr.ITEM_ID.items()}
    by = {code[i["item_id"]]: i for i in out["items"]}
    assert {c for c, i in by.items() if i["check_status"] == "undetermined"} == {"A03", "B02", "C02"}
    assert all((by[c]["level"], by[c]["check_reason"], by[c]["needs_review"]) == (None, "visual_incomplete", True) for c in ("A03", "B02", "C02"))
    assert all(by[c]["level"] == "SAFE" for c in by if c not in ("A03", "B02", "C02", "B03"))   # 말·자막으로 끝낸 항목은 그대로
    assert out["status"] == "partial" and all(out["axes"][a]["level"] is None and out["axes"][a]["check_status"] == "incomplete" for a in "AB")
    assert (out["check_summary"]["scope"], out["check_summary"]["all_checked"]) == ("partial", False)
    assert {code[s["item_id"]] for s in out["check_summary"]["item_scopes"] if s["scope"] == "undecided"} == set()   # 판단을 못 한 것이 아니라 일부를 못 본 것
    assert "screen_not_read" not in json.dumps(out)


@pytest.mark.parametrize("marked", [True, False])
@pytest.mark.parametrize("level", ["CARE", "ALERT", "DANGER"])
def test_a_confirmed_risk_survives_a_partly_seen_screen(level, marked):
    out = _half({"A03": level, "A04": "CARE"}, marked)[0]
    item = next(i for i in out["items"] if i["item_id"] == cr.ITEM_ID["A03"])
    assert (item["level"], item["check_status"]) == (level, "undetermined") and out["axes"]["A"]["level"] == level
    assert out["axes"]["A"]["check_status"] == "incomplete" and out["axes"]["B"]["level"] is None and len(out["hits"]) == 2


def test_a_fully_seen_screen_is_unchanged():
    out = _half(marked=False, cov=FULL)[0]
    assert out["status"] == "ok" and [out["axes"][a]["level"] for a in "AB"] == ["SAFE", "SAFE"] and out["check_summary"]["scope"] == "complete"


@pytest.mark.parametrize("status,reason", [("ok", "evaluation_failed"), ("ok", "no_frames"), ("failed", "screen_not_read"), ("ok", None)])
def test_a_mark_that_does_not_match_the_screen_record_is_refused(status, reason):
    _, job, rep, jr = _half()
    rep["risk_scoring"]["visual"]["status"] = status
    rep["risk_scoring"]["items"]["A03"]["visual_unchecked"]["reason"] = reason
    with pytest.raises(cr.ConversionError):
        cr.build(job, rep, jr)


def test_unknown_without_a_screen_mark_is_still_refused():
    _, job, rep, jr = _half()
    rep["risk_scoring"]["items"]["A05"]["level"] = "UNKNOWN"
    with pytest.raises(cr.ConversionError):
        cr.build(job, rep, jr)


@pytest.mark.parametrize("error", ["까닭을 모르는 미완료", "NATAM 일부 미검사: 판정 불가 항목 있음", "LLM_RESULT_UNKNOWN: x"])
def test_an_unseen_part_does_not_explain_another_gap(error):
    """표시 없는 옛 결과: 까닭을 모르는 미완료가 있으면 화면을 다 본 결과처럼 모든 SAFE 를 거둔다."""
    whole, half = (_half(marked=False, cov=c, error=error)[0] for c in (FULL, PART))
    assert not any(i["level"] == "SAFE" for o in (whole, half) for i in o["items"])
    assert [o["axes"][a]["level"] for o in (whole, half) for a in "AB"] == [None] * 4


def test_a_reference_only_gap_keeps_the_spoken_items_when_the_screen_was_partly_seen():
    _, job, rep, jr = _half(marked=False, error="PARTIAL_RECORD_ONLY: C01")
    rep["risk_scoring"]["items"]["C01"].update(status="UNCERTAIN", level="UNKNOWN")
    out = cr.build(job, rep, jr)
    assert _by(out, "A04")["level"] == "SAFE" and _by(out, "A03")["level"] is None and _by(out, "C01")["level"] is None


@pytest.mark.parametrize("code, label", [("B04", "G16L04"), ("C01", "G18L02"), ("B02", "G19L02"), ("B05", "G20L02")])
def test_a_genre_screen_label_counts_without_the_engine_mark(code, label):
    rep = {"meta": {"screen_coverage": PART}, "risk_scoring": {"visual": {"status": "ok"}, "scan_scope": {"frames": SEEN}, "items": {code: {"checked_labels": [label]}, "A04": {"checked_labels": ["A04L01"]}}}}
    assert cr._half_seen(rep) == {code}


LOST = {"llm_result_unknown": [{"stage": "tier2"}]}


@pytest.mark.parametrize("levels", [{}, {"A03": "ALERT"}, {"A04": "ALERT"}])
@pytest.mark.parametrize("error", [None, "NATAM 일부 미검사: 판정 불가 항목 있음", "LLM_RESULT_UNKNOWN: x", "LLM_BUDGET_EXCEEDED: x"])
@pytest.mark.parametrize("meta", [{}, LOST, {"llm_result_unknown": [{"stage": "risk"}]}])
@pytest.mark.parametrize("change", [{}, {"uncertain": [{"item": "A03"}]}, {"uncertain": [{"item": None}]}])
@pytest.mark.parametrize("gaps", [[], [{"start": 1, "end": 2, "reason": "transcript_truncated", "cause": "cut"}], [{"start": 1, "end": 2, "reason": "transcript_skipped"}]])
def test_a_partly_seen_screen_never_changes_the_daily_limit(levels, error, meta, change, gaps):
    """화면을 다 본 같은 결과와 차감·면제가 같다(PM 103차: 한도 정책은 바꾸지 않음)."""
    def exempt(cov, marked):
        out, job, rep, jr = _half(levels, marked, cov, error, meta, change, transcript_gaps=gaps)
        return cr.system_partial(job, out, jr, rep) or cr.no_valid_judgment(job, out, rep)
    assert exempt(PART, True) == exempt(PART, False) == exempt(FULL, False)


# ── PM 104차 1항: 기록용 C 항목의 보류는 A·B 판정을 거두지 않는다 ─────────────────────────
C_GAP = {"보류": dict(status="CHECKED", level="UNKNOWN", hold_count=1), "판정 불가": dict(status="UNCERTAIN", level="UNKNOWN")}


def _c_gap(kind, cov=FULL, marked=False, levels=None, meta=None, ab=None):
    """kind 만큼 C01 을 미완료로 만든 결과. 작업 문구는 워커와 같게. → (고객 결과, 한도 면제)"""
    _, job, rep, jr = _half(levels, marked, cov, None, meta)
    sc, items = rep["risk_scoring"], rep["risk_scoring"]["items"]
    if kind:
        items["C01"].update(C_GAP[kind])
    if ab:
        items["A04"].update(C_GAP[ab])
    left = {a: any(cr.ITEMS[c][0] == a and v["level"] == "UNKNOWN" for c, v in items.items()) for a in "ABC"}
    sc["axes"] = {a: {"incomplete": x} for a, x in left.items()}
    sc["evaluation_status"] = "partial" if left["A"] or left["B"] or kind == "판정 불가" else "ok"
    err = ("LLM_RESULT_UNKNOWN: x" if meta else None if sc["evaluation_status"] == "ok" else
           "NATAM 일부 미검사: 판정 불가 항목 있음" if left["A"] or left["B"] else "PARTIAL_RECORD_ONLY: C01")
    job.update(error=err, status="partial" if err else "ok")
    before = json.dumps(rep, sort_keys=True)
    out = cr.build(job, rep, jr)
    assert json.dumps(rep, sort_keys=True) == before   # 저장된 원본은 바꾸지 않는다
    return out, cr.system_partial(job, out, jr, rep) or cr.no_valid_judgment(job, out, rep)


@pytest.mark.parametrize("kind", C_GAP)
@pytest.mark.parametrize("cov,marked", [(FULL, False), (PART, False), (PART, True)], ids=["화면 전부", "화면 일부(옛 결과)", "화면 일부"])
@pytest.mark.parametrize("levels", [{}, {"A05": "ALERT"}, {"B01": "CARE"}, {"A03": "DANGER"}])
@pytest.mark.parametrize("meta", [{}, LOST])
@pytest.mark.parametrize("ab", [None, "보류", "판정 불가"])
def test_a_held_reference_item_never_changes_the_final_axes(kind, cov, marked, levels, meta, ab):
    (alone, _), (out, _) = (_c_gap(k, cov, marked, levels, meta, ab) for k in (None, kind))
    ab_items = lambda o: [i for i in o["items"] if i["axis"] in cr.AXIS_NAME]
    assert (ab_items(out), out["axes"]) == (ab_items(alone), alone["axes"])
    assert _by(out, "C01")["level"] is None and _by(out, "C01")["needs_review"] is True
    assert out["status"] == "partial" and out["check_summary"]["all_checked"] is False and out["check_summary"]["scope"] != "complete"


def test_a_held_reference_item_is_reported_as_a_reference_gap():
    out, exempt = _c_gap("보류")
    assert (out["error"]["code"], exempt) == ("REFERENCE_INCOMPLETE", False)
    assert [out["axes"][a]["level"] for a in "AB"] == ["SAFE", "SAFE"]


@pytest.mark.parametrize("levels,want", [({}, True), ({"A05": "ALERT"}, False)])
def test_a_tier2_loss_next_to_an_undecided_reference_item(levels, want):
    """위험을 준 결과는 차감, SAFE 만 있으면 면제 그대로(PM 106차 3항 — 105차까지는 둘 다 면제였다)."""
    assert _c_gap("판정 불가", levels=levels, meta=LOST)[1] is want


@pytest.mark.parametrize("axes", [{}, None, {"A": {"incomplete": False}}, {"A": {"incomplete": False}, "B": {"incomplete": True}}])
def test_without_the_engine_saying_the_final_axes_are_done_nothing_is_restored(axes):
    _, job, rep, jr = _half(marked=False, cov=FULL, error="LLM_RESULT_UNKNOWN: x", meta=LOST)
    rep["risk_scoring"].update(evaluation_status="partial", axes=axes)
    rep["risk_scoring"]["items"]["C01"].update(C_GAP["판정 불가"])
    out = cr.build(job, rep, jr)
    assert not any(i["level"] == "SAFE" for i in out["items"]) and out["axes"]["A"]["level"] is None


def test_an_old_result_whose_hit_is_now_held_keeps_the_other_items_next_to_a_reference_gap():
    """옛 엔진이 확정으로 낸 근거 없는 히트(여기서 보류로 읽음) + Tier2 유실: C01 의 판정 불가가 겹쳐도 A·B 는 같다."""
    got = []
    for gap in ({}, C_GAP["판정 불가"]):
        _, job, rep, jr = _half({"A04": "ALERT"}, False, FULL, "LLM_RESULT_UNKNOWN: x", LOST)
        sc = rep["risk_scoring"]
        sc["hits"][0].update(status="hit", score_note="", evidence="자막에 없는 말", flags=["evidence_not_in_transcript"])
        sc["items"]["C01"].update(gap)
        sc.update(evaluation_status="partial" if gap else "ok", axes={a: {"incomplete": a == "C" and bool(gap)} for a in "ABC"})
        got.append(cr.build(job, rep, jr))
    assert _by(got[0], "A04")["check_status"] == "pending_review" and got[0]["axes"] == got[1]["axes"]
    assert got[0]["axes"]["B"]["level"] is None and [i for i in got[0]["items"] if i["axis"] != "C"] == [i for i in got[1]["items"] if i["axis"] != "C"]


def _no_safe(out):
    return not any(i["level"] == "SAFE" for i in out["items"] if i["axis"] in "AB" and i["item_id"] != cr.ITEM_ID["B03"]) and not any(a["level"] for a in out["axes"].values())


# ── PM 105차 3항: A·B 항목 하나가 판정 불가여도 Tier2 유실이 나머지 항목의 판정을 거두지 않는다 ─────────────
def _ab_gap(kind, meta, levels=None, items=("A04",), cov=FULL, marked=False, axes=None, gaps=()):
    """items 를 kind 만큼 미완료로 만든 결과. meta 가 있으면 Tier2 유실이 겹친다. → (고객 결과, 한도 면제)"""
    _, job, rep, jr = _half(levels, marked, cov, None, meta, **({"transcript_gaps": list(gaps)} if gaps else {}))
    sc = rep["risk_scoring"]
    for c in items:
        sc["items"][c].update(C_GAP[kind])
    left = {a: sorted(c for c, v in sc["items"].items() if cr.ITEMS[c][0] == a and v["level"] == "UNKNOWN") for a in "ABC"}
    sc["axes"] = axes or {a: {"incomplete": bool(x), "incomplete_items": x} for a, x in left.items()}
    sc["evaluation_status"] = "partial"
    job.update(error="LLM_RESULT_UNKNOWN: x" if meta else "NATAM 일부 미검사: 판정 불가 항목 있음", status="partial")
    before = json.dumps(rep, sort_keys=True)
    out = cr.build(job, rep, jr)
    assert json.dumps(rep, sort_keys=True) == before
    return out, cr.system_partial(job, out, jr, rep) or cr.no_valid_judgment(job, out, rep)


@pytest.mark.parametrize("kind", C_GAP)
@pytest.mark.parametrize("items", [("A04",), ("B02",), ("A04", "B02"), ("A04", "C01")], ids="·".join)
@pytest.mark.parametrize("levels", [{}, {"A05": "ALERT"}, {"B01": "CARE"}])
@pytest.mark.parametrize("cov,marked", [(FULL, False), (PART, False), (PART, True)], ids=["화면 전부", "화면 일부(옛 결과)", "화면 일부"])
def test_a_tier2_loss_keeps_the_finished_items_next_to_an_undecided_one(kind, items, levels, cov, marked):
    (alone, _), (out, exempt) = (_ab_gap(kind, m, levels, items, cov, marked) for m in ({}, LOST))
    if levels:
        assert out["items"] == alone["items"] and out["axes"] == alone["axes"] and any(i["level"] == "SAFE" for i in out["items"])
    else:   # 유효한 위험이 없으면 Tier2 가 필수다 — 마친 항목도 SAFE 로 확정하지 않는다(PM12300 6절)
        assert _no_safe(out)
    assert all(_by(out, c)["level"] is None for c in items)
    assert out["status"] == "partial" and out["check_summary"]["all_checked"] is False
    assert exempt is True   # 고치기 전과 같다


@pytest.mark.parametrize("axes", [
    {"A": {"incomplete": True}, "B": {"incomplete": False}},                                          # 어느 항목인지 적지 않음
    {"A": {"incomplete": True, "incomplete_items": []}, "B": {"incomplete": False}},
    {"A": {"incomplete": True, "incomplete_items": ["A04", "A05"]}, "B": {"incomplete": False}},      # 고객 결과가 판정 불가로 두지 않은 항목을 가리킴
    {"A": {"incomplete": True, "incomplete_items": ["A04"]}, "B": {"incomplete": True, "incomplete_items": []}},
    {"A": {"incomplete": True, "incomplete_items": ["A04"]}},
])
def test_an_unexplained_gap_next_to_a_tier2_loss_still_withdraws_every_safe(axes):
    out, _ = _ab_gap("판정 불가", LOST, {"A06": "ALERT"}, axes=axes)
    assert not any(i["level"] == "SAFE" for i in out["items"] if i["item_id"] != cr.ITEM_ID["B03"])


@pytest.mark.parametrize("levels,want", [({}, True), ({"A05": "ALERT"}, True)])
def test_a_partly_seen_screen_next_to_a_tier2_loss_keeps_the_old_quota_answer(levels, want):
    """엔진이 화면 일부 미검사로 partial 이라 적은 결과 + Tier2 유실 + 위험: 등급은 되살아나도 면제는 그대로."""
    assert _ab_gap("보류", LOST, levels, items=(), cov=PART, marked=True)[1] is want


# ── PM 105차 4항: 전사 누락으로 엔진이 SAFE 를 거둔 항목(level UNKNOWN + judged_level SAFE) ───────────────
@pytest.mark.parametrize("hold", [0, 1])
@pytest.mark.parametrize("reason", ["transcript_truncated", "transcript_skipped", "audio_unreadable"])
@pytest.mark.parametrize("meta", [{}, LOST])
@pytest.mark.parametrize("levels", [{}, {"A05": "ALERT"}])
def test_the_withdrawn_safe_of_a_transcript_gap_reads_like_the_old_form(hold, reason, meta, levels):
    got = []
    for new in (False, True):
        _, job, rep, jr = _half(levels, False, FULL, "LLM_RESULT_UNKNOWN: x" if meta else "NATAM 일부 미검사: x", meta,
                                transcript_gaps=[{"start": 1, "end": 60, "reason": reason}])
        sc = rep["risk_scoring"]
        sc["items"]["A04"]["hold_count"] = hold
        for c, v in sc["items"].items():
            if new and c != "B03" and v["status"] == "CHECKED" and v["level"] == "SAFE":
                v.update(level="UNKNOWN", judged_level="SAFE")
        out = cr.build(job, rep, jr)
        got.append((out, cr.system_partial(job, out, jr, rep), cr.no_valid_judgment(job, out, rep)))
    assert got[0] == got[1]
    assert _by(got[1][0], "A04")["check_reason"] == "transcript_incomplete" and _by(got[1][0], "A04")["level"] is None


def test_a_withdrawn_safe_without_a_transcript_gap_is_refused():
    _, job, rep, jr = _half(marked=False, cov=FULL)
    rep["risk_scoring"]["items"]["A04"].update(level="UNKNOWN", judged_level="SAFE")
    with pytest.raises(cr.ConversionError):
        cr.build(job, rep, jr)


# ── PM 105차 5항: 파일 손상만으로는 한도를 면제하지 않는다 ────────────────────────────────
CUT = {"start": 40, "end": None, "reason": "audio_unreadable", "cause": "file_cut"}
KNOWN = {"start": 40, "end": 60, "reason": "audio_unreadable"}


@pytest.mark.parametrize("gaps,levels,meta,want", [
    ([], {"A05": "ALERT"}, LOST, False), ([CUT], {"A05": "ALERT"}, LOST, False),            # Tier2 만 유실 + 위험 = 차감. 파일이 끊긴 것은 더하지도 빼지도 않는다
    ([KNOWN], {"A05": "ALERT"}, LOST, True), ([CUT, KNOWN], {"A05": "ALERT"}, LOST, True),  # 실제로 빠진 말이 확인되면 기존 면제
    ([], {}, LOST, True), ([CUT], {}, LOST, True),                                          # 위험 없이 응답만 유실 = 기존 면제
    ([CUT], {}, {}, False), ([CUT], {"A05": "ALERT"}, {}, False), ([KNOWN], {}, {}, False), # 파일 쪽 까닭뿐이면 차감
])
def test_a_cut_file_alone_never_exempts(gaps, levels, meta, want):
    out, job, rep, jr = _half(levels, False, FULL, "LLM_RESULT_UNKNOWN: x" if meta else "NATAM 일부 미검사: x" if gaps else None, meta, transcript_gaps=gaps)
    for c, v in rep["risk_scoring"]["items"].items():
        if gaps and c != "B03" and v["level"] == "SAFE":
            v.update(level="UNKNOWN", judged_level="SAFE")
    rep["risk_scoring"]["evaluation_status"] = "partial" if gaps else "ok"
    out = cr.build(job, rep, jr)
    assert (cr.system_partial(job, out, jr, rep) or cr.no_valid_judgment(job, out, rep)) is want
    assert not gaps or not any(i["level"] == "SAFE" for i in out["items"] if i["item_id"] != cr.ITEM_ID["B03"])


# ── PM 106차 1·3항: 마친 축의 판정을 남기고, 기록용 C 만 겹친 Tier2 유실은 차감한다 ──────────────────
AXES_OK = {"A": {"incomplete": False, "incomplete_items": []}, "B": {"incomplete": False, "incomplete_items": []}, "C": {"incomplete": True, "incomplete_items": ["C01"]}}


@pytest.mark.parametrize("change,want", [
    ({}, False),
    (dict(cov=PART, marked=True), True), (dict(cov=PART), True),            # 화면 일부를 실제로 못 봄(새 엔진, 표시 없는 옛 결과) = 면제 유지
    (dict(items=("C01", "A04")), True),                                     # 필수 항목도 못 끝냄
    (dict(axes={**AXES_OK, "B": {}}), True), (dict(axes={"C": AXES_OK["C"]}), True),   # 필수 검사를 마쳤는지 모름 = 차감으로 넓히지 않는다
    (dict(gaps=[KNOWN]), True),                                             # 빠진 말이 확인됨
])
def test_only_a_reference_gap_beside_a_tier2_loss_is_charged(change, want):
    kw = {"items": ("C01",), **change}
    if "gaps" in kw:
        kw["axes"] = {a: {"incomplete": True, "incomplete_items": ["C01"] if a == "C" else [], "transcript_gaps": True} for a in "ABC"}
    out, exempt = _ab_gap("판정 불가", LOST, {"A05": "ALERT"}, **kw)
    assert exempt is want and next(i for i in out["items"] if i["item_id"] == cr.ITEM_ID["A05"])["level"] == "ALERT"


def _axis_down(axis, change=None, levels=None):
    """축 하나가 통째로 실패했고 Tier2 응답도 잃은 결과."""
    down = [c for c in cr.ITEMS if cr.ITEMS[c][0] == axis and c != "B03"]
    _, job, rep, jr = _half(levels, False, FULL, None, LOST)
    sc = rep["risk_scoring"]
    for c in down:
        sc["items"][c].update(FAILED_ITEM)
    sc["axes"] = {a: {"incomplete": a == axis, "incomplete_items": down if a == axis else []} for a in "ABC"}
    sc["evaluation_status"] = "partial"
    rep["meta"].update({"natam_failed_axes": [axis], **(change or {})})
    job.update(error="LLM_RESULT_UNKNOWN: x", status="partial")
    out = cr.build(job, rep, jr)
    return {k: next(i for i in out["items"] if i["item_id"] == v) for k, v in cr.ITEM_ID.items()}, out, cr.system_partial(job, out, jr, rep)


@pytest.mark.parametrize("axis,exempt", [("A", True), ("B", True), ("C", False)])
def test_a_failed_axis_beside_a_tier2_loss_leaves_the_finished_axes(axis, exempt):
    risk = "B01" if axis == "A" else "A05"
    by, out, got = _axis_down(axis, levels={risk: "ALERT"})
    assert all(i["level"] is None and i["check_status"] in cr.INCOMPLETE for c, i in by.items() if c[0] == axis and c != "B03")
    assert all(i["level"] == ("ALERT" if c == risk else "SAFE") for c, i in by.items() if c[0] in "AB" and c[0] != axis and c != "B03")
    assert out["status"] == "partial" and not out["check_summary"]["all_checked"] and got is exempt


@pytest.mark.parametrize("change", [{"natam_failed_axes": []}, {"natam_failed_axes": ["C"]}, {"natam_failed_axes": None},
                                    {"llm_result_unknown": [{"stage": "tier2"}, {"stage": "refine"}]}, {"llm_result_unknown": [{"stage": "tier2"}, {"stage": "risk"}]}])
def test_a_failed_axis_without_a_matching_record_still_hides_everything(change):
    by, _, exempt = _axis_down("B", change, levels={"A04": "CARE"})   # 위험이 없으면 Tier2 유실만으로 SAFE 를 거둔다(PM12300 6절)
    risk_lost = {"stage": "risk"} in change.get("llm_result_unknown", [])   # 판정 단계의 유실은 사유가 붙은 항목까지만 영향을 준다(기존 규칙)
    assert exempt and ((by["A05"]["level"] == "SAFE") is risk_lost)


# ── PM 108차: 기록용 C축의 답만 잃은 결과의 한도 ─────────────────────────────────────
C_LOST, T2_LOST = {"stage": "risk", "reason": "CLIENT_TIMEOUT", "axis": "C"}, {"stage": "tier2"}


def _c_lost(levels, events, change=None):
    """C축 호출이 응답 유실로 통째 실패한 결과(엔진 9bbf79b 의 모양). → 한도 면제 여부"""
    _, job, rep, jr = _half(levels, False, FULL, "LLM_RESULT_UNKNOWN: x", {"llm_result_unknown": events, "natam_failed_axes": ["C"]})
    sc, down = rep["risk_scoring"], [c for c in cr.ITEMS if cr.ITEMS[c][0] == "C"]
    for c in down:
        sc["items"][c].update(status="NOT_CHECKED", status_reason="evaluation_failed", level="UNKNOWN", checked_labels=[])
    sc.update(evaluation_status="partial", axes={a: {"incomplete": a == "C", "incomplete_items": down if a == "C" else []} for a in "ABC"})
    (change or (lambda *_: None))(sc, job, jr, rep)
    out = cr.build(job, rep, jr)
    assert out["status"] == "partial" and not any(i["level"] for i in out["items"] if i["axis"] == "C")
    return cr.system_partial(job, out, jr, rep) or cr.no_valid_judgment(job, out, rep)


@pytest.mark.parametrize("events,exempt", [
    ([C_LOST], False), ([C_LOST, C_LOST], False),
    ([{**C_LOST, "axis": "A"}], True), ([{**C_LOST, "axis": "visual"}], True), ([{**C_LOST, "axis": "c"}], True), ([{**C_LOST, "axis": ["C"]}], True),
    ([{"stage": "risk"}], True), ([C_LOST, {"stage": "risk"}], True), ([C_LOST, {**C_LOST, "axis": "B"}], True),
    ([C_LOST, {"stage": "genre"}], True), ([{**C_LOST, "stage": "transcribe"}], True)])
def test_losing_only_the_reference_axis_is_charged_with_or_without_a_risk(events, exempt):
    """PM12100 4.1절: 필수 A·B 를 마쳤고 기록용 C 만 잃었으면 위험이 없어도 차감. 어느 축인지 모르거나 다른 것도 잃었으면 면제 그대로."""
    assert _c_lost({"A05": "ALERT"}, events) is exempt and _c_lost({}, events) is exempt


def test_losing_the_reference_axis_and_tier2_is_charged_only_with_a_risk():
    """Tier2 까지 잃은 것은 C 만 잃은 것이 아니다 — C 가 없을 때와 같게 위험을 줬을 때만 차감한다(PM 96·106차)."""
    def held(sc, job, jr, rep):
        rep["two_tier"] = {"adjudicated": [{"adjudication": "unverified"}]}
    assert [_c_lost(lv, [C_LOST, T2_LOST], held) for lv in ({"A05": "ALERT"}, {})] == [False, True]


@pytest.mark.parametrize("change", [
    lambda sc, job, jr, rep: sc["axes"]["B"].update(incomplete=True),
    lambda sc, job, jr, rep: sc.pop("axes"),
    lambda sc, job, jr, rep: rep["meta"].update(screen_coverage=PART),
    lambda sc, job, jr, rep: sc.update(transcript_gaps=[KNOWN], axes={a: {**v, "incomplete": True, "transcript_gaps": True} for a, v in sc["axes"].items()}),
    lambda sc, job, jr, rep: sc["items"]["A04"].update(status="UNCERTAIN", level="UNKNOWN"),
], ids=["B 미완료", "축 기록 없음", "화면 일부", "전사 누락", "A 항목 판정 불가"])
def test_losing_the_reference_axis_next_to_a_required_gap_stays_exempt(change):
    assert _c_lost({"A05": "ALERT"}, [C_LOST], change) is True


def test_losing_the_reference_axis_with_a_system_copyright_failure_stays_exempt():
    def no_copyright(sc, job, jr, rep):
        job["include_copyright"] = True
        jr.update({k: v for k, v in _engine(cr_ok=False)[1].items() if k.startswith("copyright")}, copyright_fail_reason="timeout")
        rep["copyright"] = {"status": "failed"}
        sc["items"]["B03"].update(status="NOT_CHECKED", status_reason="copyright_failed", level="UNKNOWN")
    assert _c_lost({"A05": "ALERT"}, [C_LOST], no_copyright) is True


# ── PM 113차 3절: 보조 신호 없는 간접 신호만 남은 항목 ─────────────────────────────────
def _withhold(rep, codes):
    """엔진이 SAFE 표시를 거둔 모양으로 바꾼다: 등급 없음 + 보류 수 + judged_level, 축과 결과는 미완료."""
    sc = rep["risk_scoring"]
    axes = sc["axes"] = {a: {"incomplete": False, "incomplete_items": [], **(sc.get("axes") or {}).get(a, {})} for a in "ABC"}
    for c in codes:
        assert sc["items"][c]["status"] == "CHECKED" and sc["items"][c]["level"] in ("SAFE", "UNKNOWN")
        sc["items"][c].update(level="UNKNOWN", judged_level="SAFE", hold_count=1)
        axes[c[0]] = {**axes[c[0]], "incomplete": True, "incomplete_items": sorted({*axes[c[0]]["incomplete_items"], c})}
    if any(c[0] in "AB" for c in codes):
        sc["evaluation_status"] = "partial"


def _screen_part(sc, job, jr, rep):
    rep["meta"].update(screen_coverage=PART)


def _speech_part(sc, job, jr, rep, gap=KNOWN):
    sc.update(transcript_gaps=[gap], axes={a: {**v, "incomplete": True, "transcript_gaps": True} for a, v in sc["axes"].items()})
    for c, v in sc["items"].items():
        if v["status"] == "CHECKED" and v["level"] == "SAFE" and c != "B03":
            v.update(level="UNKNOWN", judged_level="SAFE")


def _speech_doubt(*a):
    _speech_part(*a, gap={**KNOWN, "reason": "transcript_skipped"})


@pytest.mark.parametrize("codes", [("A02",), ("B01",), ("A02", "B01"), ("A03",)])
@pytest.mark.parametrize("change", [None, _screen_part, _speech_part, _speech_doubt], ids=["누락 없음", "화면 일부", "전사 누락", "누락 의심"])
@pytest.mark.parametrize("levels", [{"A05": "ALERT"}, {}], ids=["위험 있음", "위험 없음"])
@pytest.mark.parametrize("events,c_down", [([T2_LOST], False), ([C_LOST], True), ([C_LOST, T2_LOST], True), ([{**C_LOST, "stage": "refine"}], False), ([], False)])
def test_withholding_safe_for_a_lone_signal_never_changes_the_quota(codes, change, levels, events, c_down):
    def exempt(withheld):
        _, job, rep, jr = _half(levels, False, FULL, "LLM_RESULT_UNKNOWN: x" if events else None, {"llm_result_unknown": events} if events else None)
        sc, down = rep["risk_scoring"], [c for c in cr.ITEMS if c[0] == "C"] if c_down else []
        for c in down:
            sc["items"][c].update(status="NOT_CHECKED", status_reason="evaluation_failed", level="UNKNOWN", checked_labels=[])
        sc.update(evaluation_status="partial" if down or change else "ok", failed_axes=["C"] if down else [],
                  axes={a: {"incomplete": bool(down) and a == "C", "incomplete_items": down if a == "C" else []} for a in "ABC"})
        if down:
            rep["meta"]["natam_failed_axes"] = ["C"]
        if change:
            change(sc, job, jr, rep)
        if withheld:
            _withhold(rep, codes)
        if sc["evaluation_status"] != "ok" and job["status"] == "ok":
            job.update(status="partial", error="NATAM 일부 미검사: 판정 불가 항목 있음 — SAFE 로 읽지 말 것")
        out = cr.build(job, rep, jr)
        if withheld:
            assert out["status"] == "partial" and all(i["level"] is None for i in out["items"] if i["item_id"] in {cr.ITEM_ID[c] for c in codes})
            assert all(out["axes"][c[0]]["level"] != "SAFE" for c in codes)
        return cr.system_partial(job, out, jr, rep) or cr.no_valid_judgment(job, out, rep)
    assert exempt(True) is exempt(False)


def test_a_signal_the_model_itself_held_keeps_the_old_quota_rule():
    """judged_level 이 없는 보류(모델이 판정을 미룸)는 전처럼 미완료다."""
    _, job, rep, jr = _half({"A05": "ALERT"}, False, FULL, "LLM_RESULT_UNKNOWN: x", {"llm_result_unknown": [T2_LOST]})
    _withhold(rep, ["A02"])
    assert cr.system_partial(job, cr.build(job, rep, jr), jr, rep) is False
    del rep["risk_scoring"]["items"]["A02"]["judged_level"]
    assert cr.system_partial(job, cr.build(job, rep, jr), jr, rep) is True


@pytest.mark.parametrize("mark,kinds", [({"unsettled": True, "screen": False}, ["speech"]), ({"unsettled": True, "screen": True}, ["screen"]), ({}, []), ({"unsettled": "예"}, [])])
def test_a_lone_signal_is_announced_like_the_report_does(mark, kinds):
    _, job, rep, jr = _half({}, False, FULL)
    _withhold(rep, ["A02"])
    rep["risk_scoring"]["rejected_hits"] = [{"reason": "indirect_without_support", "raw": {"label": "A02L01"}, **mark}]
    out = cr.build(job, rep, jr)
    assert [n["kind"] for n in out.get("undecided_notes", [])] == kinds and "A02L01" not in json.dumps(out, ensure_ascii=False)


@pytest.mark.parametrize("events", [[T2_LOST], [C_LOST], [C_LOST, T2_LOST]])
def test_a_lone_signal_does_not_hide_that_the_screen_was_undecided(events):
    """화면 모델이 판정 불가로 답한 항목은 미확정 신호가 겹쳐도 미완료다 — 유실이 있으면 면제 그대로(PM 114차)."""
    def exempt(lone):
        _, job, rep, jr = _half({"A05": "ALERT"}, False, FULL, "LLM_RESULT_UNKNOWN: x", {"llm_result_unknown": events}, {"uncertain": [{"item": "A02", "reason": "흐림"}]})
        if C_LOST in events:
            sc, down = rep["risk_scoring"], [c for c in cr.ITEMS if c[0] == "C"]
            for c in down:
                sc["items"][c].update(status="NOT_CHECKED", status_reason="evaluation_failed", level="UNKNOWN", checked_labels=[])
            rep["meta"]["natam_failed_axes"] = ["C"]
            sc.update(evaluation_status="partial", failed_axes=["C"], axes={a: {"incomplete": a == "C", "incomplete_items": down if a == "C" else []} for a in "ABC"})
        if lone:
            _withhold(rep, ["A02"])
        out = cr.build(job, rep, jr)
        assert next(i for i in out["items"] if i["item_id"] == cr.ITEM_ID["A02"])["level"] is None
        return cr.system_partial(job, out, jr, rep) or cr.no_valid_judgment(job, out, rep)
    assert exempt(True) is exempt(False) is True


# ── PM11600 4절: 화면 판정을 끈 작업 ─────────────────────────────────────────────
def _turn_screen_off(rep, new=True):
    """엔진이 화면 판정을 껐을 때의 모양. new = 화면을 봐야 하는 항목의 SAFE 를 거두는 판, 아니면 SAFE 로 두던 옛 판."""
    sc = rep["risk_scoring"]
    sc.pop("visual", None)
    rep["meta"]["screen_coverage"] = {"scope": "none", "max_gap_sec": None, "last_checked_sec": None}
    sc["scan_scope"] = {**(sc.get("scan_scope") or {}), "frames": {"status": "not_checked", "reason": "engine_does_not_read"}}
    axes = sc["axes"] = {a: {"incomplete": False, "incomplete_items": [], **(sc.get("axes") or {}).get(a, {})} for a in "ABC"}
    off = {c for c in {x[:3] for x in cr.SCREEN_LABELS} & set(cr.ITEMS) if sc["items"][c]["status"] == "CHECKED" and c != "B03"}
    for c in off:
        v = sc["items"][c]
        v["unchecked_labels"] = [x for x in cr.SCREEN_LABELS if x[:3] == c]
        if new and v["level"] == "SAFE":
            v["level"] = "UNKNOWN"
            axes[c[0]] = {**axes[c[0]], "incomplete": True, "incomplete_items": sorted({*axes[c[0]]["incomplete_items"], c})}
    if new:
        sc["evaluation_status"] = "partial"
    return off


@pytest.mark.parametrize("levels", [{}, {"A02": "ALERT"}, {"A05": "ALERT"}], ids=["위험 없음", "화면 항목의 위험", "말로만 보는 항목의 위험"])
@pytest.mark.parametrize("events", [[], [T2_LOST], [{**C_LOST, "stage": "refine"}]], ids=["유실 없음", "Tier2 유실", "교정 유실"])
def test_an_unwatched_screen_is_never_safe_and_never_changes_the_quota(levels, events):
    def run(new):
        _, job, rep, jr = _half(levels, False, FULL, "LLM_RESULT_UNKNOWN: x" if events else None, {"llm_result_unknown": events} if events else None)
        off = _turn_screen_off(rep, new)
        if new and job["status"] == "ok":
            job.update(status="partial", error="NATAM 일부 미검사: 판정 불가 항목 있음 — SAFE 로 읽지 말 것")
        out = cr.build(job, rep, jr)
        return off, out, cr.system_partial(job, out, jr, rep) or cr.no_valid_judgment(job, out, rep)
    off, out, exempt = run(True)
    assert exempt is run(False)[2]
    by = {c: next(i for i in out["items"] if i["item_id"] == cr.ITEM_ID[c]) for c in cr.ITEMS}
    assert out["status"] == "partial" and out["screen_coverage"] == {"scope": "none", "message": cr.SCREEN_NONE_MSG}
    assert all(by[c]["level"] == levels.get(c) and by[c]["check_reason"] == "visual_incomplete" for c in off)
    assert by["A05"]["level"] == levels.get("A05", None if events == [T2_LOST] and not levels else "SAFE") or events and events != [T2_LOST]
    assert not any(out["axes"][a]["level"] == "SAFE" for a in "AB")


@pytest.mark.parametrize("change", [
    lambda sc: sc["items"]["A02"].update(unchecked_labels=[]), lambda sc: sc["items"]["A02"].update(unchecked_labels=["A02L01"]),
    lambda sc: sc["items"]["A02"].pop("unchecked_labels", None), lambda sc: sc["scan_scope"].update(frames={"status": "checked", "reason": None}),
    lambda sc: sc.pop("scan_scope")], ids=["못 본 라벨 없음", "화면 라벨이 아님", "기록 없음", "화면을 봤다고 적힘", "범위 기록 없음"])
def test_a_missing_grade_without_a_screen_record_is_still_refused(change):
    _, job, rep, jr = _half({}, False, FULL)
    _turn_screen_off(rep)
    change(rep["risk_scoring"])
    job.update(status="partial", error="NATAM 일부 미검사: x")
    with pytest.raises(cr.ConversionError):
        cr.build(job, rep, jr)


def test_a_misread_length_shows_the_length_the_worker_measured():
    """N-002(PM11700 2절): 워커가 어긋남을 적었을 때만 바꾼다."""
    _, job, rep, jr = _half({}, False, FULL)
    rep["meta"]["duration_sec"], jr["duration_sec"] = 39.4, 60.0
    assert cr.build(job, rep, jr)["video"]["duration_sec"] == 39.4
    jr["length_mismatch"] = {"start": 39.4, "end": 60.0}
    assert cr.build(job, rep, jr)["video"]["duration_sec"] == 60.0


@pytest.mark.parametrize("gap,want", [
    ({"start": 100.03, "end": 300.02}, 300.02),   # 길이 표가 틀린 MP3: 적힌 길이 뒤에도 소리가 있다
    ({"start": 90.0, "end": 102.0}, 100.0), ({"start": 80.0, "end": None}, 100.0), ({"start": 10.0, "end": 20.0}, 100.0), ({"start": 80.0}, 100.0)])
def test_sound_found_after_the_written_length_is_part_of_the_length(gap, want):
    rep = {"meta": {"duration_sec": 100.0}, "risk_scoring": {"transcript_gaps": [{**gap, "reason": "audio_unreadable"}]}}
    assert cr._video({}, rep, {"duration_sec": 100.0})["duration_sec"] == want
    assert cr._video({}, rep, {"duration_sec": 60.0, "length_mismatch": {"start": 60.0, "end": 100.0}})["duration_sec"] == 60.0   # 워커가 잰 값이 먼저다


# ── PM11900 7·8절: 손상 검사 실패(A-11)와 듣지 않은 음성 트랙(A-05) ─────────────────────────
def _unverified(*why, notes=None, risky=False, meta=None, error=None, **scoring):
    """엔진이 말을 다 들었다고 하지 못해 SAFE 를 거둔 결과. 전사 누락(transcript_gaps)은 없다."""
    items = {c: {**_item(level="UNKNOWN"), "judged_level": "SAFE"} for c in cr.ITEMS if c != "B03"}
    rep, jr = _engine(items={**items, **({"A05": _item(level="CARE")} if risky else {})}, version="risk-labels/v2.4.2",
                      hits=[_hit("A05L01", "A05", 50.0, "ALERT", 1.0, 2.0)] if risky else ())
    rep["meta"].update(meta or {})
    if meta:
        rep["two_tier"] = {"adjudicated": UNVERIFIED}
    rep["risk_scoring"].update(evaluation_status="partial", speech_unverified=list(why), input_notes=list(notes or why), visual={"status": "ok"},
                               axes={a: {"transcript_gaps": False, "incomplete": True, "incomplete_items": []} for a in "ABC"}, **scoring)
    job = dict(_job("e" * 32, status="partial"), error=error or "NATAM 일부 미검사: 소리")
    return job, rep, dict(jr, status="partial")


@pytest.mark.parametrize("why", ["damage_check", "audio_tracks"])
def test_unheard_sound_is_never_safe_and_says_why(why):
    job, rep, jr = _unverified(why, risky=True)
    out = cr.build(job, rep, jr)
    assert out["status"] == "partial" and "SAFE" not in {i["level"] for i in out["items"] if i["item_id"] != cr.ITEM_ID["B03"]}
    assert _by(out, "A05")["level"] == "CARE" and len(out["hits"]) == 1 and out["check_summary"]["all_checked"] is False
    assert out["input_notes"] == [{"kind": why, "message": cr.INPUT_NOTE_MSG[why]}] and "speech_unverified" not in json.dumps(out)


def test_heard_all_only_tells_and_unknown_notes_are_dropped():
    rep, jr = _engine()
    before = cr.build(_job("e" * 32), rep, jr)
    rep["risk_scoring"].update(speech_unverified=[], input_notes=["damage_check", "모르는 값"])
    after = cr.build(_job("e" * 32), rep, jr)
    assert after.pop("input_notes") == [{"kind": "damage_check", "message": cr.INPUT_NOTE_MSG["damage_check"]}] and after == before   # 등급·상태는 그대로


TIER2_LOST = {"llm_result_unknown": [{"stage": "tier2", "reason": "PROVIDER_503"}]}


@pytest.mark.parametrize("risky,meta,error,want", [
    (True, None, None, False), (False, None, None, False),           # 이 까닭만으로는 면제하지 않는다
    (True, TIER2_LOST, UNKNOWN_ERR, False),                           # 위험을 줬고 Tier2 만 잃음 → 차감(PM 96차)
    (False, TIER2_LOST, UNKNOWN_ERR, True)])                          # 다른 면제 까닭이 있으면 그대로 면제
def test_unheard_sound_alone_never_moves_the_daily_limit(risky, meta, error, want):
    got = []
    for why in ((), ("damage_check",), ("audio_tracks",)):
        job, rep, jr = _unverified(*why, risky=risky, meta=meta, error=error)
        if not why:   # 같은 일이 없었을 때의 결과
            for v in rep["risk_scoring"]["items"].values():
                v["level"] = v.pop("judged_level", v["level"])
            rep["risk_scoring"].update(evaluation_status="ok", axes={a: {"incomplete": False, "incomplete_items": []} for a in "ABC"})
        out = cr.build(job, rep, jr)
        got.append(cr.system_partial(job, out, jr, rep) or cr.no_valid_judgment(job, out, rep))
    assert got == [want] * 3


@pytest.mark.parametrize("screen_lost,want", [(False, False), (True, True)])
def test_notes_next_to_a_lost_record_axis_or_screen_keep_the_limit(screen_lost, want):
    """위험을 줬고 기록용 C 만 잃음 → 차감(PM 108차), 화면까지 못 봄 → 면제. 안내가 겹쳐도 같다."""
    got = []
    for why in ((), ("damage_check",), ("audio_tracks",)):
        job, rep, jr = _unverified(*why, risky=True, error=UNKNOWN_ERR, meta={"llm_result_unknown": [{"stage": "risk", "reason": "CLIENT_TIMEOUT", "axis": "C"}], "natam_failed_axes": ["C"]})
        rs = rep["risk_scoring"]
        rs["items"].update({c: _item("NOT_CHECKED", "evaluation_failed", None, unchecked=()) for c in cr.ITEMS if c[0] == "C"})
        if screen_lost:
            rs["visual"] = {"status": "failed"}
            rs["items"]["A03"].update(unchecked_labels=["A03L07"], visual_unchecked={"reason": "evaluation_failed", "labels": ["A03L07"]})
        if not why:
            for c, v in rs["items"].items():
                v["level"] = v.pop("judged_level", v["level"]) if not (screen_lost and c == "A03") else v["level"]
        rs.update(failed_axes=["C"], axes={a: {"incomplete": a == "C" or bool(why) or screen_lost and a == "A", "incomplete_items": [c for c in cr.ITEMS if c[0] == "C"] if a == "C" else ["A03"] if screen_lost and a == "A" else []} for a in "ABC"})
        out = cr.build(job, rep, jr)
        got.append(cr.system_partial(job, out, jr, rep) or cr.no_valid_judgment(job, out, rep))
    assert got == [want] * 3


@pytest.mark.parametrize("lost,risky,want", [("C", True, [False, True]), ("C", False, [False, True]), ("A", True, [True, True])])
def test_a_sound_file_is_free_when_losing_the_record_axis_withholds_its_grades(lost, risky, want):   # PM12200 2.5절: 화면이 있는 파일은 A·B 등급을 다 받으므로 차감(4.1절), 소리 파일은 받지 못하므로 면제
    got = []
    for scope in ("full", "no_screen"):
        items = {c: dict(_item(unchecked=[c + "L99"]), checked_labels=[x for x in cr.REQUIRED_LABELS if x[:3] == c and x not in cr.REQUIRED_SCREEN_LABELS] + [c + "L98"])
                 for c in cr.ITEMS if c != "B03"}
        items["A03"]["unchecked_labels"] = ["A03L07", "A03L08"] if scope == "no_screen" else []
        items["A03"]["checked_labels"] += [] if scope == "no_screen" else ["A03L07", "A03L08"]
        items.update({c: _item("NOT_CHECKED", "evaluation_failed", None, unchecked=()) for c in cr.ITEMS if c[0] == lost and c != "B03"})
        hits = [_hit("B01L02", "B01", 50.0, "ALERT", 1.0, 2.0)] if risky else ()
        if risky:
            items["B01"]["level"] = "CARE"
        rep, jr = _engine(items=items, hits=hits, version="risk-labels/v2.4.2", requested=False)
        rep["meta"].update(screen_coverage={"scope": scope, "max_gap_sec": 5, "last_checked_sec": 280}, natam_failed_axes=[lost],
                           llm_result_unknown=[{"stage": "risk", "reason": "CLIENT_TIMEOUT", "axis": lost}])
        rep["risk_scoring"].update(evaluation_status="partial", failed_axes=[lost], visual={"status": "ok" if scope == "full" else "no_frames", "no_screen": scope != "full"},
                                   scan_scope={**OFFERED, "frames": SEEN if scope == "full" else {"status": "not_checked", "reason": "no_frames"},
                                               "speech": {"status": "partial", "reason": "evaluation_failed", "failed_axes": [lost]}},
                                   axes={a: {"incomplete": a == lost, "incomplete_items": [c for c in cr.ITEMS if c[0] == a and c != "B03"] if a == lost else []} for a in "ABC"})
        job = dict(_job("e" * 32, status="partial", requested=False), error=f"LLM_RESULT_UNKNOWN: LLM 결과 불명확으로 일부 미판정(단계 risk) — 자동 재실행 안 함. NATAM {lost}축 일시 장애")
        out = cr.build(job, rep, dict(jr, status="partial"))
        got.append(cr.system_partial(job, out, dict(jr, status="partial"), rep) or cr.no_valid_judgment(job, out, rep))
    assert got == want


# ── PM12000 8절: 필수 답이 깨지거나 잘려 결과를 주지 못하면 하루 한도를 면제한다 ──
def _broken(rows, levels=None, held=True, error=None, meta=None, down=(), change=None):
    """Tier2 문장이 보류됐거나(held) 축이 실패한(down) 결과에 엔진의 '못 읽은 답' 기록(rows)을 붙인다 → (결과, 한도 면제)."""
    items = {**{c: {**READ_SAFE} for c in cr.ITEMS if c != "B03"}, **{c: _item(level=lv) for c, lv in (levels or {}).items()}, **(change or {})}
    items.update({c: _item("NOT_CHECKED", "evaluation_failed", "UNKNOWN") for c in cr.ITEMS if c[0] in down and c != "B03"})
    rep, jr = _engine(items=items, requested=False, version="risk-labels/v2.5.0")
    rep["meta"].update({"natam_failed_axes": list(down)}, **({} if rows is None else {"llm_answer_unusable": rows}), **(meta or {}))
    if held:
        rep["two_tier"] = {"adjudicated": [{"adjudication": "unverified", "severity": "UNVERIFIED"}]}
    left = {a: [c for c in cr.ITEMS if c[0] == a and c != "B03" and (a in down or (change or {}).get(c, {}).get("status") == "UNCERTAIN")] for a in "ABC"}
    rep["risk_scoring"].update(failed_axes=list(down), evaluation_status="partial" if down or change else "ok",
                               axes={a: {"incomplete": bool(v), "incomplete_items": v} for a, v in left.items()})
    job = dict(_job("j1", status="partial", requested=False), error=error or ("NATAM 일부 미검사: 축 판정 실패" if down else "Tier2 판정 보류: x"))
    out = cr.build(job, rep, jr)
    assert out["status"] == "partial" and "llm_answer_unusable" not in json.dumps(out)
    return out, cr.system_partial(job, out, jr, rep) or cr.no_valid_judgment(job, out, rep)


T2, AX = {"stage": "tier2", "cause": "cut"}, lambda a, c="damaged": {"stage": "risk", "axis": a, "cause": c}


@pytest.mark.parametrize("rows,kw,want", [
    ([T2], {}, True), ([{**T2, "cause": "damaged"}], {}, True),                      # 깨지거나 잘린 Tier2 답, 위험 없음
    ([T2], {"levels": {"A05": "ALERT"}}, False),                                     # 확인한 위험을 줬다 = 전처럼 차감
    (None, {}, True), ([], {}, True),                                                # 답은 왔지만 판정하지 못한 문장도 필수 미완료다(PM12400 4절)
    (None, {"held": False}, False), ([], {"held": False}, False),                    # 위험 0건이라는 사실만으로는 면제하지 않는다
    ([AX("A")], {"down": "A", "held": False}, True), ([AX("B", "cut")], {"down": "B", "held": False}, True),
    ([AX("A")], {"down": "A", "held": False, "levels": {"B01": "CARE"}}, True),        # 다른 축의 위험이 있어도 필수 판정을 못 끝냈다(PM12100 4.2절)
    ([AX("C")], {"down": "C", "held": False}, False),                                # 기록용 C 답만 깨짐 = 차감(PM 106·108차)
    ([AX("C")], {}, True), ([AX("C")], {"levels": {"A05": "ALERT"}}, False),          # Tier2 보류로 면제된다. 위험이 있으면 C 의 기록이 면제를 만들지 않는다
    ([T2, AX("C")], {}, True),
    ([T2], {"meta": {"llm_budget_exceeded": [{"stage": "refine"}]}}, True), ([T2], {"error": "LLM_BUDGET_EXCEEDED: x"}, True),   # 예산 도달이 필수 실패를 덮어쓰지 않는다(PM12200 2.3절)
    ([T2], {"error": "LLM_BUDGET_EXCEEDED: x", "levels": {"A05": "ALERT"}}, False),   # 유효한 A·B 히트가 있으면 엔진이 Tier2 답을 A·B 에 쓰지 않는다 = 보강(2.2절)
    ("cut", {"held": False}, False), ([None, "x", {"stage": "tier2"}, {"stage": "tier2", "cause": "other"}, {"stage": "risk", "cause": "cut"}, {"stage": "genre", "cause": "cut"}], {"held": False}, False),   # 모르는 모양
])
def test_an_unreadable_answer_decides_only_the_daily_limit(rows, kw, want):
    out, exempt = _broken(rows, **kw)
    assert exempt is want
    plain, _ = _broken(None, **kw)
    if isinstance(rows, list) and T2 in rows and not kw.get("levels") or rows == [{**T2, "cause": "damaged"}]:
        assert _no_safe(out)   # 필수 Tier2 를 못 읽었다(PM12300 6절)
        return
    assert {k: v for k, v in out.items() if k != "generated_at"} == {k: v for k, v in plain.items() if k != "generated_at"}   # 한도만 다르다. 고객 결과는 같다


# ── PM12100 4절: 필수 A·B 답을 못 받았거나 못 읽었으면 위험을 찾았어도 면제, 기록용 C 만이면 위험이 없어도 차감 ──
UNREAD_LINE = _item("UNCERTAIN", cr.UNREAD_REASON, "UNKNOWN")
NOT_TOLD, A_RISK = _item("UNCERTAIN", "undetermined", "UNKNOWN"), _item(level="ALERT")
LOST_AT = lambda a: {"llm_result_unknown": [{"stage": "risk", "reason": "CLIENT_TIMEOUT", "axis": a}]}
OVER_BUDGET = {"llm_budget_exceeded": [{"stage": "risk"}]}


@pytest.mark.parametrize("rows,kw,want", [
    ([AX("B", "cut")], {"down": "B", "levels": {"A05": "DANGER"}}, True),                       # 필수 B 를 못 읽음 + A 위험
    ([], {"down": "B", "levels": {"A05": "DANGER"}, "meta": LOST_AT("B"), "error": UNKNOWN_ERR}, True),     # 못 받은 것도 같다
    ([AX("A")], {"levels": {"A05": "ALERT"}, "change": {"A01": NOT_TOLD}}, True),                 # 이름 없는·모르는 항목의 판정 불가(4.3절)로 A01 이 빠짐
    ([AX("A")], {"change": {"A01": NOT_TOLD}}, True),
    ([AX("A")], {"levels": {"A05": "ALERT"}, "held": True}, False),                             # 답 일부가 깨졌어도 항목은 다 판정했다 — 남은 보류는 다른 까닭
    ([AX("visual")], {"levels": {"A05": "ALERT"}, "held": True}, False),                        # 화면 답 일부만 깨졌고 화면 라벨은 다 판정함
    ([AX("A")], {"levels": {"A05": "ALERT"}, "change": {"B01": NOT_TOLD}}, False),                # 깨진 답(A)과 못 끝낸 항목(B)이 서로 다르다
    ([AX("A")], {"change": {"B04": UNREAD_LINE}}, True), ([AX("C")], {"levels": {"A05": "ALERT"}, "change": {"B04": UNREAD_LINE}}, True),   # 깨진 줄이 다른 축의 필수 항목을 가리킴
    ([AX("A")], {"change": {"C01": UNREAD_LINE}, "error": "PARTIAL_RECORD_ONLY: x"}, False),                                            # 못 읽은 것이 기록용 항목뿐이다
    ([], {"levels": {"A05": "ALERT"}, "change": {"A01": NOT_TOLD}}, False),                       # 모델이 판정 불가로 답함(기록 없음) = 전처럼 차감
    ([AX("C")], {"down": "C", "levels": {"A05": "ALERT"}}, False), ([AX("C")], {"down": "C"}, False),
    ([], {"down": "C", "meta": LOST_AT("C"), "error": UNKNOWN_ERR}, False),                        # C 만 못 받음 + 위험 없음(4.1절)
    ([AX("C")], {"down": "C", "change": {"A01": NOT_TOLD}}, False),                               # C 의 기록으로 A 의 판정 불가까지 면제하지 않는다
    ([AX("B")], {"down": "B", "levels": {"A05": "DANGER"}, "meta": OVER_BUDGET}, True),              # 예산 도달이 필수 실패를 덮어쓰지 않는다(PM12200 2.3절)
    ([T2], {"levels": {"A05": "ALERT"}, "held": True}, False),                                  # Tier2 만: A·B 는 다 판정했다 = 전처럼 차감
])
def test_a_missing_required_judgment_is_free_even_with_a_risk(rows, kw, want):
    kw = {"held": False, **kw}
    out, exempt = _broken(rows, **kw)
    assert exempt is want
    for c, lv in (kw.get("levels") or {}).items():
        assert _item_of(out, c)["level"] == lv                                                  # 확인한 위험은 그대로 남는다
    lost = {i["item_id"] for i in out["items"] if i["check_status"] in ("failed", "undetermined")}
    assert lost and not [i for i in out["items"] if i["item_id"] in lost and i["level"] == "SAFE"] or kw["held"]


@pytest.mark.parametrize("rows,meta", [([AX("visual", "cut")], {}), ([], LOST_AT("visual"))])
def test_a_lost_screen_judgment_of_a_required_item_is_free_even_with_a_risk(rows, meta):   # 화면도 A·B 항목의 라벨을 판정한다
    rep, jr = _engine(requested=False, version="risk-labels/v2.5.0", items={**{c: dict(READ_SAFE) for c in cr.ITEMS if c != "B03"}, "A05": A_RISK, "C01": NOT_TOLD})
    rep["meta"].update(meta, llm_answer_unusable=rows)
    rep["risk_scoring"]["visual"] = {"status": "failed"}
    rep["risk_scoring"]["items"]["A03"].update(level="UNKNOWN", unchecked_labels=["A03L07"], visual_unchecked={"reason": "evaluation_failed", "labels": ["A03L07"]})
    job = dict(_job("j1", "partial", requested=False), error="NATAM 일부 미검사: x")
    out = cr.build(job, rep, jr)
    assert cr.system_partial(job, out, jr, rep) and _item_of(out, "A05")["level"] == "ALERT"


@pytest.mark.parametrize("held,levels,want", [("budget_exceeded", {}, True), ("budget_exceeded", {"A05": "ALERT"}, False), (None, {}, True), (None, {"A05": "ALERT"}, False)])
def test_a_tier2_refusal_is_free_only_when_the_engine_needs_its_answer(held, levels, want):   # PM12200 2.2·2.3절
    rep, jr = _engine(requested=False, version="risk-labels/v2.5.0", items={**{c: dict(READ_SAFE) for c in cr.ITEMS if c != "B03"}, **{c: _item(level=v) for c, v in levels.items()}})
    rep["meta"]["llm_budget_exceeded"] = [{"stage": "tier2"}]
    rep["two_tier"] = {"adjudicated": [{"adjudication": "unverified", "severity": "UNVERIFIED", "hold_reason": held}]}
    rep["risk_scoring"]["axes"] = {a: {"incomplete": False, "incomplete_items": []} for a in "ABC"}
    job = dict(_job("j1", "partial", requested=False), error="LLM_BUDGET_EXCEEDED: 분석 예산 한도로 일부 미판정(단계 tier2, Tier2 보류 1건)")
    out = cr.build(job, rep, jr)
    assert (cr.system_partial(job, out, jr, rep) or cr.no_valid_judgment(job, out, rep)) is want


@pytest.mark.parametrize("stage", ["refine", "other"])
def test_only_an_optional_call_stopped_by_the_budget_is_charged(stage):   # PM12200 2.3절
    rep, jr = _engine(requested=False, version="risk-labels/v2.5.0", items={c: dict(READ_SAFE) for c in cr.ITEMS if c != "B03"})
    rep["meta"].update(llm_budget_exceeded=[{"stage": stage, "purpose": "incident_summary"}], refine_failed_budget=1)
    job = dict(_job("j1", "partial", requested=False), error=f"LLM_BUDGET_EXCEEDED: 분석 예산 한도로 일부 미판정(단계 {stage})")
    out = cr.build(job, rep, jr)
    assert out["status"] == "partial" and not cr.system_partial(job, out, jr, rep) and not cr.no_valid_judgment(job, out, rep)


def test_a_server_setting_error_is_free_and_tells_the_customer_nothing_internal():   # PM12100 4.4절
    err = f"{cr.SERVER_CONFIG}: RuntimeError: 설정 오류: ENABLE_TIER2='maybe' — 1 또는 0"
    got = cr.job_error("failed", err)
    assert err.startswith(cr.SYSTEM_FAULT_PREFIXES) and (got["code"], got["fault"]) == ("ANALYSIS_FAILED", "system")
    assert not any(w in json.dumps(got, ensure_ascii=False) for w in ("ENABLE_TIER2", "maybe", "설정"))
    assert not "RuntimeError: 설정 오류: x".startswith(cr.SYSTEM_FAULT_PREFIXES)   # 옛 워커가 적은 기록을 소급해 바꾸지 않는다


# ── PM12300 4·5·6절: Tier2 실패 이유, 필수 전사 누락, SAFE 방지 ───────────────────────────────
def _tier2_case(row, levels=None, hold=None, meta=None, hits=None):
    _, job, rep, jr = _half(levels, False, FULL, cr.TIER2_HELD + "1건", meta)
    rep["two_tier"] = {"adjudicated": [{"adjudication": "unverified", "is_controversy": None, "segment_idx": 0, **row}]}
    rep["risk_scoring"]["tier2_hold"] = {"count": 1, "items": None, "segments": [0], "ranges": [], **(hold or {})}
    if hits is not None:
        rep["risk_scoring"]["hits"] = hits
    before = json.dumps(rep, sort_keys=True)
    out = cr.build(job, rep, jr)
    assert json.dumps(rep, sort_keys=True) == before   # 저장된 결과는 바꾸지 않는다
    return out, cr.system_partial(job, out, jr, rep) or cr.no_valid_judgment(job, out, rep), rep


@pytest.mark.parametrize("cause", sorted(cr.TIER2_CAUSES) + ["unknown", "새 값", 3])
def test_a_failed_required_tier2_is_never_safe_and_only_customer_input_is_charged(cause):
    out, exempt, rep = _tier2_case({"fail_cause": cause}, hold={"required": True})
    assert _no_safe(out) and out["status"] == "partial" and out["check_summary"]["all_checked"] is False
    assert exempt is (cause != "input")
    assert cr.quota_unclear(rep) is (cause in ("unknown", "새 값", 3))
    assert not re.search(r"fail_cause|request_invalid|not_sent|새 값", json.dumps(out, ensure_ascii=False))


@pytest.mark.parametrize("cause", ["lost", "budget", "unknown"])
def test_a_failed_optional_tier2_keeps_every_grade_and_is_charged(cause):
    out, exempt, _ = _tier2_case({"fail_cause": cause}, {"A05": "ALERT"}, {"required": False})
    assert _by(out, "A05")["level"] == "ALERT" and _by(out, "B01")["level"] == "SAFE" and exempt is False


@pytest.mark.parametrize("row,hold", [({"fail_cause": "undecided"}, {"required": True}), ({"rationale": "맥락이 부족함"}, None), ({}, {"required": True})],
                         ids=["새 엔진", "옛 엔진", "상한을 넘어 묻지 못한 문장(줄에 까닭 없음)"])
def test_a_required_sentence_left_undecided_is_not_safe_and_is_free(row, hold):   # PM12400 4절
    out, exempt, rep = _tier2_case(row, hold=hold)
    assert _no_safe(out) and exempt and not cr.quota_unclear(rep) and any(n["kind"] == "speech" for n in out["undecided_notes"])
    assert _by(out, "C01")["level"] == "SAFE"   # 따로 끝난 기록용 항목은 그대로(5절)


def test_the_engine_decides_whether_the_unfinished_tier2_was_required():
    risk = {"A05": "ALERT"}
    for row in ({}, {"fail_cause": "undecided"}):
        out, exempt, _ = _tier2_case(row, hold={"required": False})   # 상한을 넘은 가벼운 문장만 남음 등
        assert _by(out, "A05")["level"] == "SAFE" and exempt is False
    out, exempt, _ = _tier2_case({"fail_cause": "lost"}, risk, {"required": True})   # 찾은 위험은 남기고 나머지 SAFE 만 거둔다. 위험이 있어도 면제
    assert _by(out, "A05")["level"] == "ALERT" and _by(out, "B01")["level"] is None and exempt
    out, exempt, _ = _tier2_case({"fail_cause": "input"}, risk, {"required": True})
    assert _by(out, "B01")["level"] is None and exempt is False
    out, _, _ = _tier2_case({"fail_cause": "lost"}, hold={"required": True, "items": ["A04"]})   # 어느 항목인지 알면 그것만
    assert _by(out, "A04")["level"] is None and _by(out, "A05")["level"] == "SAFE"


def test_an_old_result_without_a_cause_reads_a_failed_call_as_unclear():
    out, exempt, rep = _tier2_case({"rationale": "Tier2 호출 실패, 판정 보류: 400 x"})
    assert _no_safe(out) and exempt and cr.quota_unclear(rep)


def test_what_the_engine_already_withdrew_reads_the_same():
    row, hold = {"fail_cause": "lost"}, {"required": True}
    _, job, rep, jr = _half(None, False, FULL, "NATAM 일부 미검사: x")
    rep["two_tier"] = {"adjudicated": [{"adjudication": "unverified", **row}]}
    sc = rep["risk_scoring"]
    sc["tier2_hold"] = {"count": 1, "items": None, "segments": [0], "ranges": [], **hold}
    by_backend = cr.build(job, copy.deepcopy(rep), jr)
    for c, v in sc["items"].items():
        if c[0] in "AB" and c != "B03" and v["status"] == "CHECKED" and v["level"] == "SAFE":
            v.update(status="UNCERTAIN", level="UNKNOWN", judged_level="SAFE", status_reason="말의 맥락을 확인하는 판정을 끝내지 못했습니다")
    sc["evaluation_status"] = "partial"
    by_engine = cr.build(job, rep, jr)
    assert by_engine["items"] == by_backend["items"] and by_engine["axes"] == by_backend["axes"]


def test_an_item_judged_only_on_the_screen_keeps_its_safe():
    _, job, rep, jr = _half(None, False, FULL, "NATAM 일부 미검사: x")
    rep["two_tier"] = {"adjudicated": [{"adjudication": "unverified", "fail_cause": "lost"}]}
    rep["risk_scoring"]["items"]["A06"]["checked_labels"] = ["A06L02"]
    out = cr.build(job, rep, jr)
    assert _by(out, "A06")["level"] == "SAFE" and _by(out, "A05")["level"] is None and out["axes"]["A"]["level"] is None


@pytest.mark.parametrize("gaps,want", [
    (_gaps("transcript_truncated"), True), ([{"start": 1.0, "end": 9.0, "reason": "transcript_truncated", "cause": "not_sent"}], True),
    (_gaps("transcript_truncated", "audio_unreadable"), True),                       # 시스템 누락이 하나라도 있으면 필수 검사를 못 했다
    (_gaps("audio_unreadable"), False), (_gaps("transcript_skipped"), False),         # 파일 쪽 문제, 누락 의심
    ([{"start": 1.0, "end": 9.0, "reason": "transcript_truncated", "cause": "neighbor_heard"}], False)])
@pytest.mark.parametrize("levels", [{}, {"A05": "ALERT"}])
def test_missing_speech_from_a_system_failure_is_free_even_with_a_risk(gaps, want, levels):
    gaps = gaps["transcript_gaps"] if isinstance(gaps, dict) else gaps
    _, job, rep, jr = _half(levels, False, FULL, "NATAM 일부 미검사: x", transcript_gaps=gaps)
    out = cr.build(job, rep, jr)
    assert _by(out, "A05")["level"] == levels.get("A05") and _no_safe({**out, "axes": {}})   # 찾은 위험은 남기고 못 들은 말은 SAFE 가 아니다
    assert (cr.system_partial(job, out, jr, rep) or cr.no_valid_judgment(job, out, rep)) is want
