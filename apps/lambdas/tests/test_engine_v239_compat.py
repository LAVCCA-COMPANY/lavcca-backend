"""
엔진 v2.3.9(ai ebbec4d) 호환성 시험 — 합성 fixture(같은 생성기, 같은 입력). 상한은 PM 승인(2026-12-21)으로 2.3.9.
v2.3.9 의 구조 변화: hits[].score_note(내부 판정 근거) 추가, reason 은 고객 문장.
"""
import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import customer_result as cr   # noqa: E402

FX = Path(__file__).parent / "fixtures"
V238 = json.loads((FX / "engine_v238_synthetic.json").read_text(encoding="utf-8"))
V239 = json.loads((FX / "engine_v239_synthetic.json").read_text(encoding="utf-8"))
ERRORS = {"budget_exceeded": "LLM_BUDGET_EXCEEDED: 축 B", "c_only_uncertain": "PARTIAL_RECORD_ONLY: C02"}


def _build(doc, name):
    c = copy.deepcopy(doc["cases"][name])
    job = {"id": "e" * 32, "status": c["engine_status"], "include_copyright": name != "no_copyright_clean",
           "input_name": "a.mp4", "finished_at": "2026-12-21T10:00:00+09:00", "error": ERRORS.get(name)}
    return cr.build_internal(job, c["report"], c["job_result"])


def test_fixture_is_from_the_v239_engine_and_has_the_new_field():
    assert V239["version"] == "risk-labels/v2.3.9" and V239["engine_ref"].startswith("ebbec4d")
    assert set(V239["cases"]) == set(V238["cases"])
    notes = [h.get("score_note") for c in V239["cases"].values() for h in c["report"]["risk_scoring"]["hits"]]
    assert notes and all(notes)


@pytest.mark.parametrize("version", ["risk-labels/v2.3.10", "risk-labels/v2.4.0", "risk-labels/v3.0.0"])
@pytest.mark.parametrize("name", sorted(V239["cases"]))
def test_engines_above_v239_are_not_supported(name, version):
    """PM 2026-12-21: v2.3.10·v2.4.0 은 계약 변경·호환성 검증 전까지 지원 완료가 아니다. E-1: 지원은 목록에 든 판뿐(v2.4.10 은 DEF-BE-CONV-V248 후보)."""
    assert cr.SUPPORTED_VERSIONS == ((2, 3, 9), (2, 4, 2), (2, 4, 10))
    doc = copy.deepcopy(V239)
    doc["cases"][name]["report"]["risk_scoring"]["version"] = version
    with pytest.raises(cr.ConversionError):
        _build(doc, name)


@pytest.mark.parametrize("name", sorted(V239["cases"]))
def test_v239_converts_like_v238_and_leaks_no_score_note(name):
    h0 = "(내부 판정 근거: S·P·CM 을 고른 이유)"
    marked = copy.deepcopy(V238)   # v2.3.8 회귀 비교용: 같은 입력에 score_note 칸만 더한 것(원본은 아래 시험대로 변환하지 않는다)
    for h in marked["cases"][name]["report"]["risk_scoring"]["hits"]:
        h["score_note"] = h0   # 원본 v2.3.9 합성본과 같은 값
    marked["cases"][name]["report"]["risk_scoring"]["version"] = "risk-labels/v2.3.9"   # 하한 v2.3.9 — 번호도 올려야 변환된다
    new, old = _build(V239, name), _build(marked, name)
    assert new["engine"]["risk_model"] == "risk-labels/v2.3.9"
    assert new == old   # 상태·오류·축·항목·히트가 v2.3.8 과 같다
    text = json.dumps(new, ensure_ascii=False)
    assert "score_note" not in text and "내부 판정 근거" not in text


@pytest.mark.parametrize("name", sorted(V238["cases"]))
def test_real_v238_output_with_hits_is_a_legacy_result(name):
    """PM 2026-12-21(4차): 지원 하한 v2.3.9 — v2.3.8 결과는 히트가 있든 없든 이전 결과 형식이다."""
    with pytest.raises(cr.LegacyResult):
        _build(V238, name)
