"""
api.py — 웹(Manus 프런트)이 부르는 작업 API. Lambda Function URL 또는 API Gateway HTTP API(payload 2.0).
초안이며 배포 전이다. 모든 요청은 Authorization: Bearer <Supabase access token> 필요.

  POST /jobs                {"file_name", "size_bytes", "include_copyright"?}
       → 일일 한도 확인과 jobs 행(uploading) 생성을 DB 함수 하나로(lavcca_create_job, 0005), S3 presigned POST(크기 제한 포함) 발급
       헤더 Idempotency-Key(선택, 0020 + CREATE_IDEMPOTENCY_ENABLED="true" 일 때만): 같은 사용자·같은 키·같은 내용 재요청은 한도를
       쓰지 않고 처음 작업을 200 으로 다시 알린다(uploading 이면 새 업로드 양식, 그 뒤 상태면 양식 없이 display_status).
       같은 키에 다른 내용 409 IDEMPOTENCY_KEY_REUSED, 형식 오류 400 INVALID_IDEMPOTENCY_KEY
  POST /jobs/{id}/submit    {"genre"?} 업로드 끝난 뒤 호출 → 객체 확인, 비용 예약 + jobs=queued(lavcca_budget_submit, 0011 — 한 트랜잭션), SQS 에 넣음.
                            genre = 사용자가 고른 리스크 라벨 장르("auto" 또는 "G01"~"G20", 없으면 엔진 기본값). jobs.risk_genre(0013)에도 적어
                            재투입 때 그대로 쓴다. 내부·sandbox submit 도 같은 본문을 받는다.
                            예산 거부: 402 BUDGET_EXCEEDED / 423 BUDGET_HOLD / 503 HALTED·BUDGET_UNAVAILABLE(상태 그대로, 큐에 안 넣음).
                            고객은 customer_beta 버킷(베타 전 $0)이라 지금은 402
  GET  /jobs/{id}           작업 객체(계약 r3.4 §2-1): status·display_status·시각·risk_model(항상 null, ai#49)·error(§5 주 오류, 원문 아님)
  GET  /jobs/{id}/result    lavcca.result/v2(계약 r3.4 §3) — 요청 시점에 _internal/report.json·job_result.json 을 변환(customer_result.py).
                            ok·partial·failed·retry_later(고객에겐 최종 실패) 에서 200, 그 외 409 RESULT_NOT_READY, risk-labels v2.3.9 미만 409 LEGACY_RESULT,
                            계약 규칙이 없는 엔진 출력(미검증 버전·화면 히트·손상된 형식 등)은 500 INTERNAL(로그에 사유)
  GET  /jobs/{id}/files     고객 파일 없음(PM A2: 엔진 원본 리포트를 고객에게 주지 않는다) — ok/partial 이면 files=[]
                            폴더 = jobs.report_prefix(현재 시도가 최종 기록에서만 쓰는 ai-output/{id}/attempts/{attempt}/,
                            예전 작업은 ai-output/{id}/ 또는 null). 같은 폴더의 _internal/ 은 내부용이라 주지 않는다
  GET  /me                  베타 권한과 오늘 사용량(PM 58차 마이페이지). 베타 승인 전 사용자도 200(beta_allowed false, usage null)
  그 밖의 모든 고객 경로: 로그인 + app_metadata.lavcca_beta=true(아니면 403 BETA_NOT_ALLOWED).

상태 조회는 GET /jobs/{id}. Supabase 직접 조회는 0017 적용 뒤 고객 허용 열만(RLS: 자기 것만).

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
import base64
import hashlib
import json
import os
import re
import unicodedata
import uuid
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timedelta, timezone

import customer_result
import internal_auth
import jobmsg
from jobmsg import ATTEMPT_ID_RE
from supa import Supabase, SupabaseError, config as supa_config

# 확장자 → 업로드 Content-Type(presigned POST 조건과 제출 시 확인). 확장자 목록은 mvp_ver_1_9_3 CLI 와 같음
MIME = {".mp4": "video/mp4", ".mov": "video/quicktime", ".avi": "video/x-msvideo", ".mkv": "video/x-matroska",
        ".webm": "video/webm", ".m4a": "audio/mp4", ".mp3": "audio/mpeg", ".wav": "audio/wav"}
VIDEO_EXTS = set(MIME)
AUDIO_EXTS = {e for e, m in MIME.items() if m.startswith("audio/")}
CUSTOMER_EXTS = VIDEO_EXTS - AUDIO_EXTS   # 고객은 베타에서 소리 파일을 받지 않는다(PM 154·155차). 영상 안의 소리 유무와는 다른 조건이다. 내부·Sandbox 는 VIDEO_EXTS 그대로
# 고객은 엔진 원본 리포트(report.pdf·md — 내부 점수·근거 포함)를 받지 않는다(PM A2, 계약 r3.4). 결과는 GET /jobs/{id}/result
CUSTOMER_FILES = ()
INTERNAL_FILES = ("report.pdf", "report.md", "_internal/report.json")   # 팀원은 JSON 리포트도 받는다(전사·job_result 는 주지 않음)
JOB_PATH_RE = re.compile(r"^/jobs/([A-Za-z0-9_-]{1,64})(?:/(submit|files|cancel|result))?\Z")
CUSTOMER_JOB_FIELDS = "id,status,input_name,include_copyright,created_at,submitted_at,started_at,finished_at,error,report_prefix,input_bytes"
DISPLAY_STATUS = {"uploading": "waiting_upload", "queued": "queued", "running": "analyzing", "ok": "done",
                  "partial": "done_partial", "failed": "failed", "retry_later": "failed",
                  "canceled": "canceled"}   # 계약 r3.4 §2-1 + canceled(M3, PM 2026-12-21)
INTERNAL_JOB_RE = re.compile(r"^/internal/v1/(sandbox/)?jobs/([A-Za-z0-9_-]{1,64})(/submit|/files|/cancel)?\Z")
INTERNAL_JOB_FIELDS = "id,status,input_name,include_copyright,created_at,submitted_at,started_at,finished_at,error"
INTERNAL_FILE_FIELDS = "id,status,report_prefix,lane,owner_principal"   # 결과 폴더가 lane·팀원에 따라 다르다
INTERNAL_LIST_LIMIT = 50
UPLOAD_TTL = 15 * 60
IDEMPOTENCY_KEY_RE = re.compile(r"[A-Za-z0-9_-]{8,64}\Z")   # 0020 jobs_idempotency_key_format 과 같은 규칙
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
    # NFC: macOS 는 한글 파일명을 NFD(자모 분해)로 보낸다 — ECS RunTask 가 NFC 아닌 command override 를 거부(INCIDENT 10-21).
    # 키·input_name·presigned POST 가 모두 이 이름에서 나오므로 여기 한 곳에서 맞춘다
    name = re.sub(r"[\x00-\x1f\x7f/\\]", "", unicodedata.normalize("NFC", str(name or ""))).strip().lstrip(".")
    stem, ext = os.path.splitext(name)
    if ext.lower() not in VIDEO_EXTS or not stem:
        return None
    return stem[:150] + ext.lower()


def _neutral(name: str) -> str:
    """저장 경로에 쓸 이름: 형식(확장자)만 남긴다."""
    return "video" + os.path.splitext(name)[1]


def _max_bytes() -> int:
    return int(_env("MAX_UPLOAD_MB", "500")) * 1024 * 1024


MP4_FAMILY = {".mp4", ".mov", ".m4a"}   # ISO BMFF: mvhd 에 전체 길이가 있다
VIDEO_TOLERANCE_SEC = 1                   # worker.VIDEO_TOLERANCE_SEC 와 같은 허용(인코더 패딩)


def _range(key: str, start: int, n: int) -> bytes:
    return s3().get_object(Bucket=_env("UPLOAD_BUCKET"), Key=key, Range=f"bytes={start}-{start + n - 1}")["Body"].read()


def probe_duration(key: str, size: int) -> float | None:
    """업로드된 파일 자체의 길이(초, 4g). 클라이언트가 신고한 값은 쓰지 않는다. 못 읽으면 None → 워커 ffprobe 가 다시 잰다.
    shortcut: MP4·MOV·M4A 만 읽는다(최상위 상자 헤더 몇 번 + moov 앞 4 KB). mkv·webm·avi·mp3·wav 는 워커 몫 — 업로드 비중이 크면 추가."""
    if os.path.splitext(key)[1] not in MP4_FAMILY:
        return None
    pos = 0
    for _ in range(16):   # ftyp·free·mdat·moov 정도. 상자가 이보다 많으면 포기(워커가 잰다)
        if pos + 8 > size:
            return None
        h = _range(key, pos, 16)
        n, kind, hdr = int.from_bytes(h[:4], "big"), h[4:8], 8
        if n == 1:
            n, hdr = int.from_bytes(h[8:16], "big"), 16
        elif n == 0:
            n = size - pos
        if n < hdr:
            return None
        if kind == b"moov":
            return _mvhd_seconds(_range(key, pos + hdr, min(n - hdr, 4096)))
        pos += n
    return None


def _mvhd_seconds(b: bytes) -> float | None:
    i = 0
    while i + 8 <= len(b):
        n, kind = int.from_bytes(b[i:i + 4], "big"), b[i + 4:i + 8]
        if kind == b"mvhd":
            v1 = b[i + 8:i + 9] == b"\x01"
            ts = int.from_bytes(b[i + 28:i + 32] if v1 else b[i + 20:i + 24], "big")
            raw = b[i + 32:i + 40] if v1 else b[i + 24:i + 28]
            if len(raw) < (8 if v1 else 4) or not ts or raw == b"\xff" * len(raw):   # 잘림·0·길이 모름
                return None
            return int.from_bytes(raw, "big") / ts
        if n < 8:
            return None
        i += n
    return None


def _owned_job(user_id, job_id):
    return _job_by_owner({"user_id": f"eq.{user_id}"}, job_id)


def _job_by_owner(owner: dict, job_id, select="id,status,input_key,include_copyright,report_prefix"):
    """owner = 고객 {"user_id": "eq.…"} 또는 내부 {"owner_principal": "eq.…"} — 소유자가 다르면 None(존재를 알리지 않음)."""
    rows = supabase().select("jobs", dict({"id": f"eq.{job_id}"}, **owner, select=select))
    return rows[0] if rows else None


def _copyright_blocked():
    """베타에서 고객 저작권 검사를 막는다(PM13000). 정식 때 환경변수를 켠다 — 없거나 다른 값이면 막힘. 내부·Sandbox 경로는 쓰지 않는다."""
    if os.getenv("CUSTOMER_COPYRIGHT_ENABLED") == "true":
        return None
    return _err(400, "INVALID_OPTION", "저작권 검사는 베타에서 제공하지 않습니다. 저작권 검사를 끄고 다시 업로드해 주세요.")


def _upload_request(body, exts=VIDEO_EXTS, copyright_default=True):
    """(파일명, 크기, 저작권 검사 여부) 또는 오류 응답. 고객·내부 공통 검증. exts = 그 경로가 받는 확장자."""
    name = safe_file_name(body.get("file_name"))
    if not name or os.path.splitext(name)[1] not in exts:
        return _err(400, "UNSUPPORTED_FILE", f"지원하지 않는 파일 형식. 허용: {sorted(exts)}")
    max_bytes = _max_bytes()
    size = body.get("size_bytes")
    if not isinstance(size, int) or isinstance(size, bool) or not 0 < size <= max_bytes:
        return _err(400, "INVALID_SIZE", f"size_bytes 는 1 ~ {max_bytes} 사이 정수")
    copyright_flag = body.get("include_copyright", copyright_default)
    if not isinstance(copyright_flag, bool):   # bool("false") 는 True — 문자열·숫자를 조용히 바꾸지 않는다
        return _err(400, "INVALID_OPTION", "include_copyright 는 true 또는 false")
    return name, size, copyright_flag


def _upload_created(job_id, key, name, status=201, **extra):
    """키(정확히 이 경로)·크기·Content-Type 을 S3 가 강제한다. 파일 내용 검사는 워커(ffprobe)가 한다."""
    mime = MIME[os.path.splitext(name)[1]]
    post = s3().generate_presigned_post(
        _env("UPLOAD_BUCKET"), key, Fields={"Content-Type": mime},
        Conditions=[["content-length-range", 1, _max_bytes()], {"Content-Type": mime}],
        ExpiresIn=UPLOAD_TTL)
    return _resp(status, {"job_id": job_id, "upload": post, "expires_in": UPLOAD_TTL, **extra})


def _unconvertible_recent(user_id) -> list:
    """S-6(PM 2026-12-21 5차): 끝났지만 고객 결과로 변환할 수 없는 작업(고객에겐 실패로 보인다)의 id — 한도 면제 후보.
    DB 상태를 바꾸지 않으려고 만들 때마다 다시 판정한다. 본인·오늘·ok/partial 인지는 0019 함수가 다시 거른다.
    이전 결과 형식(LEGACY)은 끝난 분석이라 넣지 않는다. 저작권 검사만 시스템 원인으로 못 끝냈거나(PM 70차 3절)
    공급자 응답을 잃은 부분 분석도 넣는다(PM 71차 3절). 시스템 원인으로 유효한 A·B 판정이 하나도 없는 부분 분석도 넣는다(PM 83·86차).
    저작권만 못 끝낸 작업은 유효한 A·B 판정이 하나라도 있으면 넣지 않는다(PM 92차).
    L-5(PM 6차): 결과 원본이 영구히 없거나(S3 NoSuchKey) 깨진 것은 넣는다. 일시 조회 실패(권한·시간 초과·5xx)는 넣지 않는다."""
    since = (datetime.now(timezone.utc) - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")   # KST 오늘은 길어야 24시간 전부터
    rows = supabase().select("jobs", {"user_id": f"eq.{user_id}", "status": "in.(ok,partial)", "created_at": f"gte.{since}",
                                      "select": CUSTOMER_JOB_FIELDS, "order": "created_at.desc", "limit": "10"})
    out = []
    for job in rows:
        try:
            report, jr = _load_internal(job)
        except Exception as e:
            if _original_lost(e):
                out.append(job["id"])
            else:
                print(f"면제 판정: 결과 원본을 읽지 못함(일시 장애일 수 있음) {job.get('id')} {type(e).__name__}")
            continue
        try:
            result = customer_result.build(job, report, jr)
            if customer_result.system_partial(job, result, jr, report) or customer_result.no_valid_judgment(job, result, report):
                out.append(job["id"])
                if customer_result.quota_unclear(report):
                    print(f"한도 확인 필요: 추가 판정이 이유를 모르는 실패로 끝나 차감하지 않음 {job['id']}")
        except customer_result.LegacyResult:
            pass
        except Exception:
            out.append(job["id"])
    return out


def create_job(user, body, idem_key=None):
    req = _upload_request(body, CUSTOMER_EXTS, copyright_default=False)   # 값이 없으면 끔 — 고객이 고르지 않은 유료 검사를 켜지 않는다
    if not isinstance(req, tuple):
        return req
    name, size, copyright_flag = req
    if copyright_flag and (blocked := _copyright_blocked()):
        return blocked
    # 요청 키(PM 2026-12-22): 0020 적용 뒤 CREATE_IDEMPOTENCY_ENABLED="true" 일 때만. 꺼져 있거나 키가 없으면 지금 그대로
    keyed = os.getenv("CREATE_IDEMPOTENCY_ENABLED") == "true" and idem_key is not None
    if keyed and not IDEMPOTENCY_KEY_RE.match(idem_key):
        return _err(400, "INVALID_IDEMPOTENCY_KEY", "요청을 확인할 수 없습니다. 접수 상태를 확인해 주세요.")   # PM 10차 문구 — 헤더명·키 규격은 개발자 계약에만
    limit = int(_env("DAILY_JOB_LIMIT", "5"))
    job_id = uuid.uuid4().hex
    # 원래 파일 이름은 input_name 에만 둔다 — 경로에 넣으면 워커 로그·결과 경로·S3 감사 기록(180일)에도 남아 삭제할 수 없다(PM 148차)
    key = f"{_env('UPLOAD_PREFIX', 'uploads/')}{job_id}/{_neutral(name)}"
    # 세기와 넣기를 사용자별 잠금 아래 한 트랜잭션으로 — 따로 부르면 동시 요청이 함께 한도를 넘는다(KST 자정 기준)
    args = {"p_id": job_id, "p_user_id": user["id"], "p_input_key": key, "p_input_name": name,
            "p_include_copyright": copyright_flag, "p_daily_limit": limit}
    fn = "lavcca_create_job"
    # S-6(PM 2026-12-21): 서버 기록으로 확인되는 시스템 귀책 실패만 하루 N건까지 한도에서 뺀다. 0019 적용 뒤에만 켠다(없으면 지금 함수 그대로)
    exempt = customer_result.fault_exempt_max()   # 고객 문구(L-4)와 같은 값
    if os.getenv("DAILY_FAULT_EXEMPT_MAX", "") and not exempt:
        print(f"DAILY_FAULT_EXEMPT_MAX 는 1~3(PM: 하루 최대 3건): {os.getenv('DAILY_FAULT_EXEMPT_MAX', '')[:20]!r} — 면제 없이 기존 한도로 처리")   # 설정 오류로 작업 생성을 막지 않는다
    if exempt:
        fn, args = "lavcca_create_job_v2", dict(args, p_exempt_max=exempt,
                                                p_system_fault=list(customer_result.SYSTEM_FAULT_PREFIXES), p_unconvertible=[])
    if keyed:   # 정규화한 입력(검증 뒤 값)의 지문 — 같은 키에 다른 내용이면 DB 가 mismatch 로 알린다
        fn, args = "lavcca_create_job_keyed", dict(args, p_idempotency_key=idem_key, p_request_hash=hashlib.sha256(
            # 해시 입력(정규화한 이름·크기·저작권)은 바뀌면 안 된다 — safe_file_name 이 바뀌면 기존 키 재요청이 409 가 된다
            json.dumps([name, size, copyright_flag], ensure_ascii=False).encode()).hexdigest())
    rpc = (lambda a: _keyed_result(supabase().rpc(fn, a))) if keyed else (lambda a: supabase().rpc(fn, a))
    created = rpc(args)
    if created is False and exempt:   # 한도에 걸렸을 때만 변환 불가 작업을 찾는다(S3 읽기) — 평소 생성을 느리게 하지 않는다
        failed_ids = _unconvertible_recent(user["id"])
        if failed_ids:
            created = rpc(dict(args, p_unconvertible=failed_ids))
    if keyed and isinstance(created, dict) and created["result"] == "mismatch":
        return _err(409, "IDEMPOTENCY_KEY_REUSED", "이전 요청과 내용이 달라 접수할 수 없습니다. 이전 요청의 상태를 확인해 주세요.")   # PM 10차 — 새 키 자동 재요청 유도 안 함
    if keyed and isinstance(created, dict):   # replay — 한도를 쓰지 않고 처음 만든 작업을 다시 알린다
        if created["status"] != "uploading":   # 제출 뒤에는 입력을 덮어쓸 수 있는 업로드 양식을 주지 않는다
            return _resp(200, {"job_id": created["job_id"], "display_status": DISPLAY_STATUS[created["status"]], "replayed": True})
        return _upload_created(created["job_id"], created["input_key"], created["input_name"], status=200, replayed=True)
    if created is False:
        return _err(429, "DAILY_LIMIT", f"오늘 분석 한도({limit}건)를 다 썼습니다.")
    if created is not True:
        raise SupabaseError("lavcca_create_job: 예상 밖 응답")
    return _upload_created(job_id, key, name)


def me(user):
    """PM 58차 마이페이지: 서버가 아는 베타 권한과 오늘 사용량. 읽기만 한다. 이메일 등 계정 정보는 로그인 토큰에 있어 다시 내지 않는다.
    세는 기준은 작업 생성(0005·0019 함수)과 같아야 한다 — KST 오늘 만든 작업 전부(미제출·취소 포함), 면제 스위치가 켜져 있으면
    서버 귀책 실패를 정해진 수까지 뺀다. 표시용이라 잠금은 없다(최종 판정은 POST /jobs 의 429)."""
    if (user.get("app_metadata") or {}).get("lavcca_beta") is not True:
        return _resp(200, {"beta_allowed": False, "usage": None})
    limit = int(_env("DAILY_JOB_LIMIT", "5"))
    day = datetime.now(timezone(timedelta(hours=9))).replace(hour=0, minute=0, second=0, microsecond=0)   # KST 자정
    rows = supabase().select("jobs", {"user_id": f"eq.{user['id']}", "select": "id,status,error", "limit": "200",
                                      "created_at": f"gte.{day.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}"})
    exempt_max = customer_result.fault_exempt_max()
    exempt = sum(j["status"] == "retry_later" or (j["status"] == "failed" and (j.get("error") or "").startswith(customer_result.SYSTEM_FAULT_PREFIXES))
                 for j in rows) if exempt_max else 0
    if exempt_max and len(rows) - min(exempt, exempt_max) >= limit:   # 생성과 같은 순서: 한도에 걸릴 때만 변환 불가 작업을 찾는다(S3 읽기)
        lost = set(_unconvertible_recent(user["id"]))
        exempt += sum(j["status"] in ("ok", "partial") and j["id"] in lost for j in rows)
    used = len(rows) - min(exempt, exempt_max)
    return _resp(200, {"beta_allowed": True, "usage": {
        "daily_limit": limit, "used_today": used, "remaining": max(0, limit - used),
        "resets_at": (day + timedelta(days=1)).isoformat()}})


def _keyed_result(res):
    """lavcca_create_job_keyed(0020) 응답 → True(생성)·False(한도)·dict(replay·mismatch). 그 밖은 None(예상 밖 응답 처리로)."""
    kind = res.get("result") if isinstance(res, dict) else None
    if kind in ("replay", "mismatch"):
        return res
    return {"created": True, "limit": False}.get(kind)


# 목록(S-8, PM 2026-12-21). 결과 상태(완료·부분)는 요청 시점 변환으로만 알 수 있다(S3 2회) — 목록은 작업마다 S3 를 읽지 않는다.
# 그래서 끝난 작업(ok·partial)은 성공·완전 분석을 뜻하지 않는 "finished" 로만 보이고, 완료·부분은 GET /jobs/{id} 가 답한다.
LIST_FIELDS = "id,status,input_name,include_copyright,created_at,submitted_at,finished_at,input_bytes,report_prefix"   # error·비용·user_id 없음. report_prefix 는 미판정 확인에만 쓰고 내보내지 않는다
LIST_DISPLAY = dict(DISPLAY_STATUS, ok="finished", partial="finished")
LIST_DEFAULT, LIST_MAX = 20, 50
LIST_CHECK_SEC = 3   # 목록의 미판정 확인에 쓰는 전체 시간 상한(함수 제한 15초 안). 넘긴 행은 단정하지 않는다
CURSOR_TIME_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?(\+00:00|Z)\Z")
JOB_ID_ONLY_RE = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")


def _cursor_decode(text):
    """커서 = 마지막 행의 (created_at, id). 형식이 정확할 때만 — 필터 문자열에 그대로 들어가므로 다른 글자는 받지 않는다."""
    try:
        at, jid = json.loads(base64.urlsafe_b64decode(text.encode() + b"=" * (-len(text) % 4)))
    except Exception:
        return None
    ok = isinstance(at, str) and isinstance(jid, str) and CURSOR_TIME_RE.match(at) and JOB_ID_ONLY_RE.match(jid)
    return (at, jid) if ok else None


def list_jobs(user, query):
    """고객 본인 작업만, 최신순. (created_at, id) 키셋 커서 — 사이에 새 작업이 생겨도 건너뛰거나 겹치지 않는다."""
    raw = query.get("limit", str(LIST_DEFAULT))
    if not (isinstance(raw, str) and len(raw) <= 2 and raw.isascii() and raw.isdigit() and 1 <= int(raw) <= LIST_MAX):
        return _err(400, "INVALID_LIMIT", f"limit 는 1 ~ {LIST_MAX}")
    limit = int(raw)
    params = {"user_id": f"eq.{user['id']}", "select": LIST_FIELDS, "order": "created_at.desc,id.desc", "limit": str(limit + 1)}
    if query.get("cursor") is not None:
        cur = _cursor_decode(query["cursor"]) if isinstance(query["cursor"], str) else None
        if not cur:
            return _err(400, "INVALID_CURSOR", "cursor 형식이 올바르지 않습니다.")
        params["or"] = f'(created_at.lt."{cur[0]}",and(created_at.eq."{cur[0]}",id.lt.{cur[1]}))'
    rows = supabase().select("jobs", params)
    page, more = rows[:limit], len(rows) > limit
    last = page[-1] if page else None
    # PM 55차: 필수 분석이 전부 미판정인 과거 partial 은 목록에서도 실패(상세·/result·/files 와 같은 뜻). partial 행만 원본을 읽는다
    old = [j for j in page if j["status"] == "partial"]
    if old:
        s3()   # 스레드보다 먼저 만든다
        ex = ThreadPoolExecutor(8)
        futs = {ex.submit(_nothing_judged, j): j["id"] for j in old}
        lost = {futs[f] for f in wait(futs, timeout=LIST_CHECK_SEC).done if f.result()}
        # shortcut: 멈춘 읽기는 boto 제한 시간까지 스레드에 남는다(응답은 기다리지 않는다), 자주 생기면 읽기 제한이 짧은 전용 클라이언트로 바꾼다
        ex.shutdown(wait=False, cancel_futures=True)
    return _resp(200, {
        "jobs": [{"job_id": j["id"], "display_status": "failed" if old and j["id"] in lost else LIST_DISPLAY[j["status"]],
                  "input_name": j.get("input_name"), "include_copyright": j.get("include_copyright"), "created_at": j.get("created_at"),
                  "submitted_at": j.get("submitted_at"), "finished_at": j.get("finished_at"),
                  "size_bytes": j.get("input_bytes")} for j in page],   # 영상 길이는 작업 행에 없다 — 내지 않는다
        "next_cursor": base64.urlsafe_b64encode(json.dumps([last["created_at"], last["id"]]).encode()).decode().rstrip("=")
        if more else None})


def submit_job(user, job_id, body):
    # S-7(PM 2026-12-21): 고객 영상 상한 900초. 내부·Sandbox 상한은 그대로
    # 길이를 못 읽은 영상은 워커가 다시 잰다 — 워커의 900초는 새 이미지 배포 뒤 CUSTOMER_WORKER_LIMIT_ENABLED 를 켜야 적용(그 전엔 공용 1800)
    job = _owned_job(user["id"], job_id)
    if job and os.path.splitext(job.get("input_key") or "")[1] in AUDIO_EXTS:   # 접수와 같은 기준 — 이 수정 전에 만든 소리 파일 작업도 제출 전에 막는다
        return _err(400, "UNSUPPORTED_FILE", f"지원하지 않는 파일 형식. 허용: {sorted(CUSTOMER_EXTS)}")
    if job and job["status"] == "uploading" and job["include_copyright"] and (blocked := _copyright_blocked()):   # 막기 전에 켬으로 만들어 둔 작업. 끝난 작업의 결과는 그대로
        return blocked
    # shortcut: 확장자로만 가른다. 영상 확장자인데 화면 없이 소리만 든 파일은 통과해 엔진이 '화면 없음'으로 다룬다 — 막으려면 워커가 화면 트랙을 보고 거절해야 한다
    return _submit(job, job_id, {"p_principal": None, "p_user_id": user["id"]}, body=body,
                   limit_env="CUSTOMER_MAX_VIDEO_SEC")


# lavcca_budget_submit 거부 코드 → HTTP. 모르는 코드는 503(안전한 쪽 — 큐에 넣지 않는다)
BUDGET_DENY = {"ALREADY_SUBMITTED": (409, "이미 제출됨"), "JOB_NOT_FOUND": (404, "작업 없음"),
               "BUDGET_EXCEEDED": (402, "이번 달 분석 예산을 다 썼습니다."),
               "BUDGET_HOLD": (423, "분석 예산이 보류되어 있습니다(PM 확인 필요)."),
               "HALTED": (503, "분석이 일시 중단되어 있습니다."),
               "BUDGET_UNAVAILABLE": (503, "예산을 확인할 수 없어 제출하지 않았습니다.")}


def _s3_down(e) -> bool:
    """S3 가 잠깐 응답하지 못했나(연결 실패·시간 초과·5xx·429). 403 은 아니다 — 업로드 버킷은 목록 권한이 없어 없는 파일도 403 으로 온다."""
    from botocore.exceptions import BotoCoreError
    http = ((getattr(e, "response", None) or {}).get("ResponseMetadata") or {}).get("HTTPStatusCode") or 0
    return isinstance(e, (BotoCoreError, OSError)) or http >= 500 or http == 429


def _submit(job, job_id, owner_args, queue_env="QUEUE_URL", body=None, limit_env=None):
    if body is None:
        return _err(400, "INVALID_JSON", "JSON 본문 필요")
    genre = body.get("genre")
    if genre is not None and not (isinstance(genre, str) and jobmsg.GENRE_RE.match(genre)):
        return _err(400, "INVALID_GENRE", "genre 는 auto 또는 G01~G20")
    # 환경별 장르 스위치: 공용 워커가 --genre 를 알기 전엔 공용(QUEUE_URL)은 PUBLIC_GENRE_ENABLED="true" 일 때만 장르를 쓴다.
    # 꺼져 있으면 값만 버린다(엔진 기본값으로 분석, 행·메시지에 장르 없음). Sandbox 는 늘 켬
    if genre is not None and queue_env == "QUEUE_URL" and os.getenv("PUBLIC_GENRE_ENABLED") != "true":
        print(f"공용 장르 꺼짐 — 무시: {job_id}")
        genre = None
    if not job:
        return _err(404, "JOB_NOT_FOUND", "작업 없음")
    if job["status"] != "uploading":
        return _err(409, "ALREADY_SUBMITTED", "이미 제출됨")
    try:
        head = s3().head_object(Bucket=_env("UPLOAD_BUCKET"), Key=job["input_key"])
    except Exception as e:
        if _s3_down(e):
            print(f"제출: 업로드 파일을 확인하지 못함(일시 장애일 수 있음) {job_id} {type(e).__name__}")
            return _err(503, "UPSTREAM_UNAVAILABLE", "잠시 후 다시 시도해 주세요.")
        return _err(400, "UPLOAD_MISSING", "업로드된 파일이 없습니다.")
    # presigned POST 조건이 막지만, 조건 없이 올린 객체(콘솔·다른 경로)는 여기서 거른다
    size, ctype = head.get("ContentLength"), head.get("ContentType")
    if (not isinstance(size, int) or not 0 < size <= _max_bytes()
            or ctype != MIME.get(os.path.splitext(job["input_key"])[1])):
        return _err(400, "UPLOAD_MISMATCH", "업로드된 파일의 크기·형식이 요청과 다릅니다.")
    # 4g: 예약·큐 전에 실제 파일 길이로 거른다(유료 실행 0). 상한은 lane 별(공용 1800, Sandbox 900 — 워커 MAX_VIDEO_SEC 와 같은 값)
    limit = int(_env(limit_env, "900") if limit_env else
                _env("SANDBOX_MAX_VIDEO_SEC" if queue_env == "SANDBOX_QUEUE_URL" else "MAX_VIDEO_SEC", "1800"))
    try:
        seconds = probe_duration(job["input_key"], size)
    except Exception as e:   # 읽기 실패는 막지 않는다 — 워커가 엔진 전에 다시 잰다
        print(f"길이 확인 건너뜀: {job_id} {type(e).__name__}")
        seconds = None
    if seconds is not None and seconds > limit + VIDEO_TOLERANCE_SEC:
        print(f"길이 초과 거부: {job_id} {seconds:.1f}s > {limit}s")
        return _err(400, "VIDEO_TOO_LONG", f"영상 길이 {seconds / 60:.1f}분이 상한 {limit // 60}분을 넘습니다.")

    # 예약과 uploading→queued 를 DB 한 트랜잭션으로(0011). 동시에 두 번 눌러도 한 번만 예약·queued, 진 쪽은 아무것도 바꾸지 않는다
    try:
        res = supabase().rpc("lavcca_budget_submit", dict(owner_args, p_job_id=job_id, p_input_bytes=size))
    except Exception as e:   # 연결 실패·시간 초과·RPC 없음(0011 미적용) — 예산을 모르면 넣지 않는다
        print(f"예산 확인 실패: {type(e).__name__}")
        return _err(503, "BUDGET_UNAVAILABLE", BUDGET_DENY["BUDGET_UNAVAILABLE"][1])
    if not isinstance(res, dict) or res.get("ok") is not True:
        code = res.get("code") if isinstance(res, dict) else None
        code = code if code in BUDGET_DENY else "BUDGET_UNAVAILABLE"
        print(f"제출 거부: {job_id} {code} {'고객' if owner_args.get('p_user_id') else '내부'}")   # 알람 lavcca-customer-budget-exceeded 가 센다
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


CANCELABLE = ("uploading", "queued", "retry_later", "running")


CUSTOMER_CANCELABLE = ("uploading", "queued", "running")   # M2(PM 4차): 고객의 retry_later 는 최종 실패 — 취소 대상이 아니다


def cancel_job(job, job_id, owner: dict, cancelable=CANCELABLE):
    """사용자 취소. 이전 상태를 조건으로 한 번만 바꾼다 — 워커 완료·dispatcher 잡기와 겹치면 먼저 쓴 쪽만 남는다.
    queued: 이번 실행은 안 떴음 → 열린 예약 해제(앞 실행에 묶인 예약은 DB 가 거부). running: 태스크 중지는 reconcile(StopTask 권한)이 다음 주기에,
    정산은 task_stopped 가 실제 실행 시간·LLM 비용으로(발생 비용은 지우지 않는다). 이용권 환불은 하지 않는다(PM 결정 사항)."""
    if not job:
        return _err(404, "JOB_NOT_FOUND", "작업 없음")
    was = job["status"]
    if was not in cancelable:
        return _err(409, "NOT_CANCELABLE", "취소할 수 없는 상태입니다.")
    done = supabase().update("jobs", dict({"id": f"eq.{job_id}", "status": f"eq.{was}"}, **owner),
                             {"status": "canceled", "error": f"사용자 취소({was})",
                              "finished_at": datetime.now(timezone.utc).isoformat()})
    if not done:
        return _err(409, "STATE_CHANGED", "그 사이 작업 상태가 바뀌었습니다. 다시 확인하세요.")
    if was == "queued":   # retry_later 는 이미 한 번 돌았다 — 묶기·정산이 유실됐으면 이 예약이 그 비용이다(정산 이벤트 또는 sweep 이 닫는다)
        _release(job_id, "canceled")
    return _resp(200, {"job_id": job_id, "status": "canceled", "was": was})


# 4d 실패 분류 — jobs.error 는 코드가 쓰는 고정 문구라 읽을 때 나눈다(DB 변경 없음). (코드, 분류, 다시 시도 가능, 고객 문구)
FAILURE = {
    "INVALID_INPUT": ("user_input", False, "영상을 읽을 수 없습니다. 다른 파일로 다시 올려 주세요."),
    "VIDEO_TOO_LONG": ("user_input", False, "영상이 지원 길이를 넘습니다. 잘라서 다시 올려 주세요."),
    # C-1(PM 2026-12-18): 엔진(ai #27)이 음성 기반 분석을 할 수 없는 입력 — 시스템 장애·고객센터 안내와 구분, 자동 재실행 없음
    "NO_SPEECH": ("unanalyzable_input", False, "영상에서 분석 가능한 음성을 확인하지 못했습니다. 음성 또는 대화가 포함된 영상을 "
                                               "다시 제출해 주세요. 음성이 없다는 이유로 분석하지 못한 것이며, 영상에 시각적 위험이 없다는 뜻은 아닙니다."),
    "NO_AUDIO": ("unanalyzable_input", False, "영상에 오디오 트랙이 없어 현재 음성 기반 분석을 수행할 수 없습니다. 음성이 없다는 이유로 분석하지 못한 것이며, 영상에 시각적 위험이 없다는 뜻은 아닙니다."),
    "INFRA_TRANSIENT": ("infra_transient", True, "일시적인 서버 문제로 분석하지 못했습니다. 잠시 후 다시 시도해 주세요."),
    "MODEL_TRANSIENT": ("model_transient", True, "AI 모델이 일시적으로 혼잡합니다. 잠시 후 다시 시도해 주세요."),
    "BUDGET": ("budget", False, "분석 예산이 부족해 실행하지 않았습니다. 관리자에게 문의해 주세요."),
    # 엔진 v2.3.5 실행 중 LLM 예산 소진(Proxy 403) — 자동 재실행 안 함(PM 2026-12-15). partial·failed 둘 다
    "LLM_BUDGET_EXCEEDED": ("budget", False, "분석 예산 한도에 도달해 판정하지 못한 항목이 있습니다. 판정되지 않은 항목은 안전으로 "
                                             "보지 마세요. 자동으로 다시 실행하지 않습니다."),
    "SYSTEM_FAILURE": ("system_permanent", False, "분석 중 오류가 발생했습니다. 고객센터로 문의해 주세요."),
    "PARTIAL_JUDGMENT": ("partial", False, "일부 항목을 판정하지 못했습니다. 판정되지 않은 항목은 안전으로 보지 마세요."),
    # C-12(PM 2026-12-18): 상태는 partial 그대로, 최종 등급 축이 완전한 경우만 표기를 나눈다
    "PARTIAL_RECORD_ONLY": ("partial", False, "최종 등급 항목은 모두 판정했습니다. 기록용 항목 일부는 판정하지 못했습니다. "
                                              "판정되지 않은 항목은 안전으로 보지 마세요."),
    # C-11(PM 2026-12-18): 결과 불명확(과금 여부 모름) 재시도 상한 소진 — 자동 재실행 없음, 사용자 재제출은 새 분석
    "LLM_RESULT_UNKNOWN": ("system_transient_billed", False, "AI 분석 서버의 응답을 확인하지 못해 분석을 끝내지 못했습니다. "
                                                             "같은 영상을 다시 제출할 수 있으며, 이 경우 분석이 처음부터 다시 진행됩니다."),
    "CANCELED": ("canceled", False, "취소한 작업입니다."),
}
_PARTIAL_UNKNOWN_NOTE = " 일부 항목은 AI 응답을 확인하지 못해 판정하지 않았습니다."
_INFRA_MARKS = ("워커 시작 실패", "태스크 중지", "태스크 기동 실패", "태스크 없음", "디스패치 중단", "재투입 실패", "대기열", "S3 업로드 실패",
                "SIGTERM", "실행 시간 초과")


def classify_failure(status: str, error: str | None) -> dict | None:
    e = error or ""
    if status == "canceled":
        code = "CANCELED"
    elif status in ("partial", "failed") and e.startswith("LLM_BUDGET_EXCEEDED"):   # 워커가 붙이는 앞머리
        code = "LLM_BUDGET_EXCEEDED"
    elif status == "failed" and e.startswith("LLM_RESULT_UNKNOWN"):   # 워커 앞머리(#144)
        code = "LLM_RESULT_UNKNOWN"
    elif status == "partial" and e.startswith("PARTIAL_RECORD_ONLY"):
        code = "PARTIAL_RECORD_ONLY"
    elif status == "partial":
        code = "PARTIAL_JUDGMENT"
    elif status == "retry_later":
        code = "MODEL_TRANSIENT" if ("Gemini" in e or "429" in e) else "INFRA_TRANSIENT"
    elif status == "failed":
        if e.startswith("VIDEO_TOO_LONG"):
            code = "VIDEO_TOO_LONG"
        elif e.startswith("VIDEO_UNREADABLE"):
            code = "INVALID_INPUT"
        elif e.startswith("NoSpeechError"):   # 워커 형식 "<예외 이름>: <내용>"
            code = "NO_SPEECH"
        elif e.startswith("NoAudioError"):
            code = "NO_AUDIO"
        elif e.startswith(("BUDGET_", "HALTED")):
            code = "BUDGET"
        elif any(m in e for m in _INFRA_MARKS):
            code = "INFRA_TRANSIENT"
        else:
            code = "SYSTEM_FAILURE"   # 모르는 문구는 안전한 쪽(자동 재시도 대상 아님)
    else:
        return None
    category, retryable, message = FAILURE[code]
    if code == "PARTIAL_JUDGMENT" and e.startswith("LLM_RESULT_UNKNOWN"):
        message += _PARTIAL_UNKNOWN_NOTE
    return {"code": code, "category": category, "retryable": retryable, "message": message}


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


NOT_READY_MSG = "아직 결과가 준비되지 않았습니다."   # PD-04 22번(PM 6차): 내부 작업 상태값을 문구에 넣지 않는다
JOB_CANCELED_MSG = "취소한 작업이라 결과가 없습니다."   # M3: RESULT_NOT_READY 는 "곧 나온다"로 읽힌다


def job_files(user, job_id):
    job = _owned_job(user["id"], job_id)
    if job and job["status"] == "canceled":
        return _err(409, "JOB_CANCELED", JOB_CANCELED_MSG)
    if job and job["status"] == "retry_later":   # M2: 고객에게는 최종 실패(내부 상태명을 내지 않는다)
        job = dict(job, status="failed")
    if job and job["status"] in ("ok", "partial"):
        job = dict(job, status=_shown_status(job))   # 상세·/result 와 같은 상태(PM 99차 C08). 무엇을 내려받게 하는지는 그대로다
    return _files(job, job_id, CUSTOMER_FILES)


def _shown_status(job) -> str:
    """고객 결과로 바꾼 상태. 원본을 읽지 못하거나 바꿀 수 없으면 단정하지 않는다 — 전처럼 저장된 상태로 파일을 준다."""
    try:
        return customer_result.build(job, *_load_internal(job))["status"]
    except customer_result.NoJudgment:
        return "failed"
    except Exception as e:
        print(f"파일 조회: 결과 상태 확인 못 함 {job.get('id')} {type(e).__name__}")
        return job["status"]


def _nothing_judged(job) -> bool:
    """과거 전 항목 미판정 작업인가. 원본을 읽지 못하면 단정하지 않는다 — 전처럼 파일을 준다."""
    try:
        return customer_result.nothing_judged(job, *_load_internal(job))
    except Exception as e:
        print(f"미판정 확인 못 함: {job.get('id')} {type(e).__name__}")
        return False


def _original_lost(e) -> bool:
    """결과 원본이 영구히 없거나 깨졌나. 그 밖(시간 초과·5xx·권한·설정 오류)은 다시 읽으면 될 수 있다."""
    if isinstance(e, (json.JSONDecodeError, UnicodeDecodeError)):
        return True
    # 시간 초과 예외는 response=None 을 가진다 — 그 경우도 일시 장애로(독립 검수 M-1)
    return (((getattr(e, "response", None) or {}).get("Error") or {}).get("Code")) in ("NoSuchKey", "404")


def _load_internal(job):
    """결과 폴더의 _internal/report.json·job_result.json(워커가 올린 원본) — 변환 입력으로만 쓰고 고객에게 그대로 주지 않는다."""
    bucket, prefix = _env("OUTPUT_BUCKET"), _result_prefix(job)
    return tuple(json.loads(s3().get_object(Bucket=bucket, Key=f"{prefix}_internal/{n}")["Body"].read())
                 for n in ("report.json", "job_result.json"))


def job_status(user, job_id):
    """계약 r3.4 §2-1 작업 객체. error 원문·경로·비용은 내보내지 않는다."""
    job = _job_by_owner({"user_id": f"eq.{user['id']}"}, job_id, CUSTOMER_JOB_FIELDS)
    if not job:
        return _err(404, "JOB_NOT_FOUND", "작업 없음")
    st = job["status"]
    if st not in DISPLAY_STATUS:   # 계약 밖 상태 — 추정해 보이지 않는다
        raise RuntimeError(f"계약 밖 작업 상태: {st}")
    error, display = customer_result.job_error(st, job.get("error")), DISPLAY_STATUS[st]
    if st == "retry_later":   # M2(PM 2026-12-21 4차): 고객 작업은 다시 돌지 않는다 — 최종 실패. /result 와 같은 뜻(DB 는 그대로)
        st = "failed"
    size, seconds = job.get("input_bytes"), None   # 확인된 값만(PM 133차). 크기 = 제출 때 서버가 잰 값, 길이 = 만들어진 결과의 값. 모르거나 비정상이면 null
    if st in ("ok", "partial"):
        _result_prefix(job)   # 이 작업 폴더가 아닌 report_prefix 는 상태 조회도 거부(500)
        try:
            try:
                report, jr = _load_internal(job)
            except Exception as e:
                if _original_lost(e):
                    raise
                # 잠깐 못 읽은 것을 최종 실패로 답하지 않는다(웹이 조회를 멈춘다)
                print(f"상태 조회: 결과 원본을 읽지 못함(일시 장애일 수 있음) {job_id} {type(e).__name__}")
                return _err(503, "UPSTREAM_UNAVAILABLE", "잠시 후 다시 시도해 주세요.")
            out = customer_result.build(job, report, jr)
            st, error, display = out["status"], out["error"], DISPLAY_STATUS[out["status"]]   # R2: 작업 상태 = 결과 상태
            seconds = out["video"]["duration_sec"]
        except customer_result.LegacyResult:
            # D6: 구 엔진 작업은 끝난 상태 유지(PM 2026-12-21). 이전 형식 안내는 /result 409 LEGACY_RESULT
            if st == "partial":   # 부분 분석은 error 없이 보이지 않는다(§2-1)
                error = customer_result.error_obj("ANALYSIS_INCOMPLETE")
        except customer_result.NoJudgment:   # 새 작업은 워커가 failed 로 끝낸다. 과거 작업도 같게 보인다(/result·/files 와 같은 뜻)
            st, display, error = "failed", "failed", customer_result.job_error("failed", job.get("error"))
        except Exception as e:
            # S-5(PM 2026-12-21): 결과를 만들 수 없으면 완료로 보이지 않는다(/result 는 500). 재요청을 권하지 않는 코드로
            print(f"상태 조회: 결과 변환 불가 {job_id} {type(e).__name__}: {e}")
            error, display = customer_result.error_obj("ANALYSIS_FAILED"), "failed"
    return _resp(200, {"job_id": job["id"], "status": st, "display_status": display,
                       "input_name": job.get("input_name"), "source_id": None,
                       "include_copyright": job["include_copyright"],
                       **{k: job.get(k) for k in ("created_at", "submitted_at", "started_at", "finished_at")},
                       "size_bytes": size if type(size) is int and size > 0 else None,
                       "duration_sec": seconds if seconds is not None and seconds > 0 else None,
                       "risk_model": None,   # ai#49: 엔진·라벨 버전은 고객에게 내보내지 않는다(운영 기록 = _internal/report.json). 웹 검증 때문에 키는 남긴다
                       "error": error})


def job_result(user, job_id):
    """계약 r3.4 §3 lavcca.result/v2 — 요청 시점 변환(PM A1·R5). 계약 밖 입력은 결과를 만들지 않는다(500, 로그에 사유)."""
    job = _job_by_owner({"user_id": f"eq.{user['id']}"}, job_id, CUSTOMER_JOB_FIELDS)
    if not job:
        return _err(404, "JOB_NOT_FOUND", "작업 없음")
    st = job["status"]
    if st not in DISPLAY_STATUS:   # 계약 밖 상태 — 상태 조회와 같이 500
        raise RuntimeError(f"계약 밖 작업 상태: {st}")
    if st == "canceled":
        return _err(409, "JOB_CANCELED", JOB_CANCELED_MSG)
    if st in ("failed", "retry_later"):   # M2: retry_later 고객 작업 = 최종 실패(상태 조회와 같음)
        return _resp(200, customer_result.build_failed(job, customer_result.job_error(st, job.get("error")), _copyright_checked(job)))
    if st not in ("ok", "partial"):
        return _err(409, "RESULT_NOT_READY", NOT_READY_MSG)
    _result_prefix(job)   # 이 작업 폴더가 아닌 report_prefix 는 500(상태 조회와 같음)
    try:
        report, jr = _load_internal(job)
    except Exception as e:
        if _original_lost(e):
            raise
        # 상태 조회와 같게: 잠깐 못 읽은 것은 503(다시 조회), 원본이 없는 것만 500
        print(f"결과 조회: 결과 원본을 읽지 못함(일시 장애일 수 있음) {job_id} {type(e).__name__}")
        return _err(503, "UPSTREAM_UNAVAILABLE", "잠시 후 다시 시도해 주세요.")
    try:
        out = customer_result.build(job, report, jr)
    except customer_result.LegacyResult:
        return _err(409, "LEGACY_RESULT",   # PM 2026-12-21: 완료 상태는 유지, 이전 결과 형식임을 알린다
                    "분석은 끝난 작업이지만 이전 결과 형식이라 지금 화면에서는 볼 수 없습니다.")   # 유료 재분석을 권하지 않는다(N-1). L-6(PM 6차): 보존 기간 확정 전 보존 보장 문구 삭제
    except customer_result.NoJudgment:
        return _resp(200, customer_result.build_failed(job, customer_result.job_error("failed", job.get("error")),
                                                       customer_result.copyright_checked(job, report, jr)))
    except customer_result.ConversionError as e:
        print(f"결과 변환 실패: {job_id} {e}")
        return _err(500, "INTERNAL", "서버 오류")
    if out["status"] != st:
        print(f"R2 상태 불일치: {job_id} 작업 {st}, 고객 결과 {out['status']}")
    return _resp(200, out)


def _copyright_checked(job) -> bool | None:
    """실패한 작업의 저작권 검사가 끝났나(PM 57차 선택 칸). 결과 폴더가 없거나 읽지 못하면 None — 칸을 싣지 않는다(PM 99차 C08)."""
    if not (job.get("report_prefix") and job.get("include_copyright") is True):
        return None
    try:
        return customer_result.copyright_checked(job, *_load_internal(job))
    except Exception as e:
        print(f"저작권 검사 여부 확인 못 함: {job.get('id')} {type(e).__name__}")
        return None


def _files(job, job_id, names):
    if not job:
        return _err(404, "JOB_NOT_FOUND", "작업 없음")
    if job["status"] not in ("ok", "partial"):
        return _err(409, "RESULT_NOT_READY", "결과 파일이 없습니다." if job["status"] in ("failed", "canceled") else NOT_READY_MSG)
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
    if m and method == "POST" and m.group(3) == "/cancel":
        return cancel_job(_job_by_owner(owner, m.group(2), "id,status"), m.group(2), owner)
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
    key = f"{_env('UPLOAD_PREFIX', 'uploads/')}{job_id}/{_neutral(name)}"   # 고객과 같은 접두사(dispatcher·워커 검사 그대로), 소유권은 DB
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
    key = f"{_env('SANDBOX_UPLOAD_PREFIX', 'internal/')}{who.principal_id}/{job_id}/{_neutral(name)}"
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
    v["failure"] = classify_failure(job.get("status"), job.get("error"))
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
    # 초대·베타 승인 사용자만(P0-02). app_metadata 는 service_role 만 쓰는 칸 — 사용자가 고치는 user_metadata 는 보지 않는다.
    # /auth/v1/user 가 요청마다 DB 의 현재 값을 주므로 회수는 다음 호출부터 바로 적용된다. 문구는 PD-04 승인 대상
    if method == "GET" and path == "/me":   # 베타 승인 전 사용자도 자기 상태는 본다(PM 58차) — 다른 경로는 아래에서 403
        return me(user)
    if (user.get("app_metadata") or {}).get("lavcca_beta") is not True:
        return _err(403, "BETA_NOT_ALLOWED", "베타 이용 승인이 필요합니다.")

    if method == "GET" and path == "/jobs":
        return list_jobs(user, event.get("queryStringParameters") or {})
    if method == "POST" and path == "/jobs":
        body = _json_body(event)
        return _err(400, "INVALID_JSON", "JSON 본문 필요") if body is None else create_job(
            user, body, (event.get("headers") or {}).get("idempotency-key"))   # HTTP API·Function URL 은 헤더 이름을 소문자로 준다
    m = JOB_PATH_RE.match(path)
    if m and method == "POST" and m.group(2) == "submit":
        return submit_job(user, m.group(1), _json_body(event))
    if m and method == "GET" and m.group(2) is None:
        return job_status(user, m.group(1))
    if m and method == "GET" and m.group(2) == "result":
        return job_result(user, m.group(1))
    if m and method == "GET" and m.group(2) == "files":
        return job_files(user, m.group(1))
    if m and method == "POST" and m.group(2) == "cancel":
        owner = {"user_id": f"eq.{user['id']}"}
        return cancel_job(_job_by_owner(owner, m.group(1), "id,status"), m.group(1), owner, CUSTOMER_CANCELABLE)
    return _err(404, "ROUTE_NOT_FOUND", "없는 경로")
