"""Generate synthetic engine outputs with the pinned engine (ai ae0711e, risk-labels v2.3.8) pure functions.
No LLM / network. All text is virtual. Usage: python gen_fixtures.py <ai repo> <out dir>"""
import json
import re
import subprocess
import sys
from pathlib import Path

ai, out = Path(sys.argv[1]), Path(sys.argv[2])
sys.path.insert(0, str(ai))
import risk_labels as r  # noqa: E402

VER = tuple(int(x) for x in re.search(r"v(\d+)\.(\d+)\.(\d+)", r.VERSION).groups())
REF = subprocess.run(["git", "-C", str(ai), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
G = "G02"
GENRE = {"code": G, "name": r.GENRES[G]["name"], "source": "auto", "reason": "(내부 이유)"}
CHECK = r.checkable_labels(True, G)
SEG = {i: (i * 10.0, i * 10.0 + 4.0, f"(가상 자막 {i})") for i in range(40)}
META_LABEL = next(c for codes in CHECK.values() for c in codes if r.ALL_LABELS[c][1] == ("M05",))


def hit(label, seg=None, s=0.8, p=0.8, cm="CM2", status="hit", review=False, loc=None):
    h = {"label": label, "status": status, "hit_grade": "direct", "s": s, "p": p, "cm": cm,
         "evidence": f"(가상 자막 {seg})" if seg is not None else "(가상 제목)", "reason": "(판정 이유)",
         "manual_review": review}
    if VER >= (2, 3, 9):   # v2.3.9: 내부 판정 근거(고객에게 나가면 안 되는 칸)
        h["score_note"] = "(내부 판정 근거: S·P·CM 을 고른 이유)"
    if seg is None:
        h["location"] = loc
    else:
        h["segment"] = seg
    return h


def report(result, cr_level=None, requested=True, duration=287.0):
    rep = {"meta": {"duration_sec": duration, "llm_cost_usd": 0.12, "natam_failed_axes": []},
           "risk_scoring": result, "natam_risk": {"overall_b": "x"}}
    if requested:
        rep["copyright"] = ({"summary": {"overall_risk_level": cr_level, "overall_risk_score": 7}} if cr_level else None)
    r.apply_copyright(result, {"HIGH": "DANGER", "MEDIUM": "ALERT", "LOW": "CARE", "SAFE": "SAFE"}.get(cr_level),
                      requested=requested)
    return rep


def job_result(requested, ok):
    return {"copyright_requested": requested, "copyright_ok": ok, "duration_sec": 287.2, "llm_cost_usd": 0.31,
            "input": "s3://lavcca-dev-customer-uploads/uploads/x/a.mp4"}


cases = {}
# 1) 정상: 위험 히트(자막 2라벨, 제목 1라벨, 보류 없음), 저작권 요청·LOW(CARE)
res = r.evaluate([hit("G02L03", 4), hit("G02L03", 13), hit("A05L01", 20, s=0.6, p=0.6), hit(META_LABEL, loc="title", review=True),
                  hit("C01L01", 30, s=0.4, p=0.4)], [], SEG, CHECK, genre=GENRE)
cases["ok_copyright_care"] = (report(res, "LOW"), job_result(True, True))
# 2) 부분: B축 판정 실패 + A07 판정 불가(위험 히트) + A03 보류만, 저작권 SAFE
res = r.evaluate([hit("A07L02", 8), hit("A03L01", 9, status="hold")], [{"item": "A07", "reason": "(판정 불가 이유)"}],
                 SEG, CHECK, failed={"B"}, genre=GENRE)
cases["partial_b_failed"] = (report(res, "SAFE"), job_result(True, True))
# 3) 예산 소진 축(v2.3.5 budget_exceeded) — 계약 규칙 없음(R1)
res = r.evaluate([hit("A05L01", 3)], [], SEG, CHECK, failed={"B"}, budget_axes={"B"}, genre=GENRE)
cases["budget_exceeded"] = (report(res, "SAFE"), job_result(True, True))
# 4) 전사 못 한 구간(v2.3.8) — 계약 규칙 없음(R4)
res = r.evaluate([], [], SEG, CHECK, genre=GENRE, transcript_gaps=[{"start": 14, "end": 30, "reason": "truncated"}])
cases["transcript_gaps"] = (report(res, "SAFE"), job_result(True, True))
# 5) 저작권 미요청, 위험 없음, 장르 없음(기본 세트)
res = r.evaluate([], [], SEG, r.checkable_labels(False, None), genre=None)
cases["no_copyright_clean"] = (report(res, requested=False), job_result(False, None))
# 6) 저작권 요청 실패(결과 없음) + C축만 판정 불가
res = r.evaluate([], [{"item": "C02", "reason": "(판정 불가)"}], SEG, CHECK, genre=GENRE)
cases["copyright_failed_c_uncertain"] = (report(res, None), job_result(True, False))
# 7) C축만 판정 불가, 저작권 정상 — 엔진·워커 partial(C-12) ↔ 계약 §3-4 고객 ok (R2)
res = r.evaluate([], [{"item": "C02", "reason": "(판정 불가)"}], SEG, CHECK, genre=GENRE)
cases["c_only_uncertain"] = (report(res, "SAFE"), job_result(True, True))

out.mkdir(parents=True, exist_ok=True)
doc = {"_note": f"합성 엔진 출력 — ai {REF[:7]}({r.VERSION.replace('/', ' ')}) risk_labels.evaluate·apply_copyright 로 생성. "
                f"가상 문구만, 실제 영상·고객 데이터 없음. 생성: tests/fixtures/gen_engine_v238_synthetic.py <ai 저장소({REF[:7]})> tests/fixtures",
       "engine_ref": REF, "version": r.VERSION,
       "cases": {k: {"report": rep, "job_result": jr, "engine_status": rep["risk_scoring"]["evaluation_status"]}
                 for k, (rep, jr) in cases.items()}}
(out / f"engine_v{''.join(map(str, VER))}_synthetic.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
for k, c in doc["cases"].items():
    print(k, c["engine_status"])
