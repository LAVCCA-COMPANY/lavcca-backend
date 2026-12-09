"""P3-6 B1·B3: Proxy 시크릿 검증·TTL 캐시, thinking 토큰 1회 계량. 실제 AWS·Gemini·DB 호출 없음."""
import json
import os
import ssl
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import llm_proxy  # noqa: E402

GOOD = {"gemini_api_key": "G-KEY-VALUE", "db_host": "h", "db_port": "6543", "db_name": "postgres",
        "db_user": "lavcca_llm_proxy", "db_password": "PW-VALUE"}


class SM:
    def __init__(self, *vals):
        self.vals, self.n = list(vals), 0

    def get_secret_value(self, SecretId):
        self.n += 1
        v = self.vals.pop(0) if len(self.vals) > 1 else self.vals[0]
        if isinstance(v, Exception):
            raise v
        return {"SecretString": v if isinstance(v, str) else json.dumps(v)}


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("LLM_PROXY_SECRET_ARN", "arn:aws:secretsmanager:ap-northeast-2:000000000000:secret:p")
    monkeypatch.setenv("JOB_TOKEN_SECRET_ARN", "arn:aws:secretsmanager:ap-northeast-2:000000000000:secret:t")
    clients = {}
    monkeypatch.setattr(llm_proxy, "_clients", clients)
    now = [1000.0]
    monkeypatch.setattr(llm_proxy.time, "time", lambda: now[0])

    def use(sm):
        clients["secretsmanager"] = sm
        return sm
    return use, now, clients


def test_valid_secret_is_reused_within_ttl_then_refreshed(env):
    use, now, _ = env
    sm = use(SM(GOOD, {**GOOD, "gemini_api_key": "G-NEW"}))
    assert llm_proxy._secret()["gemini_api_key"] == "G-KEY-VALUE"
    now[0] += llm_proxy.SECRET_TTL_SEC - 1
    assert llm_proxy._secret()["gemini_api_key"] == "G-KEY-VALUE" and sm.n == 1     # 캐시 재사용
    now[0] += 2
    assert llm_proxy._secret()["gemini_api_key"] == "G-NEW" and sm.n == 2           # 만료 뒤 새 값


@pytest.mark.parametrize("bad", [
    {k: v for k, v in GOOD.items() if k != "db_password"},
    {**GOOD, "gemini_api_key": ""}, {**GOOD, "gemini_api_key": "  "}, {**GOOD, "db_user": None},
    {**GOOD, "db_host": 123}, {**GOOD, "db_port": "abc"}, {**GOOD, "db_port": "0"}, {**GOOD, "db_port": 70000},
    {**GOOD, "db_port": True}, {**GOOD, "db_ca_pem": "not a cert"}, {**GOOD, "db_ca_pem": 5}, ["x"], "not json"])
def test_invalid_secret_fails_closed_without_values(env, bad):
    use, _, clients = env
    use(SM(bad))
    with pytest.raises(llm_proxy.Unavailable) as e:
        llm_proxy._secret()
    msg = str(e.value)
    assert "G-KEY-VALUE" not in msg and "PW-VALUE" not in msg and "000000000000" not in msg
    assert "secret" not in clients                       # 잘못된 값은 캐시하지 않는다


def test_int_port_accepted(env):
    use, _, _ = env
    use(SM({**GOOD, "db_port": 6543}))
    assert llm_proxy._secret()["db_port"] == 6543


def test_valid_ca_pem_accepted(env, tmp_path):
    use, _, _ = env
    paths = ssl.get_default_verify_paths()   # 네트워크 없이: 시스템 CA 묶음의 첫 인증서를 쓴다
    src = next((f for f in (paths.cafile, paths.openssl_cafile, "/etc/ssl/certs/ca-certificates.crt")
                if f and os.path.exists(f)), None)
    if not src:
        pytest.skip("시스템 CA 파일 없음")
    body = open(src).read()
    first = body[body.index("-----BEGIN CERTIFICATE-----"):body.index("-----END CERTIFICATE-----") + 25]
    use(SM({**GOOD, "db_ca_pem": first}))
    assert llm_proxy._secret()["db_ca_pem"] == first


def test_fetch_error_is_unavailable_and_not_cached_then_recovers(env):
    use, _, clients = env
    sm = use(SM(RuntimeError("AccessDenied arn:aws:iam::000000000000:role/x"), GOOD))
    with pytest.raises(llm_proxy.Unavailable) as e:
        llm_proxy._secret()
    assert "000000000000" not in str(e.value) and "secret" not in clients
    assert llm_proxy._secret()["db_user"] == "lavcca_llm_proxy" and sm.n == 2


