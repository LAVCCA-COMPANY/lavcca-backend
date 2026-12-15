"""proxy_d8_race.py — run_isolated_0014.sh 가 부른다(로컬 컨테이너 전용, pg8000 필요). 실제 llm_proxy.generate 를 lavcca_llm_proxy
로그인으로 실제 0012(+0014) 함수에 붙여 동시에 돌린다. Gemini·ECS·토큰만 가짜. 출력: 한 줄 JSON 요약.
인자: <host> <port> <password> <job> <attempt> <scenario> [container]
scenario: long(12호출·동시4) short(5호출) exhaust(실비 큼) timeout(멈춘 pending) dup(같은 call_id 6) settle(대기 중 태스크 멈춤)
          cancel(대기 중 작업 정산) slots(Lambda 슬롯 SLOTS 개 흉내 + 엔진 동시 6 + 상태 기록 스레드)
STAGE_PLAN(0015, run_isolated_0015.sh): "tier2:9,risk:3" → 호출 순서대로 x-lavcca-stage 를 붙이고 단계별 결과를 따로 센다.
          RISK_OUT_TOKENS: risk 호출만 다른 출력 토큰(기본 = 시나리오 값).
엔진 흉내: 429 면 retryDelay(없으면 짧은 백오프)만큼 기다렸다 새 call_id 로 최대 8번(ai ca30843: 모델당 4 × 2 모델)."""
import re
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "apps" / "lambdas"))
import pg8000.native  # noqa: E402

import llm_proxy      # noqa: E402

host, port, pw, job, att, scen = sys.argv[1:7]
container = sys.argv[7] if len(sys.argv) > 7 else ""
os.environ.update({"LLM_MAX_OUTPUT_TOKENS": "16384", "LLM_OUTPUT_RESERVE_FACTOR": "2",
                   "LLM_PRICES_PER_1M": json.dumps({"gemini-3.8-flash": {"in": 1.5, "out": 7.5}}),
                   "LLM_BUDGET_WAIT_SEC": os.getenv("WAIT", "20"), "LLM_BUDGET_RETRY_SEC": os.getenv("RETRY", "1"),
                   "COUNT_TOKENS_PER_MIN": "1000"})
SLOTS = int(os.getenv("SLOTS", "0"))
slot = threading.BoundedSemaphore(SLOTS) if SLOTS else None
writer = {"ok": 0, "throttled": 0}
OUT_TOKENS = {"exhaust": 14000}.get(scen, 3000)      # 실제 출력(생각 포함) 토큰
GEN_SEC = float(os.getenv("GEN_SEC", "1.0"))

tl = threading.local()


def _db():
    if not hasattr(tl, "db"):                         # Lambda 인스턴스마다 연결 1개 흉내
        d = llm_proxy.Db({})
        d._connect = lambda: pg8000.native.Connection(user="lavcca_llm_proxy", password=pw, host=host, port=int(port), database="postgres")
        tl.db = d
    return tl.db


lock, live = threading.Lock(), {"now": 0, "max": 0, "gen": 0}


def fake_gemini(model, method, body, timeout, key=None):
    if method == "countTokens":
        return 200, b'{"totalTokens": 4000}'
    with lock:
        live["now"] += 1; live["gen"] += 1; live["max"] = max(live["max"], live["now"])
    time.sleep(GEN_SEC)
    with lock:
        live["now"] -= 1
    out = int(os.getenv("RISK_OUT_TOKENS", OUT_TOKENS)) if getattr(tl, "stage", None) == "risk" else OUT_TOKENS
    return 200, json.dumps({"candidates": [], "usageMetadata": {"promptTokenCount": 4000, "candidatesTokenCount": out - 500,
                                                                  "thoughtsTokenCount": 500}}).encode()


