"""Generate synthetic risk-labels v2.4.2 (ai PR #37 후보, 미병합) outputs with visual(화면) judgment — 16 cases.
Pure engine functions only (risk_labels.evaluate·mark_visual_unchecked·frames_scope·apply_copyright). No LLM / network /
ffmpeg. All text is virtual. Usage: python gen_engine_v242_visual_synthetic.py <ai repo @ pr37> <out dir>

화면 판정 배선은 ai mvp_ver_1_9_2.assess_risk_labels(921~1030행)를, 프레임 준비 실패는 4310~4321행을,
워커 jobs 행(status·error)은 apps/worker/worker.py run_job(667~705행)을 그대로 흉내 낸다."""
import json
import re
import runpy
import subprocess
import sys
import tempfile
from pathlib import Path

ai, out = Path(sys.argv[1]), Path(sys.argv[2])
sys.path.insert(0, str(ai))
import risk_labels as r  # noqa: E402

VER = tuple(int(x) for x in re.search(r"v(\d+)\.(\d+)\.(\d+)", r.VERSION).groups())
assert VER == (2, 4, 2), r.VERSION
REF = subprocess.run(["git", "-C", str(ai), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
VF_VERSION = re.search(r'^VERSION = "([^"]+)"', (ai / "visual_frames.py").read_text(encoding="utf-8"), re.M).group(1)
G = "G02"
GENRE = {"code": G, "name": r.GENRES[G]["name"], "source": "auto", "reason": "(내부 이유)"}
SEG = {i: (i * 10.0, i * 10.0 + 4.0, f"(가상 자막 {i})") for i in range(40)}
FR = {i: round(i * 12.5, 2) for i in range(24)}   # visual_frames.prepare frames: (번호, 초, 자막) → 번호 → 초
STATS = {"version": VF_VERSION, "keyframes": 31, "frames": len(FR), "sheets": 6, "per_sheet": 4, "max_frames": 96,
         "sheet_bytes": 480000, "prepare_sec": 3.1}
TEXT = r.checkable_labels(True, G)
VIS = r.visual_only(r.checkable_labels(True, G, visual=True), TEXT)
NOTE = "(내부 판정 근거: S·P·CM 을 고른 이유)"
COPY_LEVEL = {"HIGH": "DANGER", "MEDIUM": "ALERT", "LOW": "CARE", "SAFE": "SAFE"}


def text_label(item):   # 그 항목의 자막(발화) 라벨 하나
    return next(c for c in TEXT[item] if set(r.ALL_LABELS[c][1]) & r.SENTENCE_MEDIA)


def thit(label, seg, ev=None, s=0.8, p=0.8, status="hit"):
    return {"label": label, "segment": seg, "status": status, "hit_grade": "direct", "s": s, "p": p, "cm": "CM2",
            "evidence": ev or f"(가상 자막 {seg})", "reason": "(판정 이유)", "score_note": NOTE, "manual_review": False}


def mhit(label, loc):
    return {"label": label, "location": loc, "status": "hit", "hit_grade": "direct", "s": 0.8, "p": 0.8, "cm": "CM2",
            "evidence": "(가상 제목)", "reason": "(판정 이유)", "score_note": NOTE, "manual_review": False}


def vhit(label, frame, frame_end=None, ev="(가상 화면 묘사: 인물이 상대를 향해 위협하는 손짓)", reason="(화면 판정 이유)",
         s=1.0, p=1.0, cm="CM2", status="hit", note=NOTE, **kw):
    h = {"label": label, "frame": frame, "status": status, "hit_grade": kw.pop("hit_grade", "direct"), "s": s, "p": p, "cm": cm,
         "evidence": ev, "reason": reason, "manual_review": False, **kw}
    if frame_end is not None:
        h["frame_end"] = frame_end
    if note is not None:
        h["score_note"] = note
    return h


def assess(text_hits=(), vis_hits=(), visual="ok", has_meta=True, failed=(), budget_axes=(), uncertain=(), gaps=None,
           vis_error=None, force_no_labels=False):
    """mvp_ver_1_9_2.assess_risk_labels 의 화면 배선. visual: ok·failed·budget_exceeded·no_frames·off.
    force_no_labels: 지금 라벨 세트(기본·G01~G20)는 모두 화면 라벨이 있어 no_labels 가 실제로 나오지 않는다 — 모양 확인용으로 비운다."""
    text = r.checkable_labels(has_meta, G)
    frames = [] if visual in ("no_frames", "off") else [(i, s, "(가상 자막)") for i, s in FR.items()]
    parts = ["sheet"] if frames else []
    checkable = r.checkable_labels(has_meta, G, visual=bool(frames and parts))
    vis_checkable = r.visual_only(checkable, text)
    vis_codes = set() if force_no_labels else {c for codes in vis_checkable.values() for c in codes}
    if force_no_labels:
        checkable = text
    stats = dict(STATS) if frames else {"version": VF_VERSION, "error": "RuntimeError: (가상) 키프레임 추출 실패", "prepare_sec": 0.4}
    vis_info = None if visual == "off" else {**stats, "requested": True, "labels": len(vis_codes), "hits": 0,
                                             "status": "ok" if vis_codes else ("no_frames" if not frames else "no_labels")}
    raw = list(text_hits)
    if visual in ("failed", "budget_exceeded"):   # 화면 호출 실패 → 화면 라벨만 미검사(992~997행)
        checkable = text
        vis_info.update(status=visual, error=vis_error)
    elif vis_info and vis_info["status"] == "ok":
        raw += [h for h in vis_hits if h["label"] in vis_codes]
        vis_info["uncertain"] = []
    meta_fields = list(r.META_LOCATIONS) if has_meta else []
    res = r.evaluate(raw, list(uncertain), SEG, checkable, set(failed), False, GENRE, budget_axes=set(budget_axes),
                     meta_fields=meta_fields, transcript_gaps=gaps, frames={i: s for i, s, _ in frames})
    if vis_info is not None:
        vis_info["hits"] = sum(1 for h in res["hits"] if h.get("location") == r.FRAME_LOCATION)
        res["visual"] = vis_info
        if vis_info["status"] == "no_frames":   # 23c735b: 프레임 준비 실패로 빠진 화면 라벨도 visual_unchecked
            vis_codes = {c for codes in r.visual_only(r.checkable_labels(has_meta, G, visual=True), text).values() for c in codes}
        r.mark_visual_unchecked(res, vis_codes)
        res["scan_scope"]["frames"] = r.frames_scope(vis_info["status"])
    return res


def report(res, budget=(), unknown=(), cr="LOW", requested=True, asr="gemini"):
    """mvp_ver_1_9_2 4368~4401행 meta 중 워커·변환기가 읽는 칸. natam_* 는 저작권 반영 전(to_natam 시점) 값."""
    meta = {"duration_sec": 287.0, "asr_engine": asr, "llm_cost_usd": 0.12,
            "natam_evaluation_status": res["evaluation_status"], "natam_transient": bool(res["transient"]),
            "natam_failed_axes": res.get("failed_axes") or [], "transcript_gaps": res["transcript_gaps"],
            "llm_budget_exceeded": [dict(e) for e in budget], "llm_result_unknown": [dict(e) for e in unknown]}
    rep = {"meta": meta, "risk_scoring": res, "natam_risk": {"overall_b": "x"}}
    if requested:
        rep["copyright"] = {"summary": {"overall_risk_level": cr, "overall_risk_score": 7}} if cr else None
    r.apply_copyright(res, COPY_LEVEL.get(cr), requested=requested)
    return rep


def job_result(requested, ok):
    return {"copyright_requested": requested, "copyright_ok": ok, "duration_sec": 287.2, "llm_cost_usd": 0.31,
            "input": "s3://lavcca-dev-customer-uploads/uploads/x/a.mp4"}


def worker_row(rep, copyright_ok):
    """worker.run_job 667~705행(Tier2 보류 없음 가정). 반환 {status, error}."""
    meta = rep["meta"]
    stages = {k: sorted({str(e.get("stage") or "other") for e in meta.get(k) or []}) for k in ("llm_budget_exceeded", "llm_result_unknown")}
    fail = ["NATAM 평가 실패(전 항목 미판정)"] if meta["natam_evaluation_status"] == "failed" else []
    if stages["llm_budget_exceeded"]:
        return {"status": "failed" if fail else "partial",
                "error": f"LLM_BUDGET_EXCEEDED: 분석 예산 한도로 일부 미판정(단계 {'·'.join(stages['llm_budget_exceeded'])}) — SAFE 로 읽지 말 것"
                         + (". " + ", ".join(fail) if fail else "")}
    if stages["llm_result_unknown"] and fail:
        return {"status": "failed", "error": "LLM_RESULT_UNKNOWN: …"}   # 이 묶음에는 없음
    incomplete = meta["natam_evaluation_status"] == "partial"
    row = {"status": "ok" if copyright_ok is not False and not incomplete else "partial", "error": None}
    if incomplete:
        axes = meta["natam_failed_axes"]
        gaps = {a: v for a, v in rep["risk_scoring"]["axes"].items() if v.get("incomplete")}
        if gaps and all(v.get("record_only") for v in gaps.values()) and not axes and copyright_ok is not False:
            items = "·".join(i for v in gaps.values() for i in v.get("incomplete_items") or []) or "·".join(gaps)
            row["error"] = f"PARTIAL_RECORD_ONLY: 기록용 항목 일부 판정 불가({items}) — 최종 등급 축은 완전, 판정 불가 항목은 SAFE 로 읽지 말 것"
        else:
            row["error"] = "NATAM 일부 미검사: " + (f"{'·'.join(axes)}축 판정 실패" if axes else "판정 불가 항목 있음") + " — SAFE 로 읽지 말 것"
    return row


cases = {}


def add(key, group, memo, rep, copyright_requested=True, copyright_ok=True, row=None):
    cases[key] = {"group": group, "memo": memo, "report": rep, "job_result": job_result(copyright_requested, copyright_ok),
                  "job": row or worker_row(rep, copyright_ok), "engine_status": rep["risk_scoring"]["evaluation_status"]}


# 1) 기존 v2.3.9 fixture 7개 사례: 같은 생성기·같은 입력을 v2.4.2 엔진으로(화면 판정 끔 = visual 키 없음)
with tempfile.TemporaryDirectory() as tmp:
    argv, sys.argv = sys.argv, [str(Path(__file__).with_name("gen_engine_v238_synthetic.py")), str(ai), tmp]
    runpy.run_path(sys.argv[0], run_name="__main__")
    sys.argv = argv
    old = json.loads(next(Path(tmp).glob("engine_v*_synthetic.json")).read_text(encoding="utf-8"))
OLD_ERRORS = {"budget_exceeded": "LLM_BUDGET_EXCEEDED: 축 B", "c_only_uncertain": "PARTIAL_RECORD_ONLY: C02"}   # test_engine_v239_compat 와 같다
for name, c in old["cases"].items():
    cases[f"c01_{name}"] = {"group": 1, "memo": "v2.3.9 fixture 와 같은 입력, v2.4.2 엔진 재생성(화면 끔). 변환 결과가 v2.3.9 판과 같아야 함(버전 문자열 제외)",
                            "report": c["report"], "job_result": c["job_result"],
                            "job": {"status": c["engine_status"], "error": OLD_ERRORS.get(name)}, "engine_status": c["engine_status"]}

A06T, B02T = text_label("A06"), text_label("B02")
A06V, B02V = VIS["A06"][0], VIS["B02"][0]
BASE_T = [thit("A05L01", 20, s=0.6, p=0.6)]

add("c02_visual_hits_with_subtitle", 2, f"화면 정상. {A06V} 화면 히트 2건(단일 프레임 3, 프레임 8~10) + 같은 항목 A06 자막 히트 {A06T}. "
    "E-2: occurrences location=frame + 시간, frame_idx·칸 번호 없음. E-5: 화면 히트 제안에 '발언' 없음",
    report(assess(BASE_T + [thit(A06T, 6)], [vhit(A06V, 3), vhit(A06V, 8, 10)])))
add("c03_visual_ok_no_hit", 3, "화면 정상, 화면 히트 없음. 화면 라벨은 검사 완료 — 미검사 사유 없음",
    report(assess(BASE_T)))
add("c04_visual_failed_no_meta", 4, "화면 판정 실패(JSON 파싱 실패·MAX_TOKENS 상당), meta 기록 없음, 워커 ok. "
    "visual_unchecked.reason=evaluation_failed. E-3: check_reason≠media_not_supported, E-4: 영향 항목 SAFE 금지",
    report(assess(BASE_T, visual="failed", vis_error="ValueError: JSON 파싱 실패")))
BUDGET_EV = {"stage": "risk", "scope": "job", "model": "(가상 모델)"}
add("c05_visual_budget_exceeded", 5, "화면 예산 소진 + meta.llm_budget_exceeded[stage=risk] + 워커 partial(LLM_BUDGET_EXCEEDED). "
    "visual_unchecked.reason=budget_exceeded. E-3·E-4",
    report(assess(BASE_T, visual="budget_exceeded", vis_error="LLMBudgetExceeded: 403 LLM_BUDGET_EXCEEDED"), budget=[BUDGET_EV]))
add("c06_visual_and_b_budget_exceeded", 6, "화면 예산 소진 + 자막 B축 예산 소진(NOT_CHECKED/budget_exceeded) 동시. 워커 partial. E-3·E-4",
    report(assess(BASE_T, visual="budget_exceeded", failed={"B"}, budget_axes={"B"}, vis_error="LLMBudgetExceeded: 403 LLM_BUDGET_EXCEEDED"),
           budget=[BUDGET_EV, BUDGET_EV]))
add("c07_visual_result_unknown", 7, "화면 응답 불명확 meta.llm_result_unknown[stage=risk], 워커 ok(판정 누락 없음 → unknown_hit 아님). "
    "visual_unchecked.reason=evaluation_failed. E-3·E-4",
    report(assess(BASE_T, visual="failed", vis_error="LLMResultUnknown: UPSTREAM_ERROR"),
           unknown=[{"stage": "risk", "reason": "UPSTREAM_ERROR", "model": "(가상 모델)"}]))
add("c08_no_frames", 8, "프레임 준비 실패(no_frames, 23c735b): visual_unchecked.reason=no_frames, scan_scope.frames not_checked/no_frames. "
    "워커 ok. E-3·E-4", report(assess(BASE_T, visual="no_frames")))
add("c08_no_labels", 8, "no_labels: 프레임은 있으나 화면 라벨 0(현재 라벨 세트로는 발생 불가 — 모양 확인용). visual_unchecked 없음",
    report(assess(BASE_T, force_no_labels=True)))
add("c08_visual_off", 8, "화면 판정 끔: visual 키 없음, scan_scope.frames not_checked/engine_does_not_read. 화면 라벨은 엔진 미지원 매체(기존 규칙)",
    report(assess(BASE_T, visual="off")))
add("c09_identity_guess", 9, f"{B02V} 화면 히트, 근거·이유의 인물 짐작을 엔진이 지움(strip_identity_guess) → flags identity_guess, manual_review. "
    "고객 needs_review=true, 실존 인물 짐작 문구 없음",
    report(assess(BASE_T, [vhit(B02V, 5, ev="무대 위 홍길동 추정 인물이 상대를 밀치는 장면(가상)",
                                reason="화면 속 행동이 폭력으로 보일 수 있습니다 (홍길동으로 보이는 사람)")])))
add("c10_frame_refs_stripped", 10, f"{B02V} 화면 히트 근거에 칸 번호 '[3] 칸에'·'[3]~[4] 칸에서' — strip_frame_refs 로 지워짐, "
    "인용부호 안 '[3] 번 출구'는 화면 글자라 유지. E-2: 인용부호 밖 [숫자] 없음",
    report(assess(BASE_T, [vhit(B02V, 3, 4, ev="[3] 칸에 가상 인물이 표지판 앞에서 주먹을 휘두르고, 표지판에 '[3] 번 출구' 글자가 보임",
                                reason="[3]~[4] 칸에서 위협하는 동작이 이어집니다")])))
add("c11_visual_score_note_none", 11, f"{B02V} 화면 히트 score_note=None(모델이 칸을 비움). 현행 변환 규칙은 score_note 없는 히트를 ConversionError — "
    "화면 히트에 같은 규칙을 둘지 미정(PM·엔진 결정 필요). 공통 수용 시험에서 뺀다",
    report(assess(BASE_T, [vhit(B02V, 6, note=None)])))
add("c12_visual_hold_safe_uncounted", 12, "화면 히트가 보류(hold)·SAFE(낮은 점수)·미집계(CM0 기각)뿐 — 고객 hits 에 화면 히트 없음(D4)",
    report(assess(BASE_T, [vhit(B02V, 2, status="hold"), vhit(VIS["A06"][1], 4, s=0.2, p=0.2, cm="CM1", cm_evidence="(가상) 풍자 맥락", hit_grade="indirect", support_signal="(가상 보조 신호)"),
                           vhit(VIS["A03"][0], 7, cm="CM0", cm_evidence="(가상) 뉴스 화면 인용 — 기각 근거")])))
THUMB = next(c for c in sorted(r.THUMBNAIL_LABELS) if c in TEXT.get(r.item_of(c), ()))
add("c13_thumbnail_title_hit", 13, f"썸네일 라벨 {THUMB} 제목 히트 — 항목 {r.item_of(THUMB)} unchecked_labels 에 남아 일부 검사(썸네일 미검사). 화면 정상",
    report(assess(BASE_T + [mhit(THUMB, "title")])))
add("c14_merged_subtitle_hit", 14, f"{B02T} 자막 히트 2건(구간 4·5, 다른 근거)이 merged_from 으로 합쳐짐. 화면 정상. merged_from 미노출",
    report(assess([thit(B02T, 4, ev="(가상 자막 4)"), thit(B02T, 5, ev="(가상 자막 5)")])))
add("c15_fallback_transcript_gaps", 15, "대체 전사(aws_transcribe) 손상 구간 transcript_gaps reason=audio_unreadable. 화면 정상. "
    "자막 근거 빠짐 → SAFE 금지·partial(R4)",
    report(assess(BASE_T, gaps=[{"start": 14.0, "end": 30.0, "reason": "audio_unreadable"}]), asr="aws_transcribe"))
add("c16_no_meta_visual_ok", 16, "제목·설명 없음(meta_fields 없음, scan_scope title·description not_provided) + 화면 정상 + 화면 히트 1건(count 5 → DANGER: E-5 의 DANGER 제안 문구 확인용)",
    report(assess(BASE_T, [vhit(B02V, 9, count=5)], has_meta=False)))

assert len({c["group"] for c in cases.values()}) == 16
out.mkdir(parents=True, exist_ok=True)
doc = {"_note": f"합성 엔진 출력 — ai {REF[:7]}({r.VERSION.replace('/', ' ')}, PR #37 병합본 main — 트리는 후보 49b56a9 와 같다) risk_labels 순수 함수로 생성. "
                "화면 판정 16종(그룹 1~16). 가상 문구만, 실제 영상·고객 데이터 없음. "
                f"생성: tests/fixtures/gen_engine_v242_visual_synthetic.py <ai 저장소({REF[:7]})> tests/fixtures",
       "engine_ref": REF, "version": r.VERSION, "cases": cases}
(out / "engine_v242_visual_synthetic.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
for k, c in cases.items():
    vis = c["report"]["risk_scoring"].get("visual") or {}
    vu = {i: v["visual_unchecked"]["reason"] for i, v in c["report"]["risk_scoring"]["items"].items() if v.get("visual_unchecked")}
    fh = [(h["label"], h["start_sec"], h["end_sec"], h["level"], h["status"]) for h in c["report"]["risk_scoring"]["hits"] if h.get("location") == "frame"]
    print(k, c["engine_status"], c["job"], vis.get("status"), vu, fh)
