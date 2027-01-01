"""
worker.py — 영상 1개 = 작업 1개를 비대화식으로 처리하는 서비스 진입점 (컨테이너 ENTRYPOINT).

  python worker.py --job-id JOB123 --input /data/in/video.mp4 --output-dir /data/out/JOB123
  python worker.py ... --no-copyright        # 위기 분석만
  python worker.py ... --genre G08           # 리스크 라벨 장르 세트(사용자 선택, auto·G01~G20). 없으면 엔진 기본값(RISK_LABEL_GENRE)
  python worker.py --job-id JOB123 --input s3://lavcca-dev-customer-uploads/uploads/JOB123/video.mp4 \
                   --output-dir /tmp/out --output-s3 s3://lavcca-dev-datalake/ai-output/JOB123/attempts/<uuid>/ \
                   --attempt-id <uuid>      # ECS(dispatcher 가 부여): 이 시도가 jobs.attempt_id 일 때만 상태를 쓰고 결과를 공개

입력은 로컬 영상 파일 또는 s3:// (URL 다운로드는 워커 밖에서). 결과는 --output-dir 에 쓴다.
  report_*.json, FINAL_REPORT_*.md/.pdf   통합 리포트 3종(이름은 원본 영상 파일명에서 나온다)
  transcripts/                            전사·교정 결과(리포트가 참조)
  logs/worker_*.log                       콘솔 전체 로그
  job_result.json                         상태·산출물·단계별 소요/메모리·LLM 비용
--output-s3 를 주면 끝난 뒤 이름을 고정해 올린다(upload_layout).
  report.pdf, report.md                   내부 팀원용 — 고객에게는 파일을 주지 않고 화면으로 보인다(api.CUSTOMER_FILES)
  _internal/report.json, _internal/transcripts/…, _internal/job_result.json   내부용
  logs/ 는 올리지 않는다(CloudWatch 에 같은 내용). job_result.json 은 맨 마지막 = 완료 표시.

상태: ok(리포트 3종 + 저작권 결과 + NATAM 완전) / partial(리포트 3종, 저작권 실패 또는 NATAM partial 의 영구 미검사·판정 불가, 유효한 판정이 있는 Tier2 보류) / failed(리포트 누락·예외·업로드 실패·영구 판정 누락)
      / retry_later(PM 60차: 과금 없음이 확실한 실패만 — Proxy 의 사전 거절·연결 전 실패. 그 밖의 429·5xx·끊김은 failed 또는 partial).
      400·JSON 파싱 실패로 비어 있는 판정은 failed(A·B 에 유효한 판정이 남은 Tier2 보류는 partial). 영구 실패가 하나라도 있으면 재시도하지 않는다.
      retry_later 는 나중에 같은 작업을 다시 돌리라는 뜻(재투입은 T5 큐 쪽 몫). 컨테이너는 WHISPER_FALLBACK=0.
종료 코드: ok·partial → 0, retry_later → 75(EX_TEMPFAIL), failed → 1.
제한 시간: --timeout-sec(기본 env WORKER_TIMEOUT_SEC, 없으면 3600초, 0=끔). Fargate 는 태스크 실행 시간 제한이 없어서
      멈춘 작업이 계속 과금되는 걸 막는다. Linux 는 SIGALRM 으로 분석을 끊고 failed 를 남긴 뒤 올린다.
      그래도 끝나지 않으면(또는 Windows) 제한+300초에 강제 종료(124) — 상태는 task-stopped Lambda 가 failed 로.
SIGTERM(ECS 중지·Fargate Spot 회수): 분석을 끊고 failed 를 남긴다(보낸 호출의 과금 여부 모름). 엔진 시작 전이면 retry_later(75). 업로드 중 SIGTERM 은 무시한다.
영상 길이(Phase 5 D2): 다운로드 직후·엔진 전에 ffprobe 로 길이를 잰다. MAX_VIDEO_SEC(기본·상한 1800초) + 허용 1초(인코더 패딩) 초과 → failed "VIDEO_TOO_LONG",
      읽을 수 없음 → failed "VIDEO_UNREADABLE". 엔진(LLM)을 부르지 않았으므로 llm_cost_usd=0 으로 기록한다(비용 예약의 상한 근거 = 30분).
실행 시도(--attempt-id, jobs.attempt_id 0006): 상태 PATCH 는 전부 id + status=running + attempt_id 조건. 0행이면 소유권을 잃은 것 —
      시작 전이면 분석 안 함, 업로드 전이면 업로드 안 함, 최종 기록이면 공개하지 않고 1 로 끝낸다. 결과는 시도별 폴더라 늦은 업로드가
      현재 결과를 덮지 못하고, 고객에게는 jobs.report_prefix(현재 시도가 최종 기록에서만 쓴다)가 가리키는 폴더만 보인다.
      최종 기록이 일시 오류면 3번까지 다시 시도하고, 끝내 못 쓰면 0 이 아니게 끝낸다(task-stopped 가 같은 시도를 failed 로).
SUPABASE_URL·SUPABASE_SERVICE_ROLE_KEY(새 sb_secret_ 키 권장, 레거시 service_role JWT 도 가능)가 있으면 jobs/job_steps 에 상태를 기록한다
(스키마: 저장소 루트 infra/supabase/migrations/0001_jobs.sql, 배포 순서: infra/README.md). 없으면 기록 생략.
CASEDB_S3_URI(s3://버킷/접두사/<버전>/)가 있으면 분석 전에 유사 사례 인덱스(casedb_manifest.json·casedb_embeddings.npy·casedb_meta.jsonl)를
같은 접두사의 SHA256SUMS 와 대조해 엔진 옆 casedb/ 에 둔다(install_casedb). 없거나 실패하면 유사 사례 없이 분석한다 — 결과는
job_result.json 의 similar_cases_index(not configured / ok / 실패 사유)에 남는다.
비밀값은 환경변수로 받는다. 저작권 감지기는 자기 폴더의 .env 와 환경변수를 쓴다.
"""
import argparse
import hashlib
import inspect
import json
import math
import mimetypes
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

try:
    import resource   # Linux 전용. Windows 로컬 실행에서는 메모리 기록 생략
except ImportError:
    resource = None

# Windows 한국어 콘솔(cp949)에서 이모지/한글 출력 시 UnicodeEncodeError 방지 → UTF-8 강제
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
GENRE_RE = re.compile(r"^(auto|G(0[1-9]|1[0-9]|20))\Z")   # apps/lambdas/jobmsg.GENRE_RE 와 같게
ATTEMPT_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")   # = apps/lambdas/jobmsg.py
FINAL_WRITE_SEC = 60       # 강제 종료 전에 최종 상태를 쓸 시간(3번 × 10초 + 대기 6초보다 길다)
FINAL_WRITE_TRIES = 3
FINAL_WRITE_MORE = (8, 16, 30, 60, 60)   # N-065: 그 뒤에도 DB 가 끊겨 있으면 강제 종료까지 여유가 있을 때만 약 3분 더 기다려 본다
# 시작·업로드 전 소유권 확인 기록(P3-6 D4): 네트워크 오류·STATUS_TRANSIENT_HTTP(429·502·503·504) 만 제한적으로 다시 시도(1·2·4초, 최대 4번).
#   401·403(인증·권한·예산 거부)·400·404·0행(소유권 잃음)은 다시 시도하지 않는다. 상태 기록만 — Gemini 호출과 무관.
START_WRITE_TRIES = 4
STATUS_TRANSIENT_HTTP = frozenset({429, 502, 503, 504})   # P3-6 D4(a4b3af7) 그대로: 500 은 상태 기록 재시도 안 함
# Sandbox signer(같은 태스크의 127.0.0.1 사이드카) 준비 대기 상한(P3-6 D5). 넘으면 분석하지 않고 끝낸다.
SIGNER_WAIT_SEC = int(os.getenv("SIGNER_WAIT_SEC", "60"))
EXIT_RETRY_LATER = 75   # sysexits EX_TEMPFAIL
EXIT_HARD_TIMEOUT = 124  # timeout(1) 관례
HARD_GRACE_SEC = 300     # 제한 시간 뒤 정리·업로드에 주는 여유
# google.genai 오류의 일시 장애 판정(PM 60차 표: 공급자 429·500·503 = 일시 장애, 미과금 입증 못 하면 재실행 없음).
# C15 W6/F08: 예전에는 같은 이름이 두 번 정의돼 이 집합(500 포함)이 상태 기록 재시도까지 덮어써 D4 와 달랐다(PM AP-10c)
TRANSIENT_HTTP = frozenset({429, 500, 502, 503, 504})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _maxrss_mb(who) -> float | None:
    """최대 상주 메모리(MB). Linux ru_maxrss 단위는 KB."""
    if resource is None:
        return None
    return round(resource.getrusage(who).ru_maxrss / 1024, 1)


class Steps:
    """단계별 소요 시간과 그 시점의 최대 메모리를 기록한다(사이징 근거)."""

    def __init__(self):
        self.items = []

    def run(self, name, fn, *args, **kwargs):
        t = time.time()
        try:
            return fn(*args, **kwargs)
        finally:
            self.items.append({
                "name": name,
                "sec": round(time.time() - t, 1),
                "maxrss_mb": _maxrss_mb(resource.RUSAGE_SELF) if resource else None,
            })


# ── S3 ──────────────────────────────────────────────────────────────
def split_s3(uri: str) -> tuple[str, str]:
    """s3://bucket/key → (bucket, key). key 는 비어 있을 수 있다(접두사)."""
    if not uri.startswith("s3://"):
        raise ValueError(f"s3:// 경로가 아님: {uri}")
    bucket, _, key = uri[5:].partition("/")
    if not bucket:
        raise ValueError(f"버킷 없음: {uri}")
    return bucket, key


def download_input(uri: str, dest_dir: Path, s3=None) -> Path:
    import boto3
    s3 = s3 or boto3.client("s3")
    bucket, key = split_s3(uri)
    # 파일명이 리포트 이름(base)이 되므로 원래 이름을 유지한다
    path = dest_dir / Path(key).name
    s3.download_file(bucket, key, str(path))
    return path


