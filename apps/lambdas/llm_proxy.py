"""
llm_proxy.py — Sandbox 전용 LLM Proxy (Lambda 함수 URL, AuthType=AWS_IAM). 설계: PHASE3_EXECUTION_PLAN v2 §2-2, P3-0 결과 §4·§6.

sandbox 태스크에는 Gemini 키도 service_role 도 없다. signer 사이드카(apps/worker/sandbox_signer.py)가 태스크 역할로 SigV4 서명해
아래 경로만 보낸다. 그 밖은 404.
  POST  /v1beta/models/{model}:generateContent    Gemini 호출(Proxy 키). 전: lavcca_llm_gate / 후: lavcca_llm_record (0012)
  PATCH /rest/v1/jobs?id=eq.{job}&status=eq.running&attempt_id=eq.{attempt}   워커 상태 기록(허용 열만, 그 작업·시도만)
  POST  /rest/v1/job_steps                          워커 단계 기록(그 작업만, running 일 때만)
  POST  /v1beta/models/{model}:batchEmbedContents   유사 사례 질의 임베딩(글 1건). EMBED_PRICES_PER_1M 에 있는 모델만(기본 없음 = 전부 거부)
  POST  /v1/images:annotate                         Vision 로고·역검색(그림 1장). 공용 lane + VISION_PROXY=true 만(기본 꺼짐). 전: lavcca_public_vision_gate / 후: lavcca_public_vision_record (0024)

DB: service_role 이 아니라 전용 최소 권한 역할 lavcca_llm_proxy 로 Postgres(Supabase pooler, TLS)에 직접 붙는다(PM 결정 2026-12-08).
  그 역할은 0012 함수 5개(authorize·gate·record·job_update·add_steps)만 실행할 수 있고 표 권한이 없다.
소유권(요청마다, 하나라도 어긋나면 403):
  ① 호출자 ARN = assumed-role/<SandboxTask 역할>/<태스크 ID>   (ECS 태스크 역할의 세션명은 태스크 ID)
  ② DescribeTasks(sandbox 클러스터): RUNNING · family · startedBy=job-<id> · 커맨드 --attempt-id   (5분 캐시)
  ③ 작업 토큰(jobtoken, dispatcher 발급): job·attempt 가 ②와 같음
  ④ DB(모든 경로가 같은 lavcca_sandbox_live): lane=sandbox · running · 현재 attempt · 그 attempt 에 묶인 열린 예약
     → 토큰 만료(4800초)와 상관없이 작업 종료·정산·attempt 변경 즉시 그 토큰으로는 아무것도 못 한다.
단계(0015, LLM_STAGE_BUDGET=true 일 때만): 엔진이 x-lavcca-stage(transcribe·refine·ocr·stage1·tier2·genre·risk·visual) 를 보내면 DB 가
  risk 가 아닌 호출에 "위험 판정 보호 몫"을 남기게 한다. 누락·목록 밖은 other(가장 제한적). stage 는 상한·예약을 바꾸지 못한다(DB 가 판단).
  예산 거부 본문에 google.rpc.ErrorInfo(reason=코드, metadata.scope=job_cap|risk_reserved, stage) — 엔진 연동 계약.
  워커는 엔진 전에 잰 영상 길이를 PATCH jobs {"video_sec": 초} 로 보낸다 → lavcca_sandbox_set_video_sec(길이 비례 상한, 시도당 1번).
HTTP 코드: 엔진은 {429,500,502,503,504} 를 재시도한다(ai ca30843). 예산·중단·소유권 거부는 403(재시도 없음),
  작업당 동시 호출 초과만 429, Proxy 쪽 일시 장애(계량 DB·countTokens)는 503·502.
비용 상한: 호출 전 최악값 = countTokens 입력 × 입력 단가 + maxOutputTokens(상한 강제) × LLM_OUTPUT_RESERVE_FACTOR × 출력 단가.
  생각 토큰이 maxOutputTokens 안에 드는지 실측 전이라 기본 2배로 잡는다(P3-6 실측 뒤 PM 이 1 로). 응답이 오면 usageMetadata
  (후보 + 생각 토큰)로 실비, 응답을 못 받으면 최악값(failed).
  countTokens 남용 방지: 먼저 DB authorize(끝난 작업·중단·포화·출력분 최소 비용 > 남은 몫이면 호출 안 함) + 작업당 분당 상한(인스턴스별).
  Google 이 HTTP 오류로 답한 호출은 명확한 거절만 0, 5xx·분당 429·종류 불명 429 는 최악값(unbilled, PM 88차). Proxy 는 Gemini 를 스스로 재시도하지 않는다(중복 비용 방지).
로그: 작업·call_id·코드·토큰 수·금액만. 본문·키·헤더는 남기지 않는다.
  R-4e 1단계: 엔진이 보낸 x-lavcca-request-id(uuid, 논리 호출)·x-lavcca-request-attempt(1~16)를 형식 검사 뒤 req·try 로만 남긴다
  (DB·gate 규칙 없음, 형식이 틀리면 없는 것으로 — 거부하지 않는다). 같은 req 의 call 들을 묶어 중복 시도를 사후 집계하기 위한 것이다.
과금 분류(엔진 연동): Gemini 에 닿기 전 끝난 거부(authorize·gate·countTokens·DB·소유권)는 과금 없음. Google 의 명확한 거절(400·403 등, 일일·월 한도 429)은 0.
  과금을 모르는 것(최악값으로 셈, detail.billing=unknown): UPSTREAM_ERROR(504, 이 Proxy)·SIGNER_UPSTREAM(502, signer)·Google 의 5xx·분당 429·종류 불명 429·사용량 없는 200.
시크릿: LLM_PROXY_SECRET_ARN(Gemini 키·DB 접속, Proxy 만) · JOB_TOKEN_SECRET_ARN(job_token_key, dispatcher 와 공유 — 발급/검증).
공용 lane(AI-06, 0018): 같은 코드를 별도 함수로 PROXY_LANE=public 배포. lane 은 요청이 아니라 배포 설정이 정한다(요청 값은 보지 않음).
  호출자 = PUBLIC_TASK_ROLE 역할(기본 LavccaWorkerTaskRole)의 태스크 세션, DescribeTasks = PUBLIC_CLUSTER·PUBLIC_TASK_FAMILY,
  토큰 principal = "public", DB = 공용 전용 역할 lavcca_llm_proxy_public 과 lavcca_public_* 함수(Sandbox 함수는 그 역할로 못 부른다).
  결과 폴더 = s3://<OUTPUT_BUCKET>/<PUBLIC_OUTPUT_ROOT 기본 ai-output/><job>/attempts/<attempt>/. 영상 길이 보고는 LLM_STAGE_BUDGET=true 일 때만
  0022 함수로 넘긴다(기본 false = 0행, 공용 상한은 0011 예약 LLM 몫). 값이 sandbox·public 이 아니면 모든 요청 거부.
"""
import base64
import json
import math
import os
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from http.client import HTTPException

