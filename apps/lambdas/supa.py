"""
supa.py — Lambda 에서 쓰는 최소 Supabase REST 클라이언트 (표준 라이브러리만, requests 없음).

  · get_user(token)        사용자 access token 검증 (GET /auth/v1/user)
  · insert/update/select   PostgREST, service_role 키로 호출(RLS 우회 — 서버 전용)
  · count                  Prefer: count=exact 로 행 수만
  · rpc                    DB 함수 호출(POST /rest/v1/rpc/<fn>) — 여러 쿼리를 한 트랜잭션으로 해야 할 때

키: 서버 키는 새 secret 키(sb_secret_…) 기본, 레거시 service_role JWT 도 받는다. anon 자리는 publishable(sb_publishable_…).
새 sb_ 키는 apikey 헤더로만 보낸다 — Authorization: Bearer 에 넣으면 플랫폼이 JWT 로 파싱해 거부한다.
"""
import http.client
import json
import urllib.error
import urllib.parse
import urllib.request


class SupabaseError(RuntimeError):
    status = 0   # rpc 의 HTTP 상태(예: 42501 → 403). 그 밖은 0


class Supabase:
    def __init__(self, url: str, service_key: str, anon_key: str = "", opener=None, timeout=10):
        if service_key.startswith("sb_publishable_"):
            raise SupabaseError("서버 키 자리에 publishable 키가 들어옴 — sb_secret_ 키를 넣는다")
        self.url = url.rstrip("/")
        self.service_key = service_key
        self.anon_key = anon_key or service_key
        self.opener = opener or urllib.request.urlopen
        self.timeout = timeout

    def _req(self, method, path, body=None, headers=None, bearer=None, apikey=None):
        key = apikey or self.service_key
        h = {"apikey": key, "Content-Type": "application/json"}
        # 사용자 JWT 는 그대로 Bearer. 키 자체는 레거시 JWT 일 때만 Bearer 에도 넣는다(sb_ 키는 거부됨)
        token = bearer or (None if key.startswith("sb_") else key)
        if token:
            h["Authorization"] = f"Bearer {token}"
        h.update(headers or {})
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(f"{self.url}{path}", data=data, method=method, headers=h)
        try:
            with self.opener(req, timeout=self.timeout) as r:
                raw = r.read()
                return r.status, dict(r.headers), (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers or {}), None
        except (OSError, http.client.HTTPException) as e:   # 연결 실패·시간 초과·본문 끊김(N-044): HTTP 5xx 와 같이 503 으로 답하게
            raise SupabaseError(f"{method} {path.partition('?')[0]}: {type(e).__name__}") from e

    def get_user(self, access_token: str) -> dict | None:
        """유효한 로그인 토큰이면 사용자 dict, 토큰이 틀리면 None.
        인증 서버 장애(HTTP 5xx)와 요청 제한(429)은 SupabaseError — 로그인 실패(401)가 아니라 503 으로 답해야 한다
        (401 이면 웹이 멀쩡한 로그인을 지우고 다시 로그인시킨다)."""
        if not access_token:
            return None
        status, _, data = self._req("GET", "/auth/v1/user", bearer=access_token, apikey=self.anon_key)
        if status >= 500 or status == 429:
            raise SupabaseError(f"auth/v1/user: HTTP {status}")
        return data if status == 200 and isinstance(data, dict) and data.get("id") else None

    @staticmethod
    def _qs(params: dict) -> str:
        return urllib.parse.urlencode(params, safe=",.()*:")

    def insert(self, table: str, row: dict) -> None:
        status, _, _ = self._req("POST", f"/rest/v1/{table}", row, {"Prefer": "return=minimal"})
        if status >= 300:
            raise SupabaseError(f"insert {table}: HTTP {status}")

    def update(self, table: str, filters: dict, fields: dict) -> list:
        """filters 예: {"id": "eq.j1", "status": "in.(queued,running)"}. 바뀐 행 목록을 돌려준다."""
        status, _, data = self._req("PATCH", f"/rest/v1/{table}?{self._qs(filters)}", fields,
                                    {"Prefer": "return=representation"})
        if status >= 300:
            raise SupabaseError(f"update {table}: HTTP {status}")
        return data or []

    def select(self, table: str, params: dict) -> list:
        status, _, data = self._req("GET", f"/rest/v1/{table}?{self._qs(params)}")
        if status >= 300:
            raise SupabaseError(f"select {table}: HTTP {status}")
        return data or []

    def rpc(self, fn: str, args: dict):
        status, _, data = self._req("POST", f"/rest/v1/rpc/{fn}", args)
        if status >= 300:
            e = SupabaseError(f"rpc {fn}: HTTP {status}")
            e.status = status
            raise e
        return data

    def count(self, table: str, params: dict) -> int:
        q = dict(params, select="id")
        status, headers, _ = self._req("GET", f"/rest/v1/{table}?{self._qs(q)}", None,
                                       {"Prefer": "count=exact", "Range": "0-0"})
        if status >= 300:
            raise SupabaseError(f"count {table}: HTTP {status}")
        cr = {k.lower(): v for k, v in headers.items()}.get("content-range", "")
        total = cr.rpartition("/")[2]          # "0-0/5" 또는 "*/0"
        if not total.isdigit():
            raise SupabaseError(f"count {table}: content-range 없음({cr!r})")
        return int(total)


def config(get_secret=None) -> dict:
    """SUPABASE_URL·SUPABASE_SERVICE_ROLE_KEY·SUPABASE_ANON_KEY.
    SUPABASE_SECRET_ARN 이 있으면 Secrets Manager JSON 에서(배포 — 값이 Lambda 설정 화면에 평문으로 안 남는다), 없으면 환경변수(로컬·테스트).
    get_secret(arn) -> SecretString 은 테스트용 주입."""
    import os
    arn = os.getenv("SUPABASE_SECRET_ARN")
    if not arn:
        return {k: os.getenv(k, "") for k in ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_ANON_KEY")}
    if get_secret is None:
        import boto3
        sm = boto3.client("secretsmanager")
        get_secret = lambda a: sm.get_secret_value(SecretId=a)["SecretString"]   # noqa: E731
    data = json.loads(get_secret(arn))
    return {k: str(data.get(k) or "") for k in ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_ANON_KEY")}
