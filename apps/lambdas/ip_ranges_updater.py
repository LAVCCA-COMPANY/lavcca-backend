"""
ip_ranges_updater.py — Sandbox 보안 그룹이 참조하는 관리형 접두사 목록(IPv4)을 AWS 공개 IP 범위로 맞춘다(P3-3).

왜: Sandbox 태스크의 443 송신을 "서울 리전 AWS 서비스 주소"로만 좁힌다(ECR·CloudWatch Logs·STS·Proxy 함수 URL).
    S3 는 게이트웨이 엔드포인트(버킷 정책 제한)로 따로 간다. 이름 기반 제한은 DNS Firewall 이 맡는다.
    한계: 이 목록 안의 다른 AWS 서비스 주소로 IP 를 직접 쓰는 연결은 막지 못한다(PR 본문의 잔여 위험).

  handler(event)  ① CloudFormation 사용자 지정 리소스(Create/Update → 맞춤, Delete → 아무것도 안 함)
                  ② SNS AmazonIpSpaceChanged(us-east-1) 알림 → 맞춤
  · https://ip-ranges.amazonaws.com/ip-ranges.json 에서 REGION·SERVICE IPv4 만, EXCLUDE_SERVICES(기본 없음)를 빼고 합친다.
    EC2 를 빼면 안 된다: ECR·Logs·Lambda 서울 엔드포인트가 EC2 대역에 있다(P3-0)
  · 정렬 뒤 PREFIX_LIST_IDS 순서대로 목록마다 최대 PREFIX_LIST_MAX(기본 50)개. 넘치면 바꾸지 않고 실패(기존 목록 유지)
  · SNS 알림의 md5 가 있으면 받은 파일과 맞는지 확인

환경변수: PREFIX_LIST_IDS(쉼표), PREFIX_LIST_MAX(기본 50), REGION(기본 ap-northeast-2), SERVICE(기본 AMAZON),
          EXCLUDE_SERVICES(쉼표, 기본 빈 값)
"""
import hashlib
import ipaddress
import json
import os
import urllib.request

URL = "https://ip-ranges.amazonaws.com/ip-ranges.json"
_clients = {}


def _ec2():
    if "ec2" not in _clients:
        import boto3
        _clients["ec2"] = boto3.client("ec2")
    return _clients["ec2"]


def fetch(expected_md5: str | None = None) -> dict:
    with urllib.request.urlopen(URL, timeout=20) as r:
        raw = r.read()
    if expected_md5 and hashlib.md5(raw).hexdigest() != expected_md5:   # noqa: S324 — AWS 가 알림에 주는 무결성 값
        raise RuntimeError("ip-ranges.json md5 불일치")
    return json.loads(raw)


def _subtract(nets, minus):
    out = []
    for n in nets:
        parts = [n]
        for m in minus:
            nxt = []
            for p in parts:
                if not p.overlaps(m):
                    nxt.append(p)
                elif m.subnet_of(p):
                    nxt.extend(p.address_exclude(m))
                # p 가 m 안에 있으면 버린다
            parts = nxt
        out.extend(parts)
    return out


def cidrs(data: dict, region: str, service: str, exclude: list[str]) -> list[str]:
    def pick(s):
        return [ipaddress.ip_network(p["ip_prefix"]) for p in data.get("prefixes", [])
                if p.get("region") == region and p.get("service") == s]
    nets = list(ipaddress.collapse_addresses(pick(service)))
    minus = list(ipaddress.collapse_addresses([n for s in exclude for n in pick(s)]))
    return [str(n) for n in ipaddress.collapse_addresses(_subtract(nets, minus))]


def split(items: list[str], lists: int, per: int) -> list[list[str]]:
    if not items or len(items) > lists * per:
        raise RuntimeError(f"CIDR {len(items)}개 — 접두사 목록 {lists}×{per} 에 맞지 않음(바꾸지 않음)")
    return [items[i * per:(i + 1) * per] for i in range(lists)]


def apply(pl_id: str, want: list[str]) -> dict:
    ec2 = _ec2()
    pl = ec2.describe_managed_prefix_lists(PrefixListIds=[pl_id])["PrefixLists"][0]
    have, token = set(), None
    while True:
        kw = {"PrefixListId": pl_id, **({"NextToken": token} if token else {})}
        r = ec2.get_managed_prefix_list_entries(**kw)
        have |= {e["Cidr"] for e in r.get("Entries", [])}
        token = r.get("NextToken")
        if not token:
            break
    add, rm = sorted(set(want) - have), sorted(have - set(want))
    if add or rm:
        ec2.modify_managed_prefix_list(PrefixListId=pl_id, CurrentVersion=pl["Version"],
                                       AddEntries=[{"Cidr": c, "Description": "aws ip-ranges"} for c in add],
                                       RemoveEntries=[{"Cidr": c} for c in rm])
    return {"id": pl_id, "add": len(add), "remove": len(rm), "total": len(want)}


def sync(expected_md5: str | None = None) -> dict:
    ids = [i for i in os.environ["PREFIX_LIST_IDS"].split(",") if i]
    exclude = [s for s in os.getenv("EXCLUDE_SERVICES", "").split(",") if s]
    data = fetch(expected_md5)
    want = cidrs(data, os.getenv("REGION", "ap-northeast-2"), os.getenv("SERVICE", "AMAZON"), exclude)
    parts = split(want, len(ids), int(os.getenv("PREFIX_LIST_MAX", "50")))
    out = {"syncToken": data.get("syncToken"), "lists": [apply(i, p) for i, p in zip(ids, parts)]}
    print(json.dumps(out))
    return out


def _cfn_respond(event, status, reason=""):
    body = json.dumps({"Status": status, "Reason": reason[:200] or "see CloudWatch Logs",
                       "PhysicalResourceId": event.get("PhysicalResourceId") or "sandbox-ip-ranges",
                       "StackId": event["StackId"], "RequestId": event["RequestId"],
                       "LogicalResourceId": event["LogicalResourceId"], "Data": {}}).encode()
    req = urllib.request.Request(event["ResponseURL"], data=body, method="PUT",
                                 headers={"content-type": "", "content-length": str(len(body))})
    urllib.request.urlopen(req, timeout=20).close()


def handler(event, context=None):
    if "RequestType" in event:   # CloudFormation 사용자 지정 리소스 — 반드시 응답(안 하면 스택이 1시간 멈춘다)
        try:
            if event["RequestType"] != "Delete":
                sync()
            _cfn_respond(event, "SUCCESS")
        except Exception as e:
            print(f"동기화 실패: {type(e).__name__}: {e}")
            _cfn_respond(event, "FAILED", f"{type(e).__name__}: {e}")
        return None
    md5 = None
    for rec in event.get("Records", []):   # SNS: {"create-time","synctoken","md5","url"}
        try:
            md5 = json.loads(rec["Sns"]["Message"]).get("md5") or md5
        except (KeyError, ValueError):
            pass
    return sync(md5)
