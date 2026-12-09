"""
api.py — 웹(Manus 프런트)이 부르는 작업 API. Lambda Function URL 또는 API Gateway HTTP API(payload 2.0).
초안이며 배포 전이다. 모든 요청은 Authorization: Bearer <Supabase access token> 필요.

  POST /jobs                {"file_name", "size_bytes", "include_copyright"?}
       → 일일 한도 확인과 jobs 행(uploading) 생성을 DB 함수 하나로(lavcca_create_job, 0005), S3 presigned POST(크기 제한 포함) 발급
  POST /jobs/{id}/submit    {"genre"?} 업로드 끝난 뒤 호출 → 객체 확인, 비용 예약 + jobs=queued(lavcca_budget_submit, 0011 — 한 트랜잭션), SQS 에 넣음.
                            genre = 사용자가 고른 리스크 라벨 장르("auto" 또는 "G01"~"G20", 없으면 엔진 기본값). jobs.risk_genre(0013)에도 적어
                            재투입 때 그대로 쓴다. 내부·sandbox submit 도 같은 본문을 받는다.
                            예산 거부: 402 BUDGET_EXCEEDED / 423 BUDGET_HOLD / 503 HALTED·BUDGET_UNAVAILABLE(상태 그대로, 큐에 안 넣음).
                            고객은 customer_beta 버킷(베타 전 $0)이라 지금은 402
  GET  /jobs/{id}/files     ok/partial 작업의 고객용 리포트(report.pdf·report.md) presigned GET 링크
                            폴더 = jobs.report_prefix(현재 시도가 최종 기록에서만 쓰는 ai-output/{id}/attempts/{attempt}/,
                            예전 작업은 ai-output/{id}/ 또는 null). 같은 폴더의 _internal/ 은 내부용이라 주지 않는다

상태 조회는 웹이 Supabase 에서 직접 jobs 를 읽는다(RLS: 자기 것만).

내부 팀원 API(/internal/v1/*, API GW 라우트 AuthorizationType=AWS_IAM — Supabase 토큰을 쓰지 않는다):
  GET  /internal/v1/me                 SigV4 서명자(AWS SSO 세션)를 internal_principals(0009)와 맞춰 본인 신원·권한을 돌려준다
  POST /internal/v1/jobs               작업 생성(lavcca_create_internal_job, 0010 — 1인 하루 3건) + presigned POST(키는 고객과 같은 uploads/{id}/)
  GET  /internal/v1/jobs               본인 작업 목록(최근 50). ?all=1 은 관리자(Lavcca-Admin 세션 + role admin)만 — 내부 작업 전체
  GET  /internal/v1/jobs/{id}          본인 작업 상태
  POST /internal/v1/jobs/{id}/submit   QUEUE_MAPPING_ENABLED 와 INTERNAL_SUBMIT_ENABLED 가 둘 다 "true" 일 때만(Phase 5 전 PM 승인 스위치).
                                       아니면 403 SUBMIT_DISABLED — DB·S3·큐를 건드리지 않는다
  GET  /internal/v1/jobs/{id}/files    본인 ok/partial 작업의 report.pdf·report.md·_internal/report.json presigned GET
  /internal/v1/sandbox/jobs[...]       Sandbox(Phase 3, 0012 lane=sandbox) — 위 jobs 경로와 같은 모양. 허용 팀원(sandbox_principals)만(아니면 403
                                       SANDBOX_NOT_ALLOWED), 저작권 검사 없음(true 는 400), 1인 하루 3건(공용과 따로). 업로드 키
                                       SANDBOX_UPLOAD_PREFIX(기본 internal/){팀원}/{id}/, 결과 SANDBOX_OUTPUT_PREFIX(기본 sandbox-output/){팀원}/{id}/.
                                       제출은 SANDBOX_SUBMIT_ENABLED="true" 일 때만 SANDBOX_QUEUE_URL 로(아니면 403 SUBMIT_DISABLED).
                                       공용 /internal/v1/jobs 경로는 lane=public 작업만, sandbox 경로는 lane=sandbox 작업만 본다
  GET  /internal/v1/budget             이번 달(KST) 본인 버킷 한도·사용·열린 예약(lavcca_budget_status, 0011). ?all=1 은 관리자만 — 전체 버킷
  모든 경로: 서명 신원 확인(internal_auth.py, 환경변수 INTERNAL_ACCOUNT_ID) → 소유권(owner_principal = 서명자). 남의 작업·고객 작업 = 404.
  위에 없는 경로·메서드는 인증 뒤 404 ROUTE_NOT_FOUND(인증 전에는 401·403 — 경로 존재를 알리지 않는다).

환경변수: UPLOAD_BUCKET(고객 업로드, 예 lavcca-dev-customer-uploads), UPLOAD_PREFIX(기본 uploads/),
          OUTPUT_BUCKET(결과, 예 lavcca-dev-datalake), OUTPUT_PREFIX(기본 ai-output/),
          QUEUE_URL, SUPABASE_SECRET_ARN(배포: Secrets Manager JSON) 또는 SUPABASE_URL·SUPABASE_ANON_KEY·SUPABASE_SERVICE_ROLE_KEY,
          DAILY_JOB_LIMIT(기본 5), MAX_UPLOAD_MB(기본 500)

계약(요청·응답·오류 코드, SQS 메시지): docs/AWS_BACKEND_CONTRACTS.md. 오류 본문은 {"error": 사람용 문장, "code": 기계용 코드}.
"""
import json
import os
import re
import uuid

