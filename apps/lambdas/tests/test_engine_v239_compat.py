"""
엔진 v2.3.9(ai ebbec4d) 호환성 시험 — 합성 fixture(같은 생성기, 같은 입력). 상한(MAX_VERSION)은 이 시험만으로 올리지 않는다.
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
    return cr.build(job, c["report"], c["job_result"])


def test_fixture_is_from_the_v239_engine_and_has_the_new_field():
    assert V239["version"] == "risk-labels/v2.3.9" and V239["engine_ref"].startswith("ebbec4d")
    assert set(V239["cases"]) == set(V238["cases"])
    notes = [h.get("score_note") for c in V239["cases"].values() for h in c["report"]["risk_scoring"]["hits"]]
    assert notes and all(notes)


@pytest.mark.parametrize("name", sorted(V239["cases"]))
def test_v239_is_rejected_until_the_bound_is_raised(name):
    assert cr.MAX_VERSION == (2, 3, 8)   # 올릴 때 이 줄과 아래 시험을 같이 본다(PM 승인 뒤)
    with pytest.raises(cr.ConversionError):
        _build(V239, name)


@pytest.mark.parametrize("name", sorted(V239["cases"]))
def test_v239_converts_like_v238_and_leaks_no_score_note(monkeypatch, name):
    monkeypatch.setattr(cr, "MAX_VERSION", (2, 3, 9))
    new, old = _build(V239, name), _build(V238, name)
    assert new["engine"]["risk_model"] == "risk-labels/v2.3.9"
    new["engine"]["risk_model"] = old["engine"]["risk_model"]
    assert new == old   # 상태·오류·축·항목·히트가 v2.3.8 과 같다
    text = json.dumps(new, ensure_ascii=False)
    assert "score_note" not in text and "내부 판정 근거" not in text
