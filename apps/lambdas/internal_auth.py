"""
internal_auth.py — 내부 팀원 API(/internal/v1/*)의 신원 확인. 새 로그인 계정 없이 기존 AWS IAM Identity Center 세션을 쓴다.

흐름: 팀원 CLI 가 SSO 임시 자격증명으로 SigV4 서명 → API Gateway 라우트(AuthorizationType=AWS_IAM)가 서명 검증
      → Lambda 는 requestContext.authorizer.iam 만 믿는다(헤더·본문·쿼리의 사용자명·owner 는 읽지 않는다).

  userArn = arn:aws:sts::<계정>:assumed-role/AWSReservedSSO_<PermissionSet>_<16hex>/<SSO UserName>
  · 계정 = INTERNAL_ACCOUNT_ID 와 같아야 한다
  · 역할 이름 끝 해시는 Permission Set 재생성 때 바뀔 수 있어 비교하지 않는다(이름만)
  · 세션 이름은 IAM Identity Center 가 UserName 으로 고정한다(사용자가 정할 수 없음)
  · SSO 역할이 아닌 주체(IAM 사용자·서비스 역할·임의 AssumeRole)는 거부
  → public.internal_principals 에서 sso_username 정확 일치 + 활성 + 요청 Permission Set 이 허용 목록에 있을 때만 통과.
관리자 = principal.role 이 admin 이고 요청 세션이 Lavcca-Admin Permission Set 일 때만(둘 중 하나만으로는 안 됨).

닮은 이름 방어: userArn 에는 IAM path 가 없어서, iam:CreateRole 권한자가 일반 역할을 AWSReservedSSO_AI-Dev_<16hex> 로 만들고
  세션 이름을 Leejihu 로 붙이면 정규식은 통과한다. 그래서 iam:GetRole 로 그 역할의 Path 가 /aws-reserved/sso.amazonaws.com/ 이고
  RoleId 가 서명 문맥 userId(<RoleId>:<세션>) 의 앞부분과 같은지 확인한다(IAM Identity Center 가 만든 역할만 그 path 에 있다).
  API Lambda 의 iam:GetRole 은 그 path 의 역할로만 제한 → 다른 path 의 닮은 역할은 AccessDenied = 거부.
"""
import re
import time
from dataclasses import dataclass

ADMIN_PERMISSION_SET = "Lavcca-Admin"
# 세션 이름 글자 = IAM RoleSessionName 규칙. Permission Set 이름 = IAM Identity Center 규칙([\w+=,.@-]{1,32})
SSO_ROLE_PATH_PREFIX = "/aws-reserved/sso.amazonaws.com/"
ROLE_CACHE_TTL = 300
_role_cache: dict = {}   # (역할 이름, RoleId) → 확인 시각. 통과한 것만 저장
USER_ARN_RE = re.compile(
    r"^arn:aws:sts::(?P<account>\d{12}):assumed-role/AWSReservedSSO_(?P<ps>[\w+=,.@-]{1,32})_(?P<hash>[0-9a-f]{16})"
    r"/(?P<session>[\w+=,.@-]{2,64})\Z")


class AuthError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


@dataclass(frozen=True)
class Principal:
    principal_id: str
    sso_username: str
    permission_set: str      # 이번 요청 세션의 Permission Set
    is_admin: bool