CASEDB_FILES = ("casedb_manifest.json", "casedb_embeddings.npy", "casedb_meta.jsonl")   # 엔진이 읽는 3개(FAISS 는 메모리에서 다시 만든다)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def install_casedb(uri: str, dest: Path, s3=None) -> str:
    """유사 사례 인덱스를 s3://…/<버전>/ 에서 받아 dest 에 둔다. 반환: "ok" 또는 실패 사유.
    같은 접두사의 SHA256SUMS(`<hex>  <파일명>`)와 하나라도 다르면 dest 에 아무것도 두지 않는다."""
    import boto3
    s3 = s3 or boto3.client("s3")
    bucket, prefix = split_s3(uri.rstrip("/") + "/")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=".casedb_", dir=dest.parent))   # 같은 파일시스템 — 옮기기가 원자적
    try:
        s3.download_file(bucket, prefix + "SHA256SUMS", str(tmp / "SHA256SUMS"))
        sums = {}
        for line in (tmp / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
            digest, _, name = line.strip().partition("  ")
            if name:
                sums[name.lstrip("*")] = digest.lower()
        for name in CASEDB_FILES:
            if name not in sums:
                return f"SHA256SUMS 에 {name} 없음"
            s3.download_file(bucket, prefix + name, str(tmp / name))
            if _sha256(tmp / name) != sums[name]:
                return f"{name} 해시 불일치"
        dest.mkdir(exist_ok=True)
        for name in CASEDB_FILES:
            os.replace(tmp / name, dest / name)
        return "ok"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


CASEDB_ENV = ("CASEDB_DOWNLOAD_STATUS", "CASEDB_DOWNLOAD_REASON")   # ai #51: 엔진이 '사용 안 함'과 '받지 못함'을 가르는 값


def set_casedb_download(result: dict, status: str, reason: str | None = None) -> None:
    """내려받기 결과(not_configured·ok·failed)를 엔진(환경변수)과 job_result.json(casedb.download)에 같은 값으로 남긴다."""
    for k, v in zip(CASEDB_ENV, (status, reason)):
        os.environ.pop(k, None) if v is None else os.environ.update({k: v})
    result["casedb"]["download"] = {"status": status, "reason": reason}


def casedb_failure(outcome) -> str:
    """install_casedb 의 실패(사유 문구 또는 예외) → 계약의 이유 코드. S3 목록 권한이 없으면 없는 파일도 403 이라 DOWNLOAD_FAILED 가 된다."""
    if isinstance(outcome, str):
        return "HASH_MISMATCH" if outcome.endswith("해시 불일치") else "FILE_MISSING"
    aws = getattr(outcome, "response", None)
    code = (aws.get("Error") or {}).get("Code") if isinstance(aws, dict) else None
    return "FILE_MISSING" if code in ("404", "NoSuchKey") else "DOWNLOAD_FAILED"


def set_aside_casedb(dest: Path) -> None:
    """이번 작업에서 받은 것이 아니면 남아 있던 사례집을 엔진이 읽는 자리에서 치운다(옛 엔진은 환경변수를 모른다). 지우지 않고 옆 폴더로 옮긴다.
    못 옮기면 예외 → 분석(과금) 전에 failed: 옛 사례집으로 분석하는 것보다 낫다."""
    if dest.exists():
        os.replace(dest, Path(tempfile.mkdtemp(prefix=".casedb_unused_", dir=dest.parent)) / dest.name)


CUSTOMER_NAMES = {"pdf": "report.pdf", "md": "report.md", "json": "_internal/report.json"}


def upload_layout(out_dir: Path, outputs: dict) -> list[tuple[Path, str]]:
    """(로컬 파일, 접두사 아래 키) 목록. 리포트 3종은 고정 이름(원본 파일명이 S3 키에 안 들어가게),
    나머지는 _internal/ 아래, logs/ 는 뺀다. job_result.json 은 맨 마지막(완료 표시)."""
    fixed = {Path(outputs[k]).resolve(): name for k, name in CUSTOMER_NAMES.items() if outputs.get(k)}
    pairs = []
    for p in sorted(out_dir.rglob("*")):
        rel = p.relative_to(out_dir)
        if not p.is_file() or rel.parts[0] == "logs":
            continue
        if p.suffix.lower() == ".pdf" and p.resolve() not in fixed:   # 빈·만들다 만 PDF: 원본 파일명이 든 이름으로 _internal/ 에 올라간다
            continue
        pairs.append((p, fixed.get(p.resolve(), "_internal/" + rel.as_posix())))
    pairs.sort(key=lambda x: x[1] == "_internal/job_result.json")   # 안정 정렬 → 그것만 맨 뒤로
    return pairs


def upload_outputs(out_dir: Path, uri: str, outputs: dict, s3=None, only: set | None = None) -> int:
    """only: 이 파일 이름들만 다시 올린다(예: {"job_result.json"})."""
    import boto3
    s3 = s3 or boto3.client("s3")
    bucket, prefix = split_s3(uri)
    if prefix and not prefix.endswith("/"):
        prefix += "/"
    pairs = [(p, k) for p, k in upload_layout(out_dir, outputs) if only is None or p.name in only]
    errors = []   # 파일 하나가 실패해도 나머지 증거는 올린다. 3개째면 S3 전체 장애로 보고 멈춘다(제한 시간)
    for p, key in pairs:
        if errors and p.name == "job_result.json":   # 상태가 아직 성공으로 적혀 있다 — 호출자가 고쳐서 다시 올린다
            break
        ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        if p.suffix in (".md", ".log", ".json"):
            ctype = {"md": "text/markdown", "log": "text/plain",
                     "json": "application/json"}[p.suffix[1:]] + "; charset=utf-8"
        try:
            s3.upload_file(str(p), bucket, prefix + key, ExtraArgs={"ContentType": ctype})
        except Exception as e:
            errors.append(e)
            if len(errors) == 3:
                break
    if errors:
        raise errors[0]
    return len(pairs)


class UploadStalled(Exception):
    pass


def upload_or_give_up(deadline, *a, **k) -> int:
    """업로드가 끝까지 멈추면 강제 종료(_hard_exit) 직전에 기다리기만 그만둔다 — 전에는 실패 기록도 실제 비용도 없이 죽어 예약 전액이 정산됐다.
    다시 올리지 않고 종료 시각도 늘리지 않는다. 남은 업로드 스레드는 프로세스와 함께 끝난다(__main__ 의 os._exit)."""
    if not deadline.ends:
        return upload_outputs(*a, **k)
    box = {}

    def work():
        try:
            box["n"] = upload_outputs(*a, **k)
        except BaseException as e:   # noqa: BLE001 — 부른 쪽으로 그대로 올린다
            box["e"] = e
    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(max(0, deadline.ends + HARD_GRACE_SEC - FINAL_WRITE_SEC - time.time()))
    if t.is_alive():
        deadline.interrupted = True
        raise UploadStalled("제한 시간 안에 끝나지 않음")
    if "e" in box:
        raise box["e"]
    return box["n"]


# ── Supabase 상태 기록 (선택) ─────────────────────────────────────────
def affected_rows(content_range: str | None) -> int | None:
    """PostgREST 쓰기 응답의 Content-Range → 바뀐 행 수. "0-0/1"·"*/0"(count=exact), "0-2/*"·"*/*"(count 없음).
    헤더가 없거나 형식을 모르면 None."""
    rng, sep, total = (content_range or "").strip().partition("/")
    if not sep:
        return None
    if total.isdigit():
        return int(total)
    if rng == "*":
        return 0
    lo, _, hi = rng.partition("-")
    return int(hi) - int(lo) + 1 if lo.isdigit() and hi.isdigit() else None


class JobStatus:
    """PostgREST 로 jobs 행을 갱신하고 job_steps 를 넣는다. 환경변수가 없으면 아무것도 안 한다.
    기록 실패는 경고만 남기고 errors 로 센다 — S3 의 job_result.json 이 결과의 원본 사본.
    로그에는 키·헤더를 넣지 않는다(메서드, 경로, HTTP 코드, 응답 본문 앞부분만)."""

    def __init__(self, url: str = "", key: str = "", session=None):
        if key.startswith("sb_publishable_"):
            print("⚠️ SUPABASE_SERVICE_ROLE_KEY 에 publishable 키가 들어옴 → 상태 기록 생략(sb_secret_ 키 필요)")
            key = ""
        self.url = url.rstrip("/")
        self.key = key
        self.session = session
        self.errors = 0
        self.last_http = None   # 마지막 호출의 HTTP 코드. None = 예외(연결 실패·시간 초과) 또는 꺼짐

    @classmethod
    def from_env(cls):
        url, key = os.getenv("SUPABASE_URL", ""), os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
        if bool(url) != bool(key):
            missing = "SUPABASE_SERVICE_ROLE_KEY" if url else "SUPABASE_URL"
            print(f"⚠️ {missing} 없음 → Supabase 상태 기록 꺼짐(SUPABASE_URL·SUPABASE_SERVICE_ROLE_KEY 둘 다 필요)")
        return cls(url, key)

    @property
    def enabled(self) -> bool:
        return bool(self.url and self.key)

    def error_count(self) -> int | None:
        """job_result.json 의 status_write_errors: 기록 꺼짐이면 None, 켜져 있으면 실패 횟수."""
        return self.errors if self.enabled else None

    def _fail(self, method, path, why):
        self.errors += 1
        print(f"⚠️ 상태 기록 실패 {method} {path}: {why}")

    def _call(self, method, path, body, prefer="return=minimal"):
        """성공하면 응답, 꺼져 있거나 실패하면 None."""
        if not self.enabled:
            return None
        try:
            if self.session is None:
                import requests
                self.session = requests.Session()
            headers = {"apikey": self.key, "Content-Type": "application/json", "Prefer": prefer}
            if not self.key.startswith("sb_"):   # 레거시 JWT 키만 Bearer 로도(새 sb_secret_ 키는 Bearer 에서 거부됨)
                headers["Authorization"] = f"Bearer {self.key}"
            r = self.session.request(
                method, f"{self.url}/rest/v1/{path}", json=body, timeout=10, headers=headers)
        except Exception as e:
            self.last_http = None
            self._fail(method, path, type(e).__name__)   # 예외 문자열은 요청 정보를 담을 수 있어 이름만
            return None
        self.last_http = r.status_code
        if r.status_code >= 300:
            self._fail(method, path, f"HTTP {r.status_code} {r.text[:200]}")
            return None
        return r

    def update(self, job_id: str, attempt_id: str | None = None, when_status: str = "running", **fields):
        """True = 1행 갱신, False = 0행(소유권 잃음)·행 수 확인 불가, None = 호출 실패(꺼짐·HTTP 오류·예외 — 다시 시도할 만함).
        attempt_id 가 있으면 그 시도가 아직 현재 running 일 때만 쓴다."""
        path = f"jobs?id=eq.{job_id}"
        if attempt_id:
            path += f"&status=eq.{when_status}&attempt_id=eq.{attempt_id}"
        r = self._call("PATCH", path, fields, prefer="return=minimal, count=exact")
        if r is None:
            return None
        n = affected_rows(r.headers.get("Content-Range"))
        if n == 0:
            self._fail("PATCH", path, "실행 세대 불일치 또는 갱신 대상 0행")
            return False
        if n is None:
            self._fail("PATCH", path, "갱신 행 수 확인 불가")
            return False
        return n == 1

    def update_retrying(self, job_id: str, attempt_id: str, **fields):
        """update 와 같다. 다만 일시 오류(예외·STATUS_TRANSIENT_HTTP)면 START_WRITE_TRIES 번까지 1·2·4초 뒤 다시 시도."""
        for i in range(START_WRITE_TRIES):
            if i:
                time.sleep(2 ** (i - 1))
            r = self.update(job_id, attempt_id=attempt_id, **fields)
            if r is not None or (self.last_http is not None and self.last_http not in STATUS_TRANSIENT_HTTP):
                return r
        return None

    def report_video_sec(self, job_id: str, attempt_id: str, sec: float) -> bool:
        """Sandbox 길이 비례 LLM 상한용(0015). 최선 노력: 실패해도 분석을 계속하고 status_write_errors 에 세지 않는다
        (길이가 없으면 예약의 LLM 몫이 상한 — 상한은 그대로 지켜진다)."""
        before = self.errors
        ok = bool(self.update(job_id, attempt_id=attempt_id, video_sec=round(sec, 3)))
        self.errors = before
        print(f"🎞️ 영상 길이 보고 {sec:.1f}초: {'반영' if ok else '미반영(정책 꺼짐·이전 Proxy·오류 — 분석은 계속)'}")
        return ok

    def add_steps(self, job_id: str, steps: list):
        if steps:
            self._call("POST", "job_steps", [dict(s, job_id=job_id) for s in steps])


# ── 쓰지 않는 Google 서비스 계정 키 ──────────────────────────────────
def drop_google_credentials() -> None:
    """GOOGLE_CREDENTIALS_JSON 이 주입돼 있으면 환경에서 지우기만 한다. 엔진은 Vision 을 API 키로 부르므로 파일로 쓰지 않고,
    키 내용이 하위 프로세스에 상속되지도 않게 한다."""
    os.environ.pop("GOOGLE_CREDENTIALS_JSON", None)


# ── 일시 장애 판정 ───────────────────────────────────────────────────
def transient_error(e: BaseException) -> tuple[bool, float | None]:
    """(일시 장애인가, 권장 대기 초). 엔진의 TransientAPIError 와 google-genai APIError(code 429·5xx)."""
    if hasattr(e, "retry_after"):   # mvp_ver_1_9_2.TransientAPIError (엔진 import 없이 판정)
        return True, e.retry_after
    if type(e).__module__.startswith("google.genai") and getattr(e, "code", None) in TRANSIENT_HTTP:
        return True, None
    return False, None


OPTIONAL_PURPOSES = ("case_summary", "case_search")   # ai #51: 필수 판정 밖의 기능. customer_result.py 와 같아야 한다


def split_optional(meta: dict, key: str) -> tuple[list, list]:
    """meta.similar_index[key](PM 142차) → (선택 기능 실패, 필수로 되돌릴 기록). 허용한 용도이고 단계가 other 인 기록만 선택으로 믿는다 —
    엔진이 필수 실패를 잘못 넣어도 정상으로 보이지 않게, 나머지는 영향 범위를 모르는 필수 실패(other)로 읽는다."""
    idx = meta.get("similar_index")
    raw = idx.get(key) if isinstance(idx, dict) else idx   # 칸 자체가 깨졌으면 아래에서 필수 실패로 읽는다
    if not raw:
        return [], []
    good = [e for e in raw if isinstance(e, dict) and e.get("purpose") in OPTIONAL_PURPOSES
            and e.get("stage") == "other"] if isinstance(raw, list) else []
    return good, [] if isinstance(raw, list) and len(good) == len(raw) else [{"stage": "other"}]


_CODE_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}\Z")   # 상태·이유·모델 이름 꼴. 문장(공백·한글)이면 엔진이 오류 원문을 넣은 것


