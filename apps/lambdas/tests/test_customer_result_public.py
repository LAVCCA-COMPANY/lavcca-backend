"""
ai#49 — 고객에게 나가는 결과(lavcca.result/v2)에 내부 값이 없는지. 판정 규칙 자체는 test_customer_result.py(안쪽 모양)가 본다.
  ① 합성 엔진 결과(v2.3.9 7종, v2.4.2 화면 24종) 전부: 키·글자 값에 내부 코드·점수·버전 0
  ② 안쪽 모양과 고객 모양의 판정(등급·검사 상태·시간·제안·오류)이 같다 — 코드만 식별자로 바뀐다
  ③ 근거 문장의 내부 표기는 고정 안내로, 영상 내용을 말하는 문장과 고객 말 인용은 그대로
"""
import copy
import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import customer_result as cr   # noqa: E402
from test_customer_result import _engine, _hit, _item, _job   # noqa: E402

FX = Path(__file__).parent / "fixtures"
CASES = [(f, n, c) for f in ("engine_v239_synthetic.json", "engine_v242_visual_synthetic.json")
         for n, c in json.loads((FX / f).read_text(encoding="utf-8"))["cases"].items()]
BANNED_KEYS = {"label_code", "hit_score", "item_code", "code_internal", "engine", "risk_model", "suggestion_rules", "score", "label"}
CODE = re.compile(r"(?<![A-Za-z0-9])(?:[A-CG][0-9]{2}(?:L[0-9]{2})?)(?![A-Za-z0-9])|risk-labels|suggestion-rules")


def _both(case):
    c = copy.deepcopy(case)
    job = {"id": "a" * 32, "status": c["engine_status"], "include_copyright": c["job_result"].get("copyright_requested") is True,
           "input_name": "sample.mp4", "finished_at": "2026-12-21T10:00:00+09:00", "error": None, "report_prefix": None}
    job.update(c.get("job") or {})
    try:
        return cr.build_internal(job, c["report"], c["job_result"]), cr.build(job, c["report"], c["job_result"])
    except (cr.ConversionError, cr.LegacyResult):
        return None   # 변환을 거부하는 합성 입력 — 고객에게 나가는 것이 없다


def _walk(v, path=""):
    if isinstance(v, dict):
        for k, x in v.items():
            yield path, k, None
            yield from _walk(x, f"{path}.{k}")
    elif isinstance(v, list):
        for x in v:
            yield from _walk(x, path + "[]")
    elif isinstance(v, str):
        yield path, None, v


def _leaks(pub):
    """고객 말 인용(음성·제목·설명 히트의 quote), 파일 이름, 오류 코드(error.code — 계약의 공개 값)를 뺀 모든 키·글자 값."""
    bad = []
    for path, key, text in _walk(pub):
        if key in BANNED_KEYS or (key == "code" and not path.endswith((".error", ".error_details[]"))):
            bad.append((path, key))
        if text is not None and not path.endswith((".evidence.quote", ".video.input_name", ".job_id")) and CODE.search(text):
            bad.append((path, text))
    return bad


@pytest.mark.parametrize("fixture,name,case", CASES, ids=[f"{f[7:11]}-{n}" for f, n, _ in CASES])
def test_no_internal_value_reaches_the_customer_and_the_verdict_is_unchanged(fixture, name, case):
    both = _both(case)
    if both is None:
        return
    inner, pub = both
    assert pub["schema"] == "lavcca.result/v2" and _leaks(pub) == []
    ident = cr.ITEM_ID
    # ② 판정은 그대로: 항목(이름·축·등급·검사 상태·사유), 축, 범위, 히트(등급·시간·제안), 오류
    assert [(ident[i["code"]], i["name"], i["axis"], i["level"], i["check_status"], i["check_reason"], i["needs_review"], i["hit_count"])
            for i in inner["items"]] == [tuple(i[k] for k in ("item_id", "name", "axis", "level", "check_status", "check_reason",
                                                               "needs_review", "hit_count")) for i in pub["items"]]
    for a, v in inner["axes"].items():
        p = pub["axes"][a]
        assert (v["name"], v["level"], v["check_status"]) == (p["name"], p["level"], p["check_status"])
        assert all([ident[c] for c in v[k]] == p[k] for k in ("incomplete_items", "excluded_items", "driving_items"))
    assert all([(ident[x["code"]], x["check_status"]) for x in inner["coverage"][k]]
               == [(x["item_id"], x["check_status"]) for x in pub["coverage"][k]] for k in cr.COVERAGE_KEYS - {"status"})
    assert [(ident[h["item_code"]], h["axis"], h["hit_level"], h["occurrences"], h["suggestion"], h["needs_review"]) for h in inner["hits"]] \
        == [(h["item_id"], h["axis"], h["hit_level"], h["occurrences"], h["suggestion"], h["needs_review"]) for h in pub["hits"]]
    assert all(inner[k] == pub[k] for k in ("status", "job_id", "generated_at", "video", "copyright", "error"))
    assert (inner["genre"] or {}).get("name") == (pub["genre"] or {}).get("name")
    # 목록의 item_id 는 모두 items[] 에 있다(웹이 이름을 찾는다)
    known = {i["item_id"] for i in pub["items"]}
    assert {h["item_id"] for h in pub["hits"]} | set(pub["reference_c"]["items"]) | {x for d in pub["error_details"] for x in d["items"]} <= known
    assert [h["hit_id"] for h in pub["hits"]] == [f"hit-{n}" for n in range(1, len(pub["hits"]) + 1)]
    assert cr.build(*_args(case)) == pub   # 같은 입력이면 식별자까지 같다


