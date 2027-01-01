"""
실행 시도(attempt)별 소유권·S3 결과 격리 — 워커 두 개(이전 A, 새 B)를 같은 가짜 DB·S3 위에서 엇갈리게 돌린다.
엔진·AWS·Supabase 는 가짜. DB 가짜는 PostgREST PATCH 의 필터(id·status·실행 식별자)를 실제로 적용하고 Content-Range 로 답한다.
"""
import functools
import json
import sys
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_worker import _fake_engine, _report, worker   # noqa: E402

# 실행 식별자(워커 인자 ↔ jobs 컬럼). 세대 식별 방식이 바뀌면 여기만 바꾼다
ATTEMPT_ARG, ATTEMPT_COL = "--attempt-id", "attempt_id"
A, B = "0b7f2a3e-1111-4c1a-9d2e-00000000000a", "0b7f2a3e-2222-4c1a-9d2e-00000000000b"
LAKE = "s3://lake/ai-output/j1/"


def out_prefix(attempt):
    return f"{LAKE}attempts/{attempt}/"


class Resp:
    def __init__(self, status, content_range=None):
        self.status_code, self.text = status, ""
        self.headers = {"Content-Range": content_range} if content_range else {}


class DB:
    """jobs 1행 + PostgREST PATCH 필터 해석. fail_patches: 앞으로 n 번의 PATCH 를 HTTP 503 으로."""
    def __init__(self, **job):
        self.job = dict(id="j1", status="running", report_prefix=None, **job)
        self.patches, self.fail_patches = [], 0

    def request(self, method, url, json=None, timeout=None, headers=None):
        if method != "PATCH":
            return Resp(201)
        if self.fail_patches:
            self.fail_patches -= 1
            return Resp(503)
        q = dict(parse_qsl(urlsplit(url).query))
        match = all(str(self.job.get(k)) == unquote(v)[3:] for k, v in q.items() if v.startswith("eq."))
        self.patches.append((q, json, match))
        if match:
            self.job.update(json)
        return Resp(204, "0-0/1" if match else "*/0")


class S3:
    """키 → 내용(어느 시도가 썼는지). on_upload(key) 로 업로드 도중 끼어들 수 있다."""
    def __init__(self):
        self.objects, self.on_upload = {}, None

    def upload_file(self, path, bucket, key, ExtraArgs=None):
        if self.on_upload:
            hook, self.on_upload = self.on_upload, None
            hook(key)
        self.objects[key] = Path(path).read_bytes()

    def download_file(self, bucket, key, path):
        Path(path).write_bytes(b"video")


@pytest.fixture
def lab(monkeypatch, tmp_path):
    db, s3 = DB(**{ATTEMPT_COL: A}), S3()
    monkeypatch.setattr(worker.JobStatus, "from_env", classmethod(
        lambda cls: cls("https://x.supabase.co", "sb_secret_TEST", session=db)))
    monkeypatch.setattr(worker, "download_input", functools.partial(worker.download_input, s3=s3))
    monkeypatch.setattr(worker, "upload_outputs", functools.partial(worker.upload_outputs, s3=s3))
    for k in ("GOOGLE_CREDENTIALS_JSON", "SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY"):
        monkeypatch.delenv(k, raising=False)

    def run(attempt, tag):
        """tag: 이 시도의 PDF 내용(누구의 결과인지 구별)."""
        _fake_engine(monkeypatch, lambda out: _report(out, adjudicated=[{"is_controversy": False}]))
        real_finalize = sys.modules["mvp_ver_1_9_3"].finalize_reports

        def finalize(*a, **k):
            md, pdf = real_finalize(*a, **k)
            Path(pdf).write_bytes(tag)
            return md, pdf
        sys.modules["mvp_ver_1_9_3"].finalize_reports = finalize
        return worker.main(["--job-id", "j1", "--input", "s3://up/uploads/j1/a.mp4",
                            "--output-dir", str(tmp_path / tag.decode()), "--no-copyright",
                            "--output-s3", out_prefix(attempt), ATTEMPT_ARG, attempt])

    def take_over(attempt):
        """reconcile 재투입 → dispatcher 가 새 시도로 잡음(queued→running, 새 식별자)."""
        db.job.update(status="running", **{ATTEMPT_COL: attempt})

    return type("Lab", (), {"db": db, "s3": s3, "run": staticmethod(run), "take_over": staticmethod(take_over)})


def published_pdf(lab):
    """웹이 받는 PDF = report_prefix 아래 report.pdf."""
    prefix = lab.db.job["report_prefix"]
    return lab.s3.objects.get(prefix[len("s3://lake/"):] + "report.pdf")