def _code(v):
    """엔진이 쓴 값을 증거에 옮길 때: 코드 꼴만 그대로, 그 밖은 고정 값 — 오류 원문(고객 발화·서버 경로)을 결과 파일에 남기지 않는다."""
    return str(v) if isinstance(v, (str, int)) and not isinstance(v, bool) and _CODE_RE.match(str(v)) else "UNKNOWN_CODE"


def casedb_search(meta: dict) -> dict | None:
    """엔진의 meta.similar_index → job_result.casedb.search. 작업 상태에는 반영하지 않고 증거만 남긴다(Proxy 는 예산 거부를 DB 에 남기지 않는다).
    정해진 칸만, 코드 꼴 값만 옮긴다. 옛 엔진처럼 검색 상태가 없으면 None — 성공이나 '사례 없음'으로 추정하지 않는다.
    rejected = 선택 기능 실패로 믿지 않아 필수 실패로 되돌린 기록(어느 목록의 무엇이었는지 — 원인 추적용)."""
    idx = meta.get("similar_index")
    if not isinstance(idx, dict):
        return None
    lists, rejected = {}, []
    for key in ("llm_budget_exceeded", "llm_result_unknown"):
        good = split_optional(meta, key)[0]
        lists[key] = [{k: _code(e[k]) for k in ("stage", "scope", "reason", "model", "purpose") if e.get(k)} for e in good]
        raw = idx.get(key)
        for e in (raw if isinstance(raw, list) else [raw] if raw else []):
            if not any(e is g for g in good):
                rejected.append({"list": key, **({k: _code(e[k]) for k in ("stage", "purpose") if e.get(k)} if isinstance(e, dict) else {})})
    if not idx.get("status") and not any(lists.values()) and not rejected:
        return None
    text = {k: _code(idx[k]) if idx.get(k) else None for k in ("status", "reason")}
    return {**text, "limits": [_code(x) for x in idx["limits"][:16]] if isinstance(idx.get("limits"), list) else [], **lists,
            "rejected": rejected[:16]}


def tier2_held_entry(a: dict) -> bool:
    """판정이 끝나지 않은 Tier2 문장인가: 보류, 또는 라벨을 읽지 못해 기각됐는데 등급이 DANGER 이거나 등급도 읽지 못한 것
    (PM 60차 D60-07·61차 2절 — 확정 위험도 SAFE 도 아니다). customer_result.tier2_held_entry 와 같아야 한다."""
    return a.get("adjudication") == "unverified" or (
        a.get("adjudication") == "label_rejected" and a.get("severity") not in ("WARNING", "CAUTION", "NONE"))


def quality_issues(report: dict) -> tuple[dict, list, list]:
    """(기록용 요약, retry_later 사유, failed 사유).

    unverified·NATAM failed 라도 transient 표시가 없으면 다시 돌리지 않는다.
    영구 실패가 하나라도 있으면 일시 장애 건도 재시도 목록에서 뺀다.
    """
    meta = report.get("meta") or {}
    natam = meta.get("natam_evaluation_status")
    adjudicated = (report.get("two_tier") or {}).get("adjudicated") or []
    unverified = [a for a in adjudicated if tier2_held_entry(a)]
    budget_n = sum(1 for a in unverified if a.get("hold_reason") == "budget_exceeded")   # 엔진 v2.3.5(E2): Proxy 예산 소진 보류
    # 예산 보류는 transient 표시가 같이 있어도 예산 쪽에만 센다(두 번 세면 영구 실패 수가 줄어든다, C15 W4)
    transient_n = sum(1 for a in unverified if a.get("transient") and a.get("hold_reason") != "budget_exceeded")
    # 한 번에 물을 수 있는 수를 넘어 Tier2 에 묻지도 못한 문장은 adjudicated 에 없고 risk_scoring.tier2_hold.count 에만 있다(PM 95차 C45)
    n = ((report.get("risk_scoring") or {}).get("tier2_hold") or {}).get("count")
    unasked = max(0, n - len(unverified)) if type(n) is int else 0
    permanent_n = len(unverified) - transient_n - budget_n + unasked
    _, bad_budget = split_optional(meta, "llm_budget_exceeded")
    _, bad_unknown = split_optional(meta, "llm_result_unknown")
    retry, fail = [], []
    if natam == "failed":
        (retry if meta.get("natam_transient") else fail).append(
            "NATAM 평가 일시 장애" if meta.get("natam_transient") else "NATAM 평가 실패(전 항목 미판정)")
    elif natam == "partial" and meta.get("natam_transient") and meta.get("natam_failed_axes"):
        # 축 일부가 429·5xx 로 미검사 → 다시 돌리면 채워질 수 있다. 영구 미검사·판정 불가는 run_job 에서 partial
        retry.append(f"NATAM {'·'.join(meta['natam_failed_axes'])}축 일시 장애")
    if transient_n:
        retry.append(f"Tier2 일시 장애 {transient_n}건")
    if permanent_n:
        fail.append(f"Tier2 판정 보류 {permanent_n}건")
    if fail:
        fail = retry + fail   # 영구 실패가 있으면 일시 장애 사유만 남기고 재시도는 하지 않는다
        retry = []
    refine_n = meta.get("refine_failed_segments")   # 교정하지 못해 원문 그대로 분석한 구간 수(기록만 — 상태·등급은 그대로)
    return {
        **({"refine_failed_segments": refine_n} if type(refine_n) is int and refine_n >= 0 else {}),
        "natam_evaluation_status": natam,
        "tier2_unverified": len(unverified),
        "tier2_transient": transient_n,
        "tier2_rejected_held": sum(1 for a in unverified if a["adjudication"] == "label_rejected"),
        "tier2_budget_held": budget_n,
        "llm_budget_exceeded": sorted({str(e.get("stage") or "other") for e in [*(meta.get("llm_budget_exceeded") or []), *bad_budget]
                                       if isinstance(e, dict)}),
        # R-4e(PM R-D4): 엔진이 결과 불명확 재시도 상한(논리 호출당 2번)을 다 쓴 단계. 엔진이 아직 안 내보내면 빈 목록
        "llm_result_unknown": sorted({str(e.get("stage") or "other") for e in [*(meta.get("llm_result_unknown") or []), *bad_unknown]
                                      if isinstance(e, dict)}),
    }, retry, fail


RISKY_LEVELS = ("CARE", "ALERT", "DANGER", "CRITICAL")


def has_valid_judgment(report: dict) -> bool:
    """A·B 축에 유효한 판정이 하나라도 있나 — 검사 완료 + 등급('위험 없음'도 유효), 또는 일부 구간을 못 봤어도(UNCERTAIN) 확정 히트로 나온 CARE 이상 등급.
    C 축 기록과 저작권 결과(B03 = copyright_detector)는 필수 판정이 아니므로 세지 않는다. 항목 정보가 없으면 False(추정하지 않는다).
    PM 64차: 장르 분류만 실패하면 항목은 판정 불가(UNCERTAIN)로 적히지만 기본 라벨 검사는 끝났다 — 엔진이 genre_status.judged_items 에 적은 항목은 유효하다."""
    if (report.get("meta") or {}).get("natam_evaluation_status") not in ("ok", "partial"):
        return False
    scoring = report.get("risk_scoring")
    items = scoring.get("items") if isinstance(scoring, dict) else None
    genre = scoring.get("genre_status") if isinstance(scoring, dict) else None
    done = genre.get("judged_items") if isinstance(genre, dict) else None
    done = [c for c in done if isinstance(c, str)] if isinstance(done, list) else []
    return isinstance(items, dict) and any(
        code[:1] in ("A", "B") and isinstance(v, dict) and v.get("status_reason") != "copyright_detector"
        and (v.get("level") in {"CHECKED": ("SAFE",) + RISKY_LEVELS, "UNCERTAIN": RISKY_LEVELS}.get(v.get("status"), ())
             # 전사 누락(PM 105차 4항)이나 필수 Tier2 실패(PM12300 6절, UNCERTAIN)로 최종 등급만 거뒀다 — 항목 판정은 했다
             or v.get("status") in ("CHECKED", "UNCERTAIN") and v.get("judged_level") == "SAFE"
             or code in done and v.get("status") == "UNCERTAIN" and not v.get("hold_count"))
        for code, v in items.items())


