"""
llm_proxy.py — Sandbox 전용 LLM Proxy (Lambda 함수 URL, AuthType=AWS_IAM). 설계: PHASE3_EXECUTION_PLAN v2 §2-2, P3-0 결과 §4·§6.

sandbox 태스크에는 Gemini 키도 service_role 도 없다. signer 사이드카(apps/worker/sandbox_signer.py)가 태스크 역할로 SigV4 서명해
아래 세 경로만 보낸다. 그 밖은 404.
  POST  /v1beta/models/{model}:generateContent    Gemini 호출(Proxy 키). 전: lavcca_llm_gate / 후: lavcca_llm_record (0012)
  PATCH /rest/v1/jobs?id=eq.{job}&status=eq.running&attempt_id=eq.{attempt}   워커 상태 기록(허용 열만, 그 작업·시도만)
  POST  /rest/v1/job_steps                          워커 단계 기록(그 작업만, running 일 때만)

소유권(요청마다, 하나라도 어긋나면 403):
  ① 호출자 ARN = assumed-role/<SandboxTask 역할>/<태스크 ID>   (ECS 태스크 역할의 세션명은 태스크 ID)
  ② DescribeTasks(sandbox 클러스터): RUNNING · family · startedBy=job-<id> · 커맨드 --attempt-id   (5분 캐시)
  ③ 작업 토큰(jobtoken, dispatcher 발급): job·attempt 가 ②와 같음
  ④ DB: gate 가 lane=sandbox · running · 현재 attempt · 그 attempt 에 묶인 열린 예약을 다시 본다(상태 기록은 같은 조건의 필터)
HTTP 코드: 엔진은 {429,500,502,503,504} 를 재시도한다(ai ca30843). 예산·중단·소유권 거부는 403(재시도 없음),
  작업당 동시 호출 초과만 429, Proxy 쪽 일시 장애(계량 DB·countTokens)는 503·502.
비용 상한: 호출 전 최악값 = countTokens(무료) 입력 × 입력 단가 + maxOutputTokens(상한 강제) × 출력 단가.
  Gemini 3.x 는 생각 토큰도 maxOutputTokens 안에 들어간다. 응답이 오면 usageMetadata 로 실비, 응답을 못 받으면 최악값(failed).
  Google 이 HTTP 오류로 답한 호출은 과금되지 않으므로 0. Proxy 는 Gemini 를 스스로 재시도하지 않는다(중복 비용 방지).
로그: 작업·call_id·코드·토큰 수·금액만. 본문·키·헤더는 남기지 않는다.
"""
import base64
import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

import jobtoken
from jobmsg import ATTEMPT_ID_RE, JOB_ID_RE
from supa import Supabase, SupabaseError, config as supa_config

MAX_BODY = 6 * 1024 * 1024          # 함수 URL 요청 한도와 같다
PER_CALL_MAX_USD = 1.0              # 0012 gate 의 max_usd 상한과 같다
OWNER_CACHE_SEC = 300
TASK_ID_RE = re.compile(r"^[0-9a-f]{32}\Z")
CALLER_RE = re.compile(r"^arn:aws:sts::\d{12}:assumed-role/([\w+=,.@-]{1,64})/([\w+=,.@-]{1,64})\Z")
GENERATE_RE = re.compile(r"^/v1beta/models/([a-z0-9][a-z0-9.-]{0,63}):generateContent\Z")
GATE_HTTP = {"GRANTED": 200, "DUPLICATE": 409, "TOO_MANY_INFLIGHT": 429}   # 나머지 코드는 전부 403
JOB_FIELDS = {"status", "finished_at", "error", "report_prefix", "llm_cost_usd"}
WORKER_STATUSES = {"running", "ok", "partial", "failed", "retry_later"}
STEP_FIELDS = {"job_id", "name", "sec", "maxrss_mb"}
REASONS = {400: "INVALID_ARGUMENT", 403: "PERMISSION_DENIED", 404: "NOT_FOUND", 409: "ABORTED", 413: "INVALID_ARGUMENT",
           429: "RESOURCE_EXHAUSTED", 502: "UNAVAILABLE", 503: "UNAVAILABLE", 504: "DEADLINE_EXCEEDED"}