# ── 1·2·3. 이전 워커가 업로드 도중 밀려나고, 새 워커가 끝낸 뒤 이전 워커의 PDF 가 늦게 도착 ──────────
def test_late_upload_from_stale_attempt_cannot_replace_published_report(lab):
    def new_attempt_runs_meanwhile(key):
        lab.take_over(B)
        assert lab.run(B, b"B") == 0                 # 새 시도는 정상 완료·공개
    lab.s3.on_upload = new_attempt_runs_meanwhile    # A 는 소유권 확인을 통과한 뒤 첫 업로드에서 멈춰 있었다
    code_a = lab.run(A, b"A")
    assert lab.db.job["status"] == "ok" and lab.db.job[ATTEMPT_COL] == B
    assert lab.db.job["report_prefix"] == out_prefix(B)
    assert published_pdf(lab) == b"B"                # 고객이 받는 것은 새 시도의 결과
    assert code_a != 0                               # 밀려난 시도는 성공으로 끝내지 않는다


# ── 4. 오래된 워커는 최종 결과 경로·상태를 바꾸지 못한다 ───────────────────────────
def test_stale_attempt_cannot_change_final_result(lab):
    lab.take_over(B)
    lab.db.job.update(status="ok", report_prefix=out_prefix(B))
    assert lab.run(A, b"A") != 0
    assert lab.db.job["status"] == "ok" and lab.db.job["report_prefix"] == out_prefix(B)
    assert not [k for k in lab.s3.objects if f"/{A}/" in k]   # 시작 확인에서 멈춤 — 업로드도 없음


# ── 5. 업로드는 끝났는데 최종 DB 갱신이 실패 ─────────────────────────────────────
def test_final_write_retries_transient_failure(lab, monkeypatch):
    monkeypatch.setattr(worker.time, "sleep", lambda s: None)
    real = lab.db.request
    calls = {"n": 0}

    def flaky(method, url, **kw):
        if method == "PATCH" and "finished_at" in (kw.get("json") or {}):
            calls["n"] += 1
            if calls["n"] == 1:
                return Resp(503)
        return real(method, url, **kw)
    monkeypatch.setattr(lab.db, "request", flaky)
    assert lab.run(A, b"A") == 0
    assert lab.db.job["status"] == "ok" and lab.db.job["report_prefix"] == out_prefix(A)


@pytest.mark.parametrize("fails,left,ends", [(6, None, "ok"), (6, 30, "running"), (99, None, "running")])
def test_final_write_waits_out_a_longer_db_outage_within_the_hard_stop(lab, monkeypatch, fails, left, ends):
    """N-065: 약 1분 끊긴 DB 도 기다린다. 강제 종료까지 남은 시간이 모자라면 더 기다리지 않고, 끝없이 시도하지도 않는다."""
    slept, n, real = [], {"n": 0}, lab.db.request
    monkeypatch.setattr(worker.time, "sleep", slept.append)
    if left is not None:   # 최종 기록 시작 때 추가 대기에 쓸 수 있는 시간을 left - 30 초로
        monkeypatch.setattr(worker, "FINAL_WRITE_SEC", 3600 + worker.HARD_GRACE_SEC - left)

    def flaky(method, url, **kw):
        if method == "PATCH" and "finished_at" in (kw.get("json") or {}):
            n["n"] += 1
            if n["n"] <= fails:
                return Resp(503)
        return real(method, url, **kw)
    monkeypatch.setattr(lab.db, "request", flaky)
    code = lab.run(A, b"A")
    assert lab.db.job["status"] == ends and (code == 0) is (ends == "ok")
    assert n["n"] <= worker.FINAL_WRITE_TRIES + len(worker.FINAL_WRITE_MORE) and sum(slept) + 10 * n["n"] < worker.HARD_GRACE_SEC


def test_final_write_failure_is_not_reported_as_success(lab, monkeypatch):
    """계속 실패하면 0 으로 끝내지 않는다 → task_stopped(같은 시도)가 failed 로. 결과 파일은 그 시도 폴더에만 남고 공개되지 않는다."""
    monkeypatch.setattr(worker.time, "sleep", lambda s: None)
    real = lab.db.request

    def down(method, url, **kw):
        if method == "PATCH" and "finished_at" in (kw.get("json") or {}):
            return Resp(503)
        return real(method, url, **kw)
    monkeypatch.setattr(lab.db, "request", down)
    assert lab.run(A, b"A") != 0
    assert lab.db.job["status"] == "running" and lab.db.job["report_prefix"] is None
    result = json.loads(lab.s3.objects[f"ai-output/j1/attempts/{A}/_internal/job_result.json"])
    assert result["status_write_errors"] >= 1


# ── 출력 경로와 실행 식별자가 어긋나면 시작하지 않는다 ────────────────────────────
@pytest.mark.parametrize("output", [LAKE, out_prefix(B), "s3://lake/ai-output/j2/attempts/" + A + "/"])
def test_output_prefix_must_be_this_attempts_folder(lab, output):
    with pytest.raises(SystemExit):
        worker.parse_args(["--job-id", "j1", "--input", "s3://up/uploads/j1/a.mp4", "--output-dir", "o",
                           "--output-s3", output, ATTEMPT_ARG, A])