def axis_completeness(report: dict) -> dict:
    """C-12(PM 2026-12-18): 축별 검사 완전성 — 엔진이 이미 낸 축 정보(risk_scoring.axes, 옛 형식은 natam_risk.axes)를 옮겨 적기만 한다.
    등급·작업 상태 계산은 바꾸지 않는다. 축 정보가 없는 옛 엔진 결과는 {}."""
    axes = next((x["axes"] for x in (report.get("risk_scoring"), report.get("natam_risk"))
                 if isinstance(x, dict) and isinstance(x.get("axes"), dict)), {})
    return {a: {"complete": not v.get("incomplete"), "record_only": bool(v.get("record_only")),
                "incomplete_items": list(v.get("incomplete_items") or [])}
            for a, v in sorted(axes.items()) if isinstance(v, dict)}


RECORD_ONLY_PARTIAL = "PARTIAL_RECORD_ONLY"   # jobs.error 앞머리(C-12) — 최종 등급 축은 완전, 기록 전용 축만 판정 불가
BUDGET_EXCEEDED = "LLM_BUDGET_EXCEEDED"   # jobs.error 앞머리 — 실패 분류·원장 정산 기록이 이것으로 예산 소진을 가른다
# jobs.error 앞머리 — LLM 호출 결과 불명확(공급자 과금 여부 모름) 재시도 상한 소진(R-4e, PM R-D4 2026-12-18).
# 자동 재실행(retry_later)하지 않는다: 같은 분석을 다시 돌리면 새 예약으로 또 과금된다
RESULT_UNKNOWN = "LLM_RESULT_UNKNOWN"
_UNKNOWN_RE = re.compile(r"lavcca-proxy: (UPSTREAM_ERROR|SIGNER_UPSTREAM)\b")
# 요청을 보낸 뒤 응답을 잃은 httpx 예외. 연결 전 실패(ConnectError·ConnectTimeout·PoolTimeout)는 과금이 없으므로 넣지 않는다
# shortcut: httpx 예외만 본다(지금 SDK 의 전송 계층), SDK 가 다른 전송 계층을 쓰면 목록을 늘린다
_LOST_AFTER_SEND = {"ReadTimeout", "WriteTimeout", "ReadError", "WriteError", "CloseError", "RemoteProtocolError"}


# Proxy 가 Gemini 생성 호출 전에 스스로 거절한 코드 = 과금 없음이 확실하다(countTokens 는 무료)
_UNSENT_RE = re.compile(r"lavcca-proxy: (LLM_BUDGET_BUSY|TOO_MANY_INFLIGHT|COUNT_TOKENS_RATE|COUNT_TOKENS_FAILED)\b")


def not_billed(e: BaseException | None) -> bool:
    """마지막 실패가 보내기 전이었음이 확실한가(PM 60차: 이때만 자동 재실행). 상태 코드(429·500·503)만으로는 미과금으로 보지 않는다.
    shortcut: 마지막 예외만 본다, 엔진이 첫 과금 불명확에서 멈추기 전에는 그 앞 시도의 과금 여부를 알 수 없다."""
    seen = 0
    while e is not None and seen < 5:
        if _UNSENT_RE.search(str(e)):
            return True
        if type(e).__module__.split(".")[0] == "httpx":
            return type(e).__name__ in ("ConnectError", "ConnectTimeout", "PoolTimeout")
        e, seen = e.__cause__ or e.__context__, seen + 1
    return False


def result_unknown(e: BaseException | None) -> bool:
    """마지막 예외(감싼 원인 포함)가 Proxy 504 UPSTREAM_ERROR·signer 502 SIGNER_UPSTREAM, 또는 보낸 뒤 끊김·시간 초과인가.
    엔진(ai #32)은 2번째 결과 불명확에서 그 예외를 그대로(또는 TransientAPIError 로 메시지째 감싸) 올린다."""
    seen = 0
    while e is not None and seen < 5:
        if _UNKNOWN_RE.search(str(e)):
            return True
        if type(e).__module__.split(".")[0] == "httpx":   # 엔진이 TransientAPIError 로 감싸도 원인(from e)에 남는다
            return type(e).__name__ in _LOST_AFTER_SEND
        e, seen = e.__cause__ or e.__context__, seen + 1
    return False


# ── 제한 시간·중지 신호 ──────────────────────────────────────────────
class WorkerInterrupted(BaseException):
    """제한 시간 초과(SIGALRM)·중지 요청(SIGTERM). 엔진 곳곳의 `except Exception` 에 삼켜지지 않게 BaseException."""

    def __init__(self, status: str, reason: str):
        super().__init__(reason)
        self.status = status
        self.reason = reason


class VideoRejected(WorkerInterrupted):
    """엔진 전에 거부한 입력(길이 초과·읽기 불가). 재시도해도 같으므로 failed. code 는 jobs.error 앞머리."""

    def __init__(self, code: str, reason: str):
        super().__init__("failed", f"{code}: {reason}")
        self.code = code


MAX_VIDEO_SEC_CAP = 1800   # 비용 예약(0011 estimate_params.max_video_sec)이 이 길이를 기준으로 LLM 상한을 잡는다 — 넘게 설정할 수 없다
VIDEO_TOLERANCE_SEC = 1    # 정책 30분에 대한 기술적 허용 오차(PM 승인). mkv·webm 은 오디오 패딩으로 명목 길이보다 0.01~0.13초 길게 잰다.
                           # 0011 estimate_params.video_tolerance_sec 와 같아야 한다(예약의 LLM 상한이 1801초 기준)


def max_video_sec() -> int:
    v = os.getenv("MAX_VIDEO_SEC", str(MAX_VIDEO_SEC_CAP))
    try:
        n = int(v)
    except ValueError:
        n = 0
    if not 1 <= n <= MAX_VIDEO_SEC_CAP:
        raise ServerConfigError(f"MAX_VIDEO_SEC 는 1~{MAX_VIDEO_SEC_CAP}: {v!r}")   # 설정 오류면 분석하지 않는다(failed)
    return n


# FFmpeg 은 확장자가 아니라 내용으로 형식을 고른다 → 이름만 .mp4 인 DASH·HLS·concat 을 열지 않게 엔진 media_input.py 와 같은 값으로 묶는다
# (엔진은 이 검사 뒤에 로드되므로 import 하지 않는다). api.py 업로드 허용 확장자 8종이 모두 이 다섯 디먹서로 열린다.
PROBE_INPUT_ARGS = ["-protocol_whitelist", "file", "-format_whitelist", "mov,matroska,avi,mp3,wav"]


