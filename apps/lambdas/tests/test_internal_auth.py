"""
내부 팀원 API(/internal/v1/*) 신원 확인과 고객 경로 회귀. AWS·Supabase 는 부르지 않는다(가짜).
신원은 API GW(AWS_IAM)가 넣는 requestContext.authorizer.iam 에서만 — 헤더·본문·쿼리의 사용자 정보는 무시돼야 한다.
"""
import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import api             # noqa: E402
import internal_auth   # noqa: E402
from test_lambdas import FakeS3, FakeSupa, _ev, env   # noqa: E402,F401

ROOT = Path(__file__).resolve().parents[3]
ACCT = "123456789012"   # 가짜(AWS 문서 예시) — 실제 계정 ID 는 공개 저장소에 넣지 않는다
HASH = {"Lavcca-Admin": "013eb1d3f9f941be", "AI-Dev": "a84d44bc99333ecb", "Data": "0123456789abcdef"}
PRINCIPALS = {
    "ChoiMingyu": {"principal_id": "minkyu", "sso_username": "ChoiMingyu", "permission_sets": ["Lavcca-Admin"], "role": "admin", "active": True},
    "Leejihu": {"principal_id": "jihu", "sso_username": "Leejihu", "permission_sets": ["AI-Dev"], "role": "member", "active": True},
    "KoGyuntak": {"principal_id": "gyuntak", "sso_username": "KoGyuntak", "permission_sets": ["Data"], "role": "member", "active": True},
}


ROLE_IDS = {"Lavcca-Admin": "AROAADMINROLEID00001", "AI-Dev": "AROAAIDEVROLEID00002", "Data": "AROADATAROLEID000003"}


class FakeIAM:
    """iam.get_role — IAM Identity Center 가 만든 역할만 /aws-reserved/sso.amazonaws.com/<리전>/ 에 있다."""
    def __init__(self, roles=None, error=None):
        self.roles = roles if roles is not None else {
            f"AWSReservedSSO_{ps}_{HASH[ps]}": {"Path": "/aws-reserved/sso.amazonaws.com/ap-northeast-2/", "RoleId": rid}
            for ps, rid in ROLE_IDS.items()}
        self.error, self.calls = error, []

    def get_role(self, RoleName):
        self.calls.append(RoleName)
        if self.error:
            raise self.error
        if RoleName not in self.roles:
            raise ClientErr("NoSuchEntity")
        return {"Role": dict(self.roles[RoleName], RoleName=RoleName)}