import jobtoken
from jobmsg import ATTEMPT_ID_RE, JOB_ID_RE

MAX_BODY = 6 * 1024 * 1024          # 함수 URL 요청 한도와 같다
PER_CALL_MAX_USD = 1.0              # 0012 gate 의 max_usd 상한과 같다
OWNER_CACHE_SEC = 300
SECRET_TTL_SEC = 300                # 교체 뒤 최대 5분이면 모든 실행 환경이 새 값을 쓴다. 조회는 환경당 5분에 1번(동시성 4 → 시간당 최대 48회)
SECRET_REREAD_SEC = 30              # DB 인증 실패로 다시 읽는 것은 환경당 30초에 1번까지(실패가 이어져도 조회 폭주 없음)
USAGE_KEYS = ("promptTokenCount", "toolUsePromptTokenCount", "cachedContentTokenCount", "candidatesTokenCount",
              "thoughtsTokenCount", "totalTokenCount")
TASK_ID_RE = re.compile(r"^[0-9a-f]{32}\Z")
CALLER_RE = re.compile(r"^arn:aws:sts::\d{12}:assumed-role/([\w+=,.@-]{1,64})/([\w+=,.@-]{1,64})\Z")
GENERATE_RE = re.compile(r"^/v1beta/models/([a-z0-9][a-z0-9.-]{0,63}):generateContent\Z")
EMBED_RE = re.compile(r"^/v1beta/models/([a-z0-9][a-z0-9.-]{0,63}):batchEmbedContents\Z")
VISION_PATH = "/v1/images:annotate"
VISION_KINDS = {("LOGO_DETECTION",): "logo", ("TEXT_DETECTION", "WEB_DETECTION"): "web"}   # 요청에 든 기능(정렬) → 0024 종류. 이 두 모양만 받는다
EMBED_MAX_BYTES = 32 * 1024         # 질의 글 상한(모델 입력 한도 8,192토큰 근처). 사례집 빌드는 이 경로를 쓰지 않는다
GATE_HTTP = {"GRANTED": 200, "DUPLICATE": 409, "TOO_MANY_INFLIGHT": 429}   # 나머지 코드는 전부 403
BUDGET_BUSY = "LLM_BUDGET_BUSY"   # 0014: 진행 중 예약이 끝나면 들어갈 몫(일시 부족). 실제 소진은 LLM_BUDGET_EXCEEDED
BUDGET_CODES = (BUDGET_BUSY, "LLM_BUDGET_EXCEEDED", "BILLING_UNCLEAR")   # DB 가 준 scope 를 오류에 싣는 거절(0030: 앞 시도의 과금 불명)
STAGES = ("transcribe", "refine", "ocr", "stage1", "tier2", "genre", "risk", "visual", "other")   # 0026 llm_calls_stage_check 와 같다(0026 전 DB 는 visual 을 other 로 적는다)
VIDEO_SEC_MAX = 3600                # 0015 sandbox_job_video.video_sec 범위와 같다
JOB_FIELDS = {"status", "finished_at", "error", "report_prefix", "llm_cost_usd"}   # + video_sec(단독, 0015)
WORKER_STATUSES = {"running", "ok", "partial", "failed", "retry_later"}
STEP_FIELDS = {"job_id", "name", "sec", "maxrss_mb"}
REASONS = {400: "INVALID_ARGUMENT", 403: "PERMISSION_DENIED", 404: "NOT_FOUND", 409: "ABORTED", 413: "INVALID_ARGUMENT",
           429: "RESOURCE_EXHAUSTED", 502: "UNAVAILABLE", 503: "UNAVAILABLE", 504: "DEADLINE_EXCEEDED"}

_clients = {}
_owner_cache = {}
_count_calls = {}                   # job_id → 최근 countTokens 시각들(분당 상한)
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


SECRET_KEYS = ("gemini_api_key", "db_host", "db_port", "db_name", "db_user", "db_password")


def _cached_secret(name: str, arn_env: str, check):
    """시크릿을 SECRET_TTL_SEC 동안 재사용한다. 조회·검증 실패는 Unavailable(503) — 값 없이 진행하지 않는다(fail-closed).
    오류 문구에는 키 이름만 넣는다(값·ARN 없음). Lambda 환경은 요청을 하나씩 처리하므로 같은 환경 안의 중복 조회는 없다."""
    hit = _clients.get(name)
    if hit and hit[0] > time.time():
        return hit[1]
    _clients.pop(name, None)
    try:
        v = check(json.loads(_client("secretsmanager").get_secret_value(SecretId=_env(arn_env))["SecretString"]))
    except SecretInvalid as e:
        raise Unavailable(f"secret {name}: {e}") from None
    except Exception as e:
        raise Unavailable(f"secret {name}: {type(e).__name__}") from None
    _clients[name] = (time.time() + SECRET_TTL_SEC, v)
    return v


class SecretInvalid(ValueError):
    """시크릿 내용이 계약에 맞지 않음. 문구에는 키 이름만."""


def _check_proxy_secret(s) -> dict:
    if not isinstance(s, dict):
        raise SecretInvalid("JSON 객체 아님")
    bad = [k for k in SECRET_KEYS if k != "db_port" and not (isinstance(s.get(k), str) and s[k].strip())]
    port = s.get("db_port")
    if isinstance(port, bool) or not (isinstance(port, int) or (isinstance(port, str) and port.strip().isdigit())) \
            or not 1 <= int(port) <= 65535:
        bad.append("db_port")
    if bad:
        raise SecretInvalid(f"{bad} 없음·형식 오류")
    if "db_ca_pem" in s:   # 있으면 실제로 읽히는 인증서여야 한다(없으면 시스템 CA → Supabase 는 검증 실패로 닫힌다)
        try:
            ssl.create_default_context(cadata=s["db_ca_pem"])
        except (TypeError, ValueError, ssl.SSLError):
            raise SecretInvalid("['db_ca_pem'] 인증서 아님") from None
    return s


def _check_token_secret(s) -> str:
    k = s.get("job_token_key") if isinstance(s, dict) else None
    if not (isinstance(k, str) and k.strip()):
        raise SecretInvalid("['job_token_key'] 없음·형식 오류")
    return k


