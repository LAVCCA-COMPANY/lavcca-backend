"""
sandbox_signer.py — Sandbox 태스크의 사이드카 컨테이너(워커와 같은 이미지, 다른 명령). 비밀값 없음.

엔진(google-genai base_url)과 워커 상태 기록(SUPABASE_URL)이 http://127.0.0.1:8787 로 보내면, 허용 경로만 골라
태스크 역할 자격증명으로 SigV4(service=lambda) 서명해 LLM Proxy 함수 URL(AuthType=AWS_IAM)로 넘긴다.
  · 허용: POST /v1beta/models/<모델>:generateContent·:batchEmbedContents, POST /v1/images:annotate(Vision, 공용 Proxy 가 켜야 통과), PATCH /rest/v1/jobs, POST /rest/v1/job_steps. 그 밖은 404(전달 안 함).
  · 받은 키 헤더(x-goog-api-key·apikey·authorization 등)는 버린다 — sandbox 의 키는 더미 값이다.
  · 요청마다 x-lavcca-call-id(uuid4)와 x-lavcca-job-token(dispatcher 가 이 컨테이너 환경변수로만 넣음)을 붙인다.
  · 스스로 재시도하지 않는다. 재시도는 엔진이 새 call_id 로 한다(같은 호출이 두 번 과금되지 않게).
    예외: Lambda 자리 부족으로 거절되면(proxy_full — Proxy 코드가 돌지 않아 과금·기록이 없다) 부른 쪽이 기다리는 동안 자리를 다시 묻는다(PM 70차 4절).
    엔진의 재시도는 20초 남짓이라, 작업이 둘 이상이면 화면은 미검사, 필수 판정은 실패가 됐다.
  · 같은 분석 요청(본문이 같고 seed·모델만 다른 것 포함)은 공급자에 한 번만 보낸다. 두 번째는 409 DUPLICATE(보내지 않음, 과금 없음).
    Proxy 가 보내기 전에 거절한 것(예산·중단·자리 부족)만 다시 물을 수 있다(PM 88차).
  · 과금을 모르는 답(공급자 5xx·분당 429·응답 유실) 뒤에는 아직 보내지 않은 유료 요청을 403 BILLING_UNCLEAR 로 막는다(PM 95차 C44):
    LLM·임베딩에서 나면 작업의 모든 유료 요청(scope job), Vision 에서 나면 Vision 만(scope copyright) — 필수 판정은 DB 가 예산을 확인하고 계속 허용한다.
    이미 보낸 요청과 상태 기록은 그대로 끝낸다. 워커가 다시 떠서 이 기억이 사라져도 DB 관문(0030)이 같은 범위로 거절한다.
  · 엔진이 붙인 x-lavcca-request-id(논리 호출, 재시도 내내 같음)·x-lavcca-request-attempt(1~16)는 그대로 넘긴다(Proxy 는 로그만, R-4e 1단계).
  · Proxy 에 못 닿거나 응답을 못 받으면 502 + ErrorInfo(domain=lavcca-proxy, reason=SIGNER_UPSTREAM) = "과금 모름"
    (요청이 이미 Proxy·Gemini 에 닿았을 수 있다). 엔진은 이 표시로 대체 모델 전환을 하지 않는다.
환경: LLM_PROXY_URL(함수 URL), LAVCCA_JOB_TOKEN, AWS_REGION, SIGNER_PORT(기본 8787)
실행: python sandbox_signer.py   (태스크 정의에서 이 컨테이너의 command)
"""
import contextlib
import hashlib
import http.client
import http.server
import itertools
import json
import os
import random
import re
import signal
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

MAX_BODY = 6 * 1024 * 1024
ALLOWED = (("POST", re.compile(r"^/v1beta/models/[a-z0-9][a-z0-9.-]{0,63}:generateContent\Z"), False),
           ("POST", re.compile(r"^/v1beta/models/[a-z0-9][a-z0-9.-]{0,63}:batchEmbedContents\Z"), False),   # 유사 사례 질의(Proxy 가 켜야 통과)
           ("POST", re.compile(r"^/v1/images:annotate\Z"), False),
           ("PATCH", re.compile(r"^/rest/v1/jobs\Z"), True),      # True: 쿼리 유지(PostgREST 필터)
           ("POST", re.compile(r"^/rest/v1/job_steps\Z"), False))
