"""
유사 사례 인덱스(CASEDB_S3_URI) 설치 테스트 — S3 는 가짜, 실제 AWS·엔진 없음.

S9 E2E(2026-12-03)에서 이미지에 casedb/ 가 없어 "유사 사례 DB 0건"으로 분석됐다(ai 저장소가 casedb/ 를 gitignore).
워커가 분석 전에 S3 의 버전 고정 접두사에서 받아 엔진 옆 casedb/ 에 두는지, 해시가 다르면 하나도 두지 않는지,
실패해도 작업은 계속되는지 본다.
"""
import hashlib
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import worker  # noqa: E402
from test_attempt_isolation import DB, A as ATTEMPT  # noqa: E402
from test_worker import _fake_engine, _report, _run  # noqa: E402

FILES = {"casedb_manifest.json": b'{"count": 2}', "casedb_embeddings.npy": b"\x93NUMPY fake", "casedb_meta.jsonl": b"{}\n{}\n"}
URI = "s3://lavcca-dev-artifacts/casedb/v1/"


def _sums(files, override=None):
    lines = [f"{(override or {}).get(n) or hashlib.sha256(b).hexdigest()}  {n}" for n, b in files.items()]
    return ("\n".join(lines) + "\n").encode()


class CaseS3:
    def __init__(self, objects):
        self.objects, self.gets = objects, []

    def download_file(self, bucket, key, path):
        self.gets.append((bucket, key))
        if key not in self.objects:
            raise FileNotFoundError(key)
        Path(path).write_bytes(self.objects[key])


def _objects(sums=None, files=FILES):
    obj = {f"casedb/v1/{n}": b for n, b in files.items()}
    obj["casedb/v1/SHA256SUMS"] = sums if sums is not None else _sums(files)
    return obj


def _leftovers(parent):
    return [p.name for p in parent.iterdir() if p.name.startswith(".casedb_")]


def test_install_ok(tmp_path):
    dest = tmp_path / "app" / "casedb"
    s3 = CaseS3(_objects())
    assert worker.install_casedb(URI, dest, s3=s3) == "ok"
    assert {p.name: p.read_bytes() for p in dest.iterdir()} == FILES
    assert ("lavcca-dev-artifacts", "casedb/v1/SHA256SUMS") in s3.gets
    assert _leftovers(dest.parent) == []


def test_install_accepts_uri_without_trailing_slash_and_binary_marker(tmp_path):
    sums = b"".join(f"{hashlib.sha256(b).hexdigest()}  *{n}\n".encode() for n, b in FILES.items())
    assert worker.install_casedb(URI.rstrip("/"), tmp_path / "casedb", s3=CaseS3(_objects(sums))) == "ok"


def test_hash_mismatch_installs_nothing(tmp_path):
    dest = tmp_path / "casedb"
    bad = _sums(FILES, {"casedb_embeddings.npy": "0" * 64})
    assert worker.install_casedb(URI, dest, s3=CaseS3(_objects(bad))) == "casedb_embeddings.npy 해시 불일치"
    assert not dest.exists() and _leftovers(tmp_path) == []


def test_file_missing_from_sums_installs_nothing(tmp_path):
    dest = tmp_path / "casedb"
    sums = _sums({k: v for k, v in FILES.items() if k != "casedb_meta.jsonl"})
    assert worker.install_casedb(URI, dest, s3=CaseS3(_objects(sums))) == "SHA256SUMS 에 casedb_meta.jsonl 없음"
    assert not dest.exists()


def test_s3_error_propagates_without_leftovers(tmp_path):
    with pytest.raises(FileNotFoundError):
        worker.install_casedb(URI, tmp_path / "casedb", s3=CaseS3({}))
    assert _leftovers(tmp_path) == []


def test_existing_index_kept_when_new_one_is_bad(tmp_path):
    dest = tmp_path / "casedb"
    dest.mkdir()
    (dest / "casedb_manifest.json").write_bytes(b"old")
    worker.install_casedb(URI, dest, s3=CaseS3(_objects(_sums(FILES, {"casedb_meta.jsonl": "f" * 64}))))
    assert (dest / "casedb_manifest.json").read_bytes() == b"old"


# ── run_job 연결 ──
def _ok_engine(monkeypatch):
    _fake_engine(monkeypatch, lambda out: _report(out, adjudicated=[{"is_controversy": False}]))


def test_run_without_env_does_not_touch_s3(tmp_path, monkeypatch):
    _ok_engine(monkeypatch)
    monkeypatch.delenv("CASEDB_S3_URI", raising=False)
    monkeypatch.setattr(worker, "install_casedb", lambda *a, **k: pytest.fail("호출되면 안 됨"))
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"], res["similar_cases_index"]) == (0, "ok", "not configured")


def test_run_installs_next_to_worker(tmp_path, monkeypatch):
    _ok_engine(monkeypatch)
    monkeypatch.setenv("CASEDB_S3_URI", f" {URI} ")
    seen = []
    monkeypatch.setattr(worker, "install_casedb", lambda uri, dest: seen.append((uri, dest)) or "ok")
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"], res["similar_cases_index"]) == (0, "ok", "ok")
    assert seen == [(URI, Path(worker.__file__).resolve().parent / "casedb")]
    assert any(s["name"] == "casedb" for s in res["steps"])