def probe_duration(path, run=subprocess.run) -> float | None:
    """ffprobe 로 컨테이너 길이(초). 읽을 수 없으면(ffprobe 오류·시간 초과·숫자 아님·0 이하) None.
    전체 길이 표가 없는 VBR MP3 는 ffprobe 가 비트레이트로 길이를 어림해 크게 틀린다(실제 300초 → 140초·670초) →
    그때만 마지막 소리 패킷의 시각으로 잰다."""
    try:
        r = run(["ffprobe", "-v", "warning", *PROBE_INPUT_ARGS, "-show_entries", "format=duration",
                 "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
                capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    try:
        d = float((r.stdout or "").strip().splitlines()[0])
    except (ValueError, IndexError):
        return None
    if "Estimating duration from bitrate" in (getattr(r, "stderr", None) or ""):
        d = _last_audio_sec(path, run) or d
    return d if math.isfinite(d) and d > 0 else None


def _last_audio_sec(path, run=subprocess.run) -> float | None:
    """마지막 소리 패킷이 끝나는 시각(초). 디코드하지 않으므로 빠르다. 못 읽으면 None."""
    try:
        r = run(["ffprobe", "-v", "quiet", *PROBE_INPUT_ARGS, "-select_streams", "a:0", "-show_entries", "packet=pts_time,duration_time",
                 "-of", "csv=p=0", str(path)], capture_output=True, text=True, timeout=60)
        a, b = (r.stdout or "").strip().splitlines()[-1].split(",")[:2]
        return float(a) + float(b)
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


LENGTH_MISMATCH_SEC = 2


def hold_length_mismatch(report: dict, sec: float) -> dict | None:
    """엔진이 읽은 길이가 워커가 잰 길이와 다르면 그 차이를 전사 못 한 구간으로 적는다(N-002, PM11700 2절). 적은 구간을 돌려준다.
    짧게 읽었으면 뒷부분을 보내지 않은 것이고, 길게 읽었으면 무엇을 들었는지 확실하지 않다. SAFE 를 거두고 위험은 남기는 일은 엔진의 rollup 이 한다."""
    meta, scoring = report.get("meta"), report.get("risk_scoring")
    heard = meta.get("duration_sec") if isinstance(meta, dict) else None
    if not isinstance(heard, (int, float)) or isinstance(heard, bool) or abs(heard - sec) <= LENGTH_MISMATCH_SEC \
            or not isinstance(scoring, dict) or not isinstance(scoring.get("items"), dict):
        return None
    lo, hi = sorted((float(heard), float(sec)))
    gaps = scoring.get("transcript_gaps") or []
    if any(isinstance(g, dict) and g.get("start", hi) <= lo + LENGTH_MISMATCH_SEC   # 칸이 없으면 덮지 않은 것으로 본다(end=None 은 끝까지)
           and (g.get("end", lo) is None or g.get("end", lo) >= hi - LENGTH_MISMATCH_SEC) for g in gaps):
        return None   # 엔진이 이미 못 들은 구간으로 적었다
    gap = {"start": round(lo, 2), "end": round(hi, 2), "reason": "transcript_truncated" if heard < sec else "transcript_skipped", "cause": "length_mismatch"}
    import risk_labels   # 엔진 폴더(PYTHONPATH). 엔진을 부른 뒤에만 온다
    scoring["transcript_gaps"] = [*gaps, gap]
    speech = (scoring.get("scan_scope") or {}).get("speech")
    if isinstance(speech, dict) and speech.get("status") == "checked":
        speech.update(status="partial", reason="transcript_gaps")
    unchecked = (report.get("rule_scan") or {}).get("unchecked")
    if isinstance(unchecked, list) and "speech" not in unchecked:
        unchecked.append("speech")
    risk_labels.rollup(scoring)
    meta.update(transcript_gaps=scoring["transcript_gaps"], natam_evaluation_status=scoring["evaluation_status"])
    print(f"⚠️ 엔진이 읽은 길이 {heard}초 ≠ 잰 길이 {sec}초 → {gap['start']}~{gap['end']}초 미검사로 표시")
    return gap


REMUX_TIMEOUT_SEC = 120   # 다시 싸기와 비교 각각의 상한
# 크롬의 AV1·H.264 녹화는 다시 싸면 그림은 같고 패킷 포장(구분 표시·길이 칸)만 바뀐다 → 비교할 때만 양쪽 포장을 맞춘다(크롬 159 실측)
REMUX_SAME_WRAP = {"av1": "av1_metadata=td=remove", "h264": "h264_mp4toannexb,filter_units=remove_types=7|8|9"}


def remux_webm(path, dest_dir: Path, run=subprocess.run) -> Path:
    """브라우저가 조각으로 녹화한 WebM 은 길이가 적혀 있지 않다 → 재인코딩 없이 다시 싸서 길이를 만든다(PM11900 11절). 원본은 그대로 둔다.
    손상·잘림의 흔적이 있거나 내용이 달라지면 원본 경로를 돌려준다 — 뒤의 길이 확인이 전처럼 거절해 손상이 정상 길이로 숨지 않는다."""
    path, out = Path(path), Path(dest_dir) / "remux" / Path(path).name   # 파일 이름이 리포트 이름이 되므로 유지
    size = path.stat().st_size
    if shutil.disk_usage(dest_dir).free < 2 * size + (64 << 20):   # 우리 쪽 원인 — 고객 파일 문제로 적지 않는다
        raise WorkerInterrupted("failed", "워커 시작 실패: 임시 공간 부족(길이 복구)")
    out.parent.mkdir()
    pick, digest = ["-map", "0:v?", "-map", "0:a?", "-c", "copy"], ["-f", "streamhash", "-hash", "sha256", "-"]
    head, limits = ["ffmpeg", "-nostdin", "-v", "error", *PROBE_INPUT_ARGS, "-i"], {"capture_output": True, "text": True, "timeout": REMUX_TIMEOUT_SEC}
    done = False
    try:
        codec = run(["ffprobe", "-v", "error", *PROBE_INPUT_ARGS, "-select_streams", "v:0", "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(path)],
                    **limits).stdout.strip()
        digest = [*(["-bsf:v", REMUX_SAME_WRAP[codec]] if codec in REMUX_SAME_WRAP else []), *digest]
        # matroska: 크롬은 .webm 에 H.264 도 담는데 webm 출력은 이를 거부한다. -fs 는 임시 공간 상한(넘으면 잘려 아래 비교에서 걸린다)
        a = run([*head, str(path), *pick, "-fs", str(2 * size + (32 << 20)), "-f", "matroska", str(out), *pick, *digest], **limits)
        b = run([*head, str(out), *pick, *digest], **limits)
        # ffmpeg 8.0.1 은 멀쩡한 Opus 소리의 끝에서도 오류 한 줄을 찍어 여기서 전부 거절된다(지금 이미지의 7.1.6 은 아님) → 바탕을 8 로 올리기 전에 고친다
        done = a.returncode == b.returncode == 0 and bool(a.stdout) and a.stdout == b.stdout and not (a.stderr or b.stderr)
    except subprocess.TimeoutExpired:
        raise WorkerInterrupted("failed", "제한 시간 안에 파일 길이를 복구하지 못함") from None
    finally:
        if not done:
            shutil.rmtree(out.parent, ignore_errors=True)
    if not done:
        print("⚠️ WebM 길이 복구 안 함: 손상 흔적이 있거나 다시 싼 내용이 원본과 다름")
    return out if done else path


def check_duration(path, limit_sec: int, probe=None) -> float:
    d = (probe or probe_duration)(path)
    if d is None:
        raise VideoRejected("VIDEO_UNREADABLE", "영상 길이를 읽을 수 없음(ffprobe)")
    if d > limit_sec + VIDEO_TOLERANCE_SEC:
        raise VideoRejected("VIDEO_TOO_LONG", f"영상 길이 {d:.1f}초 > 상한 {limit_sec}초(+허용 {VIDEO_TOLERANCE_SEC}초)")
    return round(d, 1)


class Deadline:
    """main 동안만 신호 처리기를 바꾼다. 끝나면(disarm) 원래대로 — 테스트·재호출에 남지 않게."""

    def __init__(self, timeout_sec: int):
        self.timeout_sec = timeout_sec
        self.ends = time.time() + timeout_sec if timeout_sec > 0 else None   # epoch 초
        self.interrupted = False
        self._old = {}
        self._hard = None

    def _raise(self, status, reason):
        def handler(signum, frame):
            self.soften()          # 한 번만 — 정리·업로드 중 다시 끊기지 않게
            self.interrupted = True
            raise WorkerInterrupted(status, reason)
        return handler

    def arm(self):
        if threading.current_thread() is not threading.main_thread():
            return self
        self._old[signal.SIGTERM] = signal.signal(
            signal.SIGTERM, self._raise("retry_later", "태스크 중지 요청(SIGTERM)"))
        if self.timeout_sec > 0:
            if hasattr(signal, "SIGALRM"):
                self._old[signal.SIGALRM] = signal.signal(
                    signal.SIGALRM, self._raise("failed", f"제한 시간 {self.timeout_sec}초 초과"))
                signal.alarm(self.timeout_sec)
            self._hard = threading.Timer(self.timeout_sec + HARD_GRACE_SEC, self._hard_exit)
            self._hard.daemon = True
            self._hard.start()
        return self

    def _hard_exit(self):
        print(f"⛔ 제한 시간 {self.timeout_sec}+{HARD_GRACE_SEC}초 초과 → 강제 종료", flush=True)
        os._exit(EXIT_HARD_TIMEOUT)

    def soften(self):
        """분석이 끝난 뒤: 시간 제한 신호는 끄고 SIGTERM 은 무시(업로드·상태 기록을 마치게)."""
        if getattr(signal, "SIGALRM", None) in self._old:
            signal.alarm(0)
        if self._old:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)

    def disarm(self):
        if getattr(signal, "SIGALRM", None) in self._old:
            signal.alarm(0)
        for sig, old in self._old.items():
            signal.signal(sig, old)
        self._old.clear()
        if self._hard is not None:
            self._hard.cancel()


def engine_stop(fn, deadline: Deadline | None) -> dict:
    """작업 종료 시각(epoch 초, 여유를 빼지 않은 값)을 받는 엔진에만 넘긴다 — 엔진이 자기 시계로 다시 재면 내려받기에 쓴 만큼 늦게 끝난다."""
    return {"stop_at": deadline.ends} if deadline and deadline.ends and "stop_at" in inspect.signature(fn).parameters else {}


def copyright_runner(v193, job_id: str, deadline: Deadline | None):
    """저작권 검사는 제한 시간 전에 리포트를 쓰고 올릴 시간(HARD_GRACE_SEC)을 남기고 끝낸다 — 전에는 검사가 늦으면 제한 시간에 걸려
    이미 끝난 위험 분석까지 버렸다(PM 70차 3절). stop_at 을 받지 않는 엔진은 전처럼 끝까지 기다린다."""
    stop = {}
    if deadline and deadline.ends and "stop_at" in inspect.signature(v193.CopyrightRunner).parameters:
        stop["stop_at"] = deadline.ends - HARD_GRACE_SEC
    return v193.CopyrightRunner(job_id=job_id, **stop)


# ── 실행 ────────────────────────────────────────────────────────────
REQUIRED_ENV = ("GEMINI_API_KEY",)


SERVER_CONFIG = "서버 설정 오류"   # jobs.error 앞머리(PM12100 4.4절). customer_result.SERVER_CONFIG 와 글자가 같아야 한다


class ServerConfigError(RuntimeError):
    """허용되지 않은 서버 설정 때문에 분석을 시작하지 못함. 고객 입력 문제가 아니다."""


def config_error(e: BaseException) -> bool:
    """서버 설정 오류인가: 워커의 설정 검사, 또는 엔진이 import 때 내는 "설정 오류: …"(엔진 _env_*). 그 밖의 시작 실패(꾸러미 누락 등)는 아니다."""
    return isinstance(e, ServerConfigError) or isinstance(e, RuntimeError) and str(e).startswith("설정 오류: ")


def require_env(names) -> None:
    """빈 시크릿(키만 있고 값이 빈 문자열)으로 시작한 태스크를 분석 전에 failed 로 끝낸다. 값은 출력하지 않는다."""
    missing = [n for n in names if not os.getenv(n, "").strip()]
    if missing:
        raise ServerConfigError("필수 환경변수 비어 있음: " + ", ".join(missing))


def check_vision_route(engine: Path) -> None:
    """Vision 을 공용 Proxy 로 보내는 설정(VISION_API_URL)인데 엔진이 그 값을 읽지 않으면 분석 전에 멈춘다.
    저작권 검사기는 하위 프로세스라 여기서 주소를 바꿔 넣을 수 없다 — 환경변수만 전달된다."""
    if os.getenv("VISION_API_URL", "").strip():
        src = engine / "copyright_detector/utils/google_vision_searcher.py"
        if 'getenv("VISION_API_URL"' not in src.read_text(encoding="utf-8"):
            raise ServerConfigError("엔진이 VISION_API_URL 을 읽지 않음 — Vision Proxy 를 끄거나 엔진을 바꾼다")


def require_proxy_route(attempt_id: str | None) -> None:
    """관리형 실행(dispatcher 가 --attempt-id 를 준다)의 유료 요청은 signer → Proxy 로만 나간다(PM 99차 C16·C41).
    직접 보내면 원장에 남지 않고, 정산이 엔진 추정액이라 포기한 호출의 비용이 빠진다. 로컬 실행은 그대로."""
    if not attempt_id:
        return
    vision = os.getenv("VISION_API_URL", "").strip()
    if not _is_loopback(os.getenv("GOOGLE_GEMINI_BASE_URL", "")) or vision and not _is_loopback(vision) \
            or os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "").strip().lower() in ("1", "true"):   # SDK 가 이 값을 보면 위 주소를 쓰지 않는다
        raise ServerConfigError("유료 요청이 Proxy 를 거치지 않는 설정 — PublicLlmProxy 를 켜고 배포한다")


def scope_transcribe_prefix(job_id: str) -> str:
    """AWS_TRANSCRIBE_S3(s3://버킷/접두사/)가 있으면 끝에 {job_id}/ 를 붙인다(작업별 임시 오디오 경로)."""
    base = os.getenv("AWS_TRANSCRIBE_S3", "")
    if not base:
        return ""
    scoped = base.rstrip("/") + f"/{job_id}/"
    os.environ["AWS_TRANSCRIBE_S3"] = scoped
    return scoped


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="NATAM 분석 워커 (영상 1개)")
    p.add_argument("--job-id", required=True, help="영문·숫자·_- 1~64자")
    p.add_argument("--input", required=True, help="로컬 영상/오디오 파일 경로 또는 s3://버킷/키")
    p.add_argument("--output-dir", required=True, help="결과를 쓸 폴더(없으면 만든다)")
    p.add_argument("--output-s3", help="끝난 뒤 결과 폴더를 올릴 s3://버킷/접두사/")
    p.add_argument("--no-copyright", action="store_true", help="저작권 분석 생략")
    p.add_argument("--genre", help="리스크 라벨 장르 세트: auto 또는 G01~G20 (없으면 엔진 기본값)")
    p.add_argument("--max-video-sec", type=int, help="이 작업의 영상 길이 상한(초). env MAX_VIDEO_SEC 보다 낮출 수만 있다(고객 작업 900)")
    p.add_argument("--attempt-id", help="dispatcher 가 부여한 실행 시도 uuid(jobs.attempt_id) — ECS 실행에 필수")
    p.add_argument("--timeout-sec", type=int, default=int(os.getenv("WORKER_TIMEOUT_SEC", "3600")),
                   help="작업 전체 제한 시간(초, 0=끔). 기본 env WORKER_TIMEOUT_SEC 또는 3600")
    a = p.parse_args(argv)
    if a.timeout_sec < 0:
        p.error("--timeout-sec 는 0 이상")
    if not JOB_ID_RE.match(a.job_id):
        p.error("--job-id 는 영문·숫자·_- 1~64자")
    if a.max_video_sec is not None and not 1 <= a.max_video_sec <= MAX_VIDEO_SEC_CAP:
        p.error(f"--max-video-sec 는 1~{MAX_VIDEO_SEC_CAP}")
    if a.genre is not None and not GENRE_RE.match(a.genre):
        p.error("--genre 는 auto 또는 G01~G20")
    if a.attempt_id is not None:
        if not ATTEMPT_ID_RE.match(a.attempt_id):
            p.error("--attempt-id 는 소문자 uuid")
        # 결과는 이 작업·이 시도의 폴더에만 — 다른 시도의 결과를 덮거나 섞지 않게
        if a.output_s3 and not a.output_s3.rstrip("/").endswith(f"/{a.job_id}/attempts/{a.attempt_id}"):
            p.error("--output-s3 는 .../{job_id}/attempts/{attempt_id}/ 이어야 함")
    try:
        if a.input.startswith("s3://"):
            split_s3(a.input)
        if a.output_s3:
            split_s3(a.output_s3)
    except ValueError as e:
        p.error(str(e))
    if not a.input.startswith("s3://"):
        a.input = Path(a.input).resolve()
        if not a.input.is_file():
            p.error(f"입력 파일 없음: {a.input}")
    a.output_dir = Path(a.output_dir).resolve()
    return a