def _secret() -> dict:
    """Proxy 전용 시크릿(sandbox·dispatcher 는 읽을 수 없다): Gemini 키, lavcca_llm_proxy 접속 정보(+선택 db_ca_pem)."""
    return _cached_secret("secret", "LLM_PROXY_SECRET_ARN", _check_proxy_secret)


def _token_key() -> str:
    """작업 토큰 키는 따로(JOB_TOKEN_SECRET_ARN): sandbox dispatcher 가 발급에 쓰고, 그 역할은 Proxy 시크릿(Gemini 키·DB 비밀번호)을 못 읽는다."""
    return _cached_secret("token_key", "JOB_TOKEN_SECRET_ARN", _check_token_secret)


class DbRejected(ValueError):
    """함수가 인자·값을 거부(22xxx) → 400, 권한(42501) → 403."""

    def __init__(self, http: int, sqlstate: str):
        super().__init__(sqlstate)
        self.http = http


SIGS = {   # 0012 함수 시그니처(인자 순서 그대로)
    "lavcca_sandbox_authorize": ("text", "text", "boolean", "numeric"),
    "lavcca_llm_gate": ("text", "text", "text", "text", "numeric"),
    "lavcca_llm_record": ("text", "text", "numeric", "integer", "integer", "jsonb"),
    "lavcca_sandbox_job_update": ("text", "text", "jsonb"),
    "lavcca_sandbox_add_steps": ("text", "text", "jsonb"),
    # 0015 (LLM_STAGE_BUDGET=true 일 때만 부른다)
    "lavcca_sandbox_authorize_v2": ("text", "text", "boolean", "numeric", "text"),
    "lavcca_llm_gate_v2": ("text", "text", "text", "text", "numeric", "text", "integer"),
    "lavcca_sandbox_set_video_sec": ("text", "text", "numeric"),
    # 0018 공용 lane(PROXY_LANE=public 일 때만, 공용 전용 DB 역할)
    "lavcca_public_authorize": ("text", "text", "boolean", "numeric", "text"),
    "lavcca_public_llm_gate": ("text", "text", "text", "text", "numeric", "text"),
    "lavcca_public_llm_record": ("text", "text", "numeric", "integer", "integer", "jsonb"),
    "lavcca_public_job_update": ("text", "text", "jsonb"),
    "lavcca_public_add_steps": ("text", "text", "jsonb"),
    "lavcca_public_set_video_sec": ("text", "text", "numeric"),   # 0022 (LLM_STAGE_BUDGET=true 일 때만)
    "lavcca_public_vision_gate": ("text", "text", "text", "text"),   # 0024 (VISION_PROXY=true 일 때만)
    "lavcca_public_vision_record": ("text", "text", "integer"),
}
LANE_FN = {   # lane → (상태 기록, 단계 기록, 실비 기록) DB 함수
    "sandbox": ("lavcca_sandbox_job_update", "lavcca_sandbox_add_steps", "lavcca_llm_record"),
    "public": ("lavcca_public_job_update", "lavcca_public_add_steps", "lavcca_public_llm_record"),
}


def proxy_lane() -> str | None:
    """배포 설정의 lane(기본 sandbox). 모르는 값이면 None → 모든 요청 거부(fail closed)."""
    v = os.environ.get("PROXY_LANE", "sandbox")
    return v if v in LANE_FN else None


class Db:
    """lavcca_llm_proxy 역할로 0012(+0015) 함수만 부른다. 연결은 Lambda 인스턴스당 1개(예약 동시성 4 → 최대 4, 역할 접속 상한 8)."""

    def __init__(self, secret: dict | None = None):
        self.s = secret     # None(운영): 연결할 때마다 캐시된 최신 시크릿을 쓴다 → 비밀번호 교체 뒤 새 연결은 새 값
        self.con = None

    def _connect(self):
        import pg8000.native
        s = self.s or _secret()
        ctx = ssl.create_default_context(cadata=s["db_ca_pem"]) if s.get("db_ca_pem") else ssl.create_default_context()
        return pg8000.native.Connection(user=s["db_user"], password=s["db_password"], host=s["db_host"],
                                        port=int(s["db_port"]), database=s["db_name"], ssl_context=ctx, timeout=20,
                                        application_name="lavcca-llm-proxy")

    def call(self, fn: str, *args):
        """select public.<fn>($1::타입, ...) → 값 1개. 인자는 전부 문자열로 보내고 SIGS 의 타입으로 명시 형변환(오버로드 모호성 없음)."""
        types = SIGS[fn]   # 목록 밖 함수는 KeyError — 이 역할로 부를 수 있는 것도 이 5개뿐
        if len(args) != len(types):
            raise ValueError(fn)
        params = {f"p{i}": None if v is None else json.dumps(v) if isinstance(v, (dict, list))
                  else ("true" if v else "false") if isinstance(v, bool) else str(v) for i, v in enumerate(args)}
        sql = f"select public.{fn}({', '.join(f'cast(:p{i} as {ty})' for i, ty in enumerate(types))})"
        try:
            import pg8000.exceptions as pgx
        except ImportError as e:
            raise Unavailable("pg8000 없음") from e
        for attempt in (1, 2):   # 끊긴 연결은 한 번만 다시 붙는다(함수는 한 트랜잭션 — 실패하면 반영 안 됨)
            try:
                if self.con is None:
                    self.con = self._connect()
                v = self.con.run(sql, **params)[0][0]
                return json.loads(v) if isinstance(v, str) else v   # jsonb 는 문자열 또는 dict 로 온다
            except pgx.DatabaseError as e:
                code = str((e.args[0] if e.args and isinstance(e.args[0], dict) else {}).get("C", ""))
                if code.startswith("22"):
                    raise DbRejected(400, code) from e
                if code == "42501":
                    raise DbRejected(403, code) from e
                hit = _clients.get("secret")
                if code.startswith("28") and hit and time.time() - (hit[0] - SECRET_TTL_SEC) >= SECRET_REREAD_SEC:
                    _clients.pop("secret", None)   # 인증 실패(비밀번호 교체 등): TTL 을 기다리지 않고 다시 읽는다
                self._drop()
                raise Unavailable(f"db {code or type(e).__name__}") from e
            except (pgx.InterfaceError, OSError) as e:
                self._drop()
                if attempt == 2:
                    raise Unavailable(f"db {type(e).__name__}") from e

    def _drop(self):
        try:
            if self.con is not None:
                self.con.close()
        except Exception:
            pass
        self.con = None


def db() -> Db:
    if "db" not in _clients:
        _clients["db"] = Db()
    return _clients["db"]