import internal_auth
import jobmsg
from jobmsg import ATTEMPT_ID_RE
from supa import Supabase, SupabaseError, config as supa_config

# 확장자 → 업로드 Content-Type(presigned POST 조건과 제출 시 확인). 확장자 목록은 mvp_ver_1_9_3 CLI 와 같음
MIME = {".mp4": "video/mp4", ".mov": "video/quicktime", ".avi": "video/x-msvideo", ".mkv": "video/x-matroska",
        ".webm": "video/webm", ".m4a": "audio/mp4", ".mp3": "audio/mpeg", ".wav": "audio/wav"}
VIDEO_EXTS = set(MIME)
CUSTOMER_FILES = ("report.pdf", "report.md")   # worker.py 가 결과 폴더 바로 아래에 두는 고객용 파일
INTERNAL_FILES = CUSTOMER_FILES + ("_internal/report.json",)   # 팀원은 JSON 리포트도 받는다(전사·job_result 는 주지 않음)
JOB_PATH_RE = re.compile(r"^/jobs/([A-Za-z0-9_-]{1,64})/(submit|files)\Z")
INTERNAL_JOB_RE = re.compile(r"^/internal/v1/(sandbox/)?jobs/([A-Za-z0-9_-]{1,64})(/submit|/files)?\Z")
INTERNAL_JOB_FIELDS = "id,status,input_name,include_copyright,created_at,submitted_at,started_at,finished_at,error"
INTERNAL_FILE_FIELDS = "id,status,report_prefix,lane,owner_principal"   # 결과 폴더가 lane·팀원에 따라 다르다
INTERNAL_LIST_LIMIT = 50
UPLOAD_TTL = 15 * 60
DOWNLOAD_TTL = 10 * 60

_clients = {}


def _env(name, default=None):
    v = os.getenv(name, default)
    if v is None:
        raise RuntimeError(f"환경변수 {name} 없음")
    return v


def s3():
    if "s3" not in _clients:
        import boto3
        _clients["s3"] = boto3.client("s3")
    return _clients["s3"]


def sqs():
    if "sqs" not in _clients:
        import boto3
        _clients["sqs"] = boto3.client("sqs")
    return _clients["sqs"]


def iam():
    if "iam" not in _clients:
        import boto3
        _clients["iam"] = boto3.client("iam")
    return _clients["iam"]


def supabase():
    if "supa" not in _clients:
        c = supa_config()
        if not (c["SUPABASE_URL"] and c["SUPABASE_SERVICE_ROLE_KEY"] and c["SUPABASE_ANON_KEY"]):
            raise RuntimeError("Supabase 설정 없음(SUPABASE_SECRET_ARN 또는 환경변수)")
        _clients["supa"] = Supabase(c["SUPABASE_URL"], c["SUPABASE_SERVICE_ROLE_KEY"], c["SUPABASE_ANON_KEY"])
    return _clients["supa"]


def _resp(status, body):
    return {"statusCode": status, "headers": {"Content-Type": "application/json; charset=utf-8"},
            "body": json.dumps(body, ensure_ascii=False)}


def _err(status, code, message):
    return _resp(status, {"error": message, "code": code})