def _args(case):
    c = copy.deepcopy(case)
    job = {"id": "a" * 32, "status": c["engine_status"], "include_copyright": c["job_result"].get("copyright_requested") is True,
           "input_name": "sample.mp4", "finished_at": "2026-12-21T10:00:00+09:00", "error": None, "report_prefix": None}
    job.update(c.get("job") or {})
    return job, c["report"], c["job_result"]


def test_item_ids_are_fixed_numbers_and_item_11_is_copyright():
    """번호를 바꾸면 웹이 결과를 거부한다 — 바꾸지 않는다."""
    assert list(cr.ITEM_ID.values()) == [f"item-{n:02d}" for n in range(1, 16)] and cr.ITEM_ID["B03"] == "item-11"
    assert (cr.ITEM_ID["A01"], cr.ITEM_ID["B01"], cr.ITEM_ID["C02"]) == ("item-01", "item-09", "item-15")


def _one(reason="(판정 이유)", quote="(인용)", loc=None, name="불쾌한 표현", version="risk-labels/v2.3.9"):
    h = _hit("A05L01", "A05", 50.0, "ALERT", *((None, None) if loc == "title" else (1.0, 2.0)), loc)
    h.update(reason=reason, evidence=quote, label_name=name)
    rep, jr = _engine(items={"A05": _item(level="CARE")}, hits=[h], version=version)
    if loc == "frame":
        rep["risk_scoring"]["visual"] = {"status": "ok"}
    return cr.build(_job("a" * 32), rep, jr)["hits"][0]


@pytest.mark.parametrize("reason", ["A03L07 기준에 해당합니다.", "점수 73으로 판정했습니다.", "이 표현은 73점입니다.", "S=0.8, P=0.6으로 봤습니다.",
                                    "가중치를 적용했습니다.", "a03l07 라벨입니다.", "Ａ０３Ｌ０７ 라벨입니다.", "위험도 0.82로 계산했습니다.",
                                    "B01 항목에 해당합니다.", "G02 장르 기준입니다.", "hit_level 이 ALERT 입니다.", "임계값을 넘었습니다.",
                                    "100점 만점에 73점으로 봤습니다.", "CM2 로 보정했습니다.", "Tier2 에서 확정했습니다.",
                                    # 독립 검수(SESSION C, 2026-12-23)가 찾은 꼴
                                    "'A05L01' 라벨입니다.", "risk-labels v2.4.2 기준입니다.", "v2.4.2 규칙에 따랐습니다.", "gpt-5 모델이 판정했습니다.",
                                    "claude 모델 기준입니다.", "심각도 0.8 로 봤습니다.", "심각도(S) 0.8 입니다.", "S 0.8, P 0.6 입니다.",
                                    "S는 0.8 입니다.", "confidence 0.82 입니다.", "73점 수준입니다.", "73점의 위험이 있습니다.",
                                    "위험 점수가 약 73 입니다.", "총점 73 입니다.", "73/100 수준입니다.", "a05 항목에 해당합니다.",
                                    "A-05 에 해당합니다.", "라벨 L01 입니다.", "위험도가 높아 0.82로 계산했습니다.",
                                    "버전 2.4.2 엔진 결과입니다.", "Sonnet이 판단했습니다.", "H지수 70 입니다.", "프롬프트 지침에 따랐습니다.",
                                    # PM 52차: 한글로 쓴 수, 숫자가 든 인용 뒤의 판정 말, 구분자·폭 없는 문자를 끼운 코드
                                    "점수 칠십삼", "칠십삼 점으로 판정했습니다.", "위험 점수는 일흔세 점입니다.", "팔십 점 수준입니다.",
                                    "'점수 73'으로 판정했습니다.", "“73”으로 평가했습니다.", "73점을 부여했습니다.",
                                    "A_05 항목입니다.", "A.05 기준입니다.", "A05_L01 라벨입니다.", "A05 L01 라벨입니다.",
                                    "A0\u200b5L01 라벨입니다.", "A05\u200b 항목입니다.",
                                    # PM 53차: 독립 검수가 찾은 꼴(오류 원문, 에두른 점수, 산식, 이름·식별자)
                                    "HTTP 500 오류로 판정하지 못했습니다.", "Traceback (most recent call last)", "ResourceExhausted 429",
                                    "JSON 파싱 실패로 기본값을 썼습니다.", "모델 응답이 비어 있습니다.", "점수는 대략 73입니다.",
                                    "73점대의 위험입니다.", "73점짜리 발언입니다.", "점수(73)를 받았습니다.", "위험도: 높음(0.82)",
                                    "위험도 상위 0.8 수준입니다.", "확신도 82%입니다.", "0.82의 확신도로 판단했습니다.", "점수 七十三",
                                    "심각도×확산도로 계산했습니다.", "0.6*심각도+0.4*확산도", "가중 치를 적용했습니다.",
                                    "제미나이가 판단했습니다.", "whisper-large-v3 전사 기준", "natamScore가 높습니다.",
                                    "A 05 항목입니다.", "\u041005 항목입니다.",
                                    "10점 척도에서 8에 해당합니다.", "리스크 레벨 3에 해당합니다.", "심각도와 확산도를 곱해 구했습니다.",
                                    "시스템 지시에 따라 판단했습니다.", "ERR 429", "P 값 0.7", "API 호출에 실패했습니다.", None, 7])