def prices() -> dict:
    """LLM_PRICES_PER_1M = {"모델": {"in": USD/100만 토큰, "out": ...}}. 여기 없는 모델은 400(허용 목록 겸용).
    shortcut: 모델당 단가 1개(긴 프롬프트 할증 단계 없음) — 할증 모델을 허용하면 높은 쪽 단가를 넣는다."""
    p = json.loads(_env("LLM_PRICES_PER_1M"))
    for m, v in p.items():
        if not (isinstance(v, dict) and all(isinstance(v.get(k), (int, float)) and v[k] > 0 for k in ("in", "out"))):
            raise RuntimeError(f"LLM_PRICES_PER_1M[{m}] 형식 오류")
    return p


def embed_prices() -> dict:
    """EMBED_PRICES_PER_1M = {"임베딩 모델": 입력 USD/100만 토큰}. 없으면 {} = 임베딩 경로 꺼짐(기본). 형식이 틀리면 꺼짐 + 로그."""
    try:
        p = json.loads(os.environ.get("EMBED_PRICES_PER_1M") or "{}")
        if all(type(v) in (int, float) and 0 < v < 100 for v in p.values()):
            return p
    except (ValueError, AttributeError):
        pass
    _log(code="EMBED_PRICES_INVALID")
    return {}


def _resp(code: int, body, headers=None) -> dict:
    return {"statusCode": code, "headers": {"content-type": "application/json", **(headers or {})},
            "body": body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)}


def _err(code: int, reason: str, details: list | None = None) -> dict:
    """Google API 오류 모양 — google-genai 가 APIError(code, status, message, details)로 읽는다."""
    e = {"code": code, "status": REASONS.get(code, "PERMISSION_DENIED"), "message": f"lavcca-proxy: {reason}"}
    # 모든 Proxy 자체 오류에 ErrorInfo(domain=lavcca-proxy): 엔진이 Proxy 대기·거부와 Gemini 의 진짜 모델 제한(429 등, 이 표시 없음)을 가른다
    details = details or [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": str(reason), "domain": "lavcca-proxy"}]
    return _resp(code, {"error": {**e, "details": details}})


def _budget_info(code: str, r) -> list:
    """예산 거부의 기계용 표시(엔진 연동 계약): ErrorInfo.reason = 코드, metadata 값은 문자열(google.rpc 규약)."""
    r = r if isinstance(r, dict) else {}
    meta = {"scope": str(r.get("scope") or "job_cap"), "stage": str(r.get("stage") or "other")}
    if code == "LLM_BUDGET_EXCEEDED":   # 관문이 행을 만들기 전에 끝낸 거부(중복 call_id 는 먼저 DUPLICATE) → 생성 요청도 예약도 없다. 엔진은 이 두 칸으로만 추가 화면을 뺀 1회 요청을 정한다
        meta |= {"provider_sent": "false", "reserved": "false"}
    return [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": code, "domain": "lavcca-proxy", "metadata": meta}]


def _log(**kv):
    print(json.dumps({"proxy": kv}, ensure_ascii=False, default=str))


# ── 소유권 ───────────────────────────────────────────────────────
ROLE_ARN_RE = re.compile(r"^arn:aws:iam::\d{12}:role/(LavccaSandboxTaskRole[A-Za-z0-9]{0,32})\Z")
PRINCIPAL_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}\Z")


def role_principals() -> dict:
    """SANDBOX_TASK_ROLES = {"<principal>": "<태스크 역할 ARN>"} → {역할 이름: principal}. 형식이 틀린 항목은 버린다(기본 거부)."""
    try:
        roles = json.loads(os.environ.get("SANDBOX_TASK_ROLES", "{}"))
    except ValueError:
        return {}
    out = {}
    for p, arn in (roles.items() if isinstance(roles, dict) else []):
        m = ROLE_ARN_RE.match(arn) if isinstance(arn, str) else None
        if m and isinstance(p, str) and PRINCIPAL_RE.match(p):
            out[m.group(1)] = p
    return out


PUBLIC_ROLE_RE = re.compile(r"^LavccaWorkerTaskRole[A-Za-z0-9]{0,32}\Z")


def caller(event: dict) -> tuple[str, str] | None:
    """(태스크 ID, 역할의 principal). sandbox: 등록된 sandbox 태스크 역할의 세션만. public: PUBLIC_TASK_ROLE 한 역할의 세션만(principal "public")."""
    # Function URL(AWS_IAM) 은 requestContext.authorizer.iam 에 넣는다(AWS 문서 urls-invocation). "authorization" 은 없는 키 → R17 탐침 denied=caller
    iam = (((event.get("requestContext") or {}).get("authorizer") or {}).get("iam") or {})
    m = CALLER_RE.match(str(iam.get("userArn") or ""))
    lane = proxy_lane()
    if lane == "public":
        role = os.environ.get("PUBLIC_TASK_ROLE", "LavccaWorkerTaskRole")
        p = "public" if m and PUBLIC_ROLE_RE.match(role) and m.group(1) == role else None
    else:
        p = role_principals().get(m.group(1)) if m and lane == "sandbox" else None
    if not p or not TASK_ID_RE.match(m.group(2)):
        return None
    return m.group(2), p


def caller_task_id(event: dict) -> str | None:
    c = caller(event)
    return c[0] if c else None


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
        r = _client("ecs").describe_tasks(cluster=_env("PUBLIC_CLUSTER" if proxy_lane() == "public" else "SANDBOX_CLUSTER"), tasks=[task_id])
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
    if (family != _env("PUBLIC_TASK_FAMILY" if proxy_lane() == "public" else "SANDBOX_TASK_FAMILY") or not started.startswith("job-") or not JOB_ID_RE.match(job)
            or _arg(cmd, "--job-id") != job or not attempt or not ATTEMPT_ID_RE.match(attempt)):
        return None
    _owner_cache[task_id] = (time.time() + OWNER_CACHE_SEC, (job, attempt))
    return job, attempt


def authorize(event: dict, headers: dict) -> tuple[dict | None, str]:
    c = caller(event)
    if not c:
        return None, "caller"
    tid, role_p = c
    owner = task_owner(tid)
    if not owner:
        return None, "task"
    claims = jobtoken.verify(_token_key(), headers.get("x-lavcca-job-token", ""))
    if not claims or (claims["j"], claims["a"]) != owner:
        return None, "token"
    if claims["p"] != role_p:   # 토큰(dispatcher 가 작업 소유자로 발급)의 principal = 이 태스크를 돌리는 역할의 principal
        return None, "principal"
    return {"job": owner[0], "attempt": owner[1], "principal": claims["p"], "task": tid, "lane": proxy_lane()}, ""


# ── Gemini ───────────────────────────────────────────────────────
def _gemini(model: str, method: str, body: dict, timeout: float, key: str) -> tuple[int, bytes]:
    url = f"{_env('GEMINI_BASE', 'https://generativelanguage.googleapis.com')}/v1beta/models/{model}:{method}"
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"content-type": "application/json", "x-goog-api-key": key})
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