def safe_file_name(name: str) -> str | None:
    """경로·제어문자를 지운 파일명(한글 유지). 확장자가 영상/오디오가 아니면 None."""
    name = re.sub(r"[\x00-\x1f\x7f/\\]", "", str(name or "")).strip().lstrip(".")
    stem, ext = os.path.splitext(name)
    if ext.lower() not in VIDEO_EXTS or not stem:
        return None
    return stem[:150] + ext.lower()


def _max_bytes() -> int:
    return int(_env("MAX_UPLOAD_MB", "500")) * 1024 * 1024


def _owned_job(user_id, job_id):
    return _job_by_owner({"user_id": f"eq.{user_id}"}, job_id)


def _job_by_owner(owner: dict, job_id, select="id,status,input_key,include_copyright,report_prefix"):
    """owner = 고객 {"user_id": "eq.…"} 또는 내부 {"owner_principal": "eq.…"} — 소유자가 다르면 None(존재를 알리지 않음)."""
    rows = supabase().select("jobs", dict({"id": f"eq.{job_id}"}, **owner, select=select))
    return rows[0] if rows else None


def _upload_request(body):
    """(파일명, 크기, 저작권 검사 여부) 또는 오류 응답. 고객·내부 공통 검증."""
    name = safe_file_name(body.get("file_name"))
    if not name:
        return _err(400, "UNSUPPORTED_FILE", f"지원하지 않는 파일 형식. 허용: {sorted(VIDEO_EXTS)}")
    max_bytes = _max_bytes()
    size = body.get("size_bytes")
    if not isinstance(size, int) or isinstance(size, bool) or not 0 < size <= max_bytes:
        return _err(400, "INVALID_SIZE", f"size_bytes 는 1 ~ {max_bytes} 사이 정수")
    copyright_flag = body.get("include_copyright", True)
    if not isinstance(copyright_flag, bool):   # bool("false") 는 True — 문자열·숫자를 조용히 바꾸지 않는다
        return _err(400, "INVALID_OPTION", "include_copyright 는 true 또는 false")
    return name, size, copyright_flag


def _upload_created(job_id, key, name):
    """키(정확히 이 경로)·크기·Content-Type 을 S3 가 강제한다. 파일 내용 검사는 워커(ffprobe)가 한다."""
    mime = MIME[os.path.splitext(name)[1]]
    post = s3().generate_presigned_post(
        _env("UPLOAD_BUCKET"), key, Fields={"Content-Type": mime},
        Conditions=[["content-length-range", 1, _max_bytes()], {"Content-Type": mime}],
        ExpiresIn=UPLOAD_TTL)
    return _resp(201, {"job_id": job_id, "upload": post, "expires_in": UPLOAD_TTL})


def create_job(user, body):
    req = _upload_request(body)
    if not isinstance(req, tuple):
        return req
    name, _, copyright_flag = req
    limit = int(_env("DAILY_JOB_LIMIT", "5"))
    job_id = uuid.uuid4().hex
    key = f"{_env('UPLOAD_PREFIX', 'uploads/')}{job_id}/{name}"
    # 세기와 넣기를 사용자별 잠금 아래 한 트랜잭션으로 — 따로 부르면 동시 요청이 함께 한도를 넘는다(KST 자정 기준)
    created = supabase().rpc("lavcca_create_job", {"p_id": job_id, "p_user_id": user["id"], "p_input_key": key,
                                                   "p_input_name": name, "p_include_copyright": copyright_flag,
                                                   "p_daily_limit": limit})
    if created is False:
        return _err(429, "DAILY_LIMIT", f"오늘 분석 한도({limit}건)를 다 썼습니다.")
    if created is not True:
        raise SupabaseError("lavcca_create_job: 예상 밖 응답")
    return _upload_created(job_id, key, name)


def submit_job(user, job_id, body):
    return _submit(_owned_job(user["id"], job_id), job_id, {"p_principal": None, "p_user_id": user["id"]}, body=body)


# lavcca_budget_submit 거부 코드 → HTTP. 모르는 코드는 503(안전한 쪽 — 큐에 넣지 않는다)
BUDGET_DENY = {"ALREADY_SUBMITTED": (409, "이미 제출됨"), "JOB_NOT_FOUND": (404, "작업 없음"),
               "BUDGET_EXCEEDED": (402, "이번 달 분석 예산을 다 썼습니다."),
               "BUDGET_HOLD": (423, "분석 예산이 보류되어 있습니다(PM 확인 필요)."),
               "HALTED": (503, "분석이 일시 중단되어 있습니다."),
               "BUDGET_UNAVAILABLE": (503, "예산을 확인할 수 없어 제출하지 않았습니다.")}


