"""고객 웹 호스팅 템플릿 후보(미배포) — 비공개 버킷, HTTPS, 주소 되돌림 규칙."""
import re
import subprocess
from pathlib import Path

from test_public_proxy_templates import rendered

T = (Path(__file__).resolve().parents[3] / "infra/aws/cloudformation/lavcca-web-hosting.yaml").read_text(encoding="utf-8")


def _res(domain=False):
    return rendered(T, {"HasDomain": domain})


def test_bucket_is_private_and_only_this_distribution_reads():
    r = _res()
    assert set(r["WebBucket"]["Properties"]["PublicAccessBlockConfiguration"].values()) == {True}
    allow = [s for s in r["WebBucketPolicy"]["Properties"]["PolicyDocument"]["Statement"] if s["Effect"] == "Allow"]
    assert len(allow) == 1 and allow[0]["Action"] == "s3:GetObject"   # 목록 권한 없음
    assert allow[0]["Principal"] == {"Service": "cloudfront.amazonaws.com"} and "AWS:SourceArn" in allow[0]["Condition"]["StringEquals"]
    assert "WebsiteConfiguration" not in r["WebBucket"]["Properties"]   # 공개 웹 사이트 주소를 쓰지 않는다


def test_https_only_and_no_write_methods():
    d = _res()["WebDistribution"]["Properties"]["DistributionConfig"]
    for b in [d["DefaultCacheBehavior"], *d["CacheBehaviors"]]:
        assert b["ViewerProtocolPolicy"] == "redirect-to-https" and b["AllowedMethods"] == ["GET", "HEAD"]
    assert [b["PathPattern"] for b in d["CacheBehaviors"]] == ["assets/*", "fonts/*"]
    assert all("FunctionAssociations" not in b for b in d["CacheBehaviors"])   # 없는 자산은 index.html 로 바꾸지 않는다


def test_route_function_rewrites_pages_but_not_files():
    code = _res()["SpaRouteFunction"]["Properties"]["FunctionCode"]
    js = code + """
    var out = ['/', '/password', '/status/abc', '/report/a.b/', '/assets/gone.js', '/fonts/x.woff2', '/favicon.svg', '/lavcca-build.json']
      .map(function (u) { return handler({request: {uri: u}}).uri; });
    console.log(out.join(' '));
    """
    try:
        got = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=20)
    except FileNotFoundError:
        import pytest
        pytest.skip("node 없음")
    assert got.stdout.split() == ["/index.html", "/index.html", "/index.html", "/index.html",
                                  "/assets/gone.js", "/fonts/x.woff2", "/favicon.svg", "/lavcca-build.json"], got.stderr


def test_csp_takes_the_three_build_origins_and_nothing_external():
    for name in ("SecurityHeaders", "NoStoreHeaders"):
        csp = str(_res()[name]["Properties"]["ResponseHeadersPolicyConfig"]["SecurityHeadersConfig"]["ContentSecurityPolicy"]["ContentSecurityPolicy"])
        assert "connect-src 'self' ${ApiOrigin} ${AuthOrigin} ${UploadOrigin};" in csp and "frame-ancestors 'none'" in csp and "script-src 'self';" in csp
        assert not re.search(r"https?://", csp) and "*" not in csp   # 주소는 입력값으로만, 와일드카드 없음


def test_domain_is_required_unless_the_default_domain_is_allowed_on_purpose():
    import yaml
    from test_public_proxy_templates import _Cfn
    t = yaml.load(T, Loader=_Cfn)
    assert t["Parameters"]["AllowDefaultDomain"]["Default"] == "false"
    need = t["Rules"]["DomainRequired"]
    assert need["RuleCondition"] == {"Fn::Equals": [{"Ref": "DomainName"}, ""]}
    assert need["Assertions"][0]["Assert"] == {"Fn::Equals": [{"Ref": "AllowDefaultDomain"}, "true"]}
    cert = re.compile(t["Parameters"]["CertificateArn"]["AllowedPattern"])
    arn = "arn:aws:acm:{}:123456789012:certificate/01234567-89ab-cdef-0123-456789abcdef"
    assert cert.match(arn.format("us-east-1")) and not cert.match(arn.format("ap-northeast-2"))   # CloudFront 는 us-east-1 인증서만 받는다
    name = re.compile(t["Parameters"]["DomainName"]["AllowedPattern"])
    assert name.match("app.example.com") and not name.match("https://app.example.com") and not name.match("app.example.com/")


def test_custom_domain_needs_a_certificate():
    assert "DomainNeedsCertificate" in T
    d = _res(domain=True)["WebDistribution"]["Properties"]["DistributionConfig"]
    assert d["ViewerCertificate"]["MinimumProtocolVersion"] == "TLSv1.2_2021"