_PATH_RE = re.compile(r"""(['"])(?:s3:/)?/[^'"\n]+\1|(?:s3:/|(?<![\w.:/]))/[^\s'",;)]*[^\s'",;):]""")


def safe_error(e: BaseException, source="") -> str:
    """작업 오류·로그에 남길 예외 글(K-03): 종류·코드·요청 번호는 두고 파일 이름과 경로만 가린다."""
    name = Path(str(source)).name
    text = f"{type(e).__name__}: {e}"
    return _PATH_RE.sub("<경로>", text.replace(name, "<파일>") if name else text)


def log_error(e: BaseException, source="") -> None:
    """traceback.print_exc 대신: 코드 위치는 그대로, 예외 글은 가려서(원인 예외까지) 남긴다."""
    while e is not None:
        print("".join(traceback.format_tb(e.__traceback__)) + safe_error(e, source), file=sys.stderr)
        e = e.__cause__ or (None if e.__suppress_context__ else e.__context__)


def engine_ref() -> str | None:
    """이 이미지에 겹친 엔진 커밋(L-03). 내부 기록(job_result.json)에만 쓴다. 파일이 없으면 None = 모름."""
    try:
        return (Path(__file__).with_name("ai-engine.ref").read_text(encoding="utf-8").strip() or None)
    except OSError:
        return None