def _submit(job, job_id, owner_args, queue_env="QUEUE_URL", body=None):
    if body is None:
        return _err(400, "INVALID_JSON", "JSON 본문 필요")
    genre = body.get("genre")
    if genre is not None and not (isinstance(genre, str) and jobmsg.GENRE_RE.match(genre)):
        return _err(400, "INVALID_GENRE", "genre 는 auto 또는 G01~G20")
    if not job:
        return _err(404, "JOB_NOT_FOUND", "작업 없음")
    if job["status"] != "uploading":
        return _err(409, "ALREADY_SUBMITTED", f"이미 제출됨(status={job['status']})")
    try:
        head = s3().head_object(Bucket=_env("UPLOAD_BUCKET"), Key=job["input_key"])
    except Exception:
        return _err(400, "UPLOAD_MISSING", "업로드된 파일이 없습니다.")
    # presigned POST 조건이 막지만, 조건 없이 올린 객체(콘솔·다른 경로)는 여기서 거른다
    size, ctype = head.get("ContentLength"), head.get("ContentType")
    if (not isinstance(size, int) or not 0 < size <= _max_bytes()
            or ctype != MIME.get(os.path.splitext(job["input_key"])[1])):
        return _err(400, "UPLOAD_MISMATCH", "업로드된 파일의 크기·형식이 요청과 다릅니다.")

    # 예약과 uploading→queued 를 DB 한 트랜잭션으로(0011). 동시에 두 번 눌러도 한 번만 예약·queued, 진 쪽은 아무것도 바꾸지 않는다
    try:
        res = supabase().rpc("lavcca_budget_submit", dict(owner_args, p_job_id=job_id, p_input_bytes=size))
    except Exception as e:   # 연결 실패·시간 초과·RPC 없음(0011 미적용) — 예산을 모르면 넣지 않는다
        print(f"예산 확인 실패: {type(e).__name__}")
        return _err(503, "BUDGET_UNAVAILABLE", BUDGET_DENY["BUDGET_UNAVAILABLE"][1])
    if not isinstance(res, dict) or res.get("ok") is not True:
        code = res.get("code") if isinstance(res, dict) else None
        code = code if code in BUDGET_DENY else "BUDGET_UNAVAILABLE"
        print(f"제출 거부: {job_id} {code}")
        return _err(BUDGET_DENY[code][0], code, BUDGET_DENY[code][1])
    try:
        # 장르는 예약·queued 를 이긴 이 요청만 쓴다(진 요청·거부된 요청은 행을 안 바꾼다) — 동시에 다른 장르로 눌러도 행 = 메시지.
        # 메시지보다 먼저 쓴다: dispatcher claim·reconcile 재투입은 행의 값을 쓴다. 안 골랐으면 null(이전 시도의 값이 남지 않게).
        # 쓰기에 실패하면 아래 되돌림(uploading·예약 해제) — 메시지를 보내지 않는다.
        supabase().update("jobs", {"id": f"eq.{job_id}", "status": "eq.queued"}, {"risk_genre": genre})
        sqs().send_message(QueueUrl=_env(queue_env), MessageBody=jobmsg.build(
            job_id, job["input_key"], job["include_copyright"], genre=genre))
    except Exception:
        # 장르를 못 썼거나 큐에 못 넣었으면 queued 로 남기지 않는다(아무도 안 가져가는 작업) — 되돌려 다시 제출할 수 있게.
        # 전송 결과가 불확실해도(메시지가 실제로 갔을 수 있음) 되돌림이 성공했다면 dispatcher 의 claim(queued→running)이 실패해 태스크가 뜨지 않는다.
        # 예약 해제는 되돌림이 이 요청에서 실제로 일어났을 때만. 이미 dispatcher 가 잡았으면(running) 되돌림 0행 → 해제하지 않는다
        if supabase().update("jobs", {"id": f"eq.{job_id}", "status": "eq.queued"}, {"status": "uploading"}):
            _release(job_id, "sqs_send_failed")
        raise
    return _resp(202, {"job_id": job_id, "status": "queued"})