@pytest.mark.parametrize("outcome", ["casedb_meta.jsonl 해시 불일치", PermissionError("AccessDenied s3://x")])
def test_run_continues_when_index_unavailable(tmp_path, monkeypatch, outcome):
    _ok_engine(monkeypatch)
    monkeypatch.setenv("CASEDB_S3_URI", URI)

    def fake(uri, dest):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome
    monkeypatch.setattr(worker, "install_casedb", fake)
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"]) == (0, "ok")
    expected = outcome if isinstance(outcome, str) else "error: PermissionError"   # 예외 메시지(경로 등)는 남기지 않는다
    assert res["similar_cases_index"] == expected


# ── ai #51: 내려받기 상태를 엔진과 job_result.json 에 전달(T10·T11) ─────────────────────────
class AwsError(Exception):
    def __init__(self, code):
        super().__init__("AccessDenied s3://secret/path")
        self.response = {"Error": {"Code": code}}


def _contract_engine(monkeypatch, app, seen):
    """계약 §9 대로 환경변수를 먼저 읽는 새 엔진 흉내. seen 에 받은 값과, 옛 엔진이라면 읽었을 파일이 있는지를 남긴다."""
    def analyze(out):
        status, reason = (os.environ.get(k) for k in worker.CASEDB_ENV)
        stale = (app / "casedb" / "casedb_manifest.json").exists()
        seen.append((status, reason, stale))
        search = {"not_configured": ("not_used", "NOT_CONFIGURED"), "failed": ("load_failed", reason),
                  "ok": ("no_match", None) if stale else ("load_failed", "LOAD_ERROR")}[status]
        rep, p = _report(out, adjudicated=[{"is_controversy": False}])
        rep["meta"]["similar_index"] = {"status": search[0], "reason": search[1], "limits": [], "llm_budget_exceeded": [], "llm_result_unknown": []}
        return rep, p
    _fake_engine(monkeypatch, analyze)


def _managed(tmp_path, monkeypatch):
    """dispatcher 가 띄운 실행처럼: 시도 번호 + 상태 기록 연결."""
    db = DB(attempt_id=ATTEMPT)
    monkeypatch.setattr(worker.JobStatus, "from_env", classmethod(lambda cls: cls("https://x.supabase.co", "sb_secret_TEST", session=db)))
    return _run(tmp_path, monkeypatch, "--attempt-id", ATTEMPT)


@pytest.fixture
def app(tmp_path, monkeypatch):
    """워커가 놓인 폴더(이미지의 /app). 옛 사례집이 남아 있고, 이전 값이 환경변수에 남아 있다."""
    d = tmp_path / "app"
    (d / "casedb").mkdir(parents=True)
    for n in FILES:
        (d / "casedb" / n).write_bytes(b"old")
    monkeypatch.setattr(worker, "__file__", str(d / "worker.py"))
    for k, v in zip(worker.CASEDB_ENV, ("ok", "이전 작업 값")):
        monkeypatch.setenv(k, v)
    return d


@pytest.mark.parametrize("make,reason", [
    (lambda: _objects(_sums(FILES, {"casedb_meta.jsonl": "f" * 64})), "HASH_MISMATCH"),
    (lambda: _objects(_sums({k: v for k, v in FILES.items() if k != "casedb_meta.jsonl"})), "FILE_MISSING"),
    (lambda: AwsError("404"), "FILE_MISSING"), (lambda: AwsError("403"), "DOWNLOAD_FAILED"), (lambda: TimeoutError("x"), "DOWNLOAD_FAILED")])
def test_failed_download_reaches_engine_and_never_uses_old_index(tmp_path, monkeypatch, app, make, reason):
    seen, src, real = [], make(), worker.install_casedb
    monkeypatch.setenv("CASEDB_S3_URI", URI)

    def install(uri, dest):
        if isinstance(src, Exception):
            raise src
        return real(uri, dest, s3=CaseS3(src))
    monkeypatch.setattr(worker, "install_casedb", install)
    _contract_engine(monkeypatch, app, seen)
    code, res = _run(tmp_path, monkeypatch)
    assert seen == [("failed", reason, False)]                                   # 옛 엔진이 읽을 자리에도 없다
    assert (code, res["status"], res["casedb"]["download"]) == (0, "ok", {"status": "failed", "reason": reason})
    assert (res["casedb"]["search"]["status"], res["casedb"]["search"]["reason"]) == ("load_failed", reason)
    kept = list(app.glob(".casedb_unused_*/casedb/casedb_manifest.json"))
    assert [p.read_bytes() for p in kept] == [b"old"] and "secret" not in str(res)   # 지우지 않았다, 경로는 남기지 않는다