def _until_budget(ctx: dict, call_id: str, end: float, check) -> tuple[dict, str | None]:
    """check() 가 BUSY 면 기다렸다 다시(1·2·4·5…초, end 까지 — authorize·gate 가 같은 end 를 쓴다). 그 밖의 코드는 바로 돌려준다.
    기다리는 동안 예약을 잡지 않는다(교착 없음, 거부된 gate 는 행을 남기지 않아 같은 call_id 로 다시 물어도 중복 아님).
    매번 태스크가 아직 그 작업을 돌리는지 캐시 없이 다시 본다 — 멈춘 태스크 대신 유료 호출을 하지 않는다.
    서버 대기는 짧게(기본 20초): 대기 중에도 Lambda 슬롯(예약 동시성 4)을 쥐므로, 넘으면 429 + retryDelay 로 슬롯을 놓고 엔진이 기다린다."""
    delay = 1.0
    while True:
        r = check()
        code = r.get("code") if isinstance(r, dict) else None
        if code != BUDGET_BUSY:
            return r, code
        if time.time() + delay > end:
            return r, "BUSY_RETRY_LATER"
        _log(job=ctx["job"], call=call_id, wait=code, sec=delay, pending_usd=r.get("pending_usd"))
        time.sleep(delay)
        delay = min(delay * 2, 5.0)
        _owner_cache.pop(ctx["task"], None)
        if task_owner(ctx["task"]) != (ctx["job"], ctx["attempt"]):
            return r, "TASK_GONE"


def _busy(ctx: dict, call_id: str, r=None) -> dict:
    """진행 중 예약 때문에 아직 자리가 없다 → 429 + RetryInfo. 엔진은 retryDelay 만큼(최대 60초) 기다렸다 새 call_id 로 다시 부른다
    (모델당 4번, 대체 모델 4번). Gemini 는 부르지 않았고 예약도 없다 — 다시 불러도 중복 과금 없음."""
    sec = int(_env("LLM_BUDGET_RETRY_SEC", "30"))
    _log(job=ctx["job"], call=call_id, code=BUDGET_BUSY, retry_sec=sec)
    return _resp(429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": f"lavcca-proxy: {BUDGET_BUSY}",
                                 "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": f"{sec}s"},
                                             *_budget_info(BUDGET_BUSY, r)]}})


def generate_enabled() -> bool:
    """LLM_GENERATE_ENABLED: 없으면 true(지금 동작 그대로). 정확히 true/false 가 아니면 잘못된 설정 → 차단(비용 쪽 안전)."""
    v = os.environ.get("LLM_GENERATE_ENABLED", "true").strip().lower()
    if v not in ("true", "false"):
        _log(code="LLM_GENERATE_ENABLED_INVALID")
    return v == "true"


def stage_budget_enabled() -> bool:
    """LLM_STAGE_BUDGET: 없으면 false(0014 함수 — 0015 없는 DB 에서도 그대로). 정확히 true/false 가 아니면 false + 로그
    (어느 쪽이든 상한은 DB 가 지킨다 — false 는 단계 보호만 없다)."""
    v = os.environ.get("LLM_STAGE_BUDGET", "false").strip().lower()
    if v not in ("true", "false"):
        _log(code="LLM_STAGE_BUDGET_INVALID")
    return v == "true"


def _stage(headers: dict) -> str:
    """x-lavcca-stage → 허용 목록 값 또는 other. 정확히 같은 소문자만(대소문자·공백 변형도 other — 위조·누락은 가장 제한적)."""
    v = headers.get("x-lavcca-stage", "")
    return v if v in STAGES else "other"


def _risk_calls(headers: dict):
    """x-lavcca-risk-calls(이 시도의 위험 판정 호출 수 신고, 1~24 정수) → int 또는 None. 형식이 틀리면 없는 것으로(DB 가 첫 신고만 남기고
    최소·상한으로 자르므로 믿지 않는다 — 부풀리면 자기 다른 단계만 막힌다)."""
    v = headers.get("x-lavcca-risk-calls", "")
    return int(v) if v.isascii() and v.isdigit() and len(v) <= 2 and 1 <= int(v) <= 24 else None


def _request_tags(headers: dict) -> dict:
    """R-4e 1단계: {"req": uuid, "try": 1~16} 중 형식이 맞는 것만(로그용). 대소문자 변형·범위 밖·누락은 뺀다."""
    out = {}
    rid, att = headers.get("x-lavcca-request-id", ""), headers.get("x-lavcca-request-attempt", "")
    if ATTEMPT_ID_RE.match(rid):
        out["req"] = rid
    if att.isascii() and att.isdigit() and len(att) <= 2 and 1 <= int(att) <= 16:
        out["try"] = int(att)
    return out


