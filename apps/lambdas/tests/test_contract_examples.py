"""
고객 결과 lavcca.result/v2 예시용 합성 결과(fixtures/customer_result_examples_v2.json).
전부 변환기(customer_result)가 합성 엔진 출력(fixtures/engine_v239_synthetic.json)으로 만든 실제 출력이다 — 손으로 줄이거나 고치지 않는다.
완료·부분 분석 결과는 항목 15개 전부, 실패 결과는 0개. 프론트엔드 대조 시험이 이 파일을 그대로 쓴다.
구현이 바뀌어 출력이 달라지면 이 시험이 실패한다:  python apps/lambdas/tests/test_contract_examples.py  로 다시 만든다.
"""
import copy
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import customer_result as cr   # noqa: E402

HERE = Path(__file__).parent
FIX = json.loads((HERE / "fixtures/engine_v239_synthetic.json").read_text(encoding="utf-8"))["cases"]
OUT = HERE / "fixtures/customer_result_examples_v2.json"


def _case(name, n, status=None, requested=True, error=None, meta=None, items=None):
    c = copy.deepcopy(FIX[name])
    c["report"]["meta"].update(meta or {})
    c["report"]["risk_scoring"]["items"].update(items or {})
    job = {"id": f"{n:032x}", "status": status or c["engine_status"], "include_copyright": requested, "input_name": "sample.mp4",
           "finished_at": "2026-12-21T10:00:00+09:00", "error": error, "report_prefix": None}
    return cr.build(job, c["report"], c["job_result"])


def _noted(n, asked=True, hit=None, missed=(), read=None, screen=False, music=None):
    """필수 라벨까지 다 물은 새 엔진의 결과(소리만 있는 파일, 음악 검사 꺼짐). hit = 첫 히트에 덮을 값, asked=False 면 화면 개인정보 라벨을 묻지 않은 기록."""
    c = copy.deepcopy(FIX["ok_copyright_care"])
    s = c["report"]["risk_scoring"]
    s["version"] = "risk-labels/v2.4.2"
    c["report"]["meta"]["screen_coverage"] = {"scope": "full", "max_gap_sec": 5} if screen else {"scope": "no_screen"}
    c["report"]["rule_scan"] = {"hit": False, "unchecked": list(missed), "screen_read": read}   # missed = 키워드를 못 본 곳(엔진 기록 이름)
    c["report"]["copyright"].update(music or {"music_enabled": False})
    for code, v in s["items"].items():
        v["unchecked_labels"] = [x for x in v.get("unchecked_labels") or [] if x not in cr.REQUIRED_LABELS]   # 옛 자료는 화면 라벨을 '볼 매체 없음'으로 적었다
        v["checked_labels"] = [code + "L01"] + [x for x in cr.REQUIRED_LABELS if x[:3] == code and x != code + "L01" and (asked or x != "A03L07")]
    s["scan_scope"] = {"speech": {"status": "checked", "reason": None},
                       "frames": {"status": "checked", "reason": None} if screen else {"status": "not_checked", "reason": "no_screen"}}
    if screen:
        s["visual"] = {"status": "ok"}
    if hit:
        h = next(h for h in s["hits"] if h.get("counted") and h.get("location") is None)
        h.update(hit)
        if h["start_sec"] is None:
            s["low_notes"] = [{"item": "A05", "kind": "check", "occurrences": [{"start_sec": None, "end_sec": None, "location": None}]}]
    job = {"id": f"{n:032x}", "status": "ok", "include_copyright": True, "input_name": "sample.mp4",
           "finished_at": "2026-12-21T10:00:00+09:00", "error": None, "report_prefix": None}
    return cr.build(job, c["report"], c["job_result"])


def _failed(n, status, error, requested=True):
    job = {"id": f"{n:032x}", "status": status, "include_copyright": requested, "input_name": "sample.mp4",
           "finished_at": "2026-12-21T10:00:00+09:00"}
    return cr.build_failed(job, cr.job_error(status, error))