_clients = {}
_owner_cache = {}
_open = urllib.request.urlopen      # 테스트에서 바꾼다


class Unavailable(RuntimeError):
    """Proxy 쪽 일시 장애 → 503(엔진이 재시도)."""


def _env(name, default=None):
    v = os.getenv(name, default)
    if v is None:
        raise RuntimeError(f"환경변수 {name} 없음")
    return v


def _client(name):
    if name not in _clients:
        import boto3
        _clients[name] = boto3.client(name)
    return _clients[name]


def _secret() -> dict:
    """{"gemini_api_key", "job_token_key"} — Proxy 전용 시크릿(sandbox 는 읽을 수 없다)."""
    if "secret" not in _clients:
        s = json.loads(_client("secretsmanager").get_secret_value(SecretId=_env("LLM_PROXY_SECRET_ARN"))["SecretString"])
        if not (s.get("gemini_api_key") and s.get("job_token_key")):
            raise RuntimeError("Proxy 시크릿에 gemini_api_key·job_token_key 가 없음")
        _clients["secret"] = s
    return _clients["secret"]


def supabase():
    if "supa" not in _clients:
        c = supa_config()
        if not (c["SUPABASE_URL"] and c["SUPABASE_SERVICE_ROLE_KEY"]):
            raise RuntimeError("Supabase 설정 없음")
        _clients["supa"] = Supabase(c["SUPABASE_URL"], c["SUPABASE_SERVICE_ROLE_KEY"])
    return _clients["supa"]


def prices() -> dict:
    """LLM_PRICES_PER_1M = {"모델": {"in": USD/100만 토큰, "out": ...}}. 여기 없는 모델은 400(허용 목록 겸용).
    shortcut: 모델당 단가 1개(긴 프롬프트 할증 단계 없음) — 할증 모델을 허용하면 높은 쪽 단가를 넣는다."""
    p = json.loads(_env("LLM_PRICES_PER_1M"))
    for m, v in p.items():
        if not (isinstance(v, dict) and all(isinstance(v.get(k), (int, float)) and v[k] > 0 for k in ("in", "out"))):
            raise RuntimeError(f"LLM_PRICES_PER_1M[{m}] 형식 오류")
    return p


def _resp(code: int, body, headers=None) -> dict:
    return {"statusCode": code, "headers": {"content-type": "application/json", **(headers or {})},
            "body": body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)}


def _err(code: int, reason: str) -> dict:
    """Google API 오류 모양 — google-genai 가 APIError(code, status, message)로 읽는다."""
    return _resp(code, {"error": {"code": code, "status": REASONS.get(code, "PERMISSION_DENIED"),
                                  "message": f"lavcca-proxy: {reason}"}})


def _log(**kv):
    print(json.dumps({"proxy": kv}, ensure_ascii=False, default=str))


# ── 소유권 ───────────────────────────────────────────────────────
def caller_task_id(event: dict) -> str | None:
    iam = (((event.get("requestContext") or {}).get("authorization") or {}).get("iam") or {})
    m = CALLER_RE.match(str(iam.get("userArn") or ""))
    if not m or m.group(1) != _env("SANDBOX_TASK_ROLE_NAME") or not TASK_ID_RE.match(m.group(2)):
        return None
    return m.group(2)


def _arg(cmd: list, name: str) -> str | None:
    for i, a in enumerate(cmd[:-1]):
        if a == name:
            return cmd[i + 1]
    return None


