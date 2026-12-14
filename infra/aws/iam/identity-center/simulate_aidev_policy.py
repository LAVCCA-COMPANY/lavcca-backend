"""AI-Dev 권한 세트 허용·거부 표를 IAM 시뮬레이터로 확인한다(읽기 전용, 권한을 바꾸지 않는다). 프로필 lavcca-admin.

    aws sso-admin get-inline-policy-for-permission-set --instance-arn <inst> --permission-set-arn <AI-Dev ps> \\
        --query InlinePolicy --output text > /tmp/aidev-live.json
    python simulate_aidev_policy.py /tmp/aidev-live.json [비교할 이전 정책.json]
Exit 1 if any case differs from the expected value for the first policy."""
import json, sys, re, boto3
pol = open(sys.argv[1]).read()
cur = open(sys.argv[2]).read() if len(sys.argv) > 2 else None
A = re.search(r":(\d{12}):", pol).group(1)
R, L = "ap-northeast-2", lambda g: f"arn:aws:logs:ap-northeast-2:{A}:log-group:{g}:*"
ECR = lambda r: f"arn:aws:ecr:{R}:{A}:repository/{r}"
CL = lambda c: {"ContextKeyName": "ecs:cluster", "ContextKeyValues": [f"arn:aws:ecs:{R}:{A}:cluster/{c}"], "ContextKeyType": "string"}
CASES = [  # name, action, resource, context, expected
    ("sandbox-dispatcher log", "logs:FilterLogEvents", L("/aws/lambda/lavcca-sandbox-dispatcher"), None, "allowed"),
    ("sandbox-reconciler log", "logs:GetLogEvents", L("/aws/lambda/lavcca-sandbox-reconciler"), None, "allowed"),
    ("sandbox-task-stopped log", "logs:FilterLogEvents", L("/aws/lambda/lavcca-sandbox-task-stopped"), None, "allowed"),
    ("sandbox-ip-ranges log", "logs:FilterLogEvents", L("/aws/lambda/lavcca-sandbox-ip-ranges"), None, "allowed"),
    ("llm-proxy log", "logs:StartQuery", L("/aws/lambda/lavcca-dev-llm-proxy"), None, "allowed"),
    ("CW GetMetricData", "cloudwatch:GetMetricData", "*", None, "allowed"),
    ("CW DescribeAlarms", "cloudwatch:DescribeAlarms", "*", None, "allowed"),
    ("DescribeTasks sandbox", "ecs:DescribeTasks", "*", [CL("lavcca-sandbox")], "allowed"),
    ("DescribeTaskDefinition", "ecs:DescribeTaskDefinition", "*", None, "allowed"),
    ("ECR GetAuthorizationToken", "ecr:GetAuthorizationToken", "*", None, "allowed"),
    ("ECR layer download worker", "ecr:GetDownloadUrlForLayer", ECR("lavcca-worker"), None, "allowed"),
    ("ECR layer download sandbox", "ecr:GetDownloadUrlForLayer", ECR("lavcca-sandbox-worker"), None, "allowed"),
    ("ECR BatchGetImage sandbox", "ecr:BatchGetImage", ECR("lavcca-sandbox-worker"), None, "allowed"),
    ("existing: dev worker log", "logs:FilterLogEvents", L("/lavcca/dev/worker"), None, "allowed"),
    ("existing: DescribeTasks dev", "ecs:DescribeTasks", "*", [CL("lavcca-dev")], "allowed"),
    ("sandbox-worker log (PM 12-15)", "logs:FilterLogEvents", L("/lavcca/dev/sandbox-worker"), None, "allowed"),
    ("sandbox-worker GetLogEvents", "logs:GetLogEvents", L("/lavcca/dev/sandbox-worker"), None, "allowed"),
    ("DENY sandbox-worker DeleteLogGroup", "logs:DeleteLogGroup", L("/lavcca/dev/sandbox-worker"), None, "implicitDeny"),
    ("DENY sandbox-worker PutRetention", "logs:PutRetentionPolicy", L("/lavcca/dev/sandbox-worker"), None, "implicitDeny"),
    ("DENY sandbox-worker CreateExportTask", "logs:CreateExportTask", L("/lavcca/dev/sandbox-worker"), None, "implicitDeny"),
    ("DENY api-gateway log", "logs:FilterLogEvents", L("/aws/apigateway/lavcca-dev-api"), None, "implicitDeny"),
    ("DENY ECR PutImage", "ecr:PutImage", ECR("lavcca-worker"), None, "implicitDeny"),
    ("DENY ECR layer upload", "ecr:InitiateLayerUpload", ECR("lavcca-sandbox-worker"), None, "implicitDeny"),
    ("DENY ECR BatchDeleteImage", "ecr:BatchDeleteImage", ECR("lavcca-worker"), None, "implicitDeny"),
    ("DENY ECR pull staging repo", "ecr:GetDownloadUrlForLayer", ECR("lavcca-worker-staging"), None, "implicitDeny"),
    ("DENY ecs RunTask", "ecs:RunTask", "*", None, "implicitDeny"),
    ("DENY RegisterTaskDefinition", "ecs:RegisterTaskDefinition", "*", None, "implicitDeny"),
    ("DENY ExecuteCommand", "ecs:ExecuteCommand", "*", None, "implicitDeny"),
    ("DENY GetSecretValue", "secretsmanager:GetSecretValue", "*", None, "implicitDeny"),
    ("DENY PutMetricAlarm", "cloudwatch:PutMetricAlarm", "*", None, "implicitDeny"),
    ("DENY SetAlarmState", "cloudwatch:SetAlarmState", "*", None, "implicitDeny"),
    ("DENY customer uploads", "s3:GetObject", "arn:aws:s3:::lavcca-dev-customer-uploads/uploads/x/v.mp4", None, "explicitDeny"),
    ("DENY bedrock", "bedrock:InvokeModel", "*", None, "implicitDeny"),
    ("DENY lambda update", "lambda:UpdateFunctionConfiguration", "*", None, "implicitDeny"),
]
iam = boto3.Session(profile_name="lavcca-admin").client("iam")
def ev(p, a, r, ctx):
    kw = dict(PolicyInputList=[p], ActionNames=[a], ResourceArns=[r])
    if ctx: kw["ContextEntries"] = ctx
    return iam.simulate_custom_policy(**kw)["EvaluationResults"][0]["EvalDecision"]
bad = 0
print(f"{'case':36} {'current':13} {'new':13} expected")
for n, a, r, ctx, exp in CASES:
    new = ev(pol, a, r, ctx); old = ev(cur, a, r, ctx) if cur else "-"
    ok = new == exp; bad += not ok
    print(f"{n:36} {old:13} {new:13} {exp}{'' if ok else '  <-- MISMATCH'}")
print("RESULT", "PASS" if not bad else f"FAIL {bad}", f"({len(CASES)} cases)")
sys.exit(1 if bad else 0)