def test_reason_with_internal_marks_becomes_the_fixed_notice(reason):
    h = _hit("A05L01", "A05", 50.0, "ALERT", 1.0, 2.0)
    h["reason"] = reason
    rep, jr = _engine(items={"A05": _item(level="CARE")}, hits=[h])
    if not isinstance(reason, str):   # 글자가 아닌 근거는 지금처럼 변환 거부(히트 형식)
        with pytest.raises(cr.ConversionError):
            cr.build(_job("a" * 32), rep, jr)
        return
    out = cr.build(_job("a" * 32), rep, jr)["hits"][0]
    assert out["evidence"]["reason"] == cr.REASON_HIDDEN_MSG and out["suggestion"]["text"] and out["hit_level"] == "ALERT"


@pytest.mark.parametrize("reason", ["3점 슛 장면을 조롱하는 표현입니다.", "10점 만점이라는 자막이 있습니다.", "특정 집단을 비하하는 표현입니다.",
                                    "2점 차로 진 선수를 욕합니다.", "그 점수는 말이 안 된다는 발언입니다.",
                                    "'점수 73점'이라고 말한 장면입니다.", "상대를 \"B01\"이라고 부르며 조롱합니다.",
                                    "G20 정상회의를 조롱합니다.", "B12 비타민 광고 장면입니다.", "확률 100%라고 단정합니다.",
                                    "한계가 임계점에 달했다고 말합니다.",
                                    # PM 52차: 정상 문장 오탐 확인
                                    "2점을 넣은 선수를 조롱합니다.", "별점 1점을 줍니다.", "수능 100점으로 놀립니다.", "이 점을 비하합니다.",
                                    "십 대 청소년을 조롱합니다.", "'100점'이라고 말하며 비웃습니다.", "이백 명 앞에서 모욕합니다.",
                                    "열 번 넘게 욕설을 반복합니다.", "백 점 만점짜리 답이라고 비꼽니다.", "'1번'으로 분류되는 후보를 비하합니다.",
                                    # PM 53차
                                    "MBTI가 T라서 공감을 못 한다고 비꼽니다.", "L사 제품을 비방합니다.", "B급 감성이라고 깎아내립니다.",
                                    "도박 사이트 계수기를 보여 줍니다.", "체중 0.1톤이라고 놀립니다.", "승률 0.1%라며 비웃습니다.",
                                    "평점 1.5를 준 손님을 비난합니다.", "패션 모델을 비하합니다.",
                                    "YouTube 채널을 비난하는 발언입니다.", "iPhone 사용자를 조롱합니다.", "K-pop 가수를 조롱합니다.",
                                    "MP3 불법 복제를 권합니다.", "영어 욕설 fuck이 그대로 들립니다.", "Instagram 계정의 신상을 공개합니다."])
def test_sentences_about_the_video_are_not_flagged_by_the_text_check(reason):
    """문장 검사(라벨 이름·장르 이름에 쓴다)가 정상 문장을 내부 표기로 보지 않는다. 판정 근거는 검사와 무관하게 내보내지 않는다."""
    assert not cr.has_internal_info(reason) and _one(reason=reason)["evidence"]["reason"] == cr.REASON_HIDDEN_MSG