def task_owner(task_id: str) -> tuple[str, str] | None:
    """(job_id, attempt_id) 또는 None. 긍정 결과만 5분 캐시(태스크가 멈춰도 DB 조건이 따로 막는다)."""
    hit = _owner_cache.get(task_id)
    if hit and hit[0] > time.time():
        return hit[1]
    try:
        r = _client("ecs").describe_tasks(cluster=_env("SANDBOX_CLUSTER"), tasks=[task_id])
    except Exception as e:
        raise Unavailable(f"DescribeTasks {type(e).__name__}") from e
    t = next((x for x in r.get("tasks") or [] if str(x.get("taskArn", "")).endswith("/" + task_id)), None)
    if not t or t.get("lastStatus") != "RUNNING":
        return None
    family = str(t.get("taskDefinitionArn", "")).rsplit("/", 1)[-1].split(":")[0]
    started = str(t.get("startedBy", ""))
    cmd = next((o.get("command") or [] for o in (t.get("overrides") or {}).get("containerOverrides", [])
                if o.get("name") == _env("CONTAINER_NAME", "worker")), [])
    job, attempt = started[4:], _arg(cmd, "--attempt-id")
    if (family != _env("SANDBOX_TASK_FAMILY") or not started.startswith("job-") or not JOB_ID_RE.match(job)
            or _arg(cmd, "--job-id") != job or not attempt or not ATTEMPT_ID_RE.match(attempt)):
        return None
    _owner_cache[task_id] = (time.time() + OWNER_CACHE_SEC, (job, attempt))
    return job, attempt


def authorize(event: dict, headers: dict) -> tuple[dict | None, str]:
    tid = caller_task_id(event)
    if not tid:
        return None, "caller"
    owner = task_owner(tid)
    if not owner:
        return None, "task"
    claims = jobtoken.verify(_secret()["job_token_key"], headers.get("x-lavcca-job-token", ""))
    if not claims or (claims["j"], claims["a"]) != owner:
        return None, "token"
    return {"job": owner[0], "attempt": owner[1], "principal": claims["p"], "task": tid}, ""


