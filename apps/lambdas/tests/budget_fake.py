"""budget_fake.py — 0011 원장 RPC 의 메모리 모형(Lambda 단위 테스트용).

실제 의미(잠금·권한·월 경계·금액 범위)는 infra/supabase/tests/0011_test.sql·run_isolated_0011.sh 가 진짜 Postgres 에서 본다.
여기서는 Lambda 가 RPC 를 언제·어떤 순서로 부르는지와, 그 결과로 예약이 해제·정산되는지를 본다. 의미는 SQL 과 같게 유지한다:
  · 작업당 열린 예약(reserve 뒤 release 없음) 최대 1개, 사용액 = Σreserve − Σrelease + Σsettle
  · release 는 묶이지 않은 예약 + 작업이 queued·running 아닐 때만
  · settle 은 묶인 예약(없으면 열린 미묶음을 늦게 묶음), 중복은 ALREADY_SETTLED
고객 버킷 한도는 기본 100(큐 동작 시험용). 실제 기본값 $0 은 SQL 테스트가 보고, 여기서는 customer_limit=0 시험이 따로 있다.
"""
from supa import SupabaseError

RATE = 0.27054
LLM_CAP = 0.89433   # 2.0 × (0.15 + 0.000165 × (1800 + 허용 1초))
VISION = 0.10