def test_expired_refresh_failure_fails_closed(env):
    use, now, _ = env
    use(SM(GOOD, RuntimeError("down")))
    llm_proxy._secret()
    now[0] += llm_proxy.SECRET_TTL_SEC + 1
    with pytest.raises(llm_proxy.Unavailable):          # 만료된 값을 계속 쓰지 않는다
        llm_proxy._secret()


def test_token_key_validated_and_cached(env):
    use, now, _ = env
    sm = use(SM({"job_token_key": "K1"}, {"job_token_key": ""}))
    assert llm_proxy._token_key() == "K1" and llm_proxy._token_key() == "K1" and sm.n == 1
    now[0] += llm_proxy.SECRET_TTL_SEC + 1
    with pytest.raises(llm_proxy.Unavailable):
        llm_proxy._token_key()


def test_handler_returns_503_on_secret_failure(env, monkeypatch):
    use, _, _ = env
    use(SM({"job_token_key": ""}))
    monkeypatch.setattr(llm_proxy, "authorize", lambda ev, h: (llm_proxy._token_key(), None))
    r = llm_proxy.handler({"requestContext": {"http": {"method": "PATCH"}}, "rawPath": "/rest/v1/jobs", "body": "{}"})
    assert r["statusCode"] == 503


def test_db_connects_with_current_secret_and_auth_failure_forces_reread(env, monkeypatch):
    pgx = pytest.importorskip("pg8000.exceptions")
    use, _, clients = env
    sm = use(SM(GOOD, {**GOOD, "db_password": "PW-NEW"}))
    seen = []

    class Con:
        def run(self, sql, **kw):
            raise pgx.DatabaseError({"C": "28P01", "M": "password authentication failed"})

        def close(self):
            pass

    import pg8000.native
    monkeypatch.setattr(pg8000.native, "Connection", lambda **kw: seen.append(kw["password"]) or Con())
    d = llm_proxy.db()
    with pytest.raises(llm_proxy.Unavailable):
        d.call("lavcca_sandbox_job_update", "j", "a", {})
    assert "secret" not in clients                       # 다음 연결은 TTL 을 기다리지 않고 다시 읽는다
    with pytest.raises(llm_proxy.Unavailable):
        d.call("lavcca_sandbox_job_update", "j", "a", {})
    assert seen == ["PW-VALUE", "PW-NEW"] and sm.n == 2


# ── B3: thinking 토큰 ─────────────────────────────────────────────
@pytest.mark.parametrize("um,inp,out,think", [
    ({"promptTokenCount": 1000, "candidatesTokenCount": 200, "thoughtsTokenCount": 300}, 1000, 500, 300),
    ({"promptTokenCount": 1000, "candidatesTokenCount": 200, "thoughtsTokenCount": 300, "totalTokenCount": 1500},
     1000, 500, 300),                                                    # 분리 보고(Gemini 기본)
    ({"promptTokenCount": 1000, "candidatesTokenCount": 500, "thoughtsTokenCount": 300, "totalTokenCount": 1500},
     1000, 500, 300),                                                    # candidates 가 thinking 을 이미 포함 → 중복 없음
    ({"promptTokenCount": 1000, "toolUsePromptTokenCount": 100, "candidatesTokenCount": 200}, 1100, 200, 0),
    ({"promptTokenCount": 0, "candidatesTokenCount": 0}, 0, 0, 0),
])
def test_usage_counts_thinking_once(um, inp, out, think):
    assert llm_proxy._usage(um) == ({"in": inp, "out": out}, think)


def test_r29_tokens_reproduce_recorded_costs():
    """R29 실측(입력 20147, 출력 3972 = thinking 1673 포함): 12월 단가 → 엔진 추정 $0.030005, 2027 단가 → Proxy $0.060010(호출별 반올림 합)."""
    usage, think = llm_proxy._usage({"promptTokenCount": 20147, "candidatesTokenCount": 3972 - 1673,
                                     "thoughtsTokenCount": 1673, "totalTokenCount": 20147 + 3972})
    assert usage == {"in": 20147, "out": 3972} and think == 1673
    dec = llm_proxy._usd(usage["in"], 0.75) + llm_proxy._usd(usage["out"], 3.75)
    y27 = llm_proxy._usd(usage["in"], 1.5) + llm_proxy._usd(usage["out"], 7.5)
    assert round(dec, 6) == 0.030005 and abs(y27 - 0.060010) < 2e-6 and y27 == pytest.approx(2 * dec)
