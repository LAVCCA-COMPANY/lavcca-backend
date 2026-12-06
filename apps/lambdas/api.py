"""
api.py — 웹(Manus 프런트)이 부르는 작업 API. Lambda Function URL 또는 API Gateway HTTP API(payload 2.0).
초안이며 배포 전이다. 모든 요청은 Authorization: Bearer <Supabase access token> 필요.

  POST /jobs                {"file_name", "size_bytes", "include_copyright"?}
       → 일일 한도 확인과 jobs 행(uploading) 생성을 DB 함수 하나로(lavcca_create_job, 0005), S3 presigned POST(크기 제한 포함) 발급
  POST /jobs/{id}/submit    업로드 끝난 뒤 호출 → 객체 확인, jobs=queued, SQS 에 넣음
  GET  /jobs/{id}/files     ok/partial 작업의 고객용 리포트(report.pdf·report.md) presigned GET 링크
                            폴더 = jobs.report_prefix(현재 시도가 최종 기록에서만 쓰는 ai-output/{id}/attempts/{attempt}/,
                            예전 작업은 ai-output/{id}/ 또는 null). 같은 폴더의 _internal/ 은 내부용이라 주지 않는다

상태 조회는 웹이 Supabase 에서 직접 jobs 를 읽는다(RLS: 자기 것만).

내부 팀원 API(/internal/v1/*, API GW 라우트 AuthorizationType=AWS_IAM — Supabase 토큰을 쓰지 않는다):
  GET  /internal/v1/me      SigV4 서명자(AWS SSO 세션)를 internal_principals(0009)와 맞춰 본인 신원·권한을 돌려준다
  신원 확인은 internal_auth.py. 환경변수 INTERNAL_ACCOUNT_ID(배포: AWS::AccountId).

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
JOB_PATH_RE = re.compile(r"^/jobs/([A-Za-z0-9_-]{1,64})/(submit|files)\Z")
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
    rows = supabase().select("jobs", {"id": f"eq.{job_id}", "user_id": f"eq.{user_id}",
                                      "select": "id,status,input_key,include_copyright,report_prefix"})
    return rows[0] if rows else None


def create_job(user, body):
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
    # 키(정확히 이 경로)·크기·Content-Type 을 S3 가 강제한다. 파일 내용 검사는 워커(ffprobe)가 한다
    mime = MIME[os.path.splitext(name)[1]]
    post = s3().generate_presigned_post(
        _env("UPLOAD_BUCKET"), key, Fields={"Content-Type": mime},
        Conditions=[["content-length-range", 1, max_bytes], {"Content-Type": mime}],
        ExpiresIn=UPLOAD_TTL)
    return _resp(201, {"job_id": job_id, "upload": post, "expires_in": UPLOAD_TTL})


def submit_job(user, job_id):
    job = _owned_job(user["id"], job_id)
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

    # status 조건부 갱신 — 동시에 두 번 눌러도 큐에는 한 번만 들어간다
    changed = supabase().update("jobs", {"id": f"eq.{job_id}", "status": "eq.uploading"},
                                {"status": "queued", "input_bytes": size})
    if not changed:
        return _err(409, "ALREADY_SUBMITTED", "이미 제출됨")
    try:
        sqs().send_message(QueueUrl=_env("QUEUE_URL"), MessageBody=jobmsg.build(
            job_id, job["input_key"], job["include_copyright"]))
    except Exception:
        # 큐에 못 넣었으면 queued 로 남기지 않는다(아무도 안 가져가는 작업) — 되돌려 다시 제출할 수 있게
        supabase().update("jobs", {"id": f"eq.{job_id}", "status": "eq.queued"}, {"status": "uploading"})
        raise
    return _resp(202, {"job_id": job_id, "status": "queued"})


def _result_prefix(job) -> str:
    """공개된 결과 폴더(버킷 안 키 접두사). 이 작업의 폴더 또는 그 아래 시도 폴더만 — 아니면 링크를 만들지 않는다(500)."""
    base = f"{_env('OUTPUT_PREFIX', 'ai-output/')}{job['id']}/"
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
    job = _owned_job(user["id"], job_id)
    if not job:
        return _err(404, "JOB_NOT_FOUND", "작업 없음")
    if job["status"] not in ("ok", "partial"):
        return _err(409, "RESULT_NOT_READY", f"아직 결과 없음(status={job['status']})")
    bucket, prefix = _env("OUTPUT_BUCKET"), _result_prefix(job)
    listed = s3().list_objects_v2(Bucket=bucket, Prefix=prefix, Delimiter="/")
    files = []
    for obj in listed.get("Contents", []):
        name = obj["Key"][len(prefix):]
        if name in CUSTOMER_FILES:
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
    if method == "GET" and path == "/internal/v1/me":
        print(f"internal: {who.principal_id} {method} {path}")
        return _resp(200, {"principal_id": who.principal_id, "sso_username": who.sso_username,
                           "permission_set": who.permission_set, "role": "admin" if who.is_admin else "member"})
    return _err(404, "ROUTE_NOT_FOUND", "없는 경로")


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
        try:
            raw = event.get("body") or "{}"
            if event.get("isBase64Encoded"):
                import base64
                raw = base64.b64decode(raw).decode("utf-8")
            body = json.loads(raw)
        except ValueError:
            return _err(400, "INVALID_JSON", "JSON 본문 필요")
        return create_job(user, body if isinstance(body, dict) else {})
    m = JOB_PATH_RE.match(path)
    if m and method == "POST" and m.group(2) == "submit":
        return submit_job(user, m.group(1))
    if m and method == "GET" and m.group(2) == "files":
        return job_files(user, m.group(1))
    return _err(404, "ROUTE_NOT_FOUND", "없는 경로")