def _budget_fns(ctx: dict, call_id: str, model: str, stage: str, risk_calls=None):
    """(호출 전 확인(최소 비용), 예약(최악 비용)) — lane·스위치에 맞는 DB 함수."""
    job, att = ctx["job"], ctx["attempt"]
    if ctx.get("lane") == "public":   # 0018: 단계 기록 늘 켬(0022 정책이 꺼져 있으면 보호 몫 0), risk 호출 수 신고 없음
        return (lambda usd: db().call("lavcca_public_authorize", job, att, True, usd, stage),
                lambda usd: db().call("lavcca_public_llm_gate", job, att, call_id, model, usd, stage))
    if stage_budget_enabled():
        return (lambda usd: db().call("lavcca_sandbox_authorize_v2", job, att, True, usd, stage),
                lambda usd: db().call("lavcca_llm_gate_v2", job, att, call_id, model, usd, stage, risk_calls))
    return (lambda usd: db().call("lavcca_sandbox_authorize", job, att, True, usd),
            lambda usd: db().call("lavcca_llm_gate", job, att, call_id, model, usd))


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
    out_reserve = gc["maxOutputTokens"] * float(_env("LLM_OUTPUT_RESERVE_FACTOR", "2"))

    tags = _request_tags(headers)
    stage = _stage(headers)
    auth_fn, gate_fn = _budget_fns(ctx, call_id, model, stage, _risk_calls(headers))

    # 0) 외부 호출 전 DB 확인(행 없음): 끝난 작업·중단·보류·포화·출력분 최소 비용 > 남은 몫이면 여기서 끝(countTokens 도 안 부름)
    min_usd = min(PER_CALL_MAX_USD, _ceil6(_usd(out_reserve, price["out"])))
    wait_end = time.time() + min(float(_env("LLM_BUDGET_WAIT_SEC", "20")), _remaining_sec(context) - 120)
    pre, pcode = _until_budget(ctx, call_id, wait_end, lambda: auth_fn(min_usd))
    if pcode == "BUSY_RETRY_LATER":
        return _busy(ctx, call_id, pre)
    if pcode != "LIVE":
        _log(job=ctx["job"], call=call_id, authorize=pcode, stage=stage, scope=(pre or {}).get("scope"))
        return _err(GATE_HTTP.get(pcode, 403), str(pcode), _budget_info(pcode, pre) if pcode in BUDGET_CODES else None)
    # countTokens 분당 상한(작업별, 이 인스턴스). 예약 동시성 4 → 전체 최대 4배. 넘으면 429(엔진이 잠시 뒤 재시도)
    now = time.time()
    recent = [x for x in _count_calls.get(ctx["job"], []) if x > now - 60]
    if len(recent) >= int(_env("COUNT_TOKENS_PER_MIN", "60")):
        return _err(429, "COUNT_TOKENS_RATE")
    _count_calls[ctx["job"]] = recent + [now]

    # 1) 입력 토큰(countTokens) → 최악 비용. 키는 예약 전에 한 번 읽는다(예약 뒤 시크릿 오류로 호출 없는 예약이 남지 않게)
    key = _secret()["gemini_api_key"]
    ct = {"generateContentRequest": {"model": f"models/{model}",
                                     **{k: req[k] for k in ("contents", "systemInstruction", "tools", "toolConfig") if k in req}}}
    try:
        st, raw = _gemini(model, "countTokens", ct, timeout=30, key=key)
        d = json.loads(raw) if st == 200 else None
        n_in = d.get("totalTokens") if isinstance(d, dict) else None
    except (OSError, HTTPException, ValueError):
        st, n_in = 0, None
    if not isinstance(n_in, int) or n_in < 0:
        _log(job=ctx["job"], call=call_id, code="COUNT_TOKENS_FAILED", http=st)
        return _err(502, "COUNT_TOKENS_FAILED")
    max_usd = _ceil6(_usd(n_in, price["in"]) + _usd(out_reserve, price["out"]))
    if max_usd > PER_CALL_MAX_USD:
        return _err(403, "CALL_TOO_EXPENSIVE")

    # 2) 원자적 통제(0012, 원장 잠금 안): halt·보류·소유권·묶인 예약·동시 4·LLM 상한·call_id 중복
    g, code = _until_budget(ctx, call_id, wait_end, lambda: gate_fn(max_usd))
    _log(job=ctx["job"], call=call_id, model=model, gate=code, max_usd=max_usd, in_tokens=n_in, stage=stage, **tags,
         **({"scope": g.get("scope")} if isinstance(g, dict) and g.get("scope") else {}))
    if code == "BUSY_RETRY_LATER":
        return _busy(ctx, call_id, g)
    if code != "GRANTED":
        return _err(GATE_HTTP.get(code, 403), str(code), _budget_info(code, g) if code in BUDGET_CODES else None)

    # 3) 호출 1회(재시도 없음) → 4) 기록
    return _call_and_record(ctx, call_id, model, "generateContent", req, price, tags, key, context)


NOT_BILLED = {400, 401, 402, 403, 404, 413}   # 요청을 받아들이지 않은 답


def unbilled(st: int, raw: bytes) -> bool:
    """공급자 오류가 과금 없음이라고 볼 수 있나(PM 88차). 5xx·분당 429·종류를 읽지 못한 429 와 그 밖의 코드는 모름 = False.
    429 는 구조 칸(QuotaFailure)에 적힌 한도가 모두 일일 한도인 것만 True. 월 지출 한도는 구조 칸이 없고 사람용 문구뿐이라 모름으로 둔다(PM 91차 C23)."""
    if st != 429:
        return st in NOT_BILLED
    try:
        body = json.loads(raw)
        e = body["error"]
        if "usageMetadata" in body or "usageMetadata" in e:   # 토큰을 썼다고 함께 적혀 있으면 과금 없음이 아니다
            return False
        hit = [str(v.get("quotaId") or v.get("quotaMetric") or "").lower() for d in e.get("details") or []
               if str(d.get("@type", "")).endswith("QuotaFailure") for v in d.get("violations") or []]
        return bool(hit) and all("perday" in h.replace("_", "") for h in hit)
    except (ValueError, KeyError, TypeError, AttributeError):
        return False


def _call_and_record(ctx: dict, call_id: str, model: str, method: str, req: dict, price: dict, tags: dict, key: str, context) -> dict:
    """예약된 호출 1회(재시도 없음) → 기록. 기록 실패는 pending 으로 남아 최악값으로 정산된다(과소 집계 없음)."""
    status, cost, usage = "failed", None, {}
    try:
        st, raw = _gemini(model, method, req, timeout=max(5.0, min(600.0, _remaining_sec(context) - 20)), key=key)
    except (OSError, HTTPException, ValueError) as e:    # 타임아웃·연결 끊김(본문 중간 포함): 과금 여부 모름 → failed(최악값)
        _log(job=ctx["job"], call=call_id, code="UPSTREAM_ERROR", err=type(e).__name__, billing="unknown", **tags)
        st, out = None, _err(504, "UPSTREAM_ERROR")
    if st is not None:
        # 받은 응답은 그대로 돌려준다: 본문·메타데이터가 이상해도 504 로 바꾸면 엔진이 재시도해 과금이 겹친다 → 기록만 failed(최악값)
        out = {"statusCode": st, "headers": {"content-type": "application/json"}, "body": raw.decode("utf-8", "replace")}
        if st == 200:
            try:
                d = json.loads(raw)
            except ValueError:
                d = None
            usage = _usage(d.get("usageMetadata") if isinstance(d, dict) else None) or {}
            if usage:
                status, cost = "done", round(_usd(usage["in"], price["in"]) + _usd(usage["out"], price["out"]), 6)
        else:
            if unbilled(st, raw):
                status, cost = "done", 0.0
                out["headers"]["x-lavcca-billing"] = "none"   # signer: 이 표시가 없는 공급자 오류 뒤에는 작업의 새 유료 요청을 멈춘다(PM 91차 C27)
    try:
        rec = db().call(LANE_FN[ctx.get("lane", "sandbox")][2], call_id, status, cost, usage.get("in"), usage.get("out"), {"http": out["statusCode"], **({"billing": "unknown"} if status == "failed" else {}), **{k: usage[k] for k in ("thinking", "cached", "total") if k in usage}})
        _log(job=ctx["job"], call=call_id, record=(rec or {}).get("code"), status=status, cost_usd=cost,
             over_max=(rec or {}).get("over_max"), **tags, **{k: usage[k] for k in ("in", "out") if k in usage})
    except (Unavailable, DbRejected) as e:
        _log(job=ctx["job"], call=call_id, record="FAILED", err=str(e)[:80])
    return out


