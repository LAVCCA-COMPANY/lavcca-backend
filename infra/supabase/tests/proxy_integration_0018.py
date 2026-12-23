"""
실제 llm_proxy.handler ↔ 실제 격리 PostgreSQL(0018 적용) 통합 시험. run_proxy_integration_0018.sh 가 부른다.
가짜: ECS DescribeTasks·Gemini(urlopen)·시크릿 — AWS·유료 모델 호출 없음. DB 는 진짜 Proxy 역할로 로그인한다.
인자: <port> <public_pw> <sandbox_pw>. 시드 작업(셸이 만듦): 공용 i18_p1(시도 P1), Sandbox i18_s1(시도 S1, jihu).
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps/lambdas"))
sys.path.insert(0, str(ROOT / "apps/lambdas/tests"))

import pg8000.native  # noqa: E402

import jobtoken  # noqa: E402
import llm_proxy  # noqa: E402
from test_llm_proxy import FakeGemini  # noqa: E402

PORT, PUB_PW, SBX_PW = sys.argv[1], sys.argv[2], sys.argv[3]
KEY = "k" * 40
P1, S1, P2 = "cccccccc-0000-4000-8000-000000000101", "dddddddd-0000-4000-8000-000000000101", "cccccccc-0000-4000-8000-000000000102"
TASK = "0123456789abcdef0123456789abcdef"
MODEL = "gemini-2.5-pro"
ok = bad = 0


def check(name, cond, detail=""):
    global ok, bad
    print(("PASS  " if cond else "FAIL  ") + name + ("" if cond else f"  ← {detail}"))
    ok, bad = ok + bool(cond), bad + (not cond)


class ECS:
    def __init__(self, cluster, family, job, attempt):
        self.cluster, self.family, self.job, self.attempt = cluster, family, job, attempt

    def describe_tasks(self, cluster, tasks):
        t = {"taskArn": f"arn:aws:ecs:ap-northeast-2:111122223333:task/{self.cluster}/{TASK}", "lastStatus": "RUNNING",
             "taskDefinitionArn": f"arn:aws:ecs:ap-northeast-2:111122223333:task-definition/{self.family}:1",
             "startedBy": f"job-{self.job}",
             "overrides": {"containerOverrides": [{"name": "worker", "command": ["--job-id", self.job, "--attempt-id", self.attempt]}]}}
        return {"tasks": [t] if cluster == self.cluster and tasks == [TASK] else [], "failures": []}


class RealDb(llm_proxy.Db):
    def _connect(self):   # 격리 컨테이너: TLS 없이 로컬 포트(운영 경로의 TLS 는 이 시험 범위 밖)
        return pg8000.native.Connection(user=self.s["db_user"], password=self.s["db_password"], host="127.0.0.1",
                                        port=int(PORT), database="postgres", timeout=20)


def world(lane, job, attempt, user, pw):
    import os
    os.environ.update({"PROXY_LANE": lane, "OUTPUT_BUCKET": "lake", "LLM_MAX_OUTPUT_TOKENS": "8192",
                       "LLM_PRICES_PER_1M": json.dumps({MODEL: {"in": 1.25, "out": 10.0}}), "LLM_PROXY_SECRET_ARN": "arn:x",
                       "PUBLIC_CLUSTER": "lavcca-dev", "PUBLIC_TASK_FAMILY": "lavcca-worker",
                       "SANDBOX_CLUSTER": "lavcca-sandbox", "SANDBOX_TASK_FAMILY": "lavcca-sandbox-worker",
                       "SANDBOX_TASK_ROLES": json.dumps({"jihu": "arn:aws:iam::111122223333:role/LavccaSandboxTaskRole"}),
                       "LLM_STAGE_BUDGET": "true"})
    cl, fam = ("lavcca-dev", "lavcca-worker") if lane == "public" else ("lavcca-sandbox", "lavcca-sandbox-worker")
    gem = FakeGemini()
    llm_proxy._clients = {"ecs": ECS(cl, fam, job, attempt), "db": RealDb({"db_user": user, "db_password": pw}),
                          "secret": (float("inf"), {"gemini_api_key": "FAKE"}), "token_key": (float("inf"), KEY)}
    llm_proxy._owner_cache, llm_proxy._count_calls, llm_proxy._open = {}, {}, gem
    return gem


def ev(job, attempt, principal, role, path=f"/v1beta/models/{MODEL}:generateContent", method="POST", query="", body=None,
       call="eeeeeeee-0000-4000-8000-000000000001", stage="risk"):
    h = {"x-lavcca-job-token": jobtoken.mint(KEY, job, attempt, principal, ttl=600), "x-lavcca-call-id": call,
         "content-type": "application/json", "x-lavcca-stage": stage}
    raw = json.dumps({"contents": [{"role": "user", "parts": [{"text": "hi"}]}]} if body is None else body)
    return {"requestContext": {"http": {"method": method}, "authorizer": {"iam": {
        "userArn": f"arn:aws:sts::111122223333:assumed-role/{role}/{TASK}"}}},
        "rawPath": path, "rawQueryString": query, "headers": h, "body": raw, "isBase64Encoded": False}


def cid(n):
    return f"eeeeeeee-0000-4000-8000-{n:012d}"


admin = pg8000.native.Connection(user="supabase_admin", password=sys.argv[4], host="127.0.0.1", port=int(PORT), database="postgres")
q = lambda s, **k: admin.run(s, **k)  # noqa: E731

# 1. 공용 Proxy → 공용 작업: 생성 2회(계량), 상태·단계 기록
gem = world("public", "i18_p1", P1, "lavcca_llm_proxy_public", PUB_PW)
r1 = llm_proxy.handler(ev("i18_p1", P1, "public", "LavccaWorkerTaskRole", call=cid(1)))
r2 = llm_proxy.handler(ev("i18_p1", P1, "public", "LavccaWorkerTaskRole", call=cid(2), stage="tier2"))
check("공용 generate 2회 200(실제 DB gate·record)", (r1["statusCode"], r2["statusCode"]) == (200, 200), (r1, r2))
rows = q("select call_id, status, stage, cost_usd from public.llm_calls where job_id = 'i18_p1' order by call_id")
check("llm_calls 2행 done·단계 risk/tier2·비용>0", [(r[1], r[2]) for r in rows] == [("done", "risk"), ("done", "tier2")]
      and all(r[3] > 0 for r in rows), rows)
dup = llm_proxy.handler(ev("i18_p1", P1, "public", "LavccaWorkerTaskRole", call=cid(1)))
check("같은 call_id 재요청 → 거부·Gemini 추가 호출 없음", dup["statusCode"] != 200 and len(gem.generated()) == 2, dup["statusCode"])
pre = f"s3://lake/ai-output/i18_p1/attempts/{P1}/"
jq = f"id=eq.i18_p1&status=eq.running&attempt_id=eq.{P1}"
u = llm_proxy.handler(ev("i18_p1", P1, "public", "LavccaWorkerTaskRole", "/rest/v1/jobs", "PATCH", jq, {"report_prefix": pre, "llm_cost_usd": 0.01}))
st = llm_proxy.handler(ev("i18_p1", P1, "public", "LavccaWorkerTaskRole", "/rest/v1/job_steps", body=[{"job_id": "i18_p1", "name": "probe", "sec": 1.5}]))
check("상태 기록 204·1행, 단계 201", (u["statusCode"], u["headers"].get("content-range"), st["statusCode"]) == (204, "*/1", 201), (u, st))
check("jobs.report_prefix 반영", q("select report_prefix from public.jobs where id = 'i18_p1'")[0][0] == pre)

# 2. 계량 실패: record 가 DB 장애로 실패 → 호출은 pending 으로 남고 정산이 최대값으로 센다(누락 없음)
real_call = llm_proxy.Db.call


def flaky(self, fn, *a):
    if fn == "lavcca_public_llm_record":
        raise llm_proxy.Unavailable("db down(시험)")
    return real_call(self, fn, *a)


llm_proxy.Db.call = flaky
r3 = llm_proxy.handler(ev("i18_p1", P1, "public", "LavccaWorkerTaskRole", call=cid(3)))
llm_proxy.Db.call = real_call
pend = q(f"select status, max_usd from public.llm_calls where call_id = '{cid(3)}'")
check("record 실패해도 응답은 그대로 200, 호출은 pending·max_usd 보존", r3["statusCode"] == 200 and pend and pend[0][0] == "pending", (r3["statusCode"], pend))

# 3. 교차 lane: 공용 Proxy 가 (ECS 가 속았다고 가정하고) Sandbox 작업을 요청 → DB 가 막는다
world("public", "i18_s1", S1, "lavcca_llm_proxy_public", PUB_PW)
x = llm_proxy.handler(ev("i18_s1", S1, "public", "LavccaWorkerTaskRole", call=cid(4)))
check("공용 Proxy→Sandbox 작업: DB 거부(403)·Gemini 0", x["statusCode"] == 403 and not llm_proxy._open.reqs, x["statusCode"])
# Sandbox Proxy(Sandbox 역할 로그인) 가 공용 작업 요청 → 막힘
world("sandbox", "i18_p1", P1, "lavcca_llm_proxy", SBX_PW)
y = llm_proxy.handler(ev("i18_p1", P1, "jihu", "LavccaSandboxTaskRole", call=cid(5)))
check("Sandbox Proxy→공용 작업: 거부·Gemini 0", y["statusCode"] == 403 and not llm_proxy._open.reqs, y["statusCode"])
# Sandbox Proxy 정상 경로는 그대로(회귀)
world("sandbox", "i18_s1", S1, "lavcca_llm_proxy", SBX_PW)
z = llm_proxy.handler(ev("i18_s1", S1, "jihu", "LavccaSandboxTaskRole", call=cid(6)))
check("Sandbox Proxy 정상 generate 200(회귀)", z["statusCode"] == 200, z)

# 4. 정산(service_role): 계량 합 = done 비용 + pending 최대값, 두 번째 정산 없음, 정산 뒤 호출 차단
exp = q("select sum(case status when 'done' then cost_usd else max_usd end) from public.llm_calls where job_id = 'i18_p1'")[0][0]
q("set role service_role")
s1 = json.loads(q(f"select public.lavcca_public_settle('i18_p1', '{P1}', 120, '{{}}'::jsonb)::text")[0][0])
s2 = json.loads(q(f"select public.lavcca_public_settle('i18_p1', '{P1}', 120, '{{}}'::jsonb)::text")[0][0])
q("reset role")
check("정산 SETTLED·계량액 = done 합 + pending 최대값", s1.get("code") == "SETTLED" and abs(float(s1["llm_meter_usd"]) - float(exp)) < 1e-9, (s1, exp))
check("두 번째 정산은 정산 안 함", s2.get("code") != "SETTLED", s2)
n_settle = q("select count(*) from public.cost_ledger where job_id = 'i18_p1' and kind = 'settle'")[0][0]
check("원장 settle 1행", n_settle == 1, n_settle)
world("public", "i18_p1", P1, "lavcca_llm_proxy_public", PUB_PW)
after = llm_proxy.handler(ev("i18_p1", P1, "public", "LavccaWorkerTaskRole", call=cid(7)))
check("정산 뒤 generate 차단·Gemini 0", after["statusCode"] == 403 and not llm_proxy._open.reqs, after["statusCode"])

# 5. 재시도: 새 시도 P2 로 바뀐 뒤 옛 시도 P1 토큰 → 차단(ECS 가 옛 시도를 보여줘도 DB 가 막음)
q(f"update public.jobs set status = 'running', attempt_id = '{P2}', report_prefix = null where id = 'i18_p1'")
old = llm_proxy.handler(ev("i18_p1", P1, "public", "LavccaWorkerTaskRole", call=cid(8)))
old_u = llm_proxy.handler(ev("i18_p1", P1, "public", "LavccaWorkerTaskRole", "/rest/v1/jobs", "PATCH",
                             f"id=eq.i18_p1&status=eq.running&attempt_id=eq.{P1}", {"status": "ok"}))
check("옛 시도 토큰: generate 403·상태 기록 0행", old["statusCode"] == 403 and old_u.get("headers", {}).get("content-range") in (None, "*/0")
      and q("select status from public.jobs where id = 'i18_p1'")[0][0] == "running", (old["statusCode"], old_u))

print(f"결과: PASS {ok} / FAIL {bad}")
sys.exit(1 if bad else 0)