# Vision 은 한 번에 2개만 넘긴다: 공용 Proxy 동시 실행 6 = LLM 4 + 2. 넘치면 Lambda 가 429 로 막아 그 화면이 미검사가 된다
VISION_SLOTS = threading.BoundedSemaphore(2)
VISION_TIMEOUT_SEC = 60   # Proxy 는 DB 확인 20초 + 공급자 12초 + DB 기록 20초 안에 답한다. 답을 잃은 요청이 자리 2개 중 하나를 900초 잡지 않게 한다
PASS_REQ = ("content-type", "prefer", "x-lavcca-stage", "x-lavcca-risk-calls",   # 0015: 엔진이 붙이는 분석 단계·risk 호출 수 신고(Proxy·DB 가 검사)
            "x-lavcca-request-id", "x-lavcca-request-attempt")                    # R-4e 1단계: 논리 호출·시도 번호(Proxy 가 형식 검사 뒤 로그만)
PASS_RESP = ("content-type", "content-range", "x-lavcca-billing")
# Proxy 오류와 같은 모양(google-genai APIError 가 details 를 읽는다). 결과 모름 → 엔진은 같은 모델로만 제한 재시도
UPSTREAM_502 = (b'{"error":{"code":502,"status":"UNAVAILABLE","message":"lavcca-proxy: SIGNER_UPSTREAM","details":'
                b'[{"@type":"type.googleapis.com/google.rpc.ErrorInfo","domain":"lavcca-proxy","reason":"SIGNER_UPSTREAM"}]}}')

STOPPED_403 = {scope: UPSTREAM_502.replace(b'"code":502,"status":"UNAVAILABLE"', b'"code":403,"status":"PERMISSION_DENIED"').replace(b"SIGNER_UPSTREAM", b"BILLING_UNCLEAR")
               .replace(b'"BILLING_UNCLEAR"}', b'"BILLING_UNCLEAR","metadata":{"scope":"%s"}}' % scope.encode()) for scope in ("job", "copyright")}
DUPLICATE_409 = UPSTREAM_502.replace(b'"code":502,"status":"UNAVAILABLE"', b'"code":409,"status":"ABORTED"').replace(b"SIGNER_UPSTREAM", b"DUPLICATE")


def route(method: str, raw_path: str) -> str | None:
    """전달할 경로(+쿼리) 또는 None."""
    u = urllib.parse.urlsplit(raw_path)
    for m, rx, keep_query in ALLOWED:
        if m == method and rx.match(u.path):
            return u.path + (f"?{u.query}" if keep_query and u.query else "")
    return None


def forward(method: str, path_qs: str, headers: dict, body: bytes, *, url: str, token: str, creds, region: str,
            opener=urllib.request.urlopen, timeout: float = 900) -> tuple[int, dict, bytes]:
    from botocore.auth import SigV4Auth
    from botocore.awsrequest import AWSRequest
    h = {k: v for k, v in ((k.lower(), v) for k, v in headers.items()) if k in PASS_REQ}
    h["x-lavcca-call-id"] = str(uuid.uuid4())
    h["x-lavcca-job-token"] = token
    req = AWSRequest(method=method, url=url.rstrip("/") + path_qs, data=body, headers=h)
    SigV4Auth(creds, "lambda", region).add_auth(req)
    out = urllib.request.Request(req.url, data=body, method=method, headers=dict(req.headers.items()))
    try:
        with opener(out, timeout=timeout) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items() if k.lower() in PASS_RESP}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in (e.headers or {}).items() if k.lower() in PASS_RESP}, e.read() or b""


def proxy_full(code: int, data: bytes) -> bool:
    """AWS 가 Proxy 를 실행하지 않고 거절했는가(동시 실행 자리 부족). Proxy 와 공급자의 오류 본문에는 늘 error 가 있어 이 모양과 겹치지 않는다."""
    try:
        d = json.loads(data) if code == 429 else None
    except ValueError:
        return False
    return isinstance(d, dict) and "error" not in d and str(d.get("Reason") or "").endswith("LimitExceeded")


SENT_LOCK = threading.Lock()