def _release(job_id, reason):
    """열린 미묶음 예약 해제. 실패해도 오류를 키우지 않는다 — reconciler 의 sweep 이 고아 예약을 푼다(그동안은 예약액만큼 덜 쓸 수 있음, 안전한 쪽)."""
    try:
        r = supabase().rpc("lavcca_budget_release", {"p_job_id": job_id, "p_reason": reason})
        print(f"예약 해제: {job_id} {(r or {}).get('code') if isinstance(r, dict) else r}")
    except Exception as e:
        print(f"예약 해제 실패(sweep 이 처리): {job_id} {type(e).__name__}")


def _result_prefix(job) -> str:
    """공개된 결과 폴더(버킷 안 키 접두사). 이 작업의 폴더 또는 그 아래 시도 폴더만 — 아니면 링크를 만들지 않는다(500)."""
    base = (f"{_env('SANDBOX_OUTPUT_PREFIX', 'sandbox-output/')}{job['owner_principal']}/{job['id']}/" if job.get("lane") == "sandbox"
            else f"{_env('OUTPUT_PREFIX', 'ai-output/')}{job['id']}/")
    rp = job.get("report_prefix")
    if not rp:
        return base   # 0006 전 작업·로컬 실행
    scheme = f"s3://{_env('OUTPUT_BUCKET')}/"
    key = rp[len(scheme):] if rp.startswith(scheme) else None
    rest = key[len(base):] if key and key.startswith(base) else None
    if rest == "" or (rest and rest.startswith("attempts/") and rest.endswith("/")
                      and ATTEMPT_ID_RE.match(rest[len("attempts/"):-1])):
        return key
    raise RuntimeError("report_prefix 가 이 작업의 결과 폴더가 아님")


def job_files(user, job_id):
    return _files(_owned_job(user["id"], job_id), job_id, CUSTOMER_FILES)


def _files(job, job_id, names):
    if not job:
        return _err(404, "JOB_NOT_FOUND", "작업 없음")
    if job["status"] not in ("ok", "partial"):
        return _err(409, "RESULT_NOT_READY", f"아직 결과 없음(status={job['status']})")
    bucket, prefix = _env("OUTPUT_BUCKET"), _result_prefix(job)
    # 고객은 폴더 바로 아래만 본다(Delimiter). 내부는 _internal/report.json 도 정확한 이름으로만 고른다
    extra = {} if any("/" in n for n in names) else {"Delimiter": "/"}
    listed = s3().list_objects_v2(Bucket=bucket, Prefix=prefix, **extra)
    files = []
    for obj in listed.get("Contents", []):
        name = obj["Key"][len(prefix):]
        if name in names:
            files.append({"name": name, "bytes": obj.get("Size"), "url": s3().generate_presigned_url(
                "get_object", Params={"Bucket": bucket, "Key": obj["Key"]}, ExpiresIn=DOWNLOAD_TTL)})
    return _resp(200, {"job_id": job_id, "status": job["status"], "files": files,
                       "expires_in": DOWNLOAD_TTL})


def handler(event, context=None):
    """예상 못 한 오류도 계약 형식으로 답한다(본문에 내부 정보 없음, 로그에는 예외 종류만)."""
    try:
        return _route(event)
    except SupabaseError as e:
        print(f"Supabase 오류: {e}")
        return _err(503, "UPSTREAM_UNAVAILABLE", "잠시 후 다시 시도해 주세요.")
    except Exception as e:
        print(f"처리 실패: {type(e).__name__}")
        return _err(500, "INTERNAL", "서버 오류")