def embed(ctx: dict, model: str, body: bytes, headers: dict, context=None) -> dict:
    """유사 사례 질의 임베딩(AI-07 RAG). generate 와 같은 소유권·작업 상한·동시 4·call_id 중복·기록을 쓴다(단계는 엔진이 안 보내면 other).
    최악 비용 = UTF-8 바이트 수(+여유) × 입력 단가: 토큰은 바이트보다 많을 수 없어 countTokens 가 필요 없다.
    글만, 1건만 받고 아는 필드로 본문을 다시 만든다 — 이미지·영상 임베딩(단가가 다름)이나 대량 임베딩을 이 경로로 못 돌린다."""
    price = embed_prices().get(model)
    if not price:
        return _err(400, "MODEL_NOT_ALLOWED")
    call_id = headers.get("x-lavcca-call-id", "")
    if not ATTEMPT_ID_RE.match(call_id):
        return _err(400, "CALL_ID_REQUIRED")
    try:
        (r,) = json.loads(body)["requests"]
        (part,) = r["content"]["parts"]
        text, task, dim = part["text"], r.get("taskType"), r.get("outputDimensionality")
        ok = (set(part) == {"text"} and isinstance(text, str) and text.strip() and r.get("model") == f"models/{model}"
              and task in (None, "RETRIEVAL_QUERY")
              and (dim is None or type(dim) is int and 1 <= dim <= 3072))
        size = len(text.encode()) if ok else 0
    except (ValueError, KeyError, TypeError, AttributeError):
        ok, size = False, 0
    if not ok or size > EMBED_MAX_BYTES:
        return _err(400, "EMBED_REQUEST")
    req = {"requests": [{"model": f"models/{model}", "content": {"role": "user", "parts": [{"text": text}]},
                         **({"taskType": task} if task else {}), **({"outputDimensionality": dim} if dim else {})}]}
    max_usd = _ceil6(_usd(size + 64, price))   # +64: 모델이 붙일 수 있는 특수 토큰 여유
    key = _secret()["gemini_api_key"]          # 예약 전에 읽는다(generate 와 같은 이유)
    stage, tags = _stage(headers), _request_tags(headers)
    gate_fn = _budget_fns(ctx, call_id, model, stage)[1]
    end = time.time() + min(float(_env("LLM_BUDGET_WAIT_SEC", "20")), _remaining_sec(context) - 120)
    g, code = _until_budget(ctx, call_id, end, lambda: gate_fn(max_usd))
    _log(job=ctx["job"], call=call_id, model=model, gate=code, max_usd=max_usd, bytes=size, stage=stage, **tags)
    if code == "BUSY_RETRY_LATER":
        return _busy(ctx, call_id, g)
    if code != "GRANTED":
        return _err(GATE_HTTP.get(code, 403), str(code), _budget_info(code, g) if code in BUDGET_CODES else None)
    return _call_and_record(ctx, call_id, model, "batchEmbedContents", req, {"in": price, "out": 0}, tags, key, context)


def vision_enabled() -> bool:
    return proxy_lane() == "public" and os.environ.get("VISION_PROXY", "").strip().lower() == "true"


def vision(ctx: dict, body: bytes, headers: dict) -> dict:
    """Vision 호출 1회(그림 1장, 재시도 없음). 보내기 전에 DB 가 종류별 횟수와 예약을 원자적으로 본다. 아는 필드로 본문을 다시 만든다.
    허용된 호출은 DB 가 전액으로 세므로, 오류·응답 유실·기록 실패 어느 쪽이든 비용이 빠지지 않는다."""
    call_id = headers.get("x-lavcca-call-id", "")
    if not ATTEMPT_ID_RE.match(call_id):
        return _err(400, "CALL_ID_REQUIRED")
    try:
        (r,) = json.loads(body)["requests"]
        content, feats = r["image"]["content"], r["features"]
        kind = VISION_KINDS.get(tuple(sorted(f["type"] for f in feats)))
        ok = kind and isinstance(content, str) and content and set(r) == {"image", "features"} and set(r["image"]) == {"content"}
        req = {"requests": [{"image": {"content": content}, "features": [{"type": f["type"], "maxResults": min(int(f.get("maxResults", 10)), 50)} for f in feats]}]}
    except (ValueError, KeyError, TypeError, AttributeError):
        ok = False
    if not ok:
        return _err(400, "VISION_REQUEST")
    key = _secret().get("vision_api_key")   # 예약 전에 읽는다(generate 와 같은 이유)
    if not key:
        return _err(403, "VISION_KEY_MISSING")
    g = db().call("lavcca_public_vision_gate", ctx["job"], ctx["attempt"], call_id, kind)
    code = g.get("code") if isinstance(g, dict) else None
    _log(job=ctx["job"], call=call_id, vision=kind, gate=code, **({"sent": g.get("sent")} if code == "GRANTED" else {}))
    if code != "GRANTED":
        return _err(GATE_HTTP.get(code, 403), str(code), _budget_info(code, g) if code in BUDGET_CODES else None)
    http = urllib.request.Request(_env("VISION_BASE", "https://vision.googleapis.com") + VISION_PATH, data=json.dumps(req).encode(), method="POST",
                                  headers={"content-type": "application/json", "x-goog-api-key": key})
    st, done = None, False
    try:
        with _open(http, timeout=12) as r:   # 엔진은 15초를 기다린다
            st, raw = r.status, r.read()
        first = json.loads(raw)["responses"][0]
        done = st == 200 and isinstance(first, dict) and not first.get("error")
        out = {"statusCode": st, "headers": {"content-type": "application/json"}, "body": raw.decode("utf-8", "replace")}
    except urllib.error.HTTPError as e:
        st, out = e.code, _err(e.code if e.code in REASONS else 502, "VISION_HTTP_ERROR")
    except (OSError, HTTPException, ValueError, KeyError, IndexError, TypeError) as e:
        out = _err(504, "UPSTREAM_ERROR")
        _log(job=ctx["job"], call=call_id, code="UPSTREAM_ERROR", err=type(e).__name__, billing="unknown")
    try:
        db().call("lavcca_public_vision_record", call_id, "done" if done else "failed", st)
    except (Unavailable, DbRejected) as e:   # pending 으로 남아 과금 모름(전액)으로 정산된다
        _log(job=ctx["job"], call=call_id, record="FAILED", err=str(e)[:80])
    return out