# ── Gemini ───────────────────────────────────────────────────────
def _gemini(model: str, method: str, body: dict, timeout: float) -> tuple[int, bytes]:
    url = f"{_env('GEMINI_BASE', 'https://generativelanguage.googleapis.com')}/v1beta/models/{model}:{method}"
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"content-type": "application/json", "x-goog-api-key": _secret()["gemini_api_key"]})
    try:
        with _open(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read() or b""


def _usd(tokens: int, per_1m: float) -> float:
    return tokens * per_1m / 1_000_000


def _ceil6(x: float) -> float:
    return math.ceil(round(x * 1_000_000, 3)) / 1_000_000


def _remaining_sec(context) -> float:
    ms = context.get_remaining_time_in_millis() if context and hasattr(context, "get_remaining_time_in_millis") else 900_000
    return ms / 1000


def generate(ctx: dict, model: str, body: bytes, headers: dict, context=None) -> dict:
    price = prices().get(model)
    if not price:
        return _err(400, "MODEL_NOT_ALLOWED")
    call_id = headers.get("x-lavcca-call-id", "")
    if not ATTEMPT_ID_RE.match(call_id):
        return _err(400, "CALL_ID_REQUIRED")
    try:
        req = json.loads(body)
    except ValueError:
        return _err(400, "BODY_NOT_JSON")
    gc = req.setdefault("generationConfig", {}) if isinstance(req, dict) else None
    if not isinstance(gc, dict):
        return _err(400, "BODY_NOT_OBJECT")
    cap = int(_env("LLM_MAX_OUTPUT_TOKENS", "65536"))
    mot = gc.get("maxOutputTokens")
    if mot is not None and (not isinstance(mot, int) or isinstance(mot, bool) or mot <= 0):
        return _err(400, "BAD_MAX_OUTPUT_TOKENS")
    gc["maxOutputTokens"] = min(mot or cap, cap)

    # 1) 입력 토큰(countTokens 는 과금되지 않는다) → 최악 비용
    ct = {"generateContentRequest": {"model": f"models/{model}",
                                     **{k: req[k] for k in ("contents", "systemInstruction", "tools", "toolConfig") if k in req}}}
    try:
        st, raw = _gemini(model, "countTokens", ct, timeout=30)
        d = json.loads(raw) if st == 200 else None
        n_in = d.get("totalTokens") if isinstance(d, dict) else None
    except (OSError, ValueError):
        st, n_in = 0, None
    if not isinstance(n_in, int) or n_in < 0:
        _log(job=ctx["job"], call=call_id, code="COUNT_TOKENS_FAILED", http=st)
        return _err(502, "COUNT_TOKENS_FAILED")
    max_usd = _ceil6(_usd(n_in, price["in"]) + _usd(gc["maxOutputTokens"], price["out"]))
    if max_usd > PER_CALL_MAX_USD:
        return _err(403, "CALL_TOO_EXPENSIVE")

    # 2) 원자적 통제(0012, 원장 잠금 안): halt·보류·소유권·묶인 예약·동시 4·LLM 상한·call_id 중복
    try:
        g = supabase().rpc("lavcca_llm_gate", {"p_job_id": ctx["job"], "p_attempt_id": ctx["attempt"], "p_call_id": call_id,
                                               "p_model": model, "p_max_usd": max_usd})
    except SupabaseError as e:
        raise Unavailable(str(e)) from e
    code = g.get("code") if isinstance(g, dict) else None
    _log(job=ctx["job"], call=call_id, model=model, gate=code, max_usd=max_usd, in_tokens=n_in)
    if code != "GRANTED":
        return _err(GATE_HTTP.get(code, 403), str(code))

    # 3) 호출 1회(재시도 없음) → 4) 기록. 기록 실패는 pending 으로 남아 최악값으로 정산된다(과소 집계 없음)
    status, cost, usage, out = "failed", None, {}, None
    try:
        st, raw = _gemini(model, "generateContent", req, timeout=max(5.0, min(600.0, _remaining_sec(context) - 20)))
        if st == 200:
            d = json.loads(raw)
            um = (d.get("usageMetadata") if isinstance(d, dict) else None) or {}
            usage = {"in": int(um.get("promptTokenCount") or 0) + int(um.get("toolUsePromptTokenCount") or 0),
                     "out": int(um.get("candidatesTokenCount") or 0) + int(um.get("thoughtsTokenCount") or 0)}
            if um:
                status, cost = "done", round(_usd(usage["in"], price["in"]) + _usd(usage["out"], price["out"]), 6)
        else:
            status, cost = "done", 0.0      # Google 이 오류로 답한 호출은 과금되지 않는다
        out = {"statusCode": st, "headers": {"content-type": "application/json"}, "body": raw.decode("utf-8", "replace")}
    except (OSError, ValueError) as e:    # 타임아웃·연결 끊김: 과금 여부 모름 → failed(최악값)
        _log(job=ctx["job"], call=call_id, code="UPSTREAM_ERROR", err=type(e).__name__)
        out = _err(504, "UPSTREAM_ERROR")
    try:
        rec = supabase().rpc("lavcca_llm_record", {"p_call_id": call_id, "p_status": status, "p_cost_usd": cost,
                                                   "p_in_tokens": usage.get("in"), "p_out_tokens": usage.get("out"),
                                                   "p_detail": {"http": out["statusCode"]}})
        _log(job=ctx["job"], call=call_id, record=(rec or {}).get("code"), status=status, cost_usd=cost, **usage)
    except SupabaseError as e:
        _log(job=ctx["job"], call=call_id, record="FAILED", err=str(e)[:80])
    return out


# ── 워커 상태 기록(service_role 대신) ───────────────────────────────
def _expected_prefix(ctx: dict) -> str:
    return f"s3://{_env('OUTPUT_BUCKET')}/{_env('SANDBOX_OUTPUT_PREFIX')}{ctx['job']}/attempts/{ctx['attempt']}/"


def update_job(ctx: dict, query: str, body: bytes) -> dict:
    q = urllib.parse.parse_qs(query, keep_blank_values=True)
    if q != {"id": [f"eq.{ctx['job']}"], "status": ["eq.running"], "attempt_id": [f"eq.{ctx['attempt']}"]}:
        return _err(403, "JOB_FILTER")
    try:
        f = json.loads(body)
    except ValueError:
        return _err(400, "BODY_NOT_JSON")
    if not isinstance(f, dict) or not f or not set(f) <= JOB_FIELDS:
        return _err(400, "FIELDS")
    if ("status" in f and f["status"] not in WORKER_STATUSES
            or f.get("error") is not None and not (isinstance(f["error"], str) and len(f["error"]) <= 2000)
            or f.get("finished_at") is not None and not (isinstance(f["finished_at"], str) and len(f["finished_at"]) <= 40)
            or f.get("report_prefix") is not None and f["report_prefix"] != _expected_prefix(ctx)
            or f.get("llm_cost_usd") is not None and not (isinstance(f["llm_cost_usd"], (int, float))
                                                          and not isinstance(f["llm_cost_usd"], bool) and 0 <= f["llm_cost_usd"] <= 20)):
        return _err(400, "FIELD_VALUE")
    try:
        rows = supabase().update("jobs", {"id": f"eq.{ctx['job']}", "status": "eq.running",
                                          "attempt_id": f"eq.{ctx['attempt']}", "lane": "eq.sandbox"}, f)
    except SupabaseError as e:
        raise Unavailable(str(e)) from e
    _log(job=ctx["job"], update=sorted(f), status=f.get("status"), rows=len(rows))
    return {"statusCode": 204, "headers": {"content-range": f"*/{len(rows)}"}, "body": ""}


def add_steps(ctx: dict, body: bytes) -> dict:
    try:
        rows = json.loads(body)
    except ValueError:
        return _err(400, "BODY_NOT_JSON")
    num = (int, float)
    if not (isinstance(rows, list) and 1 <= len(rows) <= 50 and all(
            isinstance(r, dict) and set(r) <= STEP_FIELDS and r.get("job_id") == ctx["job"]
            and isinstance(r.get("name"), str) and 1 <= len(r["name"]) <= 64
            and all(r.get(k) is None or isinstance(r[k], num) and not isinstance(r[k], bool) for k in ("sec", "maxrss_mb"))
            for r in rows)):
        return _err(400, "STEPS")
    try:
        if not supabase().select("jobs", {"id": f"eq.{ctx['job']}", "status": "eq.running", "attempt_id": f"eq.{ctx['attempt']}",
                                          "lane": "eq.sandbox", "select": "id"}):
            return _err(403, "NOT_CURRENT_ATTEMPT")
        supabase().insert("job_steps", rows)
    except SupabaseError as e:
        raise Unavailable(str(e)) from e
    return {"statusCode": 201, "headers": {}, "body": ""}


# ── 진입점 ───────────────────────────────────────────────────────
def handler(event, context=None):
    http = (event.get("requestContext") or {}).get("http") or {}
    method, path, query = http.get("method", ""), event.get("rawPath", ""), event.get("rawQueryString", "")
    headers = {str(k).lower(): str(v) for k, v in (event.get("headers") or {}).items()}
    raw = event.get("body") or ""
    try:
        body = base64.b64decode(raw) if event.get("isBase64Encoded") else raw.encode()
    except ValueError:
        return _err(400, "BODY_ENCODING")
    if len(body) > MAX_BODY:
        return _err(413, "BODY_TOO_LARGE")
    m = GENERATE_RE.match(path) if method == "POST" else None
    route = ("generate" if m else "jobs" if (method, path) == ("PATCH", "/rest/v1/jobs")
             else "steps" if (method, path) == ("POST", "/rest/v1/job_steps") else None)
    if not route:
        return _err(404, "ROUTE")
    try:
        ctx, why = authorize(event, headers)
        if not ctx:
            _log(route=route, denied=why)
            return _err(403, "OWNERSHIP")
        if route == "generate":
            return generate(ctx, m.group(1), body, headers, context)
        return update_job(ctx, query, body) if route == "jobs" else add_steps(ctx, body)
    except Unavailable as e:
        _log(route=route, code="UNAVAILABLE", err=str(e)[:120])
        return _err(503, "UNAVAILABLE")