llm_proxy.db = _db
llm_proxy._gemini = fake_gemini
llm_proxy._clients["secret"] = (float("inf"), {"gemini_api_key": "fake-not-a-key"})   # B단계 Secret 캐시 형식(만료, 값). 실제 Secret 없음
llm_proxy.task_owner = lambda tid: (job, att) if not os.path.exists(f"/tmp/d8_gone_{job}") else None
ctx = {"job": job, "attempt": att, "principal": "jihu", "task": "0" * 32}
body = json.dumps({"contents": [{"role": "user", "parts": [{"text": "chunk"}]}], "generationConfig": {"maxOutputTokens": 65536}}).encode()


def invoke(call_id):
    """Lambda 1회. SLOTS 가 있으면 예약 동시성 흉내(빈 슬롯 없으면 429 throttle, Lambda URL 과 같음)."""
    if slot and not slot.acquire(blocking=False):
        return 429, "LAMBDA_THROTTLE", None
    try:
        h = {"x-lavcca-call-id": call_id, **({"x-lavcca-stage": tl.stage} if getattr(tl, "stage", None) else {})}
        r = llm_proxy.generate(ctx, "gemini-3.8-flash", body, h)
    finally:
        if slot:
            slot.release()
    if r["statusCode"] == 200:
        return 200, "", None
    m = re.search(r"retryDelay['\"]?\s*[:=]\s*['\"]?(\d+(?:\.\d+)?)s", r["body"])
    return r["statusCode"], json.loads(r["body"])["error"]["message"].removeprefix("lavcca-proxy: "), float(m.group(1)) if m else None


def one(call_id):
    t = time.time()
    tl.stage = stage_of.get(call_id)
    for attempt in range(8 if scen != "dup" else 1):
        st, why, delay = invoke(call_id)
        if st != 429:
            break
        time.sleep(delay if delay is not None else min(0.3 * 2 ** (attempt % 4), 2))
        call_id = str(uuid.uuid4())        # 엔진 재시도 = signer 가 새 call_id
    code = 200 if st == 200 else f"{st}:{why}"
    return code, round(time.time() - t, 1)


def status_writer(stop):
    while not stop.is_set():
        if slot and not slot.acquire(blocking=False):
            writer["throttled"] += 1
        else:
            time.sleep(0.05)
            writer["ok"] += 1
            if slot:
                slot.release()
        time.sleep(0.2)


n = {"long": 12, "short": 5, "exhaust": 12, "timeout": 1, "dup": 6, "settle": 1, "cancel": 1, "slots": 12}[scen]
ids = [str(uuid.uuid4()) for _ in range(n)] if scen != "dup" else [str(uuid.uuid4())] * n
plan = [st for part in filter(None, os.getenv("STAGE_PLAN", "").split(",")) for st in [part.split(":")[0]] * int(part.split(":")[1])]
assert not plan or len(plan) == n, "STAGE_PLAN 호출 수"
stage_of = dict(zip(ids, plan))
if scen == "settle":   # 대기 2초 뒤 태스크가 멈췄다고 표시(Proxy 는 매 대기마다 소유 재확인)
    threading.Timer(2.0, lambda: open(f"/tmp/d8_gone_{job}", "w").close()).start()
t0 = time.time()
stop = threading.Event()
if scen == "slots":
    threading.Thread(target=status_writer, args=(stop,), daemon=True).start()
workers = 6 if scen in ("dup", "slots") else 4       # 전사 4 / 교정 4 + 요약·주장 2(엔진 최대 약 6)
with ThreadPoolExecutor(max_workers=workers) as ex:
    res = list(ex.map(one, ids))
stop.set()
codes = {}
for c, _ in res:
    codes[str(c)] = codes.get(str(c), 0) + 1
by_stage = {}
for i, (c, _) in zip(ids, res):
    k = f"{stage_of.get(i, '-')}:{c}"
    by_stage[k] = by_stage.get(k, 0) + 1
print(json.dumps({"scenario": scen, "codes": codes, "by_stage": by_stage, "gemini_calls": live["gen"], "max_concurrent_gemini": live["max"],
                  "sec": round(time.time() - t0, 1), "max_call_sec": max(s for _, s in res), "writer": writer}, sort_keys=True))
