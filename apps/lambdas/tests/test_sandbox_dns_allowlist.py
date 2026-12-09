"""
P3-6 회귀: Sandbox DNS Firewall 허용 목록. 규칙이 CNAME 각 단계를 검사하므로(INSPECT_REDIRECTION_DOMAIN) 서울 리전에서
확인한 CNAME 대상도 정확한 이름으로 있어야 한다(api.ecr → ecr-api, 버킷 이름·starport → s3-r-w).
후속 주소 무조건 신뢰(TRUST_REDIRECTION_DOMAIN)·와일드카드·리전 밖 이름은 금지. PyYAML 없이 텍스트로 읽어 CI 에서 항상 돈다.
"""
import re
from pathlib import Path

SRC = (Path(__file__).resolve().parents[3] / "infra/aws/cloudformation/lavcca-sandbox-dev.yaml").read_text(encoding="utf-8")
BLOCK = re.search(r"\n  AllowedDomains:\n(.*?)\n  AllDomains:", SRC, re.S).group(1)
ENTRIES = re.findall(r"^        - (.+?)(?:\s+#.*)?$", BLOCK, re.M)


def test_cname_targets_are_explicitly_allowed():
    subs = [e for e in ENTRIES if e.startswith("!Sub")]
    for name in ("api.ecr", "ecr-api", "s3", "s3-r-w", "logs"):
        assert f'!Sub "{name}.${{AWS::Region}}.amazonaws.com"' in subs, name
    assert any("starport-layer-bucket" in e for e in subs) and any(".dkr.ecr." in e for e in subs)


def test_only_exact_seoul_names():
    assert len(ENTRIES) == 10, ENTRIES   # 늘리려면 근거(CNAME 확인)와 함께 이 수를 고친다
    for e in ENTRIES:
        assert "*" not in e, e
        assert e.startswith("!Select") or e.endswith('.${AWS::Region}.amazonaws.com"'), e


def test_redirection_is_never_trusted():
    assert "TRUST_REDIRECTION_DOMAIN" not in SRC
    assert re.search(r"Priority: 200, Action: BLOCK, BlockResponse: NXDOMAIN", SRC)
