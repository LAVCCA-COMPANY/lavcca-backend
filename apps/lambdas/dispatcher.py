"""
dispatcher.py — SQS 작업 메시지를 받아 ECS Fargate 태스크(worker.py)를 띄운다. 초안, 배포 전.

  dispatch(event)      SQS 이벤트 소스. 메시지는 jobmsg v1(계약: docs/AWS_BACKEND_CONTRACTS.md §2)
                       · 계약에 안 맞는 메시지 → batchItemFailures → 재시도 후 DLQ(조용히 버리지 않는다)
                       · 돌고 있는 워커가 MAX_RUNNING 이상이면 같은 메시지를 DEFER_SECONDS 뒤로 다시 넣는다
                         (실패로 돌려보내면 수신 횟수가 늘어 DLQ 로 가므로 '재전송'으로 미룬다)
                       · RunTask 전에 jobs 를 queued→running 으로 조건부 갱신해 작업을 잡는다(새 attempt_id, 0006) — 못 잡으면
                         (중복 메시지·이미 실행·끝난 작업) 태스크를 띄우지 않고 메시지만 지운다
                       · RunTask 가 확실히 실패(failures 응답·4xx 거부) → running→queued 로 되돌리고 batchItemFailures → SQS 재시도.
                         마지막 수신(ApproximateReceiveCount ≥ MAX_RECEIVES)이면 jobs=failed 로 남기고 DLQ 로 보낸다
                       · RunTask 결과를 모름(응답 시간 초과·5xx·연결 끊김 — 태스크가 떴을 수 있음) → running 그대로 두고 메시지를 지운다.
                         다시 띄우지 않는다: ECS 조회는 최종 일관성이라 재시도 시점에 방금 뜬 태스크가 안 보일 수 있다(이중 실행).
                         안 떴으면 reconcile 이 CLAIM_GRACE_SEC 뒤 태스크 없음을 확인하고 한 번 다시 넣는다
                       · MAX_DEFERS 넘게 밀리면 jobs=retry_later 로 표시하고 메시지를 버린다(기본 = QUEUED_MAX_SEC 의 절반 ÷ DEFER_SECONDS,
                         미룸 × DEFER 가 QUEUED_MAX_SEC 이상이면 설정 오류로 아무것도 안 함 — 대기 한도 하나로 통일, AI-04 4a)
                       · 자리가 나면 메시지의 작업이 아니라 가장 오래 기다린 queued 작업(submitted_at 순)을 잡는다(4b). 메시지 작업은
                         다시 미룬다(미룸 1회). 가장 오래된 작업의 자기 메시지는 나중에 "queued 아님"으로 지워진다(중복 메시지와 같은 경로).
                         MAX_RUNNING_PER_OWNER(선택, 기본 없음)를 주면 그 소유자(owner_principal 또는 user_id)의 running 이 그 수 이상인
                         작업은 건너뛴다(공정성, AI-05)
                       · 비용(0011): claim 뒤·RunTask 직전에 lavcca_budget_prepare_run — 긴급 중단·보류를 여기서도 보고, 열린 예약을
                         확인(없으면 새로). 거부 → failed(BUDGET_*) + 해제, RunTask 없음. RPC 오류 → RunTask 없이 기존 재시도 경로.
                         RunTask 성공 또는 결과 불명 → lavcca_budget_bind(이후 그 예약은 해제되지 않고 정산으로만 닫힘).
                         확실한 실패면 묶지 않고, 마지막 수신일 때만(failed 로 바꾼 뒤) 해제
  task_stopped(event)  EventBridge "ECS Task State Change"(STOPPED). 워커가 상태를 못 남기고
                       죽은 경우(OOM·강제 종료) 그 태스크의 시도(커맨드의 --attempt-id)가 아직 현재 시도인 running 만 failed 로.
                       늦게 온 이전 시도의 이벤트는 새 시도를 건드리지 못한다. 시도 식별자 없는 이벤트는 무시(fail-closed).
                       모든 종료(exit 0 포함)에서 lavcca_budget_settle: Fargate 초 = pullStartedAt(없으면 startedAt)→stoppedAt
                       (올림, 최소 60초, 시작 기록 없으면 0), LLM = jobs.llm_cost_usd(그 시도가 현재 시도일 때만, 아니면 null → 예약 상한).
                       정산 RPC 오류는 예외로 올려 EventBridge 비동기 재시도에 맡긴다(끝내 실패하면 reconcile 의 sweep 이 전액 정산)
  reconcile(event)     EventBridge 일정(10분). 고착 작업 재조정(계약: docs/AWS_BACKEND_CONTRACTS.md §3·§5)
                       · running 이 CLAIM_GRACE_SEC 넘었는데 이 작업의 태스크(startedBy=job-<id>)가 없음
                         → RunTask 를 부르기 전에 Lambda 가 죽은 것(jobs.error 에 LAUNCH_MARK 없음)만 한 번 queued 로 되돌려 다시 넣고,
                         또 그러면 failed. 부른 뒤라면 태스크가 돌았을 수 있어 다시 넣지 않고 failed(PM 61차 3절)
                       · running 이 RUNNING_MAX_SEC 넘었고 태스크가 살아 있음 → StopTask(→ task_stopped 가 failed)
                         태스크가 없으면(중지 이벤트 유실 등) 다시 넣지 않고 failed — 시간 초과 작업을 또 돌리지 않는다
                       · 제출(submitted_at, 0005) 뒤 queued 가 QUEUED_MAX_SEC 넘음(메시지 유실) → failed
                       · retry_later(대기 한도·과금 없음이 확실한 일시 장애·엔진 시작 전 중지) → RETRY_LATER_DELAY_SEC 뒤 queued 로 되돌려 다시 넣는다(4c).
                         태스크를 띄운 횟수(cost_ledger bind 행)가 RETRY_LATER_MAX 를 넘으면 그대로 둔다(비용 상한). 새 실행은 dispatcher 의
                         prepare_run 이 새 예약을 잡는다(작업당 예약 5개 상한, 한도·중단·보류 재확인). submitted_at 은 처음 제출 그대로라
                         QUEUED_MAX_SEC 의 전체 대기 한도는 넘지 못한다
                       · lavcca_budget_sweep(0011): 뜬 적 없는 고아 예약 해제, 정산 누락 전액 정산, 누락 반복 시 프로그램 보류

Sandbox(Phase 3, 0012): 같은 코드를 LANE=sandbox 로 따로 배포한다(sandbox 클러스터·큐·역할). 모든 jobs 조회·갱신에
  lane 조건을 붙여 공용 인스턴스는 sandbox 작업을, sandbox 인스턴스는 공용 작업을 절대 잡거나 세거나 바꾸지 않는다.
  sandbox 만: RunTask 때 signer 컨테이너에 작업 토큰(jobtoken, JOB_TOKEN_SECRET_ARN)을 넣고, 정산은 lavcca_sandbox_settle(LLM = Proxy 계량).

배포 조건: 동시 실행 판단이 경쟁하지 않도록 dispatch Lambda 예약 동시성 1, SQS 배치 크기 1,
          이벤트 소스 매핑에 ReportBatchItemFailures 켜기.

환경변수: CLUSTER, TASK_DEFINITION(family 또는 family:rev), CONTAINER_NAME(기본 worker),
          SUBNETS, SECURITY_GROUPS(쉼표 구분), UPLOAD_BUCKET, UPLOAD_PREFIX(기본 uploads/),
          OUTPUT_BUCKET, OUTPUT_PREFIX(기본 ai-output/), QUEUE_URL, MAX_RUNNING(기본 2),
          DEFER_SECONDS(기본 120, 최대 900), MAX_DEFERS(기본 30), ASSIGN_PUBLIC_IP(기본 ENABLED),
          MAX_RECEIVES(기본 3 — 큐 RedrivePolicy maxReceiveCount 와 같게),
          CAPACITY_PROVIDER(비우면 Fargate 온디맨드, FARGATE_SPOT 이면 Spot — 클러스터에 Spot 용량 공급자 연결 필요.
            회수되면 워커가 SIGTERM 을 받아 failed 로 끝난다. 엔진 시작 전이면 retry_later),
          SUPABASE_SECRET_ARN(배포) 또는 SUPABASE_URL·SUPABASE_SERVICE_ROLE_KEY,
          LANE(public|sandbox, 기본 public — 0012 적용 뒤 배포), sandbox 만 JOB_TOKEN_SECRET_ARN·SIGNER_CONTAINER_NAME(기본 signer),
          CLAIM_GRACE_SEC(기본 600), RUNNING_MAX_SEC(기본 4200 — 워커 제한 3600+유예 300 보다 길고, 예약의 Fargate 상한 4800초보다 짧게), QUEUED_MAX_SEC(기본 21600,
          dispatcher 와 reconcile 이 같은 값), MAX_RUNNING_PER_OWNER(선택), RETRY_LATER_MAX(기본 1), RETRY_LATER_DELAY_SEC(기본 600),
          RETRY_LATER_SINCE(비면 4c 꺼짐 — 이 시각 뒤 제출 작업만 재투입)
"""
import contextlib
import json
import os
import re
import time
import uuid
from datetime import datetime, timedelta, timezone