class FakeBudget:
    def __init__(self, jobs, limit=1000.0, customer_limit=100.0, reserve_usd=1.40, updates=None):
        self._jobs = jobs if callable(jobs) else (lambda: jobs)
        self.limit, self.customer_limit, self.reserve_usd = limit, customer_limit, reserve_usd
        self.ledger, self.calls = [], []
        self.halt = self.hold = False
        self.fail = set()   # 이 이름의 RPC 는 SupabaseError(연결 실패 흉내)
        self.updates = updates if updates is not None else []   # 상태 전이 기록(가짜 Supabase 의 updates 와 같은 모양)

    # ── 조회 도우미 ──
    def rows(self, job_id, kind=None):
        return [r for r in self.ledger if r["job_id"] == job_id and (kind is None or r["kind"] == kind)]

    def _open(self, job_id):
        for r in self.rows(job_id, "reserve"):
            if not any(x["seq"] == r["seq"] for x in self.rows(job_id, "release")):
                bound = next((b["attempt_id"] for b in self.rows(job_id, "bind") if b["seq"] == r["seq"]), None)
                return r, bound
        return None, None

    def used(self, customer=False):
        s = 0.0
        for r in self.ledger:
            if (r["bucket"] == "customer") == customer:
                s += {"reserve": r["amount"], "release": -r["amount"], "settle": r["amount"]}.get(r["kind"], 0)
        return round(s, 6)

    def is_open(self, job_id):
        return self._open(job_id)[0] is not None

    def _add(self, job_id, seq, kind, amount, bucket, **kw):
        self.ledger.append(dict(job_id=job_id, seq=seq, kind=kind, amount=amount, bucket=bucket, **kw))

    def _reserve(self, job):
        if self.halt:
            return {"ok": False, "code": "HALTED"}
        if self.hold:
            return {"ok": False, "code": "BUDGET_HOLD"}
        customer = not job.get("owner_principal")
        bucket = "customer" if customer else "internal"
        if self.used(customer) + self.reserve_usd > (self.customer_limit if customer else self.limit) + 1e-9:
            return {"ok": False, "code": "BUDGET_EXCEEDED", "scope": "bucket"}
        seq = len(self.rows(job["id"], "reserve")) + 1
        if seq > 5:
            return {"ok": False, "code": "BUDGET_UNAVAILABLE", "reason": "too many reservations"}
        self._add(job["id"], seq, "reserve", self.reserve_usd, bucket)
        return {"ok": True, "code": "RESERVED", "seq": seq, "reserved_usd": self.reserve_usd}

    def _close(self, job_id, seq, settle, basis):
        bucket = self.rows(job_id, "reserve")[seq - 1]["bucket"]
        if settle is not None:
            self._add(job_id, seq, "settle", settle, bucket, basis=basis)
        if not any(x["seq"] == seq for x in self.rows(job_id, "release")):
            amt = self.rows(job_id, "reserve")[seq - 1]["amount"]
            self._add(job_id, seq, "release", amt, bucket)

    # ── RPC ──
    def call(self, fn, args):
        self.calls.append((fn, dict(args)))
        if fn in self.fail:
            raise SupabaseError(f"rpc {fn}: HTTP 503")
        return getattr(self, fn[len("lavcca_budget_"):])(**args)

    def submit(self, p_job_id, p_principal, p_user_id, p_input_bytes):
        assert (p_principal is None) != (p_user_id is None) and p_input_bytes > 0
        j = self._jobs().get(p_job_id)
        if (not j or (p_principal and j.get("owner_principal") != p_principal)
                or (p_user_id and j.get("user_id") != p_user_id)):
            return {"ok": False, "code": "JOB_NOT_FOUND"}
        if j["status"] != "uploading":
            return {"ok": False, "code": "ALREADY_SUBMITTED"}
        if self.is_open(p_job_id):
            res = {"ok": True, "code": "RESERVED", "reused": True}
        else:
            res = self._reserve(j)
            if not res["ok"]:
                return res
        j.update(status="queued", input_bytes=p_input_bytes)
        self.updates.append(("jobs", {"id": f"eq.{p_job_id}", "status": "eq.uploading"}, {"status": "queued"}))
        return res

    def prepare_run(self, p_job_id, p_attempt_id):
        j = self._jobs().get(p_job_id)
        if not j or j["status"] != "running" or j.get("attempt_id") != p_attempt_id:
            return {"ok": False, "code": "NOT_CURRENT_ATTEMPT"}
        if self.halt:
            return {"ok": False, "code": "HALTED"}
        r, bound = self._open(p_job_id)
        if r:
            if self.hold:
                return {"ok": False, "code": "BUDGET_HOLD"}
            if j.get("launch_attempt_id") not in (None, p_attempt_id):   # 0027: 앞 시도가 띄움 요청을 보냈다 → 물려받지 않는다
                bound = bound or j["launch_attempt_id"]
            if bound in (None, p_attempt_id):
                return {"ok": True, "code": "RESERVED", "seq": r["seq"], "reused": True}
            self._close(p_job_id, r["seq"], r["amount"], "unsettled_fullcharge")
        if "launch_attempt_id" in j:
            j["launch_attempt_id"] = None
        return self._reserve(j)

    def bind(self, p_job_id, p_attempt_id):
        if any(b["attempt_id"] == p_attempt_id for b in self.ledger if b["kind"] == "bind"):
            return {"ok": True, "code": "ALREADY_BOUND"}
        r, bound = self._open(p_job_id)
        if not r:
            return {"ok": False, "code": "NO_OPEN_RESERVATION"}
        if bound:
            return {"ok": False, "code": "BOUND_TO_OTHER_ATTEMPT"}
        self._add(p_job_id, r["seq"], "bind", 0, r["bucket"], attempt_id=p_attempt_id)
        return {"ok": True, "code": "BOUND", "seq": r["seq"]}

    def settle(self, p_job_id, p_attempt_id, p_fargate_sec, p_llm_usd, p_detail=None):
        b = next((b for b in self.rows(p_job_id, "bind") if b["attempt_id"] == p_attempt_id), None)
        if b is None:
            r, bound = self._open(p_job_id)
            if not r or bound:
                return {"ok": False, "code": "NO_RESERVATION"}
            self._add(p_job_id, r["seq"], "bind", 0, r["bucket"], attempt_id=p_attempt_id, late=True)
            seq = r["seq"]
        else:
            seq = b["seq"]
        if any(x["seq"] == seq for x in self.rows(p_job_id, "settle")):
            return {"ok": True, "code": "ALREADY_SETTLED", "seq": seq}
        if p_fargate_sec is None or not 0 <= p_fargate_sec <= 86400 or (p_llm_usd is not None and not 0 <= p_llm_usd <= 20):
            raise SupabaseError("rpc lavcca_budget_settle: HTTP 400")
        total = round(RATE * p_fargate_sec / 3600 + (LLM_CAP if p_llm_usd is None else p_llm_usd) + VISION, 6)
        self._close(p_job_id, seq, total, "settle_measured")
        self.rows(p_job_id, "settle")[-1].update(fargate_sec=p_fargate_sec, llm=p_llm_usd, detail=p_detail)
        return {"ok": True, "code": "SETTLED", "seq": seq, "settled_usd": total}

    def release(self, p_job_id, p_reason):
        r, bound = self._open(p_job_id)
        if not r:
            return {"ok": True, "code": "NO_OPEN_RESERVATION"}
        if bound:
            return {"ok": False, "code": "BOUND"}
        j = self._jobs().get(p_job_id)
        if j and j["status"] in ("queued", "running"):
            return {"ok": False, "code": "JOB_ACTIVE"}
        if j and j.get("launch_attempt_id") and not any(b["attempt_id"] == j["launch_attempt_id"] for b in self.rows(p_job_id, "bind")):
            return {"ok": False, "code": "MAY_HAVE_LAUNCHED"}   # 0027
        self._close(p_job_id, r["seq"], None, "release")
        return {"ok": True, "code": "RELEASED", "seq": r["seq"]}

    def sweep(self):
        return {"released": 0, "fullcharged": 0, "program_hold_set": False}

    def status(self, p_principal):
        return {"month": "2026-12-01", "halt": self.halt, "program_hold": False,
                "program": {"cap_usd": 60, "used_usd": self.used()},
                "buckets": [{"bucket": "pm" if p_principal else "all", "limit_usd": self.limit, "used_usd": self.used(),
                             "open_reserved_usd": 0, "hold": self.hold}]}
