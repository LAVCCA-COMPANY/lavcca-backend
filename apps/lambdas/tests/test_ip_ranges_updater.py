"""ip_ranges_updater: 리전·서비스 필터, EC2 빼기, 목록 분할(넘치면 바꾸지 않음), 차이만 반영, CFN 응답, SNS md5."""
import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import ip_ranges_updater as u   # noqa: E402

DATA = {"syncToken": "1", "prefixes": [
    {"ip_prefix": "3.34.0.0/15", "region": "ap-northeast-2", "service": "AMAZON"},
    {"ip_prefix": "3.34.0.0/16", "region": "ap-northeast-2", "service": "EC2"},        # 남의 EC2 — 빠져야 한다
    {"ip_prefix": "13.124.0.0/16", "region": "ap-northeast-2", "service": "AMAZON"},
    {"ip_prefix": "13.124.0.0/16", "region": "ap-northeast-2", "service": "EC2"},      # 통째로 EC2
    {"ip_prefix": "52.95.0.0/24", "region": "ap-northeast-2", "service": "AMAZON"},
    {"ip_prefix": "52.95.1.0/24", "region": "ap-northeast-2", "service": "AMAZON"},    # 붙은 것은 합친다
    {"ip_prefix": "54.0.0.0/16", "region": "us-east-1", "service": "AMAZON"},          # 다른 리전
]}


class FakeEC2:
    def __init__(self, lists):
        self.lists, self.mods = {k: set(v) for k, v in lists.items()}, []

    def describe_managed_prefix_lists(self, PrefixListIds):
        return {"PrefixLists": [{"PrefixListId": PrefixListIds[0], "Version": 7}]}

    def get_managed_prefix_list_entries(self, PrefixListId, NextToken=None):
        e = sorted(self.lists[PrefixListId])
        half = (len(e) + 1) // 2
        return ({"Entries": [{"Cidr": c} for c in e[half:]]} if NextToken
                else {"Entries": [{"Cidr": c} for c in e[:half]], **({"NextToken": "n"} if e[half:] else {})})

    def modify_managed_prefix_list(self, PrefixListId, CurrentVersion, AddEntries, RemoveEntries):
        assert CurrentVersion == 7
        self.mods.append(PrefixListId)
        self.lists[PrefixListId] |= {e["Cidr"] for e in AddEntries}
        self.lists[PrefixListId] -= {e["Cidr"] for e in RemoveEntries}


def test_cidrs_filters_and_excludes_ec2():
    assert u.cidrs(DATA, "ap-northeast-2", "AMAZON", ["EC2"]) == ["3.35.0.0/16", "52.95.0.0/23"]
    assert u.cidrs(DATA, "ap-northeast-2", "AMAZON", []) == ["3.34.0.0/15", "13.124.0.0/16", "52.95.0.0/23"]


def test_split_refuses_overflow_and_empty():
    assert u.split(["a", "b", "c"], 2, 2) == [["a", "b"], ["c"]]
    for items in ([], ["a"] * 5):
        with pytest.raises(RuntimeError):
            u.split(items, 2, 2)


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("PREFIX_LIST_IDS", "pl-a,pl-b")
    monkeypatch.setenv("PREFIX_LIST_MAX", "1")
    monkeypatch.setenv("EXCLUDE_SERVICES", "EC2")   # 빼기 동작 시험(배포 기본은 빈 값)
    ec2 = FakeEC2({"pl-a": {"9.9.9.0/24", "3.35.0.0/16"}, "pl-b": set()})
    monkeypatch.setattr(u, "_clients", {"ec2": ec2})
    raw = json.dumps(DATA).encode()

    class R:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def read(self):
            return raw

        def close(self):
            pass
    sent = []
    monkeypatch.setattr(u.urllib.request, "urlopen",
                        lambda req, timeout=None: sent.append(req) or R())
    return ec2, sent, hashlib.md5(raw).hexdigest()


def test_sync_applies_diff_only(world):
    ec2, _, md5 = world
    out = u.handler({"Records": [{"Sns": {"Message": json.dumps({"md5": md5})}}]})
    assert ec2.lists == {"pl-a": {"3.35.0.0/16"}, "pl-b": {"52.95.0.0/23"}}
    assert out["lists"] == [{"id": "pl-a", "add": 0, "remove": 1, "total": 1}, {"id": "pl-b", "add": 1, "remove": 0, "total": 1}]
    u.sync()
    assert ec2.mods == ["pl-a", "pl-b"]   # 두 번째는 바꿀 것이 없다


def test_sns_md5_mismatch_changes_nothing(world):
    ec2, _, _ = world
    with pytest.raises(RuntimeError):
        u.handler({"Records": [{"Sns": {"Message": json.dumps({"md5": "0" * 32})}}]})
    assert ec2.mods == []


def test_overflow_keeps_old_lists(world, monkeypatch):
    ec2, _, _ = world
    monkeypatch.setenv("EXCLUDE_SERVICES", "")   # 3개 > 2×1
    with pytest.raises(RuntimeError):
        u.sync()
    assert ec2.mods == []


def test_cfn_always_responds(world, monkeypatch):
    ec2, sent, _ = world
    ev = {"RequestType": "Create", "ResponseURL": "https://cfn", "StackId": "s", "RequestId": "r", "LogicalResourceId": "L"}
    u.handler(ev)
    monkeypatch.setenv("EXCLUDE_SERVICES", "")
    u.handler(dict(ev, RequestType="Update"))
    u.handler(dict(ev, RequestType="Delete"))
    cfn = [json.loads(r.data) for r in sent if not isinstance(r, str)]
    assert [c["Status"] for c in cfn] == ["SUCCESS", "FAILED", "SUCCESS"] and ec2.mods == ["pl-a", "pl-b"]