import jobmsg
import jobtoken
from jobmsg import ATTEMPT_ID_RE, JOB_ID_RE

PRINCIPAL_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}\Z")   # internal_principals.principal_id 와 같은 규칙
ROLE_ARN_RE = re.compile(r"^arn:aws:iam::\d{12}:role/LavccaSandboxTaskRole[A-Za-z0-9]{0,32}\Z")   # sandbox 태스크 역할만
from supa import Supabase, config as supa_config

class NoCapacity(RuntimeError):
    """RunTask 가 자리 부족으로 거부됨(태스크 없음이 확실). 작업 탓이 아니므로 시도로 세지 않고 미룬다(N-047)."""


class LaunchUnknown(RuntimeError):
    """RunTask 호출이 응답 없이 끝남 — 태스크가 떴는지 모른다."""


LAUNCH_MARK = "디스패치: 태스크 시작 요청함"   # RunTask 직전에 jobs.error 에 남긴다. 이것이 있으면 태스크가 떴을 수 있다(과금 여부 모름)
# 엔진이 돌았을 수 있는 실패 — 관리자 재처리(redrive)도 allow_unknown_result 가 있어야 한다
BILLING_UNKNOWN_PREFIXES = ("LLM_RESULT_UNKNOWN", "태스크 중지", "디스패치 중단(태스크 없음)", "실행 시간 초과", "제한 시간")
REQUEUE_MARK = "재조정: 태스크 없이 running → 1회 재투입"   # jobs.error 에 남겨 두 번째에는 failed
MAX_RUNNING_CAP = 4   # 비용 상한: 4 vCPU 태스크 × 4 ≈ $1.1/시간(서울 온디맨드). 넘는 설정은 거부
_clients = {}


def _env(name, default=None):
    v = os.getenv(name, default)
    if v is None:
        raise RuntimeError(f"환경변수 {name} 없음")
    return v


def _client(name):
    if name not in _clients:
        import boto3
        _clients[name] = boto3.client(name)
    return _clients[name]


def supabase():
    if "supa" not in _clients:
        c = supa_config()
        if not (c["SUPABASE_URL"] and c["SUPABASE_SERVICE_ROLE_KEY"]):
            raise RuntimeError("Supabase 설정 없음(SUPABASE_SECRET_ARN 또는 환경변수)")
        _clients["supa"] = Supabase(c["SUPABASE_URL"], c["SUPABASE_SERVICE_ROLE_KEY"])
    return _clients["supa"]


def sandbox_roles() -> dict:
    """SANDBOX_TASK_ROLES = {"<principal>": "<태스크 역할 ARN>"}(템플릿이 넣는다). 등록된 principal 만 sandbox 를 돌린다.
    역할은 작업 행의 owner_principal(서버가 인증해 기록)로만 고른다 — 메시지·클라이언트 값으로 고르지 않는다."""
    try:
        roles = json.loads(_env("SANDBOX_TASK_ROLES", "{}"))
    except ValueError:
        return {}
    return {p: a for p, a in roles.items() if isinstance(p, str) and PRINCIPAL_RE.match(p)
            and isinstance(a, str) and ROLE_ARN_RE.match(a)} if isinstance(roles, dict) else {}


def parse_sandbox(body: str) -> tuple[dict, str]:
    """입력 키 internal/<principal>/<job>/... 를 등록된 principal 접두어로만 받는다. 어느 것도 아니면 InvalidMessage."""
    err = jobmsg.InvalidMessage("등록된 sandbox principal 없음")
    for p in sandbox_roles():
        try:
            return jobmsg.parse(body, f"{_env('UPLOAD_PREFIX', 'internal/')}{p}/"), p
        except jobmsg.InvalidMessage as e:
            err = e
    raise err


def worker_command(job_id: str, input_key: str, include_copyright: bool, attempt_id: str, genre: str | None = None,
                   principal: str | None = None, max_video_sec: int | None = None) -> list:
    """입력은 고객 업로드 버킷, 결과는 데이터레이크 ai-output/{job_id}/attempts/{attempt_id}/(시도마다 따로 — 늦은 업로드가 서로 덮지 않는다)."""
    owner = f"{principal}/" if principal else ""   # sandbox: sandbox-output/<owner>/ (태스크 역할이 그 접두어만 쓸 수 있다)
    output = f"s3://{_env('OUTPUT_BUCKET')}/{_env('OUTPUT_PREFIX', 'ai-output/')}{owner}{job_id}/attempts/{attempt_id}/"
    cmd = ["--job-id", job_id,
           "--input", f"s3://{_env('UPLOAD_BUCKET')}/{input_key}",
           "--output-dir", f"/tmp/out/{job_id}",
           "--output-s3", output,
           "--attempt-id", attempt_id]
    if not include_copyright:
        cmd.append("--no-copyright")
    if genre:
        cmd += ["--genre", genre]
    if max_video_sec:
        cmd += ["--max-video-sec", str(max_video_sec)]
    return cmd


def running_count() -> int:
    """떠 있는 워커 수 = max(이 family 의 ECS 태스크(PENDING 포함), jobs 의 running 행).
    ECS 조회는 최종 일관성이라 방금 띄운 태스크가 몇 초 안 보인다 — RunTask 전에 running 으로 잡는 DB 수가 그 틈을 막는다."""
    family = _env("TASK_DEFINITION").split(":")[0]
    n, token = 0, None
    while True:
        kw = dict(cluster=_env("CLUSTER"), family=family, desiredStatus="RUNNING")
        if token:
            kw["nextToken"] = token
        r = _client("ecs").list_tasks(**kw)
        n += len(r.get("taskArns", []))
        token = r.get("nextToken")
        if not token:
            return max(n, supabase().count("jobs", {"status": "eq.running", "lane": f"eq.{lane()}"}))