def examples() -> dict:
    lost = {"status": "NOT_CHECKED", "status_reason": "budget_exceeded", "level": "UNKNOWN"}
    return {
        "ok_with_risk": _case("ok_copyright_care", 1),
        "ok_copyright_not_requested": _case("no_copyright_clean", 2, requested=False),
        "partial_items_failed": _case("partial_b_failed", 3),
        "partial_copyright_failed_and_reference": _case("copyright_failed_c_uncertain", 4),
        "partial_reference_only": _case("c_only_uncertain", 5, "partial", error="PARTIAL_RECORD_ONLY: C02"),
        "partial_transcript_gaps": _case("transcript_gaps", 6),
        "partial_limit_reached_scoped": _case("budget_exceeded", 7, "partial", error="LLM_BUDGET_EXCEEDED: 축 B",
                                              meta={"llm_budget_exceeded": [{"stage": "risk"}]}),
        "partial_limit_reached_reference_only": _case("no_copyright_clean", 8, "partial", requested=False,
                                                      error="LLM_BUDGET_EXCEEDED: C", meta={"llm_budget_exceeded": [{"stage": "risk"}]},
                                                      items={"C01": dict(lost), "C02": dict(lost)}),
        "partial_grades_kept": _case("no_copyright_clean", 9, "partial", requested=False, error="LLM_BUDGET_EXCEEDED: 교정",
                                     meta={"refine_failed_budget": 2, "llm_budget_exceeded": [{"stage": "refine"}]}),
        "partial_scope_unknown": _case("ok_copyright_care", 10, meta={"llm_result_unknown": [{"stage": "genre"}]}),
        # PM 83차: keyword_check 의 상태. unknown 은 기록이 없는 옛 결과(위의 _case 예시 전부)에 있다
        "ok_keyword_screen_unread": _noted(20, missed=["screen_text"], read={"checked": 0, "unread": 3}, screen=True),
        "ok_keyword_screen_partial": _noted(23, missed=["screen_text_limit"], read={"checked": 8, "over_limit": 4}, screen=True),
        "ok_keyword_partial": _noted(21, missed=["speech"]),
        "ok_keyword_language": _noted(24, missed=["language"]),   # PM 101차
        "ok_keyword_language_and_screen": _noted(25, missed=["language", "screen_text"], read={"checked": 0, "unread": 3}, screen=True),   # PM 102차
        "ok_keyword_failed": _noted(22, missed=["rules"]),
        "ok_requested_checks_done": _noted(15, music={"music_enabled": True, "music_check": {"status": "not_found", "incomplete": False}}),   # check_summary.message
        "ok_count_unknown": _noted(16, hit={"flags": ["count_missing"], "manual_review": True}),   # check_notes
        "ok_time_unknown": _noted(17, hit={"start_sec": None, "end_sec": None}),      # check_notes + 시각 없는 low_notes
        "ok_required_label_not_asked": _noted(18, asked=False, screen=True),                      # scope partial, 완료 문장 없음
        "failed_no_speech": _failed(11, "failed", "NoSpeechError: 말소리를 찾지 못함(전사 0구간)"),
        "failed_limit_reached": _failed(12, "failed", "BUDGET_EXCEEDED: 예산 확인에서 실행 거부", requested=False),
        "failed_retry_later_upstream": _failed(13, "retry_later", "Gemini 일시 장애로 판정 누락: B"),
        "failed_retry_later_interrupted": _failed(14, "retry_later", "태스크 중지 요청(SIGTERM)"),
    }


def test_stored_examples_are_the_current_converter_output():
    assert json.loads(OUT.read_text(encoding="utf-8"))["results"] == examples()


def test_examples_hold_the_contract_invariants():
    ex = examples()
    assert {k: v["status"] for k, v in ex.items() if not k.startswith(("ok_", "partial_", "failed_"))} == {}
    for name, r in ex.items():
        assert r["status"] == name.split("_")[0] and len(r["items"]) == (0 if r["status"] == "failed" else 15)
        for code, a in (r["axes"] or {}).items():
            mine = [i for i in r["items"] if i["axis"] == code]
            if a["level"] == "SAFE":   # SAFE 는 완전한 축 + 검사한 항목 1개 이상
                assert a["check_status"] == "complete" and any(i["check_status"] in ("checked", "partially_checked") for i in mine)
            assert a["incomplete_items"] == [i["item_id"] for i in mine if i["check_status"] in cr.INCOMPLETE]
        # 목록에 나오는 item_id 는 모두 items[] 에 있다(웹이 이름을 찾는다). item-11 = 저작권 항목(번호 고정)
        known = {i["item_id"] for i in r["items"]}
        listed = [x["item_id"] for k in ("incomplete_items", "reference_incomplete_items", "excluded_items") for x in r["coverage"][k]]
        listed += [x for a in (r["axes"] or {}).values() for k in ("incomplete_items", "excluded_items", "driving_items") for x in a[k]]
        listed += [h["item_id"] for h in r["hits"]] + [x for d in r["error_details"] for x in d["items"]]
        if r["status"] != "failed":
            assert set(listed) | set(r["reference_c"]["items"]) <= known and len(known) == 15
            assert next(i for i in r["items"] if i["item_id"] == "item-11")["name"] == "저작권 리스크"
    by = {i["item_id"]: i for i in ex["partial_scope_unknown"]["items"]}
    assert not [c for c, i in by.items() if i["level"] == "SAFE" and c != "item-11"] and by["item-11"]["check_status"] == "checked"
    assert ex["partial_limit_reached_reference_only"]["axes"]["A"]["level"] == "SAFE"
    assert ex["failed_retry_later_upstream"]["error"]["retryable"] is False
    done, count, when, unasked = (ex[k] for k in ("ok_requested_checks_done", "ok_count_unknown", "ok_time_unknown", "ok_required_label_not_asked"))
    assert done["check_summary"]["message"] == cr.REQUESTED_DONE_MSG and count["check_summary"]["not_covered"][0]["message"] == cr.MUSIC_OFF_MSG
    assert count["check_summary"]["scope"] == "partial" and "message" not in count["check_summary"]   # 음악을 보지 않은 결과는 일부 검사(PM 96차·110차)
    assert "check_notes" not in done and [n["kind"] for n in count["check_notes"]] == ["count_unknown"]
    assert [n["kind"] for n in when["check_notes"]] == ["time_unknown"] and when["low_notes"][0]["occurrences"][0]["start_sec"] is None
    assert done["screen_coverage"] == {"scope": "no_screen", "message": cr.SCREEN_ABSENT_MSG} and unasked["screen_coverage"]["scope"] == "full"
    assert unasked["check_summary"]["scope"] == "partial" and "message" not in unasked["check_summary"]


if __name__ == "__main__":
    OUT.write_text(json.dumps({
        "note": "합성 결과(실제 영상·엔진 출력 아님). customer_result 가 engine_v239_synthetic.json 으로 만든 출력 그대로 — test_contract_examples.py",
        "schema": cr.SCHEMA, "results": examples()}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(OUT, len(examples()))