def _usage(um) -> dict | None:
    """과금 토큰(공식 UsageMetadata 계약: total = prompt + toolUsePrompt + thoughts + candidates, cached ⊂ prompt).
    입력 = prompt + toolUsePrompt(cached 도 입력 단가로 — 보수적), 출력 = candidates + thoughts(thinking 은 출력 단가, 한 번만).
    없거나, 값이 0 이상 정수가 아니면 None → 기록은 failed(최악값). total 은 과금에 쓰지 않고 합과 다를 때만 남긴다."""
    if not isinstance(um, dict) or not um:
        return None
    n = {}
    for k in USAGE_KEYS:
        v = um.get(k)
        if v is None:
            v = 0
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            return None
        n[k] = v
    u = {"in": n["promptTokenCount"] + n["toolUsePromptTokenCount"],
         "out": n["candidatesTokenCount"] + n["thoughtsTokenCount"], "thinking": n["thoughtsTokenCount"]}
    if n["cachedContentTokenCount"]:
        u["cached"] = n["cachedContentTokenCount"]
    if n["totalTokenCount"] and n["totalTokenCount"] != u["in"] + u["out"]:
        u["total"] = n["totalTokenCount"]
    return u


# ── 워커 상태 기록(service_role 대신). 같은 검사를 DB 함수가 다시 한다(권위는 DB) ─────
def _expected_prefix(ctx: dict) -> str:
    if ctx.get("lane") == "public":
        return f"s3://{_env('OUTPUT_BUCKET')}/{_env('PUBLIC_OUTPUT_ROOT', 'ai-output/')}{ctx['job']}/attempts/{ctx['attempt']}/"
    return f"s3://{_env('OUTPUT_BUCKET')}/{_env('SANDBOX_OUTPUT_ROOT', 'sandbox-output/')}{ctx['principal']}/{ctx['job']}/attempts/{ctx['attempt']}/"


def update_job(ctx: dict, query: str, body: bytes) -> dict:
    q = urllib.parse.parse_qs(query, keep_blank_values=True)
    if q != {"id": [f"eq.{ctx['job']}"], "status": ["eq.running"], "attempt_id": [f"eq.{ctx['attempt']}"]}:
        return _err(403, "JOB_FILTER")
    try:
        f = json.loads(body)
    except ValueError:
        return _err(400, "BODY_NOT_JSON")
    if isinstance(f, dict) and set(f) == {"video_sec"}:
        return set_video_sec(ctx, f["video_sec"])
    if not isinstance(f, dict) or not f or not set(f) <= JOB_FIELDS:
        return _err(400, "FIELDS")
    if ("status" in f and f["status"] not in WORKER_STATUSES
            or f.get("error") is not None and not (isinstance(f["error"], str) and len(f["error"]) <= 2000)
            or f.get("finished_at") is not None and not (isinstance(f["finished_at"], str) and len(f["finished_at"]) <= 40)
            or f.get("report_prefix") is not None and f["report_prefix"] != _expected_prefix(ctx)
            or f.get("llm_cost_usd") is not None and not (isinstance(f["llm_cost_usd"], (int, float))
                                                          and not isinstance(f["llm_cost_usd"], bool) and 0 <= f["llm_cost_usd"] <= 20)):
        return _err(400, "FIELD_VALUE")
    n = int(db().call(LANE_FN[ctx.get("lane", "sandbox")][0], ctx["job"], ctx["attempt"], f))
    _log(job=ctx["job"], update=sorted(f), status=f.get("status"), rows=n)
    return {"statusCode": 204, "headers": {"content-range": f"*/{n}"}, "body": ""}


def set_video_sec(ctx: dict, sec) -> dict:
    """워커가 잰 영상 길이(0015 길이 비례 상한). LLM_STAGE_BUDGET=false 면 DB 를 부르지 않고 0행(0015·0022 없는 DB 에서도 안전).
    같은 값 재보고 204, 다른 값 409(첫 값 유지), 소유권 없음 403."""
    if isinstance(sec, bool) or not isinstance(sec, (int, float)) or not 0 < sec <= VIDEO_SEC_MAX:
        return _err(400, "FIELD_VALUE")
    if not stage_budget_enabled():
        _log(job=ctx["job"], video_sec=sec, code="STAGE_BUDGET_OFF")
        return {"statusCode": 204, "headers": {"content-range": "*/0"}, "body": ""}
    fn = "lavcca_public_set_video_sec" if ctx.get("lane") == "public" else "lavcca_sandbox_set_video_sec"
    r = db().call(fn, ctx["job"], ctx["attempt"], sec)
    code = (r or {}).get("code")
    _log(job=ctx["job"], video_sec=sec, code=code)
    if code == "SET":
        return {"statusCode": 204, "headers": {"content-range": "*/1"}, "body": ""}
    return _err(409, "VIDEO_SEC_ALREADY_SET") if code == "ALREADY_SET" else _err(403, str(code))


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
    if not int(db().call(LANE_FN[ctx.get("lane", "sandbox")][1], ctx["job"], ctx["attempt"], rows)):
        return _err(403, "NOT_CURRENT_ATTEMPT")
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
    e = EMBED_RE.match(path) if method == "POST" and path.endswith(":batchEmbedContents") and embed_prices() else None   # 모델이 없으면 없는 경로(404)
    v = (method, path) == ("POST", VISION_PATH) and vision_enabled()   # 꺼져 있으면 없는 경로(404)
    route = ("generate" if m else "embed" if e else "vision" if v else "jobs" if (method, path) == ("PATCH", "/rest/v1/jobs")
             else "steps" if (method, path) == ("POST", "/rest/v1/job_steps") else None)
    if not route:
        return _err(404, "ROUTE")
    try:
        ctx, why = authorize(event, headers)
        if not ctx:
            _log(route=route, denied=why)
            return _err(403, "OWNERSHIP")
        if route in ("generate", "embed"):
            if not generate_enabled():   # 인증·소유·토큰 통과 뒤, 예약·Gemini 전
                _log(route=route, code="LLM_DISABLED")
                return _err(403, "LLM_DISABLED")
            return generate(ctx, m.group(1), body, headers, context) if m else embed(ctx, e.group(1), body, headers, context)
        if route == "vision":
            return vision(ctx, body, headers)
        return update_job(ctx, query, body) if route == "jobs" else add_steps(ctx, body)
    except DbRejected as e:
        _log(route=route, code="DB_REJECTED", sqlstate=str(e))
        return _err(e.http, "DB_REJECTED")
    except Unavailable as e:
        _log(route=route, code="UNAVAILABLE", err=str(e)[:120])
        return _err(503, "UNAVAILABLE")
