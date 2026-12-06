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
"""
import re
from dataclasses import dataclass

ADMIN_PERMISSION_SET = "Lavcca-Admin"
# 세션 이름 글자 = IAM RoleSessionName 규칙. Permission Set 이름 = IAM Identity Center 규칙([\w+=,.@-]{1,32})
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


def caller_identity(event: dict, account_id: str) -> tuple[str, str]:
    """(Permission Set 이름, SSO 사용자명). AWS_IAM 인증 문맥이 없거나 형식이 다르면 AuthError(401·403)."""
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
    if uid is not None and (not isinstance(uid, str) or uid.rpartition(":")[2] != m["session"]):
        raise AuthError(403, "IDENTITY_MISMATCH", "서명 신원이 일치하지 않습니다.")
    return m["ps"], m["session"]


def resolve(event: dict, account_id: str, lookup) -> Principal:
    """lookup(sso_username) -> internal_principals 행 dict 또는 None (service_role 조회, 테스트는 가짜)."""
    ps, session = caller_identity(event, account_id)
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
