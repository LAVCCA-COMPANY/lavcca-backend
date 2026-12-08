"""proxy_db_smoke.py — run_isolated_0012.sh 가 부른다(로컬 컨테이너 전용, pg8000 필요). llm_proxy.Db 를 실제 lavcca_llm_proxy 로그인으로
돌려 함수 시그니처·형변환·jsonb 반환·오류 매핑과, 그 역할이 표·다른 함수에 직접 닿지 못하는지를 본다.
인자: <host> <port> <password> <job> <attempt>   (작업은 셸이 sandbox·running·bind 상태로 만들어 둔다)"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "apps" / "lambdas"))
import pg8000.exceptions as pgx   # noqa: E402
import pg8000.native             # noqa: E402

import llm_proxy                 # noqa: E402

host, port, pw, job, att = sys.argv[1:6]
d = llm_proxy.Db({})
d._connect = lambda: pg8000.native.Connection(user="lavcca_llm_proxy", password=pw, host=host, port=int(port), database="postgres")
call = "dddddddd-0000-4000-8000-000000000001"
fails = []


def ok(cond, name):
    print(("ok   " if cond else "FAIL ") + name)
    cond or fails.append(name)


ok(d.call("lavcca_sandbox_authorize", job, att, True, 0.01).get("code") == "LIVE", "authorize LIVE")
ok(d.call("lavcca_llm_gate", job, att, call, "gemini-3.8-flash", 0.123456).get("code") == "GRANTED", "gate GRANTED(numeric 형변환)")
ok(d.call("lavcca_llm_gate", job, att, call, "gemini-3.8-flash", 0.1).get("code") == "DUPLICATE", "gate DUPLICATE")
ok(d.call("lavcca_llm_record", call, "done", 0.0123, 1000, 250, {"http": 200}).get("code") == "RECORDED", "record(integer·jsonb 형변환)")
ok(d.call("lavcca_llm_record", call, "failed", None, None, None, {"http": 504}).get("code") == "ALREADY_RECORDED", "record 멱등(null 인자)")
ok(d.call("lavcca_sandbox_job_update", job, att, {"status": "running", "error": None}) == 1, "job_update 1행")
ok(d.call("lavcca_sandbox_add_steps", job, att, [{"name": "analyze", "sec": 1.5}]) == 1, "add_steps 1행")
try:
    d.call("lavcca_sandbox_job_update", job, att, {"lane": "public"})
    ok(False, "허용 밖 열 거부")
except llm_proxy.DbRejected as e:
    ok(e.http == 400, "허용 밖 열 → 400")
raw = d._connect()
for sql in ("select count(*) from public.jobs", "select count(*) from public.cost_ledger", "select count(*) from public.llm_calls",
            "select count(*) from auth.users", f"select public.lavcca_budget_settle('{job}', '{att}', 1, 0, null)",
            f"select public.lavcca_sandbox_settle('{job}', '{att}', 1, null)", "update public.jobs set status = 'ok'"):
    try:
        raw.run(sql)
        ok(False, f"직접 접근 거부: {sql[:50]}")
    except pgx.DatabaseError as e:
        ok(e.args[0].get("C") == "42501", f"직접 접근 거부(42501): {sql[:50]}")
print("결과:", "FAIL" if fails else "PASS", len(fails))
sys.exit(1 if fails else 0)
