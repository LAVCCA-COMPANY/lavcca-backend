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
