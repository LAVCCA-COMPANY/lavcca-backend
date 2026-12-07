"""Data 권한 세트(고균탁) 적용본 정적 검사 — 2026-12-07 PM 승인 범위를 벗어나지 않는지, 기존 권한이 빠지지 않았는지."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
IC = ROOT / "infra/aws/iam/identity-center"
B = "arn:aws:s3:::lavcca-dev-datalake"
DATA = [f"{B}/{p}/*" for p in ("raw", "processed", "labeled", "datasets")]

POLICY = json.loads((IC / "data-inline-policy.json").read_text(encoding="utf-8"))
BEFORE = json.loads((IC / "phase1-proposed/data-inline-policy.json").read_text(encoding="utf-8"))  # = 변경 직전 라이브


def _actions(s):
    a = s["Action"]
    return [a] if isinstance(a, str) else a


def _res(s):
    r = s["Resource"]
    return [r] if isinstance(r, str) else r


def _grants(policy):
    return {(act, res) for s in policy["Statement"] if s["Effect"] == "Allow" for act in _actions(s) for res in _res(s)}


def test_allow_only_approved_actions():
    allowed = {"s3:ListBucket", "s3:GetBucketLocation", "s3:GetObject", "s3:PutObject", "s3:DeleteObject",
               "s3:ListAllMyBuckets", "execute-api:Invoke"}
    assert all(s["Effect"] == "Allow" for s in POLICY["Statement"])
    assert {a for s in POLICY["Statement"] for a in _actions(s)} <= allowed
    text = json.dumps(POLICY)
    assert "*" not in "".join(a for s in POLICY["Statement"] for a in _actions(s))   # 와일드카드 동작 없음
    for banned in ("DeleteObjectVersion", "DeleteBucket", "PutBucketVersioning", "PutLifecycleConfiguration",
                   "PutBucketPolicy", "iam:", "sso:", "lavcca-dev-customer-uploads"):
        assert banned not in text


def test_delete_and_put_only_on_four_data_prefixes():
    for act in ("s3:DeleteObject", "s3:PutObject"):
        assert sorted(r for a, r in _grants(POLICY) if a == act) == sorted(DATA)


def test_previous_grants_kept():
    """변경 직전 라이브의 허용은 하나도 빠지지 않는다(읽기는 버킷 전체로 넓어짐)."""
    now = _grants(POLICY)
    for act, res in _grants(BEFORE):
        if act == "s3:GetObject":
            assert ("s3:GetObject", f"{B}/*") in now
        else:
            assert (act, res) in now, (act, res)
    assert not any("Condition" in s for s in POLICY["Statement"] if "s3:ListBucket" in _actions(s))


def test_public_repo_account_placeholder_and_size():
    text = json.dumps(POLICY)
    assert not re.search(r"\b\d{12}\b", text) and "__ACCOUNT_ID__" in text
    assert len(json.dumps(POLICY, separators=(",", ":"))) < 10240
