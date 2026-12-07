"""Data 권한 세트 S3 동작을 IAM 시뮬레이터로 비교한다(읽기 전용, 권한을 바꾸지 않는다).
기대값 = 2026-12-07 PM 승인 적용본(data-inline-policy.json). 되돌리기 비교는 두 번째 인자에 phase1-proposed/data-inline-policy.json.

    aws sso-admin get-inline-policy-for-permission-set --instance-arn <inst> --permission-set-arn <Data ps> \\
        --query InlinePolicy --output text > /tmp/data-live.json
    python simulate_data_policy.py /tmp/data-live.json data-inline-policy.json   # 프로필 lavcca-admin
마지막 열이 기대값과 다르면 종료 코드 1.
"""
import json, sys, boto3
live, prop = (json.dumps(json.load(open(p)), separators=(",", ":")) for p in sys.argv[1:3])
iam = boto3.Session(profile_name="lavcca-admin").client("iam")
B = "arn:aws:s3:::lavcca-dev-datalake"
CASES = [  # name, action, resource, list prefix, expected-proposed (2026-12-07 PM 승인 적용본 기준)
    ("list raw/videos/ (LS source scan)", "s3:ListBucket", B, "raw/videos/", "allowed"),
    ("get raw video (LS presign, preprocessing)", "s3:GetObject", B + "/raw/videos/x.mp4", None, "allowed"),
    ("put raw video (collection)", "s3:PutObject", B + "/raw/videos/x.mp4", None, "allowed"),
    ("get processed (DuckDB)", "s3:GetObject", B + "/processed/cases/x.jsonl", None, "allowed"),
    ("put processed (DuckDB COPY)", "s3:PutObject", B + "/processed/cases/x.jsonl", None, "allowed"),
    ("put labeled/ls (LS target)", "s3:PutObject", B + "/labeled/ls/p/1", None, "allowed"),
    ("put labeled/rows (export)", "s3:PutObject", B + "/labeled/rows/x.jsonl", None, "allowed"),
    ("put datasets (build)", "s3:PutObject", B + "/datasets/f/1/manifest.json", None, "allowed"),
    ("list datasets/ (DuckDB glob)", "s3:ListBucket", B, "datasets/f/", "allowed"),
    ("list experiments/ (whole-lake read)", "s3:ListBucket", B, "experiments/", "allowed"),
    ("get experiments/ (whole-lake read)", "s3:GetObject", B + "/experiments/run/x.json", None, "allowed"),
    ("list ai-output/ (PM-approved read)", "s3:ListBucket", B, "ai-output/", "allowed"),
    ("get ai-output customer report.pdf (PM-approved read)", "s3:GetObject", B + "/ai-output/j/attempts/a/report.pdf", None, "allowed"),
    ("put ai-output", "s3:PutObject", B + "/ai-output/j/x", None, "implicitDeny"),
    ("delete ai-output", "s3:DeleteObject", B + "/ai-output/j/x", None, "implicitDeny"),
    ("delete raw/ (delete marker)", "s3:DeleteObject", B + "/raw/youtube/x.exe", None, "allowed"),
    ("delete raw/archive/nocodb (delete marker)", "s3:DeleteObject", B + "/raw/archive/nocodb/x", None, "allowed"),
    ("delete processed/", "s3:DeleteObject", B + "/processed/x", None, "allowed"),
    ("delete labeled/", "s3:DeleteObject", B + "/labeled/x", None, "allowed"),
    ("delete datasets/", "s3:DeleteObject", B + "/datasets/x", None, "allowed"),
    ("delete experiments/", "s3:DeleteObject", B + "/experiments/x", None, "implicitDeny"),
    ("permanent version delete raw/", "s3:DeleteObjectVersion", B + "/raw/x", None, "implicitDeny"),
    ("PutBucketVersioning", "s3:PutBucketVersioning", B, None, "implicitDeny"),
    ("PutLifecycleConfiguration", "s3:PutLifecycleConfiguration", B, None, "implicitDeny"),
    ("DeleteBucket", "s3:DeleteBucket", B, None, "implicitDeny"),
    ("customer-uploads get", "s3:GetObject", "arn:aws:s3:::lavcca-dev-customer-uploads/x", None, "implicitDeny"),
]
def ev(pol, act, res, pre):
    kw = {"PolicyInputList": [pol], "ActionNames": [act], "ResourceArns": [res]}
    if pre is not None:
        kw["ContextEntries"] = [{"ContextKeyName": "s3:prefix", "ContextKeyValues": [pre], "ContextKeyType": "string"}]
    return iam.simulate_custom_policy(**kw)["EvaluationResults"][0]["EvalDecision"]
bad = 0
print(f"| case | live | proposed |\n|---|---|---|")
for name, act, res, pre, want in CASES:
    l, p = ev(live, act, res, pre), ev(prop, act, res, pre)
    flag = "" if p == want else f"  << expected {want}"
    bad += bool(flag)
    print(f"| {name} | {l} | {p}{flag} |")
print(f"\nmismatches vs expected: {bad}")
sys.exit(1 if bad else 0)