def caller_identity(event: dict, account_id: str, get_role=None) -> tuple[str, str]:
    """(Permission Set 이름, SSO 사용자명). AWS_IAM 인증 문맥이 없거나 형식이 다르면 AuthError(401·403).
    get_role(역할 이름) -> {"Path", "RoleId"} (boto3 iam.get_role()["Role"], 테스트는 가짜). None 이면 거부(설정 오류 방어)."""
    iam = (((event.get("requestContext") or {}).get("authorizer") or {}).get("iam")) or {}
    arn = iam.get("userArn")
    if not isinstance(arn, str) or not arn:
        raise AuthError(401, "IAM_AUTH_REQUIRED", "AWS SSO 서명이 필요합니다.")
    m = USER_ARN_RE.match(arn)
    if not m:
        raise AuthError(403, "NOT_SSO_PRINCIPAL", "AWS SSO 팀원 세션만 사용할 수 있습니다.")
    if not account_id or m["account"] != account_id or str(iam.get("accountId") or m["account"]) != m["account"]:
        raise AuthError(403, "WRONG_ACCOUNT", "허용되지 않은 AWS 계정입니다.")
    # userId = <역할 고유 ID>:<세션 이름>. 있으면 세션 이름이 ARN 과 같아야 한다(문맥 불일치 = 거부)
    uid = iam.get("userId")
    if not isinstance(uid, str) or uid.count(":") != 1 or uid.rpartition(":")[2] != m["session"]:
        raise AuthError(403, "IDENTITY_MISMATCH", "서명 신원이 일치하지 않습니다.")
    verify_sso_role(f"AWSReservedSSO_{m['ps']}_{m['hash']}", uid.partition(":")[0], get_role)
    return m["ps"], m["session"]


def verify_sso_role(role_name: str, role_id: str, get_role) -> None:
    """역할이 IAM Identity Center 예약 path 에 있고 RoleId 가 서명 문맥과 같아야 한다. 확인 못 하면 거부(허용으로 넘어가지 않음)."""
    key = (role_name, role_id)
    if time.monotonic() - _role_cache.get(key, -1e9) < ROLE_CACHE_TTL:
        return
    if get_role is None:
        raise AuthError(403, "NOT_SSO_PRINCIPAL", "AWS SSO 팀원 세션만 사용할 수 있습니다.")
    try:
        role = get_role(role_name) or {}
    except Exception as e:   # NoSuchEntity·AccessDenied(다른 path) = 거부, 그 밖의 AWS 오류 = 잠시 후
        code = str(getattr(e, "response", {}).get("Error", {}).get("Code", "")) if hasattr(e, "response") else ""
        if code in ("NoSuchEntity", "AccessDenied", "AccessDeniedException"):
            raise AuthError(403, "NOT_SSO_PRINCIPAL", "AWS SSO 팀원 세션만 사용할 수 있습니다.")
        print(f"역할 확인 실패: {type(e).__name__} {code}")
        raise AuthError(503, "IAM_UNAVAILABLE", "신원 확인을 잠시 할 수 없습니다.")
    if not str(role.get("Path", "")).startswith(SSO_ROLE_PATH_PREFIX) or role.get("RoleId") != role_id:
        raise AuthError(403, "NOT_SSO_PRINCIPAL", "AWS SSO 팀원 세션만 사용할 수 있습니다.")
    _role_cache[key] = time.monotonic()


def resolve(event: dict, account_id: str, lookup, get_role=None) -> Principal:
    """lookup(sso_username) -> internal_principals 행 dict 또는 None (service_role 조회, 테스트는 가짜)."""
    ps, session = caller_identity(event, account_id, get_role)
    row = lookup(session)
    # 등록 안 됨·비활성·허용 안 된 Permission Set 은 같은 답(무엇이 틀렸는지 알려 주지 않는다)
    if (not row or row.get("active") is not True or row.get("sso_username") != session
            or ps not in (row.get("permission_sets") or [])):
        raise AuthError(403, "PRINCIPAL_NOT_ALLOWED", "등록된 팀원이 아닙니다.")
    return Principal(principal_id=row["principal_id"], sso_username=session, permission_set=ps,
                     is_admin=row.get("role") == "admin" and ps == ADMIN_PERMISSION_SET)


def supabase_lookup(supa):
    """Supabase(service_role)로 sso_username 정확 일치 1행. PostgREST eq 필터는 대소문자를 구분한다."""
    def lookup(sso_username: str):
        rows = supa.select("internal_principals", {
            "sso_username": f"eq.{sso_username}",
            "select": "principal_id,sso_username,permission_sets,role,active"})
        return rows[0] if len(rows) == 1 else None
    return lookup