def run_job(args) -> dict:
    out = args.output_dir
    out.mkdir(parents=True, exist_ok=True)
    do_copyright = not args.no_copyright

    result = {
        "job_id": args.job_id,
        "engine_ref": engine_ref(),
        "status": "failed",
        "input": str(args.input),
        "copyright_requested": do_copyright,
        "genre_requested": args.genre,
        "copyright_ok": None,
        "pdf_ok": None,   # None = 리포트 생성까지 가지 못함
        "outputs": {},
        "casedb": {"download": None, "search": None},   # None = 거기까지 가지 못함('사용 안 함'·'성공'으로 추정하지 않는다)
        "steps": [],
        "started_at": _now(),
    }
    steps = Steps()
    system = None
    runner = None
    engine_started = False   # 엔진이 시작되기 전에 멈춘 것만 과금 없음이 확실하다
    tmp = None
    try:
        for k in CASEDB_ENV:   # 물려받은 값이 이번 결과로 읽히지 않게
            os.environ.pop(k, None)
        # 유료 AWS 전사는 원장 밖이다 → 배포 설정이 빠졌거나 틀려도 켜지지 않게 여기서 끈다(PM 89차). 엔진은 "aws" 일 때만 쓴다
        os.environ["TRANSCRIBE_FALLBACK"] = "off"
        # 엔진이 import 시점에 읽으므로 그 전에: Transcribe 임시 오디오를 transcribe-tmp/{job_id}/ 아래로
        scope_transcribe_prefix(args.job_id)
        # 무거운 import(whisper·torch·faiss·cv2)는 인자 검사 뒤에
        try:
            import mvp_ver_1_9_3 as v193
        except ValueError as e:   # 숫자 설정에 숫자가 아닌 값. 엔진이 이름을 적지 않는 설정은 로그의 코드 위치로 찾는다
            raise ServerConfigError(f"엔진 설정값 형식 오류: {e}") from e
        mvp = v193.mvp
        check_vision_route(Path(__file__).resolve().parent)   # 이미지의 /app = 엔진 루트 + worker.py
        require_proxy_route(args.attempt_id)   # .env 로드 뒤
        require_env(REQUIRED_ENV)   # .env 로드(엔진 import) 뒤, 다운로드·분석 전
        result["similar_cases_index"] = "not configured"
        set_casedb_download(result, "not_configured")   # 엔진 import(.env 로드) 뒤, 엔진 생성 전
        # 이미지의 /app = 엔진 루트 + worker.py → 엔진(similar_case_engine.DATA_DIR)이 읽는 casedb/ 와 같은 곳
        dest, outcome = Path(__file__).resolve().parent / "casedb", None
        if os.getenv("CASEDB_S3_URI", "").strip():
            set_casedb_download(result, "failed", "DOWNLOAD_FAILED")   # 끝까지 받아야 ok — 도중에 중지돼도 '사용 안 함'으로 남지 않는다
            try:
                outcome = result["similar_cases_index"] = steps.run("casedb", install_casedb, os.environ["CASEDB_S3_URI"].strip(), dest)
            except Exception as e:   # 인덱스 없이도 분석은 된다(유사 사례만 빠짐) — 작업을 실패시키지 않는다
                outcome, result["similar_cases_index"] = e, f"error: {type(e).__name__}"
            if outcome == "ok":
                set_casedb_download(result, "ok")
            else:
                set_casedb_download(result, "failed", casedb_failure(outcome))
            print(f"📚 유사 사례 인덱스: {result['similar_cases_index']}")
        # 받지 못했거나, 관리형 실행(dispatcher 가 --attempt-id 를 준다)에서 쓰지 않기로 한 작업.
        # 주소도 시도 번호도 없는 직접 실행은 사용자가 사례집을 넣어 둔 것일 수 있다 → 그대로 둔다
        if result["casedb"]["download"]["status"] == "failed" or (outcome is None and args.attempt_id):
            set_aside_casedb(dest)

        if v193.run_logging is not None:
            log_path = v193.run_logging.setup(log_dir=str(out / "logs"), prefix="worker")
            result["outputs"]["log"] = log_path
        print(f"🧾 job {args.job_id} 시작: {args.input}")

        video = args.input
        if isinstance(video, str):   # s3://
            tmp = Path(tempfile.mkdtemp(prefix="natam_in_"))
            video = steps.run("download", download_input, video, tmp)
        if Path(video).suffix.lower() == ".webm" and probe_duration(video) is None:
            tmp = tmp or Path(tempfile.mkdtemp(prefix="natam_in_"))
            video = steps.run("remux", remux_webm, video, tmp)
        # 엔진(LLM) 전에 길이 상한 — 넘으면 분석·과금 없이 failed. 작업별 상한(고객 900초, PM S-7)은 환경 상한을 낮출 수만 있다
        limit = min(max_video_sec(), getattr(args, "max_video_sec", None) or MAX_VIDEO_SEC_CAP)
        result["duration_sec"] = steps.run("duration_check", check_duration, video, limit)
        if getattr(args, "report_video_sec", None):   # Sandbox 만(_main 이 signer 경유일 때 넣는다)
            args.report_video_sec(result["duration_sec"])

        engine_started = True
        system = steps.run("load", mvp.CrisisConsultantSystem, report_dir=str(out),
                           **engine_stop(mvp.CrisisConsultantSystem, _last_deadline))

        runner = copyright_runner(v193, args.job_id, _last_deadline) if do_copyright else None
        report, json_path = steps.run(
            "analyze", v193.analyze_only, system, str(video),
            on_video_ready=runner.start if runner else None,
            transcript_dir=str(out / "transcripts"),
            **({"genre": args.genre} if args.genre else {}))   # 안 골랐으면 인자를 안 넘긴다(장르 인자 없는 엔진과도 동작)
        if gap := hold_length_mismatch(report or {}, result["duration_sec"]):
            result["length_mismatch"] = gap
        search = casedb_search((report or {}).get("meta") or {})
        result["casedb"]["search"] = search   # 리포트 생성이 실패해도 증거는 남게 분석 직후에
        result["outputs"]["json"] = json_path   # 생성이 예외로 끝나도 원본은 _internal/report.json 이름으로 올라간다
        result["quality"] = quality_issues(report or {})[0]   # 필수 실패로 읽은 사실. 저작권 결과를 합친 뒤 아래에서 다시 계산한다

        copyright_results = steps.run("copyright_wait", runner.result) if runner else None
        if runner:
            result["copyright_ok"] = copyright_results is not None
            # 검사가 덜 끝난 까닭(엔진 기록, 없으면 None = 모름). 고객 문구와 일일 한도는 customer_result 가 이 값으로 정한다
            result["copyright_fail_reason"] = getattr(runner, "fail_reason", None)

        # MD·PDF 도 저작권 제한 시간 초과를 말할 수 있게 까닭을 넘긴다(이 인자가 없는 옛 엔진에는 넘기지 않는다)
        why = ({"copyright_fail_reason": result["copyright_fail_reason"]} if result.get("copyright_fail_reason")
               and "copyright_fail_reason" in inspect.signature(v193.finalize_reports).parameters else {})
        saved = []   # 엔진이 JSON·MD 를 다 쓴 뒤 MD 경로를 알린다(on_saved 를 받는 엔진만). 그 뒤의 중지·시간 초과는 PDF 만 포기한다
        tell = {"on_saved": saved.append} if "on_saved" in inspect.signature(v193.finalize_reports).parameters else {}
        try:
            md_path, pdf_path = steps.run(
                "finalize", v193.finalize_reports, report, json_path, copyright_results,
                include_copyright=do_copyright, report_dir=str(out), **why, **tell, **engine_stop(v193.finalize_reports, _last_deadline))
        except WorkerInterrupted as e:
            if not saved:
                raise
            print(f"⚠️ {e.reason} — JSON·MD 는 이미 끝나 PDF 만 포기하고 결과를 올림")
            md_path, pdf_path = saved[0], None

        # PM 59차: PDF 는 MD 를 옮긴 사본이다 — 없거나 비어 있어도 분석 상태를 바꾸지 않는다. 빈 파일은 report.pdf 로 올리지 않는다
        result["pdf_ok"] = bool(pdf_path and os.path.isfile(pdf_path) and os.path.getsize(pdf_path))
        if not result["pdf_ok"]:
            print("⚠️ PDF 없음 — 분석 결과(JSON·MD)는 그대로 두고 상태는 판정으로만 정한다")
        result["outputs"].update(json=json_path, md=md_path, pdf=pdf_path if result["pdf_ok"] else None)
        result["quality"], retry_reasons, fail_reasons = quality_issues(report or {})
        q = result["quality"]
        q["axis_completeness"] = axis_completeness(report or {})
        # 전 항목 미판정이면 보여 줄 결과가 없다 → partial 이 아니라 failed(partial 이면 변환기가 거부해 고객 /result 가 500)
        all_lost = q["natam_evaluation_status"] == "failed" and not fail_reasons   # 일시 장애로만 전부 실패
        # G-05(PM 58차): 유효한 필수 판정이 있으면 Tier2 보류가 결과 전체를 버리지 않는다 → partial, 자동 재실행 없음(일시 장애가 섞여도).
        # 위험 판정이 ok·partial 이면 fail_reasons 는 Tier2 보류와 그에 딸린 일시 장애뿐이다
        # PM 60차(D59-06): 일시 장애 표시는 미과금을 입증하지 못해 다시 돌리지 않는다 → 유효한 판정이 있으면 영구 누락과 똑같이 끝낸다
        valid = has_valid_judgment(report or {})
        held_reasons = fail_reasons or [r for r in retry_reasons if r.startswith("Tier2")]
        tier2_held = bool(held_reasons) and valid
        # 필수 축 A·B 가 둘 다 실패하고 남은 판정이 없으면 C 축 기록만으로 부분 분석이라고 하지 않는다(계약: 전체 분석 실패)
        no_required = not valid and {"A", "B"} <= set(((report or {}).get("meta") or {}).get("natam_failed_axes") or []) \
            and isinstance(((report or {}).get("risk_scoring") or {}).get("items"), dict)
        ended = "failed" if (fail_reasons and not valid) or all_lost or no_required else "partial"
        # 이 문구는 customer_result.SYSTEM_FAULT_PREFIXES 와 같아야 한다 — 전에 partial(변환 불가)로 받던 일일 한도 면제 자격을 잇는다
        gap = "전 항목 미판정" if all_lost else None
        budget_hit = bool(q["llm_budget_exceeded"] or q["tier2_budget_held"])
        unknown_hit = bool(q["llm_result_unknown"]) and bool(retry_reasons or fail_reasons)
        if not all(p and os.path.isfile(p) for p in (json_path, md_path)):
            result["error"] = "리포트 3종 중 누락 있음(위 로그 참조)"   # 앞머리는 customer_result.SYSTEM_FAULT_PREFIXES 와 같아야 한다
        elif budget_hit:
            # PM 2026-12-15: 예산 소진은 자동 재실행하지 않는다(retry_later 아님). 필수 판정(NATAM)이 전부 실패했거나
            # 예산과 무관한 영구 실패가 있으면 failed, 아니면 유효한 결과가 있으므로 partial. 미판정은 SAFE 가 아니다
            what = "·".join(q["llm_budget_exceeded"]) or "tier2"
            held = f", Tier2 보류 {q['tier2_budget_held']}건" if q["tier2_budget_held"] else ""
            result["status"] = ended
            result["error"] = (f"{BUDGET_EXCEEDED}: {gap or '분석 예산 한도로 일부 미판정'}(단계 {what}{held}) — SAFE 로 읽지 말 것"
                               + (". " + ", ".join(fail_reasons + retry_reasons) if fail_reasons or retry_reasons else ""))[:500]
        elif unknown_hit:
            # PM R-D4: 결과 불명확 상한 소진 → 다시 돌리지 않는다. 유효한 결과가 있으면 partial, 영구 실패가 있으면 failed
            result["status"] = ended
            result["error"] = (f"{RESULT_UNKNOWN}: {gap or 'LLM 결과 불명확으로 일부 미판정'}(단계 {'·'.join(q['llm_result_unknown'])}) — "
                               "자동 재실행 안 함, SAFE 로 읽지 말 것. " + ", ".join(fail_reasons + retry_reasons))[:500]
        elif fail_reasons and not tier2_held:
            result["error"] = "판정 누락: " + ", ".join(fail_reasons)
        elif retry_reasons and search and (search["llm_budget_exceeded"] or search["llm_result_unknown"]):
            # PM 136차·155차(12-23 확정): 선택 기능이라도 예산 소진이나 과금 불명확이 있었으면 다시 돌리지 않는다(전체 재분석은 새 과금)
            # 앞머리에 LLM_BUDGET_EXCEEDED·LLM_RESULT_UNKNOWN 을 쓰지 않는다 — 정산 표시와 고객 등급이 필수 실패로 읽는다
            # 전 항목 미판정이면 보여 줄 결과가 없다 → failed(partial 이면 변환기가 거부해 고객 /result 가 500)
            result["status"] = "failed" if q["natam_evaluation_status"] == "failed" else "partial"
            result["error"] = ("판정 누락: " + ", ".join(retry_reasons) + " — 선택 기능의 예산 초과·결과 불명확이 겹쳐 자동 재실행 안 함, SAFE 로 읽지 말 것")[:500]
        elif retry_reasons and not valid:   # 보여 줄 판정이 없다
            result["error"] = (f"{RESULT_UNKNOWN}: {gap or '일시 장애로 미판정'}(과금 여부 확인 불가) — "
                               "자동 재실행 안 함, SAFE 로 읽지 말 것. " + ", ".join(retry_reasons))[:500]
        elif no_required:
            result["error"] = "판정 누락: 필수 축 A·B 전부 미판정 — SAFE 로 읽지 말 것"
        else:
            # partial = 리포트는 내려받을 수 있지만 완전하지 않음(저작권 실패 또는 NATAM 일부 미검사·판정 불가)
            natam = result["quality"]["natam_evaluation_status"]
            # C15 W2: 완전성을 알 수 없는 NATAM 상태(없음·미지원 값)는 ok 로 공개하지 않는다. failed(PM AP-10a, 12-29)
            unknown_natam = natam not in ("ok", "partial", "failed")
            incomplete = natam == "partial" or unknown_natam
            result["status"] = "failed" if unknown_natam else \
                "ok" if result["copyright_ok"] is not False and not incomplete and not tier2_held else "partial"
            gaps = {a: v for a, v in q["axis_completeness"].items() if not v["complete"]}
            if unknown_natam:
                result["error"] = f"NATAM 상태 미기록·알 수 없음({str(natam)[:40]}) — SAFE 로 읽지 말 것"
            elif incomplete and gaps and all(v["record_only"] for v in gaps.values()) \
                    and not (report.get("meta") or {}).get("natam_failed_axes") and result["copyright_ok"] is not False:
                # 상태는 partial 그대로(PM C-12: partial 을 ok 로 바꾸지 않음). 고객 표기만 나눈다
                items = "·".join(i for v in gaps.values() for i in v["incomplete_items"]) or "·".join(gaps)
                result["error"] = (f"{RECORD_ONLY_PARTIAL}: 기록용 항목 일부 판정 불가({items}) — 최종 등급 축은 완전, "
                                   "판정 불가 항목은 SAFE 로 읽지 말 것")[:500]
            elif incomplete:
                axes = (report.get("meta") or {}).get("natam_failed_axes") or []
                result["error"] = ("NATAM 일부 미검사: " + (f"{'·'.join(axes)}축 판정 실패" if axes
                                                             else "판정 불가 항목 있음") + " — SAFE 로 읽지 말 것")
            if tier2_held:   # 앞머리는 customer_result.TIER2_HELD 와 같아야 한다. 축 미검사 문구가 있으면 그 뒤에 붙인다(앞머리로 범위를 읽는다)
                what = "Tier2 판정 보류: " + ", ".join(held_reasons) + " — 자동 재실행 안 함"
                result["error"] = (f"{result['error']}. {what}" if result.get("error") else what)[:500]
    except WorkerInterrupted as e:
        # PM 61차 3절: 엔진이 시작된 뒤 중지되면 보낸 호출의 과금 여부를 모른다 → 다시 돌리지 않는다
        result["status"] = "failed" if engine_started else e.status
        print(f"⛔ {e.reason} → {result['status']}")   # 알람(RetryLater)이 이 문구를 센다 — 실제로 남는 상태를 찍는다
        result["error"] = e.reason
    except Exception as e:
        log_error(e, args.input)
        result["error"] = safe_error(e, args.input)[:500]   # Proxy 는 2000자를 넘는 기록을 거부한다 → 최종 상태가 남지 않는다
        if not engine_started and config_error(e):   # 무엇이 틀렸는지는 이 기록과 로그에 남는다. 고객 문구는 앞머리로만 고른다
            result["error"] = f"{SERVER_CONFIG}: {result['error']}"[:500]
        if BUDGET_EXCEEDED in str(e):   # 예산 소진이 분석 전체를 멈춤(예: 전사 403) — 재시도하지 않는다
            result["error"] = f"{BUDGET_EXCEEDED}: 분석 예산 한도로 중단. {result['error']}"[:500]
        is_transient, retry_after = transient_error(e)
        # PM R-D4·60차: 과금 여부를 모르면 자동 재실행하지 않는다(failed, 수동 재처리만). 일시 장애라도 미과금이 확실할 때만 retry_later
        # 마지막 실패가 보내기 전 거절이어도, 앞서 저작권 유료 검색을 시작했거나 LLM 응답을 받았으면 다시 돌릴 때 또 과금된다(PM 62차 검수)
        # 전사 조각은 병렬이라 다른 조각이 응답을 잃었어도 앞 조각의 거절만 올라온다 → 엔진의 결과 불명확 기록도 본다(옛 엔진에는 없을 수 있다)
        spent = bool(runner and runner.started) or bool(system and (
            system.cost.summary().get("llm_calls") or getattr(getattr(system, "client", None), "lavcca_unknown_events", None)))
        unknown = (result_unknown(e) or (is_transient and (spent or not not_billed(e)))) and BUDGET_EXCEEDED not in str(e)
        if unknown:
            # 일시 장애로 끝난 것은 PM 61차 전까지 retry_later 라 일일 한도에서 빠졌다 → failed 가 돼도 자격만 잇는다(앞머리는
            # customer_result.KEPT_EXEMPT_PREFIXES). 응답을 잃은 것(result_unknown)도 PM 72차부터 면제 후보다
            what = "LLM 결과 불명확" if result_unknown(e) else "전 항목 미판정"
            result["error"] = f"{RESULT_UNKNOWN}: {what}(과금 여부 모름) — 자동 재실행 안 함. {result['error']}"[:500]
        if is_transient and BUDGET_EXCEEDED not in str(e) and not unknown:
            result["status"] = "retry_later"
            result["retry_after_sec"] = retry_after
    finally:
        if tmp is not None:
            shutil.rmtree(tmp, ignore_errors=True)
        result["steps"] = steps.items
        result["finished_at"] = _now()
        if resource is not None:
            result["maxrss_mb"] = {"self": _maxrss_mb(resource.RUSAGE_SELF),
                                   "children": _maxrss_mb(resource.RUSAGE_CHILDREN)}
        if not engine_started:   # 보낸 유료 요청이 없다 → 모름(예약 전액)이 아니라 0
            result["llm_cost"] = {"est_usd": 0.0, "note": "엔진 실행 전 중단"}
        if system is not None:
            try:   # C15 W5: 비용 요약이 깨져도 결과 JSON·최종 상태 기록은 계속한다(정산은 Proxy 원장 기준)
                result["llm_cost"] = system.cost.summary()   # 저작권 감지기 비용은 미포함
            except Exception as e:   # noqa: BLE001
                result["llm_cost"] = {"est_usd": None, "note": f"비용 요약 실패: {type(e).__name__}"}
            unknown = unknown_llm_calls(system)
            if any(unknown.values()):
                result["llm_cost"]["unknown_calls"] = unknown
    return result