def run_worker(msg: dict, attempt_id: str, principal: str | None = None) -> str:
    job_id, key = msg["job_id"], msg["input_key"]
    sandbox = lane() == "sandbox"
    owner = f"{principal}/" if sandbox and principal else ""
    if (not JOB_ID_RE.match(job_id) or not ATTEMPT_ID_RE.match(attempt_id)
            or not key.startswith(f"{_env('UPLOAD_PREFIX', 'uploads/')}{owner}{job_id}/")):
        raise ValueError(f"잘못된 메시지: {msg}")
    provider = _env("CAPACITY_PROVIDER", "")
    if provider not in ("", "FARGATE", "FARGATE_SPOT"):
        raise RuntimeError(f"CAPACITY_PROVIDER 는 FARGATE 또는 FARGATE_SPOT: {provider}")
    # 둘 중 하나만: 용량 공급자 전략을 주면 launchType 은 빼야 한다(ECS 규칙)
    signer = []
    if lane() == "sandbox":   # 작업 토큰은 signer 컨테이너에만(워커·엔진 환경에는 없음). 저작권 검사는 sandbox 에서 늘 끔
        role = sandbox_roles().get(principal or "")
        if not role or msg.get("include_copyright"):   # 등록 안 된 소유자 = 기본 거부
            raise ValueError(f"sandbox 메시지 오류: {job_id}")
        signer = [{"name": _env("SIGNER_CONTAINER_NAME", "signer"), "environment": [
            {"name": "LAVCCA_JOB_TOKEN", "value": jobtoken.mint(_token_key(), job_id, attempt_id, principal)}]}]
    elif public_proxy():   # AI-06: 공용도 Proxy 경유 — 토큰 principal 은 lane 고정값 "public"(공용 Proxy 가 역할로 같은 값을 정한다)
        signer = [{"name": _env("SIGNER_CONTAINER_NAME", "signer"), "environment": [
            {"name": "LAVCCA_JOB_TOKEN", "value": jobtoken.mint(_token_key(), job_id, attempt_id, "public")}]}]
    launch = ({"capacityProviderStrategy": [{"capacityProvider": provider, "weight": 1}]}
              if provider == "FARGATE_SPOT" else {"launchType": "FARGATE"})
    try:
        r = _client("ecs").run_task(
            cluster=_env("CLUSTER"),
            taskDefinition=_env("TASK_DEFINITION"),
            **launch,
            count=1,
            startedBy=f"job-{job_id}",   # reconcile 이 작업별로 살아 있는 태스크를 찾는다
            tags=[{"key": "job_id", "value": job_id}],
            networkConfiguration={"awsvpcConfiguration": {
                "subnets": _env("SUBNETS").split(","),
                "securityGroups": _env("SECURITY_GROUPS").split(","),
                "assignPublicIp": _env("ASSIGN_PUBLIC_IP", "ENABLED")}},
            overrides={**({"taskRoleArn": role} if sandbox else {}), "containerOverrides": [{
                "name": _env("CONTAINER_NAME", "worker"),
                "command": worker_command(job_id, key, msg.get("include_copyright", True), attempt_id, msg.get("genre"),
                                          principal if sandbox else None, msg.get("max_video_sec"))}] + signer},
        )
    except Exception as e:
        meta = (getattr(e, "response", None) or {}).get("ResponseMetadata") or {}
        status = meta.get("HTTPStatusCode", 0)
        if ((getattr(e, "response", None) or {}).get("Error") or {}).get("Code") == "ThrottlingException":
            if meta.get("RetryAttempts") and _maybe_launched(job_id):   # SDK 가 안에서 다시 부른 뒤의 답 — 앞 호출이 띄웠을 수 있다
                raise LaunchUnknown(type(e).__name__) from e
            raise NoCapacity(f"RunTask 실패: {type(e).__name__}") from e   # 호출 제한·동시 vCPU 한도
        if 400 <= status < 500:
            raise   # 거부됨(권한·파라미터·스로틀) — 태스크는 안 떴다
        raise LaunchUnknown(type(e).__name__) from e
    if r.get("failures") or not r.get("tasks"):
        reasons = [str(f.get("reason") or "") for f in r.get("failures") or []]
        short = bool(reasons) and not r.get("tasks") and all(x.startswith("RESOURCE:") or "capacity is unavailable" in x.lower() for x in reasons)
        raise (NoCapacity if short else RuntimeError)(f"RunTask 실패: {r.get('failures')}")
    return r["tasks"][0]["taskArn"]


def lane() -> str:
    v = _env("LANE", "public")
    if v not in ("public", "sandbox"):
        raise RuntimeError(f"LANE 은 public 또는 sandbox: {v}")   # 설정 오류면 아무것도 하지 않는다
    return v


def public_proxy() -> bool:
    """AI-06(0018): 공용 태스크를 공용 Proxy 경유로 띄울지. PUBLIC_LLM_PROXY="true" 일 때만(기본 꺼짐 = 지금 공용 그대로)."""
    return lane() == "public" and os.getenv("PUBLIC_LLM_PROXY") == "true"


def _token_key() -> str:
    if "token_key" not in _clients:
        sec = _client("secretsmanager").get_secret_value(SecretId=_env("JOB_TOKEN_SECRET_ARN"))["SecretString"]
        _clients["token_key"] = json.loads(sec)["job_token_key"]
    return _clients["token_key"]


def max_running() -> int:
    n = int(_env("MAX_RUNNING", "2"))
    if not 1 <= n <= MAX_RUNNING_CAP:
        raise RuntimeError(f"MAX_RUNNING 은 1~{MAX_RUNNING_CAP}: {n}")   # 설정 오류면 아무것도 띄우지 않는다
    return n


def queued_max() -> int:
    return int(_env("QUEUED_MAX_SEC", "21600"))


def defer_seconds() -> int:
    return min(int(_env("DEFER_SECONDS", "120")), 900)


def customer_video_limit() -> int | None:
    """고객 작업에 워커로 넘길 영상 상한(초). 스위치가 꺼져 있으면 None. 값이 틀리면 설정 오류(작업을 잡기 전에 거부)."""
    if os.getenv("CUSTOMER_WORKER_LIMIT_ENABLED") != "true":
        return None
    n = int(_env("CUSTOMER_MAX_VIDEO_SEC", "900"))
    if not 1 <= n <= 1800:
        raise RuntimeError(f"CUSTOMER_MAX_VIDEO_SEC 는 1~1800: {n}")
    return n