def send_key(path: str, body: bytes) -> bytes | None:
    """같은 분석 요청인지 보는 값. seed 와 모델은 뺀다 — seed 만 바꾼 재질문과 다른 모델로 넘기는 것도 같은 요청의 재전송이다."""
    if not path.endswith(":generateContent"):
        return None
    with contextlib.suppress(ValueError, AttributeError):
        d = json.loads(body)
        (d.get("generationConfig") or {}).pop("seed", None)
        body = json.dumps(d, sort_keys=True).encode()
    return hashlib.sha256(body).digest()


def refused_before_send(code: int, data: bytes) -> bool:
    """Proxy 가 공급자에 보내기 전에 스스로 거절했나(과금 없음). 공급자의 답·응답 유실·모르는 오류는 보낸 것으로 본다."""
    try:
        reasons = {d.get("reason") for d in json.loads(data)["error"]["details"] if d.get("domain") == "lavcca-proxy"} if code >= 400 else set()
    except (ValueError, KeyError, TypeError, AttributeError):
        return False
    return bool(reasons) and not reasons & {"UPSTREAM_ERROR", "VISION_HTTP_ERROR", "SIGNER_UPSTREAM", "DUPLICATE"}


def caller_gone(conn) -> bool:
    """본문을 다 읽은 뒤 상대가 연결을 닫았는지."""
    try:
        return conn.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT) == b""
    except BlockingIOError:
        return False
    except OSError:
        return True


VISION_YIELD_SEC = 120   # Vision 은 자기보다 이만큼 늦게 온 필수 판정까지만 먼저 보낸다 — 끝없이 양보하면 엔진 제한(900초)을 넘겨 화면이 미검사가 된다(PM 72차)


class Line:
    """자리가 없어 거절된 요청의 줄(작업마다 하나). 저마다 다시 물으면 방금 끝난 요청의 다음 것이 빈자리를 먼저 채워, 필수 판정 하나가
    수십 분 기다릴 수 있다(PM 71차 7절 모의). 맨 앞 하나만 묻는다: 필수 판정·상태 기록이 Vision 보다 먼저(VISION_YIELD_SEC 까지만), 같은 종류는 온 순서대로.
    shortcut: 다른 작업의 줄은 모른다(묻는 간격이 같아 고르게 얻는다), 작업별 몫을 정하려면 DB 나 대기열이 필요하다"""

    def __init__(self):
        self.lock, self.waiting, self.next_ask = threading.Lock(), set(), 0.0

    def my_turn(self, me) -> bool:
        with self.lock:
            now = time.monotonic()
            if now < self.next_ask or any(w < me for w in self.waiting):
                self.waiting.add(me)
                return False
            if self.waiting:   # 거절은 바로 온다 — 0.3초 안에 안 오면 들어간 것으로 보고 다음 요청이 묻는다
                self.waiting.discard(me)
                self.next_ask = now + 0.3
            return True

    def refused(self, me):
        with self.lock:
            self.waiting.add(me)
            self.next_ask = time.monotonic() + random.uniform(0.3, 1)   # 작업끼리 같은 때에 몰리지 않게 흩는다

    def leave(self, me):
        with self.lock:
            self.waiting.discard(me)