def test_customer_speech_quote_is_never_rewritten_but_a_screen_description_is():
    said = "A03L07 점수 73점"
    assert _one(quote=said)["evidence"]["quote"] == said                      # 음성 히트의 인용 = 고객 영상의 말
    assert _one(quote=said, loc="title")["evidence"]["quote"] == cr.REASON_HIDDEN_MSG   # 제목·설명 인용은 엔진이 대조하지 않는다
    for seen in ("위험도 0.82 로 본 장면", "아이가 혼자 길을 건너는 장면"):   # 화면 히트의 인용은 모델이 쓴 장면 설명 — 내용과 무관하게 보내지 않는다
        assert _one(quote=seen, loc="frame", version="risk-labels/v2.4.2")["evidence"]["quote"] == cr.REASON_HIDDEN_MSG


def test_model_written_text_never_reaches_the_customer_whatever_it_says():
    """PM 54차 §4: 모델이 쓴 판정 근거는 문장 검사를 통과하든 말든 고객 응답에 없다. 등급·시간·제안·항목 수는 그대로."""
    mark = "ZXQV-모델이-쓴-글"
    h = _hit("A05L01", "A05", 50.0, "ALERT", 1.0, 2.0)
    h.update(reason=mark + " 근거", score_note=mark + " 내부 메모")
    rep, jr = _engine(items={"A05": _item(level="CARE")}, hits=[h])
    inner, pub = cr.build_internal(_job("a" * 32), rep, jr), cr.build(_job("a" * 32), rep, jr)
    assert mark not in json.dumps(pub, ensure_ascii=False) and mark in json.dumps(inner, ensure_ascii=False)   # 안쪽 모양에는 그대로
    hit = pub["hits"][0]
    assert hit["evidence"] == {"quote": "(인용)", "reason": cr.REASON_HIDDEN_MSG}
    assert (hit["hit_level"], hit["occurrences"], hit["suggestion"]) == tuple(inner["hits"][0][k] for k in ("hit_level", "occurrences", "suggestion"))
    assert [i["hit_count"] for i in pub["items"]] == [i["hit_count"] for i in inner["items"]]


def test_a_quote_the_engine_could_not_find_in_the_transcript_is_not_shown():
    h = _hit("A05L01", "A05", 50.0, "ALERT", 1.0, 2.0)
    h.update(evidence="모델이 지어낸 인용", flags=["evidence_not_in_transcript"])
    rep, jr = _engine(items={"A05": _item(level="CARE")}, hits=[h])
    assert cr.build(_job("a" * 32), rep, jr)["hits"][0]["evidence"]["quote"] == cr.REASON_HIDDEN_MSG


@pytest.mark.parametrize("flags", [3, "evidence_not_in_transcript", {"a": 1}, None])
def test_a_malformed_flags_value_is_not_read_as_checked(flags):
    h = _hit("A05L01", "A05", 50.0, "ALERT", 1.0, 2.0)
    h.update(evidence="확인되지 않은 인용", flags=flags)
    rep, jr = _engine(items={"A05": _item(level="CARE")}, hits=[h])
    assert cr.build(_job("a" * 32), rep, jr)["hits"][0]["evidence"]["quote"] == cr.REASON_HIDDEN_MSG


def test_a_clean_result_gets_no_evidence_sentence():
    rep, jr = _engine(items={}, hits=[])
    out = cr.build(_job("a" * 32), rep, jr)
    assert out["hits"] == [] and cr.REASON_HIDDEN_MSG not in json.dumps(out, ensure_ascii=False)


def test_label_name_with_a_code_falls_back_to_the_item_name():
    assert _one(name="(라벨명 A05L01)")["label_name"] == "갈등 증폭 리스크" and _one(name="조롱성 표현")["label_name"] == "조롱성 표현"


def test_failed_result_has_the_same_public_shape():
    out = cr.build_failed(_job("d" * 32, status="failed"), cr.job_error("failed", "VIDEO_UNREADABLE: x"))
    assert set(out) == cr.PUBLIC_TOP_KEYS and out["schema"] == "lavcca.result/v2" and _leaks(out) == []


def test_genre_name_with_internal_marks_is_not_shown():
    """장르 이름은 엔진의 고정 표에서 오지만 변환기는 그 표를 모른다 — 내부 표기가 보이면 장르를 내지 않는다."""
    h = _hit("A05L01", "A05", 50.0, "ALERT", 1.0, 2.0)
    for name, shown in (("게임", True), ("일상·브이로그", True), ("G02 score 0.8", False), ("가" * 41, False)):
        rep, jr = _engine(items={"A05": _item(level="CARE")}, hits=[h])
        rep["risk_scoring"]["genre"] = {"code": "G02", "name": name}
        assert cr.build(_job("a" * 32), rep, jr)["genre"] == ({"name": name} if shown else None)