def max_defers() -> int:
    """대기 한도(4a): retry_later 가 reconcile 의 메시지 유실 판정(QUEUED_MAX_SEC)보다 먼저 와야 한다. 어긋나면 fail closed."""
    d = defer_seconds()
    n = int(_env("MAX_DEFERS", str(queued_max() // 2 // d)))
    if n < 0 or n * d >= queued_max():
        raise RuntimeError(f"MAX_DEFERS × DEFER_SECONDS 는 QUEUED_MAX_SEC 보다 짧아야 함: {n}×{d} ≥ {queued_max()}")
    return n


def per_owner_cap() -> int | None:
    v = _env("MAX_RUNNING_PER_OWNER", "")
    if not v:
        return None
    n = int(v)
    if not 1 <= n <= MAX_RUNNING_CAP:
        raise RuntimeError(f"MAX_RUNNING_PER_OWNER 는 1~{MAX_RUNNING_CAP}: {n}")
    return n


def retry_later_since() -> str | None:
    """RETRY_LATER_SINCE(UTC, 예 2026-12-16T01:00:00Z). 비었으면 None(4c 꺼짐). 형식이 틀려도 꺼짐(fail closed)."""
    v = _env("RETRY_LATER_SINCE", "")
    if not v:
        return None
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00")).astimezone(timezone.utc).isoformat()
    except ValueError:
        print("RETRY_LATER_SINCE 형식 오류 → retry_later 재투입 꺼짐")
        return None


def _owner(row: dict) -> str:
    return f"p:{row['owner_principal']}" if row.get("owner_principal") else f"u:{row.get('user_id')}"


def next_queued() -> dict | None:
    """가장 오래 기다린 queued 작업(4b). 소유자 상한(AI-05)에 걸린 작업은 건너뛴다. 없으면 None, 전부 걸리면 {"blocked": True}.
    shortcut: 앞 20건만 본다 — 한 소유자가 20건 넘게 쌓아 상한에 걸리면 그 뒤 작업은 다음 자리에서 본다."""
    rows = supabase().select("jobs", {"status": "eq.queued", "lane": f"eq.{lane()}", "select": "*",
                                      "order": "submitted_at.asc,id.asc", "limit": "20"})
    cap = per_owner_cap()
    if cap is None or not rows:
        return rows[0] if rows else None
    busy = {}
    for r in supabase().select("jobs", {"status": "eq.running", "lane": f"eq.{lane()}", "select": "owner_principal,user_id",
                                        "limit": "100"}):
        busy[_owner(r)] = busy.get(_owner(r), 0) + 1
    return next((r for r in rows if busy.get(_owner(r), 0) < cap), {"blocked": True})


def _parse(body: str) -> dict:
    return parse_sandbox(body)[0] if os.environ.get("LANE") == "sandbox" else jobmsg.parse(body, _env("UPLOAD_PREFIX", "uploads/"))


def _defer(msg: dict) -> bool:
    """같은 메시지를 DEFER_SECONDS 뒤로 다시 넣는다(미룸 +1). 한도를 넘으면 retry_later 로 끝내고 False."""
    job_id, defers = msg["job_id"], msg["defers"] + 1
    if defers > max_defers():
        if _jobs(job_id, "eq.queued", {"status": "retry_later", "error": "대기열 지연 한도 초과"}):
            _release(job_id, "defer_limit")   # queued = 뜬 태스크 없음. 한 번 잡혔던 작업은 sweep 이 전액으로 닫는다
        print(f"retry_later: {job_id}")
        return False
    _client("sqs").send_message(
        QueueUrl=_env("QUEUE_URL"),
        MessageBody=jobmsg.build(job_id, msg["input_key"], msg["include_copyright"], defers, msg.get("genre")),
        DelaySeconds=defer_seconds())
    print(f"미룸({defers}회): {job_id}")
    return True


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _failed(error: str) -> dict:
    """실패로 끝내는 jobs 갱신 필드. 워커가 최종 상태를 못 쓰고 끝난 경우에도 finished_at 을 남긴다(P3-6: null 로 남던 문제)."""
    return {"status": "failed", "error": error, "finished_at": _utcnow().isoformat()}


def _now() -> str:
    return _utcnow().isoformat(timespec="seconds")


def _ago(seconds: int) -> str:
    return (_utcnow() - timedelta(seconds=seconds)).isoformat(timespec="seconds")


def _jobs(job_id, status_filter, fields, attempt_id=None) -> bool:
    filters = {"id": f"eq.{job_id}", "status": status_filter, "lane": f"eq.{lane()}"}
    if attempt_id:
        filters["attempt_id"] = f"eq.{attempt_id}"   # 그 시도가 아직 현재 시도일 때만
    return bool(supabase().update("jobs", filters, fields))


def _release(job_id: str, reason: str) -> None:
    """묶이지 않은 열린 예약 해제. DB 가 묶인 예약·queued/running 작업이면 거부한다. 실패는 로그만 — sweep 이 다시 본다."""
    try:
        r = supabase().rpc("lavcca_budget_release", {"p_job_id": job_id, "p_reason": reason[:200]})
        print(f"예약 해제: {job_id} {r.get('code') if isinstance(r, dict) else r}")
    except Exception as e:
        print(f"예약 해제 실패(sweep 이 처리): {job_id} {type(e).__name__}")


def _bind(job_id: str, attempt_id: str) -> None:
    """태스크가 떴거나 떴을 수 있다 — 예약을 이 시도에 묶는다. 실패는 로그만: 정산이 늦게 묶고, 그것도 없으면 sweep 이 전액 정산.
    오류면 한 번 더 부른다: 묶이지 않으면 Proxy 가 워커의 모든 요청을 거부해 작업이 실패한다. 이미 묶였으면 DB 가 ALREADY_BOUND 로 답한다."""
    for last in (False, True):
        try:
            r = supabase().rpc("lavcca_budget_bind", {"p_job_id": job_id, "p_attempt_id": attempt_id})
            if not (isinstance(r, dict) and r.get("ok")):
                print(f"예약 묶기 거부: {job_id} {r}")
            return
        except Exception as e:
            print(f"예약 묶기 실패({'정산·sweep 이 처리' if last else '한 번 더'}): {job_id} {type(e).__name__}")
            if not last:
                time.sleep(1)


def _try_bind_last_run(job: dict) -> bool | None:
    """다시 돌리기 전에 열린 예약을 앞 실행에 묶는다(D79-REL-02). 앞 실행의 묶기와 종료 이벤트가 유실됐으면 그 예약에 실제 비용이
    걸려 있을 수 있는데, 묶이지 않은 채 queued 가 되면 취소·배차 거부가 비용 없이 푼다. 묶이면 DB 가 모든 해제를 거부하고
    (BOUND) 다음 실행은 새 예약을 받는다. True = 이번에 새로 묶음, False = 묶을 것이 없음, None = 모름(다시 돌리지 않는다)."""
    if not job.get("attempt_id"):   # 한 번도 잡힌 적 없다
        return False
    try:
        r = supabase().rpc("lavcca_budget_bind", {"p_job_id": job["id"], "p_attempt_id": job["attempt_id"]})
        code = r.get("code") if isinstance(r, dict) else None
    except Exception as e:
        code = type(e).__name__
    if code in ("BOUND", "ALREADY_BOUND", "NO_OPEN_RESERVATION", "BOUND_TO_OTHER_ATTEMPT"):
        return code == "BOUND"
    print(f"재실행 보류(앞 실행의 예약을 묶지 못함): {job['id']} {code}")
    return None


def dispatch(event, context=None):
    limit = max_running()
    max_defers(), per_owner_cap()   # 설정 오류면 배치 전체 거부(아무것도 띄우지 않음)
    customer_limit = customer_video_limit()
    prefix = _env("UPLOAD_PREFIX", "uploads/")
    failures = []
    for rec in event.get("Records", []):
        try:
            # LANE 검증(lane())은 아래 기존 위치에서 — 잘못된 LANE 이면 지금처럼 아무것도 하지 않는다
            msg = (parse_sandbox(rec.get("body"))[0] if os.environ.get("LANE") == "sandbox"
                   else jobmsg.parse(rec.get("body"), prefix))
        except jobmsg.InvalidMessage as e:
            print(f"계약 위반(DLQ 로): {rec.get('messageId')} {e}")
            failures.append({"itemIdentifier": rec["messageId"]})
            continue
        job_id = msg["job_id"]
        swapped = False   # 더 오래된 작업으로 바꿨나 — 이 메시지는 이미 다시 넣었고 수신 횟수도 남의 것이다
        try:
            if running_count() >= limit:
                _defer(msg)
                continue
            pick = next_queued()
            if pick and pick.get("blocked"):   # 기다리는 작업 모두 소유자 상한 — 이 메시지는 다시 미룬다
                _defer(msg)
                continue
            if pick and pick["id"] != job_id:
                try:   # 행으로 만든 메시지도 계약 검사를 똑같이 통과해야 한다(못 하면 순서 보장만 포기하고 이 메시지 작업으로)
                    older = _parse(jobmsg.build(pick["id"], pick["input_key"], bool(pick.get("include_copyright", True)),
                                                genre=pick.get("risk_genre")))
                except jobmsg.InvalidMessage:
                    print(f"순서 보장 건너뜀(행 형식): {pick['id']}")
                else:
                    if _defer(msg):   # 먼저 이 메시지를 살려 두고(유실 없음) 더 오래된 작업을 잡는다
                        print(f"먼저 온 작업 우선: {pick['id']} (메시지 {job_id})")
                        msg, job_id, swapped = older, pick["id"], True
                    else:
                        continue
            attempt_id = str(uuid.uuid4())
            claimed = supabase().update("jobs", {"id": f"eq.{job_id}", "status": "eq.queued", "lane": f"eq.{lane()}"},
                                        # 비용은 그 시도가 적은 것만 정산에 쓴다 — 앞 시도의 값을 남기지 않는다(N-061). 비어 있으면 예약의 LLM 상한
                                        {"status": "running", "started_at": _now(), "attempt_id": attempt_id, "llm_cost_usd": None})
            if not claimed:
                print(f"건너뜀(queued 아님 — 중복·이미 실행·끝남): {job_id}")
                continue
            before = claimed[0].get("error")   # 잡기 전 값(재투입 표시 등) — RunTask 가 거부되면 되돌린다
            # S-7(PM 2026-12-21): 고객 작업은 워커에서도 900초. 옛 워커 이미지는 이 인자를 몰라 시작에 실패한다 →
            # 워커 이미지가 바뀐 뒤에만 켠다(장르 스위치와 같은 방식). 꺼져 있어도 API 제출 검사(900초)는 동작한다
            if claimed[0].get("user_id") and customer_limit:
                msg = {**msg, "max_video_sec": customer_limit}
            if "risk_genre" in claimed[0]:   # 0013 뒤: 장르는 행이 기준(api 가 메시지보다 먼저 씀 — 늦게 온 옛 메시지와 달라도 reconcile 과 같은 값)
                msg = {**msg, "genre": claimed[0]["risk_genre"]}
        except Exception as e:
            print(f"실패: {rec.get('messageId')} {type(e).__name__}: {e}")
            if not swapped:
                failures.append({"itemIdentifier": rec["messageId"]})
            continue
        try:
            # 앞선 RunTask 가 예외(응답 시간 초과 등)를 냈어도 태스크는 떴을 수 있다 — 재시도에서 두 번 띄우지 않는다
            if live_tasks(job_id):
                print(f"건너뜀(이 작업의 태스크가 이미 있음): {job_id}")
                continue
            # 실행 직전 예산 확인: 긴급 중단·보류·한도. 오류(예외)면 RunTask 없이 아래 재시도 경로
            prep = supabase().rpc("lavcca_budget_prepare_run", {"p_job_id": job_id, "p_attempt_id": attempt_id})
            if not (isinstance(prep, dict) and prep.get("ok") is True):
                code = prep.get("code") if isinstance(prep, dict) else "BUDGET_UNAVAILABLE"
                if code == "NOT_CURRENT_ATTEMPT":
                    print(f"건너뜀(그 사이 다른 처리가 작업을 바꿈): {job_id}")
                    _release(job_id, "changed_before_launch")   # 띄우지 않은 취소를 sweep 이 전액으로 닫지 않게(다시 잡힌 작업·묶인 예약은 DB 가 거부)
                    continue
                code = code if isinstance(code, str) and code.isupper() else "BUDGET_UNAVAILABLE"
                if _jobs(job_id, "eq.running", _failed(f"{code}: 예산 확인에서 실행 거부"[:500]), attempt_id):
                    _release(job_id, f"dispatch_denied:{code}")
                print(f"예산 거부(RunTask 없음): {job_id} {code}")
                continue
            if not _jobs(job_id, "eq.running", {"error": LAUNCH_MARK}, attempt_id):   # 쓰지 못하면(예외) 띄우지 않는다
                print(f"건너뜀(그 사이 다른 처리가 작업을 바꿈): {job_id}")
                _release(job_id, "changed_before_launch")
                continue
            try:
                arn = (run_worker(msg, attempt_id, principal=claimed[0].get("owner_principal")) if lane() == "sandbox"
                       else run_worker(msg, attempt_id))   # public 경로 호출 형태 불변
            except LaunchUnknown:
                _bind(job_id, attempt_id)   # 떴을 수 있다 — 해제 금지, 정산 또는 sweep 전액
                raise
            _bind(job_id, attempt_id)
            try:   # reconcile 이 이 태스크가 멈췄는지 직접 묻는 데 쓴다(_replay_lost_stops). 못 남겨도 실행은 그대로다
                _jobs(job_id, "eq.running", {"error": f"{LAUNCH_MARK} {arn.rsplit('/', 1)[-1]}"}, attempt_id)
            except Exception as e:
                print(f"태스크 번호 기록 실패(계속): {job_id} {type(e).__name__}")
            print(f"시작: {job_id} → {arn}")
        except LaunchUnknown as e:
            print(f"RunTask 결과 불명({e}) — running 유지, 재시도 안 함(태스크가 없으면 reconcile 이 처리): {job_id}")
        except NoCapacity as e:
            print(f"RunTask 자리 부족: {job_id} {e}")
            _jobs(job_id, "eq.running", {"status": "queued", "error": before}, attempt_id)
            if not swapped:   # 바꿔 잡은 작업은 자기 메시지가 남아 있다
                try:
                    _defer(msg)   # 미룸 한도와 QUEUED_MAX_SEC 이 끝을 정한다
                except Exception as e2:   # 다시 넣지 못했다 — 원래 메시지를 살려 둔다
                    print(f"미룸 실패: {job_id} {type(e2).__name__}")
                    failures.append({"itemIdentifier": rec["messageId"]})
        except Exception as e:
            last = not swapped and int((rec.get("attributes") or {}).get("ApproximateReceiveCount", 1)) >= int(_env("MAX_RECEIVES", "3"))
            if last:
                # 태스크는 확실히 안 떴다(거부·실패 응답·예산 RPC 오류) — failed 로 바꾼 뒤에만 예약 해제
                if _jobs(job_id, "eq.running", _failed(f"워커 시작 실패: {type(e).__name__}"[:500]), attempt_id):
                    _release(job_id, f"dispatch_failed:{type(e).__name__}")
            else:
                # 다음 재시도가 다시 잡을 수 있게. 뜨지 않은 것이 확실하므로 LAUNCH_MARK 를 잡기 전 값으로 되돌린다 — 남으면 reconcile 이 뜬 작업으로 보고 예약을 전액으로 닫는다
                _jobs(job_id, "eq.running", {"status": "queued", "error": before}, attempt_id)
            print(f"RunTask 실패({'마지막, failed' if last else '재시도'}): {job_id} {type(e).__name__}: {e}")
            if not swapped:   # 바꿔 잡은 작업은 자기 메시지가 다시 시도한다
                failures.append({"itemIdentifier": rec["messageId"]})
    return {"batchItemFailures": failures}


def _job_id_from_command(cmd: list) -> str | None:
    for i, a in enumerate(cmd[:-1]):
        if a == "--job-id":
            return cmd[i + 1]
    return None


def _command_arg(cmd: list, name: str) -> str | None:
    for i, arg in enumerate(cmd[:-1]):
        if arg == name:
            return cmd[i + 1]
    return None


def task_stopped(event, context=None):
    d = event.get("detail") or {}
    if d.get("lastStatus") != "STOPPED":
        return {"skipped": "not stopped"}
    name = _env("CONTAINER_NAME", "worker")
    cmd = next((o.get("command") or [] for o in (d.get("overrides") or {}).get("containerOverrides", [])
                if o.get("name") == name), [])
    job_id = _job_id_from_command(cmd)
    if not job_id or not JOB_ID_RE.match(job_id):
        return {"skipped": "no job_id"}
    attempt_id = _command_arg(cmd, "--attempt-id")
    if not attempt_id or not ATTEMPT_ID_RE.match(attempt_id):
        return {"skipped": "missing attempt"}
    exit_code = next((c.get("exitCode") for c in d.get("containers", []) if c.get("name") == name), None)
    out = {"job_id": job_id}
    if exit_code == 0:
        out["ok"] = True
    else:
        # 이 태스크의 시도가 아직 현재 running 일 때만. 워커가 이미 끝냈거나 새 시도가 잡았으면 바뀌는 행이 없다
        # PM 7차: 컨테이너가 분석 전에 뜨지 못한 것이 ECS 기록으로 증명될 때만(기동 실패 코드 + 종료 코드 없음 + 실행 시작 기록 없음)
        # 서버 귀책 앞머리로 적는다(L-1 면제). exit=None 하나만으로는 단정하지 않는다 — 그 밖은 아래 "태스크 중지"(L-2 차감)
        started = exit_code is not None or d.get("startedAt") or d.get("stopCode") != "TaskFailedToStart"
        reason = (f"태스크 중지(exit={exit_code}): " if started else "태스크 기동 실패: ") + str(d.get("stoppedReason", ""))
        reason = reason[:500]
        out["marked_failed"] = _jobs(job_id, "eq.running", _failed(reason), attempt_id)
        if out["marked_failed"]:   # 워커가 스스로 끝을 적지 못했다(강제 종료·메모리 부족·기동 실패) → 알람 lavcca-job-abnormal-end
            print(f"비정상 종료: {job_id} exit={exit_code}")
    out["settle"] = _settle(job_id, attempt_id, d, exit_code)
    return out


def fargate_seconds(detail: dict) -> int:
    """과금 구간 근사: 이미지 받기 시작(pullStartedAt, 없으면 startedAt) → stoppedAt. 올림, 최소 60초(Fargate 최소 과금 1분).
    시작 기록이 없으면 0(태스크가 뜨기 전에 멈춤). stoppedAt 이 없으면 이벤트를 받은 지금으로."""
    start = detail.get("pullStartedAt") or detail.get("startedAt")
    if not start:
        return 0
    t0 = datetime.fromisoformat(start.replace("Z", "+00:00"))
    stop = detail.get("stoppedAt")
    t1 = datetime.fromisoformat(stop.replace("Z", "+00:00")) if stop else _utcnow()
    sec = -(-int((t1 - t0).total_seconds() * 1000) // 1000)
    return max(60, sec)


def _settle(job_id: str, attempt_id: str, detail: dict, exit_code) -> dict:
    """정산. LLM 추정은 그 시도가 jobs 의 현재 시도일 때만 믿는다(아니면 null → DB 가 예약의 LLM 상한 전액을 쓴다).
    예외는 그대로 올린다 — Lambda 비동기 재시도, 끝내 실패하면 sweep 이 전액 정산(정산 누락이 한도를 넘기지 못한다)."""
    if lane() == "sandbox":   # LLM = Proxy 계량 합계(엔진 추정 아님). 계량 합산과 정산이 DB 한 트랜잭션·같은 잠금
        info = {"exit_code": exit_code, "task_arn": str(detail.get("taskArn", ""))[-120:],
                "stop_code": str(detail.get("stopCode", ""))[:64]}
        try:   # 원장에서 예산 소진 작업을 가른다(워커가 jobs.error 앞머리에 남김). 조회 실패는 정산을 막지 않는다
            rows = supabase().select("jobs", {"id": f"eq.{job_id}", "lane": "eq.sandbox", "select": "attempt_id,error"})
            if rows and rows[0].get("attempt_id") == attempt_id and str(rows[0].get("error") or "").startswith("LLM_BUDGET_EXCEEDED"):
                info["job_error_code"] = "LLM_BUDGET_EXCEEDED"
        except Exception as e:
            print(f"정산 표시 조회 실패(정산은 계속): {job_id} {type(e).__name__}")
        r = supabase().rpc("lavcca_sandbox_settle", {
            "p_job_id": job_id, "p_attempt_id": attempt_id, "p_fargate_sec": fargate_seconds(detail), "p_detail": info})
        code = r.get("code") if isinstance(r, dict) else None
        print(f"정산(sandbox): {job_id} {code} {r.get('settled_usd') if isinstance(r, dict) else ''}")
        return {"code": code, "settled_usd": r.get("settled_usd") if isinstance(r, dict) else None}
    overrides = (detail.get("overrides") or {}).get("containerOverrides") or []
    if any(o.get("name") == _env("SIGNER_CONTAINER_NAME", "signer") for o in overrides):
        # 이 시도는 공용 Proxy 경유로 떴다(토큰을 받은 signer) → LLM = 계량 합계. 스위치가 그 사이 바뀌어도 시도가 뜬 방식으로 정한다
        r = supabase().rpc("lavcca_public_settle", {
            "p_job_id": job_id, "p_attempt_id": attempt_id, "p_fargate_sec": fargate_seconds(detail),
            "p_detail": {"exit_code": exit_code, "task_arn": str(detail.get("taskArn", ""))[-120:],
                         "stop_code": str(detail.get("stopCode", ""))[:64]}})
        code = r.get("code") if isinstance(r, dict) else None
        print(f"정산(public 계량): {job_id} {code} {r.get('settled_usd') if isinstance(r, dict) else ''}")
        return {"code": code, "settled_usd": r.get("settled_usd") if isinstance(r, dict) else None}
    rows = supabase().select("jobs", {"id": f"eq.{job_id}", "lane": "eq.public", "select": "attempt_id,llm_cost_usd"})
    llm = None
    if rows and rows[0].get("attempt_id") == attempt_id and isinstance(rows[0].get("llm_cost_usd"), (int, float)):
        llm = rows[0]["llm_cost_usd"]
    r = supabase().rpc("lavcca_budget_settle", {
        "p_job_id": job_id, "p_attempt_id": attempt_id, "p_fargate_sec": fargate_seconds(detail), "p_llm_usd": llm,
        "p_detail": {"exit_code": exit_code, "task_arn": str(detail.get("taskArn", ""))[-120:],
                     "stop_code": str(detail.get("stopCode", ""))[:64]}})
    code = r.get("code") if isinstance(r, dict) else None
    print(f"정산: {job_id} {code} {r.get('settled_usd') if isinstance(r, dict) else ''}")
    return {"code": code, "settled_usd": r.get("settled_usd") if isinstance(r, dict) else None}


def live_tasks(job_id: str) -> list:
    """이 작업으로 떠 있는(PENDING 포함) 태스크 ARN.
    startedBy 는 ListTasks 의 유일한 필터여야 한다(ECS 문서 — 다른 필터를 더하면 InvalidParameterException).
    desiredStatus 기본값이 RUNNING 이라 결과는 같다."""
    return _client("ecs").list_tasks(cluster=_env("CLUSTER"), startedBy=f"job-{job_id}").get("taskArns", [])


def _maybe_launched(job_id: str) -> bool:
    """이 작업의 태스크가 떠 있거나, 떠 있는지 알 수 없다."""
    try:
        return bool(live_tasks(job_id))
    except Exception:
        return True


def _replay_lost_stops():
    """종료 이벤트를 잃은 작업(PM 83차): AWS 가 지금 시도의 그 태스크를 STOPPED 라고 직접 답할 때만 이벤트와 같은 길(task_stopped)로 끝낸다.
    '안 보임'(MISSING·빈 답·조회 실패)은 멈췄다는 증거가 아니다 — 아래 CLAIM_GRACE_SEC 규칙이 그대로 맡는다.
    ecs:DescribeTasks 권한이 없으면 조회 실패와 같다. 정산은 시도마다 한 번(DB)이라 이벤트가 뒤늦게 또 와도 같다."""
    for job in supabase().select("jobs", {"status": "eq.running", "lane": f"eq.{lane()}", "started_at": f"lt.{_ago(600)}",
                                          "select": "id,error,attempt_id", "order": "started_at.asc", "limit": "50"}):
        m = re.fullmatch(re.escape(LAUNCH_MARK) + " ([0-9a-f]{32})", job.get("error") or "")
        if not m:
            continue
        task = m[1]
        try:
            got = _client("ecs").describe_tasks(cluster=_env("CLUSTER"), tasks=[task]).get("tasks") or []
            cmd = [c for o in ((got[0].get("overrides") or {}).get("containerOverrides") or []) for c in o.get("command") or []] if got else []
            if got and got[0].get("lastStatus") == "STOPPED" and got[0].get("startedBy") == f"job-{job['id']}" \
                    and _command_arg(cmd, "--attempt-id") == job.get("attempt_id"):   # 앞 시도의 태스크면 지금 시도를 건드리지 않는다
                print(f"종료 이벤트 유실 복구: {job['id']}")
                task_stopped({"detail": json.loads(json.dumps(got[0], default=lambda t: t.isoformat()))})   # boto3 는 시각을 datetime 으로 준다
        except Exception as e:
            print(f"태스크 조회 실패(기존 유예 규칙으로): {job['id']} {type(e).__name__}")


def reconcile(event=None, context=None):
    """고착 작업 정리. 모든 갱신은 조건부(상태 + started_at)라 dispatcher·워커와 겹쳐도 한쪽만 바뀐다.
    한 작업의 오류는 기록하고 다음 작업과 예산 정리를 마친 뒤 실패로 끝낸다 — Lambda 오류 알람이 그대로 울린다(N-062)."""
    broken = []
    out = _reconcile(broken)
    if broken:
        raise RuntimeError(f"reconcile: 작업 {len(broken)}건 처리 실패({', '.join(broken[:5])})")
    return out


@contextlib.contextmanager
def _one_job(job_id: str, broken: list):
    try:
        yield
    except Exception as e:
        print(f"정리 중 작업 오류(다음 작업 계속): {job_id} {type(e).__name__}")
        broken.append(job_id)


def _reconcile(broken: list) -> dict:
    grace, hard = int(_env("CLAIM_GRACE_SEC", "600")), int(_env("RUNNING_MAX_SEC", "4200"))
    out = {"requeued": [], "failed": [], "stopped": []}
    _replay_lost_stops()
    rows = supabase().select("jobs", {"status": "eq.running", "started_at": f"lt.{_ago(grace)}", "lane": f"eq.{lane()}",
                                      "select": "id,input_key,include_copyright,risk_genre,error,started_at,attempt_id",
                                      "order": "started_at.asc", "limit": "50"})
    for job in rows:
        with _one_job(job["id"], broken):
            jid = job["id"]
            if not JOB_ID_RE.match(jid):
                continue
            same = {"id": f"eq.{jid}", "status": "eq.running", "started_at": f"eq.{job['started_at']}", "lane": f"eq.{lane()}"}
            overdue = datetime.fromisoformat(job["started_at"]) < _utcnow() - timedelta(seconds=hard)
            tasks = live_tasks(jid)
            if tasks:
                if overdue:
                    for arn in tasks:
                        _client("ecs").stop_task(cluster=_env("CLUSTER"), task=arn, reason="lavcca reconcile: 실행 시간 초과")
                    out["stopped"].append(jid)
                continue
            # PM 61차 3절: 떴을 수 있으면 다시 돌리지 않는다. 문구가 없거나 바뀌어도 원장에 이 시도의 묶음이 있으면 뜬 것이다
            launched = (job.get("error") or "").startswith(LAUNCH_MARK) or bool(job.get("attempt_id") and supabase().count(
                "cost_ledger", {"job_id": f"eq.{jid}", "attempt_id": f"eq.{job['attempt_id']}", "kind": "eq.bind"}))
            if overdue or launched or (job.get("error") or "").startswith(REQUEUE_MARK):
                why = ("실행 시간 초과(태스크 없음)" if overdue else "디스패치 중단(태스크 없음): 태스크를 띄운 뒤라 과금 여부 모름 — 자동 재실행 안 함" if launched
                       else "디스패치 중단 2회(태스크 없음)")
                if supabase().update("jobs", same, _failed(why)):
                    out["failed"].append(jid)
                    if not launched:   # RunTask 를 부르기 전에 끊겼다 — 쓰지 않은 예약을 sweep 이 전액으로 닫지 않게(묶인 예약은 DB 가 거부)
                        _release(jid, "reconcile_never_launched")
                continue
            if not supabase().update("jobs", same, {"status": "queued", "error": REQUEUE_MARK}):
                continue   # 그 사이 워커·다른 처리가 바꿨다
            try:
                _client("sqs").send_message(QueueUrl=_env("QUEUE_URL"), MessageBody=jobmsg.build(
                    jid, job["input_key"], bool(job.get("include_copyright", True)), genre=job.get("risk_genre")))
                out["requeued"].append(jid)
            except Exception as e:
                supabase().update("jobs", {"id": f"eq.{jid}", "status": "eq.queued", "lane": f"eq.{lane()}"},
                                  _failed(f"재투입 실패: {type(e).__name__}"))
                _release(jid, "requeue_failed")
                out["failed"].append(jid)
    for job in supabase().select("jobs", {"status": "eq.queued", "submitted_at": f"lt.{_ago(int(_env('QUEUED_MAX_SEC', '21600')))}",
                                          "lane": f"eq.{lane()}", "select": "id", "limit": "50"}):
        with _one_job(job["id"], broken):
            if supabase().update("jobs", {"id": f"eq.{job['id']}", "status": "eq.queued", "lane": f"eq.{lane()}"},
                                 _failed("대기열에서 처리되지 않음(시간 초과)")):
                _release(job["id"], "queue_expired")
                out["failed"].append(job["id"])
    # 사용자 취소(0016): API 는 StopTask 권한이 없다 → 최근 취소된 작업의 살아 있는 태스크를 여기서 멈춘다(정산은 task_stopped)
    for job in supabase().select("jobs", {"status": "eq.canceled", "lane": f"eq.{lane()}", "finished_at": f"gt.{_ago(hard)}",
                                          "started_at": "not.is.null",   # 뜬 적 없는 취소가 50개 자리를 채우지 않게
                                          "select": "id", "order": "finished_at.asc", "limit": "50"}):
        with _one_job(job["id"], broken):
            tasks = live_tasks(job["id"]) if JOB_ID_RE.match(job["id"]) else []
            for arn in tasks:
                _client("ecs").stop_task(cluster=_env("CLUSTER"), task=arn, reason="lavcca: 사용자 취소")
            if tasks:
                out["stopped"].append(job["id"])
    out["retried"] = []
    limit, delay = int(_env("RETRY_LATER_MAX", "1")), int(_env("RETRY_LATER_DELAY_SEC", "600"))
    since = retry_later_since()   # None = 4c 꺼짐. 이 시각 전에 제출된 작업은 재투입하지 않는다(배포 전 작업의 비승인 재실행 방지)
    for job in ([] if since is None else supabase().select("jobs", {
            "status": "eq.retry_later", "lane": f"eq.{lane()}", "user_id": "is.null",   # M2(PM 2026-12-21): 고객 작업은 재투입하지 않는다
            "select": "*", "submitted_at": f"gt.{since}",
            "or": f"(finished_at.is.null,finished_at.lt.{_ago(delay)})", "order": "submitted_at.asc", "limit": "20"})):
        with _one_job(job["id"], broken):
            jid = job["id"]
            if not JOB_ID_RE.match(jid):
                continue
            if _try_bind_last_run(job) is None:   # 다음 주기에 다시
                continue
            runs = supabase().count("cost_ledger", {"job_id": f"eq.{jid}", "kind": "eq.bind"})   # 태스크를 띄운 횟수
            if runs > limit:
                continue
            same = {"id": f"eq.{jid}", "status": "eq.retry_later", "lane": f"eq.{lane()}"}
            if not supabase().update("jobs", same, {"status": "queued", "error": f"재조정: retry_later → 재투입(실행 {runs}회 뒤)"}):
                continue
            try:
                _client("sqs").send_message(QueueUrl=_env("QUEUE_URL"), MessageBody=jobmsg.build(
                    jid, job["input_key"], bool(job.get("include_copyright", True)), genre=job.get("risk_genre")))
                out["retried"].append(jid)
            except Exception as e:
                supabase().update("jobs", {"id": f"eq.{jid}", "status": "eq.queued", "lane": f"eq.{lane()}"},
                                  _failed(f"재투입 실패: {type(e).__name__}"))
                _release(jid, "requeue_failed")
                out["failed"].append(jid)
    print(f"reconcile: {json.dumps({k: len(v) for k, v in out.items()})}")
    try:   # 상태 정리 뒤에(방금 failed 로 바뀐 작업도 다음 sweep 에서 본다). 실패해도 위 정리는 유지(다음 10분에 다시)
        print(f"budget sweep: {json.dumps(supabase().rpc('lavcca_budget_sweep', {}), ensure_ascii=False)}")
    except Exception as e:
        print(f"budget sweep 실패: {type(e).__name__}")
        return out   # 정리 실패는 위 줄로 이미 알린다 — 같은 원인(DB 장애, 닫지 못한 예약)을 아래 점검이 또 알리지 않게
    try:   # 0025: 로그에 남지 않는 원장 불일치(PM 70차 5절). 문구는 알람 필터(LedgerCheck*·LedgerCheckFailed*)와 같아야 한다
        r = supabase().rpc("lavcca_ledger_check", {})
        if any(r.values()):
            print(f"원장 불일치: {json.dumps(r)}")
    except Exception as e:
        # 함수가 없음(404) = 0025 적용 전이거나 되돌린 뒤 — 고장이 아니라 알람을 울리지 않는 문구로 남긴다
        print("원장 점검 안 함: 0025 미적용" if getattr(e, "status", 0) == 404 else f"원장 점검 못 함: {type(e).__name__}")
    return out


REDRIVE_BATCH_MAX = 5


def redrive(event=None, context=None):
    """관리자 재처리(DLQ·실패 작업, 2026-12-15 PM 방향). 관리자가 원인을 확인한 failed 작업만, 승인 번호와 함께 직접 부른다.
    event = {"job_ids": [...], "approval": "<PM 승인 기록>", "dry_run": true(기본)}. 자동·무조건 재처리 없음.
    - 한 번에 REDRIVE_BATCH_MAX(5)건, 작업별 태스크 실행 횟수(bind) < REDRIVE_MAX_RUNS(기본 2)일 때만 → 비용 반복 상한
    - failed → queued 조건부 1회(동시 호출·다른 처리와 겹쳐도 한 번), 이전 오류는 error 에 남긴다(이력)
    - 새 실행은 dispatcher prepare_run 이 새 예약(예산 한도·중단·보류 재확인, 작업당 예약 5개 상한) — 예산을 넘으면 실행 안 함
    - submitted_at 을 지금으로(6시간 대기 한도를 새로 센다). DLQ 메시지는 지우지 않는다(원인 기록 — 관리자가 확인 후 비움)
    - R-D4(PM 2026-12-18): error 가 LLM_RESULT_UNKNOWN 인 작업(공급자 과금 여부 모름)은 "allow_unknown_result": true 를
      따로 주어야만 재처리한다 — 재처리는 분석 전체를 새로 과금한다"""
    event = event or {}
    ids, approval, dry = event.get("job_ids") or [], str(event.get("approval") or "").strip(), event.get("dry_run", True) is not False
    allow_unknown = event.get("allow_unknown_result") is True
    if not isinstance(ids, list) or not 0 < len(ids) <= REDRIVE_BATCH_MAX or not all(isinstance(j, str) and JOB_ID_RE.match(j) for j in ids):
        raise ValueError(f"job_ids: 1~{REDRIVE_BATCH_MAX}개의 작업 id")
    if not dry and not approval:
        raise ValueError("실제 재처리는 approval(PM 승인 기록)이 필요하다")
    max_runs = int(_env("REDRIVE_MAX_RUNS", "2"))
    out = {"dry_run": dry, "approval": approval, "jobs": []}
    for jid in ids:
        rows = supabase().select("jobs", {"id": f"eq.{jid}", "lane": f"eq.{lane()}", "select": "*"})
        job = rows[0] if rows else None
        runs = supabase().count("cost_ledger", {"job_id": f"eq.{jid}", "kind": "eq.bind"}) if job else 0
        if not job or job.get("status") != "failed":
            verdict = "skip: failed 아님" if job else "skip: 없음(또는 다른 lane)"
        elif runs >= max_runs:
            verdict = f"skip: 실행 {runs}회(상한 {max_runs})"
        elif str(job.get("error") or "").startswith(BILLING_UNKNOWN_PREFIXES) and not allow_unknown:
            verdict = "skip: 결과 불명확(과금 여부 모름) — 재처리는 새 과금, allow_unknown_result 필요"
        elif dry:
            verdict = "would_requeue"
        elif (bound := _try_bind_last_run(job)) is None:
            verdict = "skip: 앞 실행의 예약을 묶지 못함 — 잠시 뒤 다시"
        elif runs + bound >= max_runs:
            verdict = f"skip: 실행 {runs + bound}회(상한 {max_runs}, 유실됐던 묶음을 되살려 셈)"
        else:
            runs += bound
            note = f"관리자 재처리({approval[:60]}, 실행 {runs}회 뒤). 이전: {(job.get('error') or '')[:300]}"
            same = {"id": f"eq.{jid}", "status": "eq.failed", "lane": f"eq.{lane()}"}
            if not supabase().update("jobs", same, {"status": "queued", "error": note[:500], "finished_at": None,
                                                    "submitted_at": _utcnow().isoformat()}):
                verdict = "skip: 그 사이 상태 바뀜"
            else:
                try:
                    _client("sqs").send_message(QueueUrl=_env("QUEUE_URL"), MessageBody=jobmsg.build(
                        jid, job["input_key"], bool(job.get("include_copyright", True)), genre=job.get("risk_genre")))
                    verdict = "requeued"
                except Exception as e:
                    supabase().update("jobs", {"id": f"eq.{jid}", "status": "eq.queued", "lane": f"eq.{lane()}"},
                                      _failed(f"재처리 전송 실패: {type(e).__name__}. {note}"[:500]))
                    verdict = f"failed: 전송 실패 {type(e).__name__}"
        out["jobs"].append({"job_id": jid, "runs": runs, "verdict": verdict})
    print(f"redrive: {json.dumps(out, ensure_ascii=False)}")   # 감사 기록(CloudWatch)
    return out