LINE, ARRIVAL = Line(), itertools.count()


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "lavcca-signer"
    cfg: dict = {}

    def log_message(self, fmt, *args):   # 요청 줄(경로·코드)만, 헤더·본문은 남기지 않는다
        sys.stderr.write("signer " + (fmt % args) + "\n")

    def _reply(self, code: int, headers: dict, body: bytes):
        self.send_response(code)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle(self, method: str):
        if method == "GET" and self.path == "/healthz":
            return self._reply(200, {}, b"ok")
        path_qs = route(method, self.path)
        if not path_qs:
            return self._reply(404, {"content-type": "application/json"}, b'{"error":{"code":404,"status":"NOT_FOUND"}}')
        n = int(self.headers.get("content-length") or 0)
        if n > MAX_BODY:
            return self._reply(413, {"content-type": "application/json"}, b'{"error":{"code":413,"status":"INVALID_ARGUMENT"}}')
        body = self.rfile.read(n) if n else b""
        c = self.cfg
        vision, paid = path_qs.startswith("/v1/"), path_qs.startswith("/v1")
        key, unsent = send_key(path_qs, body), False
        with SENT_LOCK:   # 같은 요청은 공급자에 한 번만(PM 88차) — 답이 깨졌거나 비었어도 다시 보내면 또 과금된다
            sent = self.cfg.setdefault("sent", set())   # signer 하나 = 작업 하나
            again = key in sent
            if key:
                sent.add(key)
        if again:
            sys.stderr.write("signer refused: same request already sent\n")
            return self._reply(409, {"content-type": "application/json"}, DUPLICATE_409)
        try:
            me = (time.monotonic() + (VISION_YIELD_SEC if vision else 0), next(ARRIVAL))   # 도착한 때부터 잰다 — 자리(2개)를 기다린 시간도 양보한 시간이다
            with VISION_SLOTS if vision else contextlib.nullcontext():
                try:
                    while True:
                        if caller_gone(self.connection):   # 엔진이 기다리다 포기한 요청 — 보내면 결과 없이 과금만 된다. 아래 대기도 여기서 끝난다
                            sys.stderr.write("signer dropped: caller gone\n")
                            self.close_connection = unsent = True
                            return
                        stopped = c.setdefault("unclear", set())   # "job" = 모든 유료 요청, "copyright" = Vision 만
                        if paid and ("job" in stopped or vision and stopped):   # 줄에서 기다리던 요청도 여기서 끝난다
                            unsent = True
                            code, h, data = 403, {"content-type": "application/json"}, STOPPED_403["job" if "job" in stopped else "copyright"]
                            break
                        if not LINE.my_turn(me):
                            time.sleep(0.1)
                            continue
                        code, h, data = forward(method, path_qs, dict(self.headers.items()), body, url=c["url"], token=c["token"],
                                                creds=c["session"].get_credentials().get_frozen_credentials(), region=c["region"], **({"timeout": VISION_TIMEOUT_SEC} if vision else {}))
                        if not proxy_full(code, data):
                            unsent = refused_before_send(code, data)
                            if paid and code >= 400 and not unsent and h.get("x-lavcca-billing") != "none":
                                stopped.add("copyright" if vision else "job")
                            break
                        LINE.refused(me)
                finally:
                    LINE.leave(me)
        except (OSError, http.client.HTTPException) as e:   # Proxy 에 못 닿음·응답 못 받음(타임아웃, 본문이 중간에 끊김 IncompleteRead 포함) → 502 SIGNER_UPSTREAM(과금 모름)
            # 알람(LlmSignerUpstream)은 LLM 경로만 센다 — 상태 기록(jobs·job_steps) 실패는 과금과 무관해 "db" 로 따로 남긴다
            kind = "SIGNER_UPSTREAM" if paid else "db"
            if paid:
                c.setdefault("unclear", set()).add("copyright" if vision else "job")
            sys.stderr.write(f"signer upstream {kind} {type(e).__name__}\n")
            code, h, data = 502, {"content-type": "application/json"}, UPSTREAM_502
        finally:
            if key and unsent:   # 보내지 않은 것이 확실할 때만 다시 물을 수 있다
                with SENT_LOCK:
                    sent.discard(key)
        self._reply(code, h, data)

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PATCH(self):
        self._handle("PATCH")


def main() -> int:
    from botocore.session import Session
    url, token = os.getenv("LLM_PROXY_URL", ""), os.getenv("LAVCCA_JOB_TOKEN", "")
    if not (url.startswith("https://") and token):
        print("LLM_PROXY_URL(https)·LAVCCA_JOB_TOKEN 필요", file=sys.stderr)
        return 2
    Handler.cfg = {"url": url, "token": token, "region": os.getenv("AWS_REGION", "ap-northeast-2"), "session": Session()}
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", int(os.getenv("SIGNER_PORT", "8787"))), Handler)
    # PID 1 은 기본 동작이 없는 신호를 무시한다 → ECS 의 SIGTERM 에 바로 끝나지 않고 정지 제한 시간 뒤 SIGKILL(137)이었다(P3-6 D3).
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    print(f"signer 127.0.0.1:{srv.server_address[1]} → Proxy", file=sys.stderr)
    try:
        srv.serve_forever()
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