def _internal_route(event, method, path):
    """/internal/* 는 AWS_IAM 문맥만 본다 — Authorization 헤더(SigV4·Bearer 무엇이든)·본문의 사용자 정보는 신원에 쓰지 않는다."""
    try:
        who = internal_auth.resolve(event, os.getenv("INTERNAL_ACCOUNT_ID", ""), internal_auth.supabase_lookup(supabase()),
                                    get_role=lambda name: iam().get_role(RoleName=name)["Role"])
    except internal_auth.AuthError as e:
        print(f"internal 거부: {e.code} {method} {path}")
        return _err(e.status, e.code, e.message)
    print(f"internal: {who.principal_id} {method} {path}")
    lane = "sandbox" if path.startswith("/internal/v1/sandbox/") else "public"   # 경로가 정하는 lane 의 작업만 보이고 바뀐다
    owner = {"owner_principal": f"eq.{who.principal_id}", "lane": f"eq.{lane}"}
    jobs_path = "/internal/v1/sandbox/jobs" if lane == "sandbox" else "/internal/v1/jobs"
    if method == "GET" and path == "/internal/v1/me":
        return _resp(200, {"principal_id": who.principal_id, "sso_username": who.sso_username,
                           "permission_set": who.permission_set, "role": "admin" if who.is_admin else "member"})
    if path == jobs_path and method == "POST":
        body = _json_body(event)
        return _err(400, "INVALID_JSON", "JSON 본문 필요") if body is None else internal_create_job(who, body, lane)
    if path == jobs_path and method == "GET":
        return internal_list_jobs(who, event.get("queryStringParameters") or {}, lane)
    m = INTERNAL_JOB_RE.match(path)
    if m and method == "GET" and m.group(3) is None:
        job = _job_by_owner(owner, m.group(2), INTERNAL_JOB_FIELDS)
        return _resp(200, _job_view(job)) if job else _err(404, "JOB_NOT_FOUND", "작업 없음")
    if m and method == "POST" and m.group(3) == "/submit":
        if not (sandbox_submit_enabled() if lane == "sandbox" else internal_submit_enabled()):   # 먼저 막는다 — 조회·상태 변경·큐 전송 전
            return _err(403, "SUBMIT_DISABLED", "지금은 내부 분석 제출이 꺼져 있습니다(PM 승인 필요).")
        return _submit(_job_by_owner(owner, m.group(2)), m.group(2), {"p_principal": who.principal_id, "p_user_id": None},
                       "SANDBOX_QUEUE_URL" if lane == "sandbox" else "QUEUE_URL", _json_body(event))
    if m and method == "GET" and m.group(3) == "/files":
        return _files(_job_by_owner(owner, m.group(2), INTERNAL_FILE_FIELDS), m.group(2), INTERNAL_FILES)
    if path == "/internal/v1/budget" and method == "GET":
        return internal_budget(who, event.get("queryStringParameters") or {})
    return _err(404, "ROUTE_NOT_FOUND", "없는 경로")


def internal_budget(who, query):
    """본인 버킷(관리자 ?all=1 은 전체). 금액은 DB(0011)가 계산한 값 그대로."""
    if query.get("all") is not None and not who.is_admin:
        return _err(403, "ADMIN_REQUIRED", "관리자만 전체 예산을 볼 수 있습니다.")
    try:
        st = supabase().rpc("lavcca_budget_status", {"p_principal": None if query.get("all") is not None else who.principal_id})
    except Exception as e:
        print(f"예산 조회 실패: {type(e).__name__}")
        return _err(503, "BUDGET_UNAVAILABLE", "예산을 확인할 수 없습니다.")
    if not isinstance(st, dict):
        return _err(503, "BUDGET_UNAVAILABLE", "예산을 확인할 수 없습니다.")
    return _resp(200, st)


def internal_submit_enabled() -> bool:
    """큐 매핑이 켜져 있고(스택 파라미터 QueueMappingEnabled) PM 이 내부 제출을 켰을 때만(InternalSubmitEnabled). 둘 다 기본 false."""
    return os.getenv("QUEUE_MAPPING_ENABLED") == "true" and os.getenv("INTERNAL_SUBMIT_ENABLED") == "true"


def sandbox_submit_enabled() -> bool:
    """Sandbox 큐(별도 스택)로의 제출. 기본 false — PM 승인(P3-5 이후)으로만 켠다."""
    return os.getenv("SANDBOX_SUBMIT_ENABLED") == "true"


def internal_create_job(who, body, lane="public"):
    req = _upload_request(body)
    if not isinstance(req, tuple):
        return req
    name, _, copyright_flag = req
    job_id = uuid.uuid4().hex
    if lane == "sandbox":
        return _sandbox_create_job(who, job_id, name, copyright_flag)
    key = f"{_env('UPLOAD_PREFIX', 'uploads/')}{job_id}/{name}"   # 고객과 같은 접두사(dispatcher·워커 검사 그대로), 소유권은 DB
    created = supabase().rpc("lavcca_create_internal_job", {"p_id": job_id, "p_principal": who.principal_id,
                                                            "p_input_key": key, "p_input_name": name,
                                                            "p_include_copyright": copyright_flag})
    if created is False:
        return _err(429, "DAILY_LIMIT", "오늘 내부 분석 한도(1인 3건)를 다 썼습니다.")
    if created is not True:
        raise SupabaseError("lavcca_create_internal_job: 예상 밖 응답")
    return _upload_created(job_id, key, name)