# ── 사용자 취소(0016)가 먼저 쓴 시도: 결과는 공개하지 않고 실제 LLM 비용만 남긴다(정산 근거) ──────────
def test_canceled_attempt_records_llm_cost_only(lab):
    def user_cancels_meanwhile(key):
        lab.db.job.update(status="canceled", error="사용자 취소(running)")
    lab.s3.on_upload = user_cancels_meanwhile
    assert lab.run(A, b"A") != 0
    assert lab.db.job["status"] == "canceled" and lab.db.job["report_prefix"] is None   # 공개 안 됨
    q, body, matched = lab.db.patches[-1]
    assert q["status"] == "eq.canceled" and q["attempt_id"] == f"eq.{A}" and set(body) == {"llm_cost_usd"} and matched


@pytest.mark.parametrize("stuck_at,published", [("report.md", False), (None, True)])
def test_stuck_upload_records_failure_and_real_cost_before_the_hard_stop(lab, monkeypatch, stuck_at, published):
    """업로드가 끝까지 멈추면 강제 종료 전에 failed 와 실제 비용을 남긴다. 다시 올리지 않고, 결과는 공개하지 않는다. 멈추지 않으면 전과 같다."""
    import threading
    stop, tried = threading.Event(), []
    real = lab.s3.upload_file

    def upload_file(path, bucket, key, ExtraArgs=None):
        tried.append(key.rsplit("/", 1)[-1])
        if stuck_at and key.endswith(stuck_at):
            stop.wait(20)
            raise ConnectionError("시험 끝")
        real(path, bucket, key, ExtraArgs)
    lab.s3.upload_file = upload_file
    monkeypatch.setattr(worker, "FINAL_WRITE_SEC", 3600 + worker.HARD_GRACE_SEC - 2)   # 시작 약 2초 뒤에 그만 기다린다
    try:
        code = lab.run(A, b"A")
        assert (code, lab.db.job["status"], bool(lab.db.job.get("report_prefix"))) == ((0, "ok", True) if published else (1, "failed", False))
        assert lab.db.job["llm_cost_usd"] is not None and len(tried) == len(set(tried))
        assert worker._last_deadline.interrupted is not published   # __main__ 이 멈춘 스레드를 기다리지 않는다
        if not published:
            assert lab.db.job["error"].startswith("S3 업로드 실패: UploadStalled")
    finally:
        stop.set()


def test_upload_that_fails_after_some_files_is_not_published_but_keeps_the_real_cost(lab):
    """일부만 올라간 뒤 실패: 올라간 파일은 그 시도 폴더에만 남고 공개되지 않는다. 비용은 남는다."""
    real = lab.s3.upload_file

    def upload_file(path, bucket, key, ExtraArgs=None):
        if key.endswith("report.pdf"):
            raise ConnectionError("끊김")
        real(path, bucket, key, ExtraArgs)
    lab.s3.upload_file = upload_file
    assert lab.run(A, b"A") == 1
    assert lab.db.job["status"] == "failed" and lab.db.job["report_prefix"] is None and lab.db.job["llm_cost_usd"] is not None
    assert lab.s3.objects and all(k.startswith(f"ai-output/j1/attempts/{A}/") for k in lab.s3.objects)


@pytest.mark.parametrize("db_down", [False, True])
def test_stuck_upload_keeps_the_hard_stop_and_never_claims_success(lab, monkeypatch, db_down):
    """멈춘 업로드 뒤 비용 기록까지 실패하면 상태를 바꾸지 못한 채 1 로 끝난다 → 종료 이벤트가 failed 로, 정산은 전액(지금 규칙).
    강제 종료 시각은 그대로이고, 최종 기록은 정해진 횟수만 시도하며, 한 시도의 마지막 상태는 한 번만 쓰인다."""
    import threading
    stop, final, real = threading.Event(), [], lab.db.request

    def request(method, url, **kw):
        if method == "PATCH" and "finished_at" in (kw.get("json") or {}):
            final.append(kw["json"])
            if db_down:
                return Resp(503)
        return real(method, url, **kw)
    monkeypatch.setattr(lab.db, "request", request)
    monkeypatch.setattr(worker.time, "sleep", lambda s: None)
    lab.s3.upload_file = lambda *a, **k: stop.wait(20)
    monkeypatch.setattr(worker, "FINAL_WRITE_SEC", 3600 + worker.HARD_GRACE_SEC - 2)
    try:
        assert lab.run(A, b"A") == 1
        assert lab.db.job["status"] == ("running" if db_down else "failed") and lab.db.job["report_prefix"] is None
        assert len(final) == (worker.FINAL_WRITE_TRIES if db_down else 1) and all(f["llm_cost_usd"] is not None for f in final)
        assert worker._last_deadline._hard.interval == worker._last_deadline.timeout_sec + worker.HARD_GRACE_SEC
    finally:
        stop.set()


def test_the_time_kept_for_the_last_write_covers_every_retry():
    assert worker.FINAL_WRITE_TRIES * 10 + sum(2 ** i for i in range(1, worker.FINAL_WRITE_TRIES)) < worker.FINAL_WRITE_SEC < worker.HARD_GRACE_SEC