def unknown_llm_calls(system) -> dict:
    """과금 여부를 모르는 LLM 호출 수 {"required": n, "optional": n}. 엔진 meta.call_evidence(call-evidence/1)가 있으면 그것을, 없는 옛 엔진은
    응답 유실 기록만 센다. 증거 기능은 있는데 값을 못 읽으면 1(모름)로 둔다 — 0 으로 보지 않는다."""
    if not hasattr(system, "call_evidence"):
        events = getattr(getattr(system, "client", None), "lavcca_unknown_events", None)
        return {"required": len(events) if isinstance(events, (list, tuple)) else int(events or 0), "optional": 0}
    try:
        ev = system.call_evidence()
        return {k: sum(int(stage.get("unknown", 0)) for stage in ev[k].values()) for k in ("required", "optional")}
    except Exception as e:   # noqa: BLE001 — 비용 기록 때문에 분석 결과를 버리지 않는다
        print(f"⚠️ 호출 증거를 읽지 못함({type(e).__name__}) — 과금 모름으로 처리")
        return {"required": 1, "optional": 0}


PRICE_2027_FROM, PRICE_2027_IN = "2026-12-31T15:00", 0.0015   # KST 2027-01-01 0시(UTC 표기), 입력 1천 토큰당 USD. docs/PRICE_CHANGE_20270101.md


def settle_llm_usd(result: dict):
    """jobs.llm_cost_usd. 과금을 모르는 호출이 있거나 2027년에 옛 단가로 셌으면 None → DB 가 예약의 LLM 몫 전액으로 정산한다(0011). 추정액은 job_result.json 에 남는다."""
    cost = result.get("llm_cost") or {}
    if cost.get("unknown_calls") or str(result.get("error") or "").startswith(RESULT_UNKNOWN):
        return None
    used = (cost.get("price_per_1k") or {}).get("in")
    if cost.get("est_usd") and isinstance(used, (int, float)) and used < PRICE_2027_IN and _now() >= PRICE_2027_FROM:
        print("⚠️ 2027년인데 워커 단가가 옛 값 → 추정액을 정산에 쓰지 않음(PRICE_PER_1K_IN·OUT 확인)")
        return None
    return cost.get("est_usd")


_last_deadline: Deadline | None = None   # __main__ 이 분석 스레드를 기다리지 않고 끝낼지 판단


def main(argv=None) -> int:
    global _last_deadline
    args = parse_args(argv)
    deadline = _last_deadline = Deadline(args.timeout_sec).arm()
    try:
        return _main(args, deadline)
    finally:
        deadline.disarm()


def _is_loopback(url: str) -> bool:
    import urllib.parse
    return urllib.parse.urlsplit(url or "").hostname in ("127.0.0.1", "localhost")


def wait_for_signer(url: str, limit_sec: int = SIGNER_WAIT_SEC, opener=None, sleep=time.sleep, clock=time.monotonic) -> bool:
    """상태 기록 주소가 같은 태스크의 signer(127.0.0.1·localhost)면 GET /healthz 가 200 일 때까지 기다린다(1초 간격, 상한).
    다른 주소(공용 lane 의 Supabase)는 기다리지 않는다."""
    import urllib.parse
    import urllib.request
    u = urllib.parse.urlsplit(url or "")
    if u.hostname not in ("127.0.0.1", "localhost"):
        return True
    opener = opener or urllib.request.urlopen
    end = clock() + limit_sec
    while True:
        try:
            with opener(f"{u.scheme}://{u.netloc}/healthz", timeout=2) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        if clock() >= end:
            return False
        sleep(1)


def _main(args, deadline: Deadline) -> int:
    status = JobStatus.from_env()
    try:
        refused = _start(args, status)
    except WorkerInterrupted as e:   # N-076: 분석을 시작하기 전에 온 중지·시간 초과. 보낸 유료 요청이 없다 → 비용 0. 기록은 한 번만 시도한다
        print(f"⛔ 시작 전 {e.reason} → {e.status}")
        if args.attempt_id and status.enabled:
            status.update(args.job_id, attempt_id=args.attempt_id, status=e.status, finished_at=_now(), error=e.reason, llm_cost_usd=0.0)
        return EXIT_RETRY_LATER if e.status == "retry_later" else 1
    return refused if refused is not None else _analyze(args, deadline, status)


def _start(args, status) -> int | None:
    """분석해도 되면 None, 아니면 종료 코드."""
    if not status.enabled:
        print("ℹ️ Supabase 상태 기록 꺼짐 → job_result.json status_write_errors=null")
    if isinstance(args.input, str) and args.input.startswith("s3://"):
        if not status.enabled or not args.attempt_id:
            print("⚠️ ECS 실행에 Supabase 상태 기록과 --attempt-id 가 필요함 — 실행 거부")
            return 1
    if args.attempt_id and status.enabled and not wait_for_signer(status.url):
        print(f"⚠️ signer 가 {SIGNER_WAIT_SEC}초 안에 준비되지 않음 — 분석하지 않음")
        return 1
    if not args.attempt_id:
        status.update(args.job_id, status="running")   # 로컬 수동 실행(시도 없음): 예전처럼 조건 없이
    elif not status.update_retrying(args.job_id, args.attempt_id, status="running"):
        print("⚠️ 이 시도가 현재 시도가 아님(또는 기록 실패) — 분석하지 않음")
        return 1

    if args.attempt_id and _is_loopback(status.url):   # Sandbox(signer → Proxy)만. 공용 Supabase 에는 video_sec 열이 없다
        args.report_video_sec = lambda sec: status.report_video_sec(args.job_id, args.attempt_id, sec)

    drop_google_credentials()
    return None


def _analyze(args, deadline: Deadline, status) -> int:
    try:
        result = run_job(args)
    finally:
        deadline.soften()
    path = args.output_dir / "job_result.json"

    def _write():
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    # 밀려난 시도는 올리지 않는다(비용). 이 확인과 업로드 사이에 밀려나도 시도별 폴더라 현재 결과는 그대로다
    # 기록 호출 자체가 실패한 것(None)은 밀려난 것이 아니다 — 이미 돈을 쓴 결과라 올리고, 공개는 아래 최종 기록의 조건이 정한다
    if args.attempt_id and status.update_retrying(args.job_id, args.attempt_id, status="running") is False:
        print("⚠️ 업로드 전: 이 시도가 현재 시도가 아님 — 업로드 생략")
        return 1
    status.add_steps(args.job_id, result["steps"])
    result["status_write_errors"] = status.error_count()
    _write()
    if args.output_s3:
        try:
            n = upload_or_give_up(deadline, args.output_dir, args.output_s3, result["outputs"])
            result["outputs"]["s3_prefix"] = args.output_s3
            print(f"☁️  S3 업로드 {n}개 → {args.output_s3}")
        except Exception as e:
            log_error(e, args.input)
            result["status"] = "failed"
            result["error"] = f"S3 업로드 실패: {safe_error(e, args.input)}"[:500]
            _write()
            try:
                if not isinstance(e, UploadStalled):   # 멈춘 저장소에 또 보내면 최종 상태를 쓸 시간까지 쓴다
                    upload_outputs(args.output_dir, args.output_s3, result["outputs"], only={path.name})
            except Exception as e2:
                print(f"⚠️ job_result.json 재업로드 실패: {type(e2).__name__}")

    # 최종 상태는 업로드 뒤에 쓴다(웹은 ok 를 보고 report_prefix 의 파일을 받는다) — 이 기록이 곧 결과 공개.
    # 일시 오류(None)만 다시 시도한다. 0행(소유권 잃음)은 다시 시도해도 같다. 실패하면 job_result.json 만 다시 올린다
    before = status.errors
    committed = None
    for i in range(FINAL_WRITE_TRIES + len(FINAL_WRITE_MORE) if status.enabled else 0):
        wait = 2 ** i if i < FINAL_WRITE_TRIES else FINAL_WRITE_MORE[i - FINAL_WRITE_TRIES]
        if i >= FINAL_WRITE_TRIES and ((status.last_http is not None and status.last_http not in STATUS_TRANSIENT_HTTP)
                                       or (deadline.ends and time.time() + wait > deadline.ends + HARD_GRACE_SEC - FINAL_WRITE_SEC)):
            break
        if i:
            time.sleep(wait)
        committed = status.update(args.job_id, attempt_id=args.attempt_id,
                                  status=result["status"], finished_at=result["finished_at"],
                                  error=result.get("error"),
                                  report_prefix=result["outputs"].get("s3_prefix"),
                                  llm_cost_usd=settle_llm_usd(result))
        if committed is not None:
            break
    if committed is False and args.attempt_id:
        # 사용자 취소(canceled)가 먼저 썼을 수 있다 — 결과는 공개하지 않고, 정산 근거인 실제 LLM 비용만 그 시도 행에 남긴다
        status.update(args.job_id, attempt_id=args.attempt_id, when_status="canceled",
                      llm_cost_usd=settle_llm_usd(result))
    if status.errors != before:
        result["status_write_errors"] = status.error_count()
        _write()
        if result["outputs"].get("s3_prefix"):
            try:
                upload_outputs(args.output_dir, args.output_s3, result["outputs"], only={path.name})
            except Exception as e:
                print(f"⚠️ job_result.json 재업로드 실패: {type(e).__name__}")
    # 고객이 올린 파일 때문인 실패는 알람(lavcca-job-failed)에서 뺀다. 오류 글은 찍지 않는다
    by_input = str(result.get("error") or "").startswith(("VIDEO_TOO_LONG", "VIDEO_UNREADABLE", "NoSpeechError", "NoAudioError"))
    print(f"🧾 job {args.job_id} → {result['status']}{' (입력 문제)' if by_input else ''}  ({path})")
    if args.attempt_id and committed is not True:
        print("⛔ 최종 상태를 이 시도로 기록하지 못함 — 결과 미공개, 성공으로 끝내지 않는다")
        return 1
    if result["status"] == "retry_later":
        return EXIT_RETRY_LATER
    return 0 if result["status"] in ("ok", "partial") else 1


if __name__ == "__main__":
    code = main()
    if _last_deadline is not None and _last_deadline.interrupted:
        # 끊긴 분석 스레드(스레드 풀)를 인터프리터 종료가 기다리지 않게 바로 끝낸다
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)
    sys.exit(code)
