"""
P3-6 D9: Function URL 이 실제로 보내는 이벤트 모양(AWS 문서 urls-invocation 의 요청 페이로드)으로 호출자 확인.
R17 탐침에서 Proxy 가 requestContext.authorization.iam(없는 키)을 읽어 모든 요청을 denied=caller 로 거부했다.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_llm_proxy import ROLE, TASK, w  # noqa: E402,F401

import llm_proxy  # noqa: E402


def url_event(user_arn):
    """문서의 requestContext 키 구성 그대로(값만 시험용)."""
    return {"version": "2.0", "routeKey": "$default", "rawPath": "/rest/v1/jobs", "rawQueryString": "",
            "headers": {}, "isBase64Encoded": False,
            "requestContext": {"accountId": "111122223333", "apiId": "urlid", "authentication": None,
                               "authorizer": {"iam": {"accessKey": "ASIAEXAMPLE", "accountId": "111122223333",
                                                      "callerId": "AROAEXAMPLE:" + TASK, "cognitoIdentity": None,
                                                      "principalOrgId": None, "userArn": user_arn, "userId": "AROAEXAMPLE:" + TASK}},
                               "domainName": "urlid.lambda-url.ap-northeast-2.on.aws", "domainPrefix": "urlid",
                               "http": {"method": "PATCH", "path": "/rest/v1/jobs", "protocol": "HTTP/1.1",
                                        "sourceIp": "203.0.113.1", "userAgent": "x"},
                               "requestId": "r", "routeKey": "$default", "stage": "$default", "time": "t", "timeEpoch": 0}}


def test_task_role_caller_from_documented_url_event(w):
    assert llm_proxy.caller_task_id(url_event(f"arn:aws:sts::111122223333:assumed-role/{ROLE}/{TASK}")) == TASK


def test_other_role_or_missing_identity_rejected(w):
    assert llm_proxy.caller_task_id(url_event(f"arn:aws:sts::111122223333:assumed-role/OtherRole/{TASK}")) is None
    ev = url_event("")
    ev["requestContext"]["authorizer"] = None          # AWS_IAM 이 아니면 Lambda 가 null 로 둔다
    assert llm_proxy.caller_task_id(ev) is None


# ── PM 5단계 리뷰: 픽스처가 아니라 실제 판정을 본다 ─────────────────────
import pytest  # noqa: E402

from test_llm_proxy import ev  # noqa: E402

DOC_USER_ARN = "arn:aws:iam::111122223333:user/example-user"   # AWS 문서 예시의 userArn(IAM 사용자)


@pytest.mark.parametrize("arn", [
    DOC_USER_ARN,                                                                  # IAM 사용자(역할 아님)
    f"arn:aws:sts::111122223333:assumed-role/{ROLE}/botocore-session-1700000000",  # 태스크 ID 가 아닌 세션 이름
    f"arn:aws:sts::111122223333:assumed-role/{ROLE}/{TASK.upper()}",                # 대문자 16진(ECS 태스크 ID 는 소문자)
    f"arn:aws:sts::111122223333:assumed-role/{ROLE}/{TASK}x",                      # 33자
    f"arn:aws:sts::111122223333:assumed-role/{ROLE}Extra/{TASK}",                  # 비슷한 이름의 다른 역할
    f"arn:aws:sts::111122223333:assumed-role/{ROLE}/{TASK}\n",                     # 끝 줄바꿈
    f"arn:aws:iam::111122223333:role/{ROLE}",                                      # 역할 ARN 자체(세션 아님)
])
def test_wrong_callers_rejected(w, arn):
    assert llm_proxy.caller_task_id(url_event(arn)) is None


@pytest.mark.parametrize("mutate", [
    lambda e: e.pop("requestContext"),
    lambda e: e["requestContext"].pop("authorizer"),
    lambda e: e["requestContext"].__setitem__("authorizer", {}),
    lambda e: e["requestContext"]["authorizer"].__setitem__("iam", None),
    lambda e: e["requestContext"]["authorizer"]["iam"].pop("userArn"),
    lambda e: e["requestContext"]["authorizer"]["iam"].__setitem__("userArn", None),
    lambda e: e["requestContext"]["authorizer"]["iam"].__setitem__("userArn", ["x"]),
])
def test_missing_identity_fields_rejected(w, mutate):
    e = url_event(f"arn:aws:sts::111122223333:assumed-role/{ROLE}/{TASK}")
    mutate(e)
    assert llm_proxy.caller_task_id(e) is None


def test_old_key_alone_is_not_accepted(w):
    """옛(잘못된) 키에만 신원이 있으면 거부 — 두 키를 다 받는 식으로 검증을 넓히지 않았다."""
    e = url_event("")
    e["requestContext"]["authorizer"] = None
    e["requestContext"]["authorization"] = {"iam": {"userArn": f"arn:aws:sts::111122223333:assumed-role/{ROLE}/{TASK}"}}
    assert llm_proxy.caller_task_id(e) is None


def test_handler_default_deny_without_identity_never_reaches_ecs_or_db(w):
    e = ev()
    e["requestContext"].pop("authorizer")
    r = llm_proxy.handler(e)
    assert r["statusCode"] == 403 and "OWNERSHIP" in r["body"]
    assert w.ecs.calls == 0 and not w.sb.rpcs and not w.sb.auths and not w.gem.reqs


def test_handler_order_unchanged_caller_then_task_then_token(w):
    """올바른 caller 다음에도 DescribeTasks·토큰 검증은 그대로 — 가짜 토큰은 ECS 확인 뒤 거부, DB·Gemini 없음."""
    r = llm_proxy.handler(ev(token="v1.cHJvYmU.not-a-signature"))
    assert r["statusCode"] == 403 and w.ecs.calls == 1
    assert not w.sb.rpcs and not w.sb.auths and not w.gem.reqs


def test_handler_valid_caller_and_token_proceeds(w):
    assert llm_proxy.handler(ev())["statusCode"] == 200 and w.ecs.calls == 1