def _sandbox_create_job(who, job_id, name, copyright_flag):
    if copyright_flag:   # 기본값 true 를 조용히 끄지 않는다 — Sandbox 는 저작권 검사(외부 유료 API)를 하지 않는다
        return _err(400, "INVALID_OPTION", "Sandbox 작업은 include_copyright 를 false 로 보내야 합니다.")
    # 팀원별 폴더: Sandbox 태스크 역할은 자기 팀원 접두사만 읽는다(스택). 소유권·허용 목록·한도는 DB 한 함수
    key = f"{_env('SANDBOX_UPLOAD_PREFIX', 'internal/')}{who.principal_id}/{job_id}/{name}"
    try:
        created = supabase().rpc("lavcca_create_sandbox_job", {"p_id": job_id, "p_principal": who.principal_id,
                                                               "p_input_key": key, "p_input_name": name})
    except SupabaseError as e:
        if e.status == 403:   # 42501: sandbox_principals 에 없는(또는 꺼진) 팀원
            return _err(403, "SANDBOX_NOT_ALLOWED", "Sandbox 사용이 허용된 팀원이 아닙니다.")
        raise
    if created is False:
        return _err(429, "DAILY_LIMIT", "오늘 Sandbox 분석 한도(1인 3건)를 다 썼습니다.")
    if created is not True:
        raise SupabaseError("lavcca_create_sandbox_job: 예상 밖 응답")
    return _upload_created(job_id, key, name)


def internal_list_jobs(who, query, lane="public"):
    params = {"select": INTERNAL_JOB_FIELDS, "order": "created_at.desc", "limit": str(INTERNAL_LIST_LIMIT), "lane": f"eq.{lane}"}
    if query.get("all") is not None:
        if not who.is_admin:
            return _err(403, "ADMIN_REQUIRED", "관리자만 전체 목록을 볼 수 있습니다.")
        params.update(owner_principal="not.is.null", select=INTERNAL_JOB_FIELDS + ",owner_principal")   # 고객 작업은 넣지 않는다
    else:
        params["owner_principal"] = f"eq.{who.principal_id}"
    with_owner = "owner_principal" in params["select"]
    return _resp(200, {"jobs": [_job_view(j, with_owner) for j in supabase().select("jobs", params)]})


def _job_view(job, with_owner=False):
    """응답에 넣는 칸은 여기서 정한다(조회 결과에 다른 칸이 와도 내보내지 않는다). 소유자는 관리자 전체 목록에만."""
    v = dict({"job_id": job["id"]}, **{k: job.get(k) for k in INTERNAL_JOB_FIELDS.split(",") if k != "id"})
    if with_owner:
        v["owner_principal"] = job.get("owner_principal")
    return v


def _json_body(event):
    """JSON 객체 본문(dict) 또는 None(형식 오류). 객체가 아닌 JSON 은 빈 dict — 필드 검증이 거른다."""
    try:
        raw = event.get("body") or "{}"
        if event.get("isBase64Encoded"):
            import base64
            raw = base64.b64decode(raw).decode("utf-8")
        body = json.loads(raw)
    except ValueError:
        return None
    return body if isinstance(body, dict) else {}


def _route(event):
    http = (event.get("requestContext") or {}).get("http") or {}
    method, path = http.get("method", ""), event.get("rawPath", "")
    if path == "/internal" or path.startswith("/internal/"):
        return _internal_route(event, method, path)
    auth = (event.get("headers") or {}).get("authorization", "")
    token = auth[7:] if auth.lower().startswith("bearer ") else ""
    try:
        user = supabase().get_user(token)
    except Exception as e:   # 인증 서버 장애·연결 실패는 로그인 실패(401)와 구분한다
        print(f"인증 확인 실패: {type(e).__name__}")
        return _err(503, "AUTH_UNAVAILABLE", "로그인 확인을 잠시 할 수 없습니다.")
    if not user:
        return _err(401, "UNAUTHENTICATED", "로그인이 필요합니다.")

    if method == "POST" and path == "/jobs":
        body = _json_body(event)
        return _err(400, "INVALID_JSON", "JSON 본문 필요") if body is None else create_job(user, body)
    m = JOB_PATH_RE.match(path)
    if m and method == "POST" and m.group(2) == "submit":
        return submit_job(user, m.group(1), _json_body(event))
    if m and method == "GET" and m.group(2) == "files":
        return job_files(user, m.group(1))
    return _err(404, "ROUTE_NOT_FOUND", "없는 경로")
