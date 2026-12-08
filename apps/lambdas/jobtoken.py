"""
jobtoken.py — Sandbox 작업 토큰(HMAC-SHA256). sandbox dispatcher 가 RunTask 때 발급하고 LLM Proxy 가 요청마다 검증한다.

  v1.<base64url(JSON {"j": job_id, "a": attempt_id, "p": principal, "exp": unix초})>.<base64url(HMAC)>

토큰은 소유권 검증 4겹(IAM 호출자 = 태스크, DescribeTasks, 토큰, DB) 중 하나일 뿐이다 — 이것만으로 통과시키지 않는다.
만료 기본 4800초 = 0011 예약의 Fargate 상한(fargate_cap_sec). 분석이 그보다 길면 어차피 예약을 넘는다.
"""
import base64
import hashlib
import hmac
import json
import time

from jobmsg import ATTEMPT_ID_RE, JOB_ID_RE

TTL_SEC = 4800
MIN_KEY_BYTES = 32


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _sig(key: bytes, body: str) -> str:
    return _b64(hmac.new(key, f"v1.{body}".encode(), hashlib.sha256).digest())


def _key(key) -> bytes:
    k = key.encode() if isinstance(key, str) else bytes(key or b"")
    if len(k) < MIN_KEY_BYTES:
        raise ValueError(f"작업 토큰 키는 {MIN_KEY_BYTES}바이트 이상")
    return k


def mint(key, job_id: str, attempt_id: str, principal: str, ttl: int = TTL_SEC, now: float | None = None) -> str:
    if not (JOB_ID_RE.match(job_id or "") and ATTEMPT_ID_RE.match(attempt_id or "") and principal):
        raise ValueError("잘못된 토큰 인자")
    claims = {"j": job_id, "a": attempt_id, "p": principal, "exp": int((now or time.time()) + ttl)}
    body = _b64(json.dumps(claims, separators=(",", ":"), sort_keys=True).encode())
    return f"v1.{body}.{_sig(_key(key), body)}"


def verify(key, token: str, now: float | None = None) -> dict | None:
    """서명·만료·형식이 맞으면 claims, 아니면 None(이유는 말하지 않는다)."""
    try:
        ver, body, sig = (token or "").split(".")
        if ver != "v1" or not hmac.compare_digest(sig, _sig(_key(key), body)):
            return None
        c = json.loads(_unb64(body))
    except (ValueError, TypeError):
        return None
    if not (isinstance(c, dict) and isinstance(c.get("exp"), int) and c["exp"] > (now or time.time())
            and JOB_ID_RE.match(str(c.get("j", ""))) and ATTEMPT_ID_RE.match(str(c.get("a", ""))) and c.get("p")):
        return None
    return c