class ClientErr(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class PrincipalSupa(FakeSupa):
    """internal_principals 조회만 흉내 — PostgREST eq 필터(대소문자 구분) 그대로."""
    def __init__(self, principals=None, **kw):
        super().__init__(**kw)
        self.principals = PRINCIPALS if principals is None else principals
        self.queries = []

    def select(self, table, params):
        if table != "internal_principals":
            return super().select(table, params)
        self.queries.append(params)
        name = params["sso_username"][3:]
        return [dict(r) for r in self.principals.values() if r["sso_username"] == name]


def sso_arn(ps, session, account=ACCT, h=None):
    return f"arn:aws:sts::{account}:assumed-role/AWSReservedSSO_{ps}_{h or HASH[ps]}/{session}"


def default_user_id(arn):
    m = internal_auth.USER_ARN_RE.match(arn)
    rid = ROLE_IDS.get(m["ps"], "AROAUNKNOWNROLE00000") if m else "AROAUNKNOWNROLE00000"
    return f"{rid}:{arn.rpartition('/')[2]}"


def iam_ev(method, path, arn=None, user_id=None, account=ACCT, body=None, headers=None, query=None):
    ctx = {"http": {"method": method}}
    if arn is not None:
        ctx["authorizer"] = {"iam": {"userArn": arn, "accountId": account,
                                     "userId": user_id if user_id is not None else default_user_id(arn)}}
    return {"requestContext": ctx, "rawPath": path, "headers": headers or {"authorization": "AWS4-HMAC-SHA256 Credential=…"},
            "body": json.dumps(body) if body else None, "queryStringParameters": query}


@pytest.fixture(autouse=True)
def _setup(env, monkeypatch):
    monkeypatch.setenv("INTERNAL_ACCOUNT_ID", ACCT)
    internal_auth._role_cache.clear()
    api._clients = {"supa": PrincipalSupa(), "s3": FakeS3(), "iam": FakeIAM()}


def call(ev):
    r = api.handler(ev)
    return r["statusCode"], json.loads(r["body"])


# ── 정상 ───────────────────────────────────────────────────────────
@pytest.mark.parametrize("ps,session,pid,role", [
    ("Lavcca-Admin", "ChoiMingyu", "minkyu", "admin"),
    ("AI-Dev", "Leejihu", "jihu", "member"),
    ("Data", "KoGyuntak", "gyuntak", "member"),
])
def test_me_for_each_team_member(ps, session, pid, role):
    code, body = call(iam_ev("GET", "/internal/v1/me", sso_arn(ps, session)))
    assert code == 200
    assert body == {"principal_id": pid, "sso_username": session, "permission_set": ps, "role": role}


def test_permission_set_hash_change_keeps_identity():
    """Permission Set 재생성으로 역할 이름 끝 해시가 바뀌어도 같은 사람."""
    new = "AWSReservedSSO_AI-Dev_ffffffffffffffff"
    api._clients["iam"].roles[new] = {"Path": "/aws-reserved/sso.amazonaws.com/ap-northeast-2/", "RoleId": "AROANEWAIDEVROLE0009"}
    code, body = call(iam_ev("GET", "/internal/v1/me", sso_arn("AI-Dev", "Leejihu", h="ffffffffffffffff"),
                             user_id="AROANEWAIDEVROLE0009:Leejihu"))
    assert code == 200 and body["principal_id"] == "jihu"


# ── 위조·우회 차단 ──────────────────────────────────────────────────
def test_client_supplied_identity_is_ignored():
    """본문·헤더·쿼리에 다른 사람을 적어도 서명자 본인으로만 답한다."""
    spoof = {"principal_id": "minkyu", "owner": "minkyu", "sso_username": "ChoiMingyu", "role": "admin"}
    ev = iam_ev("GET", "/internal/v1/me", sso_arn("AI-Dev", "Leejihu"), body=spoof, query=spoof,
                headers={"authorization": "Bearer good", "x-lavcca-principal": "minkyu", "x-amz-user": "ChoiMingyu"})
    code, body = call(ev)
    assert code == 200 and body["principal_id"] == "jihu" and body["role"] == "member"


def test_supabase_token_cannot_reach_internal():
    """고객 Supabase 토큰(Bearer)만 있고 AWS_IAM 문맥이 없으면 401 — JWT 로 내부 API 를 쓸 수 없다."""
    code, body = call(_ev("GET", "/internal/v1/me", token="good"))
    assert (code, body["code"]) == (401, "IAM_AUTH_REQUIRED")


@pytest.mark.parametrize("arn", [
    f"arn:aws:iam::{ACCT}:user/someone",                                              # IAM 사용자
    f"arn:aws:sts::{ACCT}:assumed-role/LavccaApiLambdaRole/lavcca-dev-api",           # 서비스 역할
    f"arn:aws:sts::{ACCT}:assumed-role/LavccaWorkerImagePromoter/Leejihu",            # 임의 AssumeRole 에 세션 이름만 맞춤
    f"arn:aws:sts::{ACCT}:assumed-role/AWSReservedSSO_AI-Dev/Leejihu",                # 해시 없음
    f"arn:aws:sts::{ACCT}:assumed-role/AWSReservedSSO_AI-Dev_a84d44bc99333ecb/Leejihu/extra",
    f"arn:aws:sts::{ACCT}:assumed-role/XAWSReservedSSO_AI-Dev_a84d44bc99333ecb/Leejihu",
    f"arn:aws:sts::{ACCT}:assumed-role/AWSReservedSSO_AI-Dev_A84D44BC99333ECB/Leejihu",   # 대문자 해시 = SSO 형식 아님
    "garbage",
])
def test_non_sso_principals_refused(arn):
    code, body = call(iam_ev("GET", "/internal/v1/me", arn))
    assert (code, body["code"]) == (403, "NOT_SSO_PRINCIPAL")


def test_other_account_refused():
    code, body = call(iam_ev("GET", "/internal/v1/me", sso_arn("Lavcca-Admin", "ChoiMingyu", account="999999999999"),
                             account="999999999999"))
    assert (code, body["code"]) == (403, "WRONG_ACCOUNT")


def test_account_context_mismatch_refused():
    code, body = call(iam_ev("GET", "/internal/v1/me", sso_arn("Lavcca-Admin", "ChoiMingyu"), account="999999999999"))
    assert (code, body["code"]) == (403, "WRONG_ACCOUNT")


def test_missing_account_config_fails_closed(monkeypatch):
    monkeypatch.delenv("INTERNAL_ACCOUNT_ID")
    code, body = call(iam_ev("GET", "/internal/v1/me", sso_arn("Lavcca-Admin", "ChoiMingyu")))
    assert (code, body["code"]) == (403, "WRONG_ACCOUNT")


@pytest.mark.parametrize("uid", ["AROAAIDEVROLEID00002:ChoiMingyu", "", "AROAAIDEVROLEID00002", "a:b:Leejihu", 123])
def test_user_id_session_mismatch_refused(uid):
    code, body = call(iam_ev("GET", "/internal/v1/me", sso_arn("AI-Dev", "Leejihu"), user_id=uid))
    assert (code, body["code"]) == (403, "IDENTITY_MISMATCH")


def test_missing_user_id_refused():
    ev = iam_ev("GET", "/internal/v1/me", sso_arn("AI-Dev", "Leejihu"))
    del ev["requestContext"]["authorizer"]["iam"]["userId"]
    assert call(ev)[1]["code"] == "IDENTITY_MISMATCH"


# ── 닮은 역할·직접 호출 위조 (iam:GetRole 로 예약 path·RoleId 확인) ───────────────
def test_lookalike_role_outside_sso_path_refused():
    """iam:CreateRole 권한자가 일반 역할을 SSO 역할 이름으로 만들고 세션 이름을 Leejihu 로 붙인 경우."""
    fake = "AWSReservedSSO_AI-Dev_0123456789abcdef"
    api._clients["iam"].roles[fake] = {"Path": "/", "RoleId": "AROAATTACKERROLE0001"}
    code, body = call(iam_ev("GET", "/internal/v1/me", sso_arn("AI-Dev", "Leejihu", h="0123456789abcdef"),
                             user_id="AROAATTACKERROLE0001:Leejihu"))
    assert (code, body["code"]) == (403, "NOT_SSO_PRINCIPAL")


def test_forged_context_with_wrong_role_id_refused():
    """Lambda 를 직접 호출해 진짜 SSO 역할 ARN 을 문맥에 넣어도, userId 의 RoleId 가 실제 역할과 다르면 거부."""
    code, body = call(iam_ev("GET", "/internal/v1/me", sso_arn("Lavcca-Admin", "ChoiMingyu"), user_id="AROAFORGEDROLEID0001:ChoiMingyu"))
    assert (code, body["code"]) == (403, "NOT_SSO_PRINCIPAL")


@pytest.mark.parametrize("err", ["NoSuchEntity", "AccessDenied"])   # 없는 역할 / 다른 path(API 역할 권한 밖)
def test_role_lookup_denied_or_missing_refused(err):
    api._clients["iam"] = FakeIAM(error=ClientErr(err))
    code, body = call(iam_ev("GET", "/internal/v1/me", sso_arn("AI-Dev", "Leejihu")))
    assert (code, body["code"]) == (403, "NOT_SSO_PRINCIPAL")


def test_role_lookup_outage_is_503_not_allow():
    api._clients["iam"] = FakeIAM(error=ClientErr("Throttling"))
    code, body = call(iam_ev("GET", "/internal/v1/me", sso_arn("AI-Dev", "Leejihu")))
    assert (code, body["code"]) == (503, "IAM_UNAVAILABLE")


def test_role_check_cached_only_for_same_role_id():
    fake_iam = api._clients["iam"]
    for _ in range(3):
        assert call(iam_ev("GET", "/internal/v1/me", sso_arn("AI-Dev", "Leejihu")))[0] == 200
    assert fake_iam.calls == ["AWSReservedSSO_AI-Dev_a84d44bc99333ecb"]          # 통과 결과만 5분 캐시
    code, _ = call(iam_ev("GET", "/internal/v1/me", sso_arn("AI-Dev", "Leejihu"), user_id="AROAFORGEDROLEID0001:Leejihu"))
    assert code == 403 and len(fake_iam.calls) == 2                              # 다른 RoleId 는 캐시를 타지 않는다


def test_no_role_verifier_fails_closed():
    with pytest.raises(internal_auth.AuthError) as e:
        internal_auth.resolve(iam_ev("GET", "/internal/v1/me", sso_arn("AI-Dev", "Leejihu")), ACCT, lambda n: PRINCIPALS.get(n))
    assert e.value.code == "NOT_SSO_PRINCIPAL"


@pytest.mark.parametrize("ps,h", [("AI-Dev2", "0123456789abcdef"), ("AI-Dev-Admin", "0123456789abcdef"),
                                  ("Lavcca-Admin2", "0123456789abcdef"), ("Data", "d07e93ec4bce1d0b")])
def test_similar_permission_set_names_refused(ps, h):
    """비슷한 이름의 (진짜) SSO 역할이 생겨도 허용 목록 정확 일치가 아니면 거부. Data 세션으로 이지후 이름도 불가."""
    role = f"AWSReservedSSO_{ps}_{h}"
    api._clients["iam"].roles[role] = {"Path": "/aws-reserved/sso.amazonaws.com/ap-northeast-2/", "RoleId": "AROASIMILARROLE00001"}
    code, body = call(iam_ev("GET", "/internal/v1/me", sso_arn(ps, "Leejihu", h=h), user_id="AROASIMILARROLE00001:Leejihu"))
    assert (code, body["code"]) == (403, "PRINCIPAL_NOT_ALLOWED")


@pytest.mark.parametrize("ps,session,principals", [
    ("AI-Dev", "Stranger", None),                                                  # 등록 안 됨
    ("AI-Dev", "leejihu", None),                                                   # 대소문자 다름
    ("Lavcca-Admin", "Leejihu", None),                                             # 허용 안 된 Permission Set
    ("Data", "Leejihu", None),
    ("AI-Dev", "Leejihu", {"Leejihu": dict(PRINCIPALS["Leejihu"], active=False)}),  # 비활성
])
def test_unregistered_inactive_or_wrong_permission_set_refused(ps, session, principals):
    if principals is not None:
        api._clients["supa"] = PrincipalSupa(principals=principals)
    api._clients["iam"].roles[f"AWSReservedSSO_{ps}_0123456789abcdef"] = {
        "Path": "/aws-reserved/sso.amazonaws.com/ap-northeast-2/", "RoleId": ROLE_IDS[ps]}
    code, body = call(iam_ev("GET", "/internal/v1/me", sso_arn(ps, session, h="0123456789abcdef")))
    assert (code, body["code"]) == (403, "PRINCIPAL_NOT_ALLOWED")


def test_admin_requires_admin_permission_set():
    """DB 에서 admin 이어도 Lavcca-Admin 세션이 아니면 member. Lavcca-Admin 세션이어도 DB 가 member 면 member."""
    p = {"Leejihu": dict(PRINCIPALS["Leejihu"], role="admin"),
         "KoGyuntak": dict(PRINCIPALS["KoGyuntak"], permission_sets=["Data", "Lavcca-Admin"])}
    api._clients["supa"] = PrincipalSupa(principals=p)
    assert call(iam_ev("GET", "/internal/v1/me", sso_arn("AI-Dev", "Leejihu")))[1]["role"] == "member"
    # 고균탁이 Lavcca-Admin Permission Set 을 받아도(진짜 SSO 역할) DB role 이 member 면 member
    assert call(iam_ev("GET", "/internal/v1/me", sso_arn("Lavcca-Admin", "KoGyuntak")))[1]["role"] == "member"


def test_unknown_internal_route_needs_auth_first():
    """인증 전에는 경로 존재 여부를 알려 주지 않는다(401), 인증 뒤 없는 경로는 404."""
    assert call(iam_ev("GET", "/internal/v1/admin/halt"))[0] == 401
    code, body = call(iam_ev("POST", "/internal/v1/me", sso_arn("AI-Dev", "Leejihu")))
    assert (code, body["code"]) == (404, "ROUTE_NOT_FOUND")


def test_lookup_uses_exact_filter_and_requires_single_row():
    supa = PrincipalSupa()
    api._clients["supa"] = supa
    call(iam_ev("GET", "/internal/v1/me", sso_arn("Data", "KoGyuntak")))
    assert supa.queries[-1]["sso_username"] == "eq.KoGyuntak"
    dup = {"a": PRINCIPALS["Leejihu"], "b": dict(PRINCIPALS["Leejihu"], principal_id="jihu2")}
    assert internal_auth.supabase_lookup(PrincipalSupa(principals=dup))("Leejihu") is None


def test_supabase_outage_is_503_not_allow():
    class Down(PrincipalSupa):
        def select(self, table, params):
            from supa import SupabaseError
            raise SupabaseError("select internal_principals: HTTP 503")
    api._clients["supa"] = Down()
    code, body = call(iam_ev("GET", "/internal/v1/me", sso_arn("Lavcca-Admin", "ChoiMingyu")))
    assert (code, body["code"]) == (503, "UPSTREAM_UNAVAILABLE")


# ── 고객 경로 회귀 ──────────────────────────────────────────────────
def test_customer_route_still_uses_supabase_token():
    assert call(_ev("POST", "/jobs", {"file_name": "a.mp4", "size_bytes": 10}))[0] == 201
    assert call(_ev("POST", "/jobs", {"file_name": "a.mp4", "size_bytes": 10}, token="bad"))[0] == 401


def test_iam_context_does_not_replace_customer_token():
    """고객 라우트는 SSO 서명 문맥이 있어도 Supabase 토큰 없이는 401(내부 신원이 고객 신원이 되지 않는다)."""
    ev = iam_ev("POST", "/jobs", sso_arn("Lavcca-Admin", "ChoiMingyu"), body={"file_name": "a.mp4", "size_bytes": 10})
    assert call(ev)[0] == 401


# ── 배포 정의(템플릿·IAM 제안) 정적 검사 ─────────────────────────────
TEMPLATE = (ROOT / "infra/aws/cloudformation/lavcca-api-dev.yaml").read_text(encoding="utf-8")


def test_template_internal_route_is_aws_iam_and_customer_routes_unchanged():
    routes = {m[0]: m[1] for m in re.findall(r'RouteKey:\s*"?([A-Z]+ /[^",]+)"?,(.*)$', TEMPLATE, re.M)}
    assert set(routes) == {"POST /jobs", "POST /jobs/{id}/submit", "GET /jobs/{id}/files", "GET /jobs/{id}", "GET /jobs/{id}/result",
                           "GET /me",     # 마이페이지(PM 58차) — 고객 경로
                           "POST /jobs/{id}/cancel",   # 고객 취소 — 조건 CustomerCancelOn(기본 닫힘)
                           "GET /jobs",   # 고객 목록(S-8, PM 9차 경로 추가) — 고객 경로라 AWS_IAM 없음(Lambda 가 Supabase 토큰 확인)
                           "GET /internal/v1/me", "ANY /internal/v1/{proxy+}"}   # 고객 GET 2개 = P0-03
    assert "AuthorizationType: AWS_IAM" in routes["GET /internal/v1/me"]
    assert "AuthorizationType: AWS_IAM" in routes["ANY /internal/v1/{proxy+}"]
    assert all("AuthorizationType" not in v for k, v in routes.items() if not k.split()[1].startswith("/internal/"))
    assert "INTERNAL_ACCOUNT_ID: !Ref AWS::AccountId" in TEMPLATE


IC = ROOT / "infra/aws/iam/identity-center"


@pytest.mark.parametrize("live,proposed", [
    ("ai-dev-inline-policy.applied-20261206.json", "phase1-proposed/ai-dev-inline-policy.json"),
    ("data-inline-policy.applied-20261206.json", "phase1-proposed/data-inline-policy.json"),
])
def test_proposed_policy_is_live_plus_one_scoped_invoke(live, proposed):
    """기존 권한 보존: 제안본 = 현재 적용본 + execute-api:Invoke 1개(internal/v1 만). 다른 것은 한 글자도 바뀌지 않는다."""
    a, b = json.loads((IC / live).read_text()), json.loads((IC / proposed).read_text())
    assert b["Statement"][:-1] == a["Statement"] and b["Version"] == a["Version"]
    new = b["Statement"][-1]
    assert new["Effect"] == "Allow" and new["Action"] == "execute-api:Invoke"
    assert re.fullmatch(r"arn:aws:execute-api:ap-northeast-2:__ACCOUNT_ID__:f2dacenubd/\*/\*/internal/v1/\*", new["Resource"])
    text = json.dumps(b)
    assert not re.search(r"\b\d{12}\b", text)   # 공개 저장소: 계정 ID 는 __ACCOUNT_ID__ 로만
    assert "sts:AssumeRole" not in text and "iam:PassRole" not in text and "ecs:RunTask" not in text
    assert len(json.dumps(b, separators=(",", ":"))) < 10240   # Permission Set 인라인 정책 한도


def test_ai_dev_plan_a_keeps_previous_and_adds_read_pull_only():
    """2026-12-13 안 A: 12-07 적용본(phase1-proposed)에서 ReadWorkerImages 를 PullWorkerImages 로 바꾸고 읽기·pull 만 더한다."""
    prev = json.loads((IC / "phase1-proposed/ai-dev-inline-policy.json").read_text())["Statement"]
    cur = json.loads((IC / "ai-dev-inline-policy.json").read_text())["Statement"]
    by = {s["Sid"]: s for s in cur}
    assert all(by[s["Sid"]] == s for s in prev if s["Sid"] != "ReadWorkerImages") and "ReadWorkerImages" not in by
    added = [s for s in cur if s["Sid"] not in {p["Sid"] for p in prev}]
    assert {s["Sid"] for s in added} == {"ReadSandboxLambdaAndProxyLogs", "ReadMetricsNoResourceLevel", "DescribeSandboxTasks",
                                        "ReadTaskDefinitionsNoResourceLevel", "EcrAuthTokenNoResourceLevel", "PullWorkerImages",
                                        "ReadSandboxWorkerLogs"}
    acts = {a for s in added for a in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])}
    assert all(a.split(":")[1].startswith(("Get", "List", "Describe", "Filter", "StartQuery", "BatchGet", "BatchCheck")) for a in acts), acts
    text = json.dumps(cur)
    # 2026-12-15 PM 결정: 내부 Sandbox 시험 메타데이터 노출 위험 수용 → sandbox-worker 로그 그룹 하나만 읽기로 추가
    assert [x["Sid"] for x in cur if "/lavcca/dev/sandbox-worker" in json.dumps(x)] == ["ReadSandboxWorkerLogs"]
    assert by["ReadSandboxWorkerLogs"]["Resource"] == "arn:aws:logs:ap-northeast-2:__ACCOUNT_ID__:log-group:/lavcca/dev/sandbox-worker:*"
    assert by["ReadSandboxWorkerLogs"]["Action"] == by["ReadSandboxLambdaAndProxyLogs"]["Action"]
    assert by["DescribeSandboxTasks"]["Condition"]["ArnEquals"]["ecs:cluster"].endswith(":cluster/lavcca-sandbox")
    assert {r.rsplit("/", 1)[1] for r in by["PullWorkerImages"]["Resource"]} == {"lavcca-worker", "lavcca-sandbox-worker"}
    assert not re.search(r"\b\d{12}\b", text) and len(json.dumps({"Version": "2012-10-17", "Statement": cur}, separators=(",", ":"))) < 10240