def test_partly_replaced_index_is_set_aside(tmp_path, monkeypatch, app):
    """세 파일을 옮기다 끊기면 새 파일과 옛 파일이 섞인다 → 그 폴더도 쓰지 않는다."""
    seen, real = [], worker.install_casedb
    monkeypatch.setenv("CASEDB_S3_URI", URI)

    def install(uri, dest):
        moves, rep = [], os.replace
        with monkeypatch.context() as m:
            m.setattr(os, "replace", lambda a, b: moves.append(b) or (rep(a, b) if len(moves) < 2 else 1 / 0))
            return real(uri, dest, s3=CaseS3(_objects()))
    monkeypatch.setattr(worker, "install_casedb", install)
    _contract_engine(monkeypatch, app, seen)
    assert _run(tmp_path, monkeypatch)[1]["status"] == "ok" and seen == [("failed", "DOWNLOAD_FAILED", False)]


def test_ok_and_not_configured_are_explicit(tmp_path, monkeypatch, app):
    seen, real = [], worker.install_casedb
    monkeypatch.setattr(worker, "install_casedb", lambda uri, dest: real(uri, dest, s3=CaseS3(_objects())))
    _contract_engine(monkeypatch, app, seen)
    monkeypatch.setenv("CASEDB_S3_URI", URI)
    res = _run(tmp_path, monkeypatch)[1]
    assert (res["status"], res["casedb"]["download"], res["casedb"]["search"]["status"]) == ("ok", {"status": "ok", "reason": None}, "no_match")
    monkeypatch.setenv("CASEDB_S3_URI", " ")
    res = _managed(tmp_path, monkeypatch)[1]
    assert (res["status"], res["casedb"]["download"], res["casedb"]["search"]["status"]) == ("ok", {"status": "not_configured", "reason": None}, "not_used")
    assert seen == [("ok", None, True), ("not_configured", None, False)]         # 이전 값이 남지 않는다. 쓰지 않기로 했으면 남은 파일도 못 읽는다
    kept = {p.name: p.read_bytes() for p in app.glob(".casedb_unused_*/casedb/*")}
    assert kept == FILES                                                          # 지우지 않고 옮겼다


def test_engine_load_failure_after_ok_download_keeps_job_ok(tmp_path, monkeypatch, app):
    seen = []
    monkeypatch.setenv("CASEDB_S3_URI", URI)
    monkeypatch.setattr(worker, "install_casedb", lambda uri, dest: os.replace(dest, dest.parent / "x") or "ok")
    _contract_engine(monkeypatch, app, seen)
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"], res["casedb"]["download"]["status"]) == (0, "ok", "ok")
    assert (res["casedb"]["search"]["status"], res["casedb"]["search"]["reason"]) == ("load_failed", "LOAD_ERROR")


def test_early_exit_does_not_claim_a_download_result(tmp_path, monkeypatch, app):
    """엔진 전 단계에서 끝남: 확인 전이면 None, 받는 도중 중지되면 failed('사용 안 함' 아님)."""
    _ok_engine(monkeypatch)
    monkeypatch.setenv("CASEDB_S3_URI", URI)
    with monkeypatch.context() as m:
        m.setattr(worker, "require_env", lambda *a: 1 / 0)
        assert _run(tmp_path, m)[1]["casedb"] == {"download": None, "search": None}

    def stopped(uri, dest):
        raise worker.WorkerInterrupted("retry_later", "태스크 중지 요청(SIGTERM)")
    monkeypatch.setattr(worker, "install_casedb", stopped)
    res = _run(tmp_path, monkeypatch)[1]
    assert (res["status"], res["casedb"]) == ("retry_later", {"download": {"status": "failed", "reason": "DOWNLOAD_FAILED"}, "search": None})


def test_direct_run_without_uri_leaves_the_users_index_alone(tmp_path, monkeypatch, app):
    """직접 실행(시도 번호 없음)에서 사용자가 넣어 둔 사례집은 옮기지 않는다 — 폴더를 볼륨으로 연결해도 작업이 실패하지 않는다."""
    seen = []
    monkeypatch.delenv("CASEDB_S3_URI", raising=False)
    monkeypatch.setattr(worker, "set_aside_casedb", lambda dest: pytest.fail("옮기면 안 됨"))
    _contract_engine(monkeypatch, app, seen)
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"], seen) == (0, "ok", [("not_configured", None, True)])
    assert {p.name for p in (app / "casedb").iterdir()} == set(FILES)


@pytest.mark.parametrize("uri", [URI, ""])
def test_unmovable_old_index_stops_before_analysis(tmp_path, monkeypatch, app, uri):
    monkeypatch.setenv("CASEDB_S3_URI", uri)
    monkeypatch.setattr(worker, "install_casedb", lambda uri, dest: "casedb_meta.jsonl 해시 불일치")
    monkeypatch.setattr(worker, "set_aside_casedb", lambda dest: (_ for _ in ()).throw(PermissionError("x")))
    _fake_engine(monkeypatch, lambda out: pytest.fail("분석하면 안 됨"))
    code, res = _managed(tmp_path, monkeypatch)
    assert (code, res["status"]) == (1, "failed")
